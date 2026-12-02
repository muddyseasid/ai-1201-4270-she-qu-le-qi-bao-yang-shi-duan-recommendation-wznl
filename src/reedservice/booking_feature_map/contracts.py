from dataclasses import dataclass

from ..schema import ContractError, active, boolean, choices, instant, integer, key, number, phrase, strings, temporal, text


@dataclass(frozen=True, slots=True)
class TurnaroundEdition:
    ref: str
    lane: str
    weight: float
    starts: int
    ends: int | None
    values: dict

    @classmethod
    def parse(cls, row):
        unknown = row.keys() - {'ref', 'lane', 'weight', 'starts', 'ends'} - FIELDS.keys()
        if unknown:
            raise ContractError('unknown_policy_field', min(unknown))
        values = {field: check(row[field], field) for field, check in FIELDS.items() if field in row}
        for missing in sorted(REQUIRED - values.keys()):
            raise ContractError('missing_policy_field', missing)
        begin, end = temporal(row)
        return cls(key(row.get('ref'), 'ref'), key(row.get('lane', 'global'), 'lane'),
                   number(row.get('weight', 1), 'weight', -10, 10), begin, end, values)

    def dump(self):
        return dict(ref=self.ref, lane=self.lane, weight=self.weight, starts=self.starts, ends=self.ends, **self.values)


def applicable(frame, rows):
    lanes = {'global', frame.demand.scope}
    service_slots = [row for row in rows if active(row, frame.demand.at) and row.lane in lanes]
    return sorted(service_slots, key=lambda row: (row.lane != frame.demand.scope, -row.starts, row.ref))




FIELDS = {
    'canonical': key,
    'legacy': key,
    'factor': lambda value, name: number(value, name, 1e-9, 1_000_000),
    'max_age': lambda value, name: integer(value, name, 1, 86_400),
    'fallback': lambda value, name: number(value, name, 0, 1_000_000),
    'maximum': lambda value, name: number(value, name, 1e-9, 1_000_000),
    'major': lambda value, name: integer(value, name, 1, 32),
}

REQUIRED = frozenset(('canonical', 'legacy', 'factor', 'max_age', 'fallback', 'maximum'))

def verify(row, existing):
    values = row.values
    if values['canonical'] == values['legacy'] or values['fallback'] > values['maximum']:
        raise ContractError('invalid_feature_unit_map', 'review units and fallback ceiling')
    for ref, previous_service in existing.items():
        if ref == row.ref or previous_service['lane'] != row.lane:
            continue
        past_end = previous_service.get('ends')
        if (past_end is None or row.starts < past_end) and (row.ends is None or previous_service['starts'] < row.ends):
            raise ContractError('overlapping_policy', ref)
