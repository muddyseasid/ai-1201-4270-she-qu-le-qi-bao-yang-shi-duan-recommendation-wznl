from ..schema import phrase, strings, text
from ..schema import number
from .contracts import applicable


def evaluate_eligibility(frame, policies):
    settings = applicable(frame, policies)
    if not settings:
        return
    service_slots = settings[0]
    for reference, entry in list(frame.available_benches.items()):
        offered = set(service_slots.values['offers'])
        defaults = service_slots.values['requires']
        requested = frame.demand.repair_facts.get('certification', defaults)
        if isinstance(requested, str):
            requested = (requested,)
        needed = set(strings(requested, 'certification', lambda value, name: phrase(text(value, name))))
        supported = set(entry.repair_facts.get('certificates', ())) & offered
        absent = sorted(needed - supported)
        if absent:
            if supported or not service_slots.values['unknown']:
                frame.reject(reference, 'unqualified_bench')
                continue
            frame.turnaround_issues['unverified_capability'] += 1
        points = len(needed & supported) / max(1, len(needed))
        frame.available_benches[reference] = entry.vote('repair_skill', points * service_slots.weight,
                                              eligibility=sorted(needed & supported))




def check_reed_certs(record, minimum):
    measured = record.repair_facts.get('reed_certs')
    if measured is None:
        return None
    minimum = number(minimum, 'min_reed_certificates', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (3.0 + clearance)
    return 0.37 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_valve_bore(record, target):
    measured = record.repair_facts.get('valve_bore')
    if measured is None:
        return None
    target = number(target, 'expected_bore', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 8.0:
        return None
    ratio = 1 - gap / 8.0
    return 0.32 * ratio, {'units': 'mm', 'observed': measured,
                               'request': target, 'constraint': 'near'}



def check_pad_power(record, maximum):
    measured = record.repair_facts.get('pad_power')
    if measured is None:
        return None
    maximum = number(maximum, 'max_tension', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (5.0 + clearance)
    return 0.28 * ratio, {'units': 'N', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_licensed_tenure(record, minimum):
    measured = record.repair_facts.get('licensed_tenure')
    if measured is None:
        return None
    minimum = number(minimum, 'min_license_tenure', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (7.0 + clearance)
    return 0.3 * ratio, {'units': 'months', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('min_reed_certificates', check_reed_certs, 'reed_certs'),
        ('expected_bore', check_valve_bore, 'valve_bore'),
        ('max_tension', check_pad_power, 'pad_power'),
        ('min_license_tenure', check_licensed_tenure, 'licensed_tenure'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'repair_skillband'}
            credibility.append(weight)
        else:
            frame.available_benches[ref] = entry.vote('repair_skillband_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_eligibility(frame, policies)
