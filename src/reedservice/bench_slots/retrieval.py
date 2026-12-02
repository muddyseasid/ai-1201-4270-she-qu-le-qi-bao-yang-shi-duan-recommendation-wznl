from collections import Counter, defaultdict
from math import log1p
import re

from ..schema import RepairSlot, active, instant, number, phrase, terms

class Shelf:
    def __init__(self, listings):
        self.listings = tuple(listings)

    def lexical(self, frame, eligible):
        wanted = tuple(dict.fromkeys(frame.instrument_terms))
        keys = set(wanted)
        phrase_tokens = tuple(terms(frame.demand.query))
        for ref, listing in eligible.items():
            if frame.indexed is not None and ref not in frame.indexed:
                continue
            description = listing.token_weights()
            active = keys & description.keys()
            if not active:
                continue
            text_chain = tuple(terms(listing.label+' '+listing.field))
            passages = {pair for pair in zip(text_chain,text_chain[1:])}
            aligned = sum(pair in passages for pair in zip(phrase_tokens,phrase_tokens[1:]))
            weights = {word:description[word] / (1 + wanted.index(word)/9) for word in active}
            strength = sum(weights.values()) / (1 + max(0,len(wanted)-len(active))/4)
            tie_breaker = .15*listing.quality / (1 + len(text_chain)/55)
            yield listing, strength + min(1., aligned / 4) + tie_breaker, weights


def lexical_candidates(frame, rows):
    shelf = Shelf(rows)
    visible = {}
    for row in shelf.listings:
        if row.ref in frame.withdrawn or not active(row, frame.demand.at):
            continue
        if permitted(frame, row):
            visible[row.ref] = row
    scores = list(shelf.lexical(frame, visible))
    for row, weight, hits in scores:
        repair_facts = row.repair_facts | {'starts': row.starts, 'ends': row.ends, 'field': row.field,
                             'keywords': row.keywords, 'matched': sorted(hits)}
        frame.available_benches[row.ref] = RepairSlot(row.ref, row.label, row.group, repair_facts).vote('lexical', weight)
    augment(frame, visible)
    operational_constraints(frame)


def permitted(frame, row):
    return True
RRF_OFFSET = 16
LEXICAL_WEIGHT = 0.85
DOMAIN_WEIGHT = 1.05
DOMAIN_LABEL = 'booking_feature_map'

def domain_lane(frame, inventory):
    requested = frame.demand.repair_facts.get('certification')
    if not isinstance(requested, str):
        return ()
    at = frame.demand.at
    return ordered((1 / (1 + max(0, row.repair_facts.get('booking_from', 0) - at)), ref)
                   for ref, row in inventory.items() if requested in row.repair_facts.get('certificates', ())
                   and row.repair_facts.get('booking_until', 0) > at)


def ordered(scored):
    above_zero = (pair for pair in scored if pair[0] > 0)
    return tuple(ref for _, ref in sorted(above_zero, key=lambda pair: (-pair[0], pair[1]))[:120])


def reciprocal(lanes):
    sums = defaultdict(float)
    for weight, ranking in lanes:
        for position, ref in enumerate(dict.fromkeys(ranking), 1):
            sums[ref] += weight / (RRF_OFFSET + position)
    return dict(sums)


def augment(frame, visible):
    rank_based = tuple(item.ref for item in frame.ordered())
    policy_based = domain_lane(frame, visible)
    fused = reciprocal(((LEXICAL_WEIGHT, rank_based), (DOMAIN_WEIGHT, policy_based)))
    for ref, normal in fused.items():
        previous = frame.available_benches.get(ref)
        listing = visible[ref]
        if previous is None:
            repair_facts = listing.repair_facts | {'starts': listing.starts, 'ends': listing.ends, 'field': listing.field,
                                     'keywords': listing.keywords, 'matched': []}
        else:
            repair_facts = previous.repair_facts
        methods = tuple(method for method, ordering in (('term', rank_based), (DOMAIN_LABEL, policy_based)) if ref in ordering)
        frame.available_benches[ref] = RepairSlot(ref, listing.label, listing.group, repair_facts | {'recall': methods}).vote('rank_fusion', normal * RRF_OFFSET)
    frame.bench_trace['recall'] = {'terms': len(rank_based), DOMAIN_LABEL: len(policy_based)}


def check_bench_experience(record, minimum):
    measured = record.repair_facts.get('bench_experience')
    if measured is None:
        return None
    minimum = number(minimum, 'min_service_experience', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (6.0 + clearance)
    return 0.33 * ratio, {'units': 'years', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_bookings_wait(record, maximum):
    measured = record.repair_facts.get('bookings_wait')
    if measured is None:
        return None
    maximum = number(maximum, 'max_waiting_bookings', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.37 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_reachable_minutes(record, maximum):
    measured = record.repair_facts.get('reachable_minutes')
    if measured is None:
        return None
    maximum = number(maximum, 'walk_to_bench_limit', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (13.0 + clearance)
    return 0.28 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('min_service_experience', check_bench_experience, 'bench_experience'),
        ('max_waiting_bookings', check_bookings_wait, 'bookings_wait'),
        ('walk_to_bench_limit', check_reachable_minutes, 'reachable_minutes'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'bench_slots'}
            credibility.append(weight)
        else:
            frame.available_benches[ref] = entry.vote('bench_slots_measurements', sum(credibility), criteria=explanations)
