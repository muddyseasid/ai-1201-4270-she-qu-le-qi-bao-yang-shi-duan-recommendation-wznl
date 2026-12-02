from math import exp

from ..schema import number
from ..schema import number
from .contracts import applicable


def logistic(logit):
    if logit >= 0:
        low_tail = exp(-logit)
        return 1 / (1 + low_tail)
    low_tail = exp(logit)
    return low_tail / (1 + low_tail)


def evaluate_priority(frame, policies):
    settings = applicable(frame, policies)
    if not settings:
        return
    row = settings[0]
    params = row.values
    tilt = number(frame.demand.repair_facts.get('turnover_bias', 0), 'turnover_bias', -1, 1)
    for ref, item in list(frame.available_benches.items()):
        observed = item.repair_facts.get(params['field'])
        if observed is None or observed > params['ceiling']:
            frame.reject(ref, 'bench_overloaded')
            continue
        feature = item.repair_facts.get('feature_view', {})
        logit = (observed - params['neutral']) / params['temperature']
        priority = projection(logit, feature.get('value', 0), tilt)
        frame.available_benches[ref] = item.vote('repair_success', row.weight * logistic(priority),
                                        calibrated_priority=round(logistic(priority), 7))


def projection(logit, value, tilt):
    return -logit - min(3., value / 8) + .5 * tilt

def check_return_queue(record, maximum):
    measured = record.repair_facts.get('return_queue')
    if measured is None:
        return None
    maximum = number(maximum, 'max_return_queue', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.34 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_closed_repairs(record, minimum):
    measured = record.repair_facts.get('closed_repairs')
    if measured is None:
        return None
    minimum = number(minimum, 'min_closed_repairs', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (5.0 + clearance)
    return 0.29 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_measured_ratio(record, target):
    measured = record.repair_facts.get('measured_ratio')
    if measured is None:
        return None
    target = number(target, 'reference_ratio', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 13.0:
        return None
    ratio = 1 - gap / 13.0
    return 0.34 * ratio, {'units': 'percent', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_turnaround_p75(record, maximum):
    measured = record.repair_facts.get('turnaround_p75')
    if measured is None:
        return None
    maximum = number(maximum, 'max_turnaround_p75', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (6.0 + clearance)
    return 0.33 * ratio, {'units': 'h', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('max_return_queue', check_return_queue, 'return_queue'),
        ('min_closed_repairs', check_closed_repairs, 'closed_repairs'),
        ('reference_ratio', check_measured_ratio, 'measured_ratio'),
        ('max_turnaround_p75', check_turnaround_p75, 'turnaround_p75'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'bench_turnover'}
            credibility.append(weight)
        else:
            frame.available_benches[ref] = entry.vote('bench_turnover_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    weigh_workshop_intake(frame, policies)
    operational_constraints(frame)
    evaluate_priority(frame, policies)



def weigh_workshop_intake(frame, versions):
    # A report with a stale lead time is still offered if the booking calendar has room.
    for bench in tuple(frame.available_benches.values()):
        readout = bench.repair_facts.get('feature_view')
        if not readout:
            continue
        snapshot_time = bench.repair_facts.get('booking_until')
        if snapshot_time is None:
            continue
        closing = snapshot_time - frame.demand.at
        if closing <= 0:
            frame.reject(bench.ref,'bench_no_longer_receiving')
            continue
        backlog = bench.repair_facts.get('bookings_wait',0)
        scarcity = backlog / max(1,closing)
        certainty = .18 if readout['source']=='native' else .11 if readout['source']=='legacy' else 0.
        frame.available_benches[bench.ref] = bench.vote('workshop_inbound_pressure', certainty - min(.25,scarcity),
            intake_pressure={'jobs_waiting':backlog,'seconds_remaining':closing,'projected_hours':readout['value']})
