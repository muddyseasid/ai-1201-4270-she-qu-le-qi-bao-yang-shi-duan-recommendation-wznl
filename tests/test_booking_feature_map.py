import json
from pathlib import Path
from unittest import TestCase

from reedservice.schema import BenchInquiry, RepairSlot, WorkshopReview
from reedservice.booking_feature_map import service
from reedservice.booking_feature_map import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'reed_bench_availability.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['booking_feature_map']
BASE_FACTS = ('report_at', 'certification', 'appointment_at', 'turnover_bias')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **repair_facts):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | repair_facts}
    return WorkshopReview(BenchInquiry.parse(request))



def ready(values, **request):
    frame = incoming(**request)
    frame.available_benches['option'] = RepairSlot('option','candidate','north',values)
    return frame


class TestBusinessRules(TestCase):
    def test_reject_duplicate_references(self):
        # TRAP-14: same sheet has two competing updates for a single business key.
        updates = [ROWS[0], ROWS[0]]
        stored, denied = service.apply_patch([], updates, 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_all_supplied_rows_round_trip(self):
        stored, denied = service.apply_patch([], ROWS, 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), len(ROWS))
        actual = [type(row['ref']) for row in stored]
        self.assertEqual(actual, [str] * len(ROWS))

    def test_tombstone_writes_one_record(self):
        stored, _ = service.apply_patch([], ROWS, 1)
        after, denied = service.apply_patch(stored, [{'ref': ROWS[0]['ref'], 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(len(after), len(stored) - 1)
        self.assertNotIn(ROWS[0]['ref'], {row['ref'] for row in after})


    def test_legacy_units_are_converted(self):
        rules = ROWS[0]
        old = {'major':1,'unit':rules['legacy'],'time':CLOCK-1,'value':2}
        trial = ready({'turnover_report': old})
        service.evaluate(trial, ROWS)
        feature = trial.available_benches['option'].repair_facts['feature_view']
        self.assertEqual(feature['source'], 'legacy')
        self.assertAlmostEqual(feature['value'], 2 * rules['factor'], places=7)

    def test_unmapped_reading_has_fallback(self):
        # TRAP-44: unsupported feature encodings fail into the bounded fallback.
        rules = ROWS[0]
        new = {'major':17,'unit':rules['canonical'],'time':CLOCK-1,'value':1}
        trial = ready({'turnover_report':new})
        service.evaluate(trial, ROWS)
        feature = trial.available_benches['option'].repair_facts['feature_view']
        self.assertEqual(feature['source'], 'unmapped')
        self.assertEqual(feature['value'], rules['fallback'])

    def test_future_sample_does_not_leak(self):
        rules = ROWS[0]
        later = {'major':2,'unit':rules['canonical'],'time':CLOCK+1,'value':1}
        frame = ready({'turnover_report':later})
        service.evaluate(frame, ROWS)
        self.assertEqual(frame.available_benches['option'].repair_facts['feature_view']['source'], 'future')
