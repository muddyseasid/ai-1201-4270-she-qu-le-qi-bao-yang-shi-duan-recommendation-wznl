from ..schema import ContractError, instant, number
from ..schema import number
from .contracts import applicable


def select_reading(report, at, version):
    if not report:
        return None, 'absent'
    policy = version.values
    if report['time'] > at:
        return None, 'future'
    if at - report['time'] >= policy['max_age']:
        return None, 'expired'
    if report['major'] == policy.get('major', 2) and report['unit'] == policy['canonical']:
        return report['value'], 'native'
    if report['major'] == 1 and report['unit'] == policy['legacy']:
        return report['value'] * policy['factor'], 'legacy'
    return None, 'unmapped'


def evaluate_telemetry(frame, policies):
    rows = applicable(frame, policies)
    if not rows:
        return
    sheet = rows[0]
    clock = min(frame.demand.at, instant(frame.demand.repair_facts.get('report_at', frame.demand.at), 'report_at'))
    for ref, entry in list(frame.available_benches.items()):
        value, status = select_reading(entry.repair_facts.get('turnover_report'), clock, sheet)
        if value is not None and value > sheet.values['maximum']:
            value, status = None, 'range'
        if value is None:
            frame.turnaround_issues['fallback_bench' + '_' + status] += 1
            value = sheet.values['fallback']
        score = contribution(value, sheet.values['maximum']) * sheet.weight
        trace = {'value': round(value, 8), 'source': status, 'rule': sheet.ref,
                 'version': frame.bench_profiles.get('booking_feature_map', {}).get('version', 0)}
        frame.available_benches[ref] = entry.vote('expected_turnover', score, feature_view=trace)


def contribution(value, maximum):
    return 1 - value / maximum

def check_legacy_missing(record, maximum):
    measured = record.repair_facts.get('legacy_missing')
    if measured is None:
        return None
    maximum = number(maximum, 'max_missing_fields', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.37 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_station_clock_bias(record, maximum):
    measured = record.repair_facts.get('station_clock_bias')
    if measured is None:
        return None
    maximum = number(maximum, 'max_clock_bias', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (5.0 + clearance)
    return 0.31 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_observed_repairs(record, minimum):
    measured = record.repair_facts.get('observed_repairs')
    if measured is None:
        return None
    minimum = number(minimum, 'min_observed_repairs', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (6.0 + clearance)
    return 0.29 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_quality_band(record, target):
    measured = record.repair_facts.get('quality_band')
    if measured is None:
        return None
    target = number(target, 'expected_report_quality', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 2.0:
        return None
    ratio = 1 - gap / 2.0
    return 0.32 * ratio, {'units': 'grade', 'observed': measured,
                               'request': target, 'constraint': 'near'}


def operational_constraints(frame):
    checks = (
        ('max_missing_fields', check_legacy_missing, 'legacy_missing'),
        ('max_clock_bias', check_station_clock_bias, 'station_clock_bias'),
        ('min_observed_repairs', check_observed_repairs, 'observed_repairs'),
        ('expected_report_quality', check_quality_band, 'quality_band'),
    )
    filtered = [(field, evaluator, metric, frame.demand.repair_facts[field]) for field, evaluator, metric in checks
                if field in frame.demand.repair_facts]
    if not filtered:
        return
    for ref, entry in list(frame.available_benches.items()):
        explanations = dict(entry.repair_facts.get('criteria', {}))
        credibility = []
        for field, verify, metric, value in filtered:
            admissible = verify(entry, value)
            if admissible is None:
                frame.reject(ref, metric + '_constraint')
                break
            weight, proof = admissible
            explanations[field] = proof | {'field': metric, 'stage': 'booking_feature_map'}
            credibility.append(weight)
        else:
            frame.available_benches[ref] = entry.vote('booking_feature_map_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_telemetry(frame, policies)
