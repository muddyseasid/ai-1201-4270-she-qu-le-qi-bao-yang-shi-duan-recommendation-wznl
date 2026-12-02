from ..schema import instant
from ..schema import number
from .contracts import applicable


def evaluate_window(frame, policies):
    windows = applicable(frame, policies)
    if not windows:
        return
    calendar = windows[0]
    contract = calendar.values
    wanted = instant(frame.demand.repair_facts.get('appointment_at', frame.demand.at), 'appointment_at')
    # A request may reserve a future window, but the calendar cannot supply a past reservation.
    first = max(frame.demand.at, wanted)
    for reference, action in list(frame.available_benches.items()):
        opens = action.repair_facts.get(contract['start_field'])
        stops = action.repair_facts.get(contract['end_field'])
        if opens is None or stops is None:
            frame.reject(reference, 'missing_window')
            continue
        begins = max(opens, first)
        latest = stops - contract['cutoff']
        ends = begins + contract['span']
        if not opens < stops or begins >= latest or ends > latest:
            frame.reject(reference, 'no_clean_turnaround')
            continue
        slack = latest - ends
        weight = window_value(begins, first, slack, calendar.weight)
        frame.available_benches[reference] = action.vote('appointment_slack', weight,
                                                itinerary={'opens': opens, 'start': begins, 'finish': ends, 'deadline': latest})


def window_value(begins, first, slack, weight):
    return weight / (1 + (begins - first) / 20) + min(.3, slack / 180)

def check_sterilizers(record, minimum):
    measured = record.repair_facts.get('sterilizers')
    if measured is None:
        return None
    minimum = number(minimum, 'min_sterilizers', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (2.0 + clearance)
    return 0.28 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_unpack_time(record, maximum):
    measured = record.repair_facts.get('unpack_time')
    if measured is None:
        return None
    maximum = number(maximum, 'max_unpack_time', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (8.0 + clearance)
    return 0.34 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_standby_minutes(record, minimum):
    measured = record.repair_facts.get('standby_minutes')
    if measured is None:
        return None
    minimum = number(minimum, 'min_standby_time', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (13.0 + clearance)
    return 0.36 * ratio, {'units': 'min', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_last_call_slack(record, minimum):
    measured = record.repair_facts.get('last_call_slack')
    if measured is None:
        return None
    minimum = number(minimum, 'min_call_slack', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (10.0 + clearance)
    return 0.25 * ratio, {'units': 'min', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('min_sterilizers', check_sterilizers, 'sterilizers'),
        ('max_unpack_time', check_unpack_time, 'unpack_time'),
        ('min_standby_time', check_standby_minutes, 'standby_minutes'),
        ('min_call_slack', check_last_call_slack, 'last_call_slack'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'capacity_calendar'}
            credibility.append(weight)
        else:
            frame.available_benches[ref] = entry.vote('capacity_calendar_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_window(frame, policies)
