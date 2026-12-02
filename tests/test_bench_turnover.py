import json
from pathlib import Path
from unittest import TestCase

from reedservice.schema import BenchInquiry, RepairSlot, WorkshopReview
from reedservice.bench_turnover import service
from reedservice.bench_turnover import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'reed_bench_availability.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['bench_turnover']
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


    def test_extreme_logit(self):
        # TRAP-31: stable logistic avoids overflow for a low-confidence outlier.
        self.assertEqual(engine.logistic(-1000), 0)
        self.assertEqual(engine.logistic(1000), 1)
        self.assertAlmostEqual(engine.logistic(0), .5)

    def test_contaminated_safety_signal_is_not_recommended(self):
        result = ready({ROWS[0]['field']: 1})
        service.evaluate(result, ROWS)
        self.assertEqual(result.turnaround_issues['bench_overloaded'], 1)

    def test_central_estimate_is_finite_probability(self):
        report = ready({ROWS[0]['field']: ROWS[0]['neutral']})
        service.evaluate(report, ROWS)
        value = report.available_benches['option'].repair_facts['calibrated_priority']
        self.assertGreaterEqual(value, 0)
        self.assertLessEqual(value, 1)
