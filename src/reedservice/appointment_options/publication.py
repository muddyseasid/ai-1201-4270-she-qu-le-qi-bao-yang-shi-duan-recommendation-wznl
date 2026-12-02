from collections import Counter, defaultdict
from heapq import heappop, heappush
from .contracts import outlet

def select_representatives(frame, versions):
    control = outlet(frame,versions)
    is_mandatory = control.fields.get('mandatory_group')
    priority = []
    for alternative in tuple(frame.available_benches.values()):
        if alternative.score >= control.min_score:
            first = bool(is_mandatory and alternative.group != is_mandatory)
            heappush(priority, (first,operational_priority(alternative,frame),alternative.ref))
        else:
            frame.reject(alternative.ref,'below_evidence_floor')
    picked = []
    counts = defaultdict(int)
    while priority and len(picked) < frame.demand.limit:
        _, _, ref = heappop(priority)
        row = frame.available_benches[ref]
        if counts[row.group] == control.group_cap:
            frame.reject(ref,'publication_group_limit')
            continue
        result = result_record(row,frame)
        if validate_proof(result,frame):
            picked.append(result)
            counts[row.group] += 1
        else:
            frame.reject(ref,'publication_evidence_missing')
    required = control.fields.get('minimum_choices') or 0
    if len(picked) < required or (is_mandatory and counts[is_mandatory]==0):
        frame.turnaround_issues['coverage_below_publication_minimum'] += 1
    return finalize(frame,control,picked)


def operational_priority(option, frame):
    at = frame.demand.at
    request = frame.demand.repair_facts
    return (option.repair_facts.get('itinerary', {}).get('start', at), option.repair_facts.get('feature_view',{}).get('value', 10**4), -option.score, option.ref)


def finalize(frame, proof, delivered):
    frame.service_slots = delivered
    frame.bench_trace['decision'] = 'book-bench_ready' if delivered else 'book-bench_no_action'
    frame.bench_trace['publication'] = proof.ref
    attach_bundle(frame)
    publication_record(frame)


RESULT_KEYS = ('feature_view', 'calibrated_priority', 'itinerary', 'certificates', 'recall', 'criteria', 'source_trace')


def result_record(entry, frame):
    record = entry.deliver(RESULT_KEYS)
    record['service_slot'] = {'bench': entry.ref, 'finishes_by': entry.repair_facts.get('itinerary', {}).get('finish'), 'turnaround_hours': entry.repair_facts.get('feature_view', {}).get('value')}
    return record


KNOWN_CRITERIA = ('min_service_experience', 'max_waiting_bookings', 'walk_to_bench_limit', 'max_missing_fields', 'max_clock_bias', 'min_observed_repairs', 'expected_report_quality', 'min_reed_certificates', 'expected_bore', 'max_tension', 'min_license_tenure', 'max_return_queue', 'min_closed_repairs', 'reference_ratio', 'max_turnaround_p75', 'min_sterilizers', 'max_unpack_time', 'min_standby_time', 'min_call_slack')

def attach_bundle(frame):
    status = {'missing': [], 'applied': {}, 'active_release_profiles': len(frame.bench_profiles)}
    requested = [field for field in KNOWN_CRITERIA if field in frame.demand.repair_facts]
    for field in requested:
        values = [item['criteria'][field] for item in frame.service_slots if field in item.get('criteria', {})]
        if not values:
            status['missing'].append(field)
            continue
        readings = [proof['observed'] for proof in values]
        status['applied'][field] = {'stage': values[0]['stage'], 'min': min(readings), 'max': max(readings),
                                    'coverage': len(values), 'units': values[0]['units']}
    if requested:
        frame.bench_trace['evidence'] = status


def validate_proof(packet, frame):
    slot = packet['service_slot']
    itinerary = packet.get('itinerary', {})
    if itinerary:
        finish = slot['finishes_by']
        if itinerary['start'] >= finish or finish > itinerary['deadline']:
            return False
        packet['bench_card'] = {'latest_pickup': itinerary['deadline'], 'allotted_seconds': finish - itinerary['start'],
                                'sanitation_complete_at': finish, 'quote_hours': slot['turnaround_hours']}
    return True


from ..schema import checksum


def publication_record(frame):
    if not frame.service_slots:
        return
    proof = [value['bench_card'] for value in frame.service_slots if 'bench_card' in value]
    origin = {name: frame.bench_profiles[name] for name in ('instrument_terms', 'bench_slots', 'capacity_calendar', 'appointment_options') if name in frame.bench_profiles}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    if proof:
        frame.bench_trace['appointment_options_receipt'] = {'count': len(proof), 'digest': checksum(packet),
                                                         'versions': {key: value['version'] for key, value in origin.items()}}
