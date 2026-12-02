import json
from pathlib import Path
from unittest import TestCase

from reedservice.schema import BenchInquiry, RepairSlot, WorkshopReview
from reedservice.instrument_terms import service
from reedservice.instrument_terms import rewrite as engine
from reedservice.journal import WorkshopRegister


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'reed_bench_availability.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['instrument_terms']
BASE_FACTS = ('report_at', 'certification', 'appointment_at', 'turnover_bias')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, thread=None, **repair_facts):
    request = DATA['demand'] | {'at': at, 'thread': thread,
                                'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                          if name in BASE_FACTS} | repair_facts}
    return WorkshopReview(BenchInquiry.parse(request))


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


    def test_scoped_dictionary_beats_global(self):
        preferred = ROWS[0]
        lower = dict(preferred, ref='common-rule', scope='global', expansions=['irrelevant'])
        draft = incoming()
        service.evaluate(draft, [lower, *ROWS])
        self.assertIn(preferred['ref'], draft.bench_trace['glossary_rules'])
        self.assertNotIn('irrelevant', draft.instrument_terms)

    def test_replacement_drops_previous_expansion(self):
        # TRAP-54: a replaced glossary must not leak its old terms into the next index scan.
        first = incoming()
        service.evaluate(first, ROWS)
        patch = dict(ROWS[0], expansions=['fresh-profile-term'])
        after, rejected = service.apply_patch(ROWS, [patch], 2)
        current = incoming()
        service.evaluate(current, after)
        self.assertEqual(rejected, [])
        self.assertIn('fresh', current.instrument_terms)
        self.assertNotIn('fresh', first.instrument_terms)

    def test_alias_cycle_does_not_duplicate_tokens(self):
        one = ROWS[0]
        two = dict(one, ref='ring-closing', form=one['expansions'][0], expansions=[one['form']])
        result = incoming()
        service.evaluate(result, [one, two])
        self.assertEqual(result.turnaround_issues['alias_cycle_stopped'], 1)
        self.assertEqual(len(result.instrument_terms), len(set(result.instrument_terms)))

    def test_time_only_follow_up_keeps_previous_instrument(self):
        # Only saying a date must not drop the instrument the earlier turn named.
        prior = json.dumps(['单簧管'], ensure_ascii=False)
        frame = WorkshopReview(BenchInquiry.parse(DATA['demand'] | {'query': '明天下午', 'thread': 'wo-1'}),
                               previous_service={'clue': prior, 'scope': 'desk', 'search_at': CLOCK})
        service.evaluate(frame, ROWS)
        self.assertIn('单簧管', frame.instrument_terms)
        self.assertTrue(frame.bench_trace['clue_reused'])
        self.assertEqual(json.loads(frame.bench_trace['remember']), ['单簧管'])

    def test_repair_project_only_follow_up_keeps_previous_instrument(self):
        prior = json.dumps(['单簧管'], ensure_ascii=False)
        frame = WorkshopReview(BenchInquiry.parse(DATA['demand'] | {'query': '换垫', 'thread': 'wo-1'}),
                               previous_service={'clue': prior, 'scope': 'desk', 'search_at': CLOCK})
        service.evaluate(frame, ROWS)
        self.assertIn('单簧管', frame.instrument_terms)
        self.assertTrue(frame.bench_trace['clue_reused'])

    def test_switched_instrument_survives_an_empty_turn(self):
        # A changed instrument replaces the clue even if this turn has no slot.
        prior = json.dumps(['单簧管'], ensure_ascii=False)
        first = WorkshopReview(BenchInquiry.parse(DATA['demand'] | {'query': '改成 长笛 返保', 'thread': 'wo-1'}),
                               previous_service={'clue': prior, 'scope': 'desk', 'search_at': CLOCK})
        service.evaluate(first, ROWS)
        self.assertIn('长笛', first.instrument_terms)
        self.assertNotIn('单簧管', first.instrument_terms)
        self.assertEqual(json.loads(first.bench_trace['remember']), ['长笛'])
        later = WorkshopReview(BenchInquiry.parse(DATA['demand'] | {'query': '下周', 'thread': 'wo-1'}),
                               previous_service={'clue': first.bench_trace['remember'], 'scope': 'desk',
                                                 'search_at': CLOCK + 10})
        service.evaluate(later, ROWS)
        self.assertIn('长笛', later.instrument_terms)
        self.assertNotIn('单簧管', later.instrument_terms)

    def test_stored_clue_is_isolated_by_reception_and_work_order(self):
        # TRAP-55: another reception identity, work order or later turn cannot leak in.
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            journal = WorkshopRegister(Path(directory) / 'clues.sqlite')
            mine = incoming(thread='wo-1')
            mine.bench_trace['remember'] = json.dumps(['单簧管'], ensure_ascii=False)
            with journal.transaction(change=True) as db:
                other = mine.demand
                journal.record_lookup(db, other, 1, mine.bench_trace['remember'], 0, None)
                # A later turn in the same thread must not be used before it happened.
                journal.record_lookup(db, BenchInquiry.parse(DATA['demand'] | {'query': '长笛', 'thread': 'wo-2',
                                                                               'at': CLOCK + 5}), 1,
                                      json.dumps(['长笛'], ensure_ascii=False), 0, None)
                found = journal.remembered(db, mine.demand)
            self.assertEqual(json.loads(found['clue']), ['单簧管'])
            stranger = BenchInquiry.parse(DATA['demand'] | {'thread': 'wo-1', 'actor': 'partner'})
            with journal.transaction() as db:
                self.assertEqual(journal.remembered(db, stranger), {})
                early = BenchInquiry.parse(DATA['demand'] | {'thread': 'wo-1', 'at': CLOCK - 1})
                self.assertEqual(journal.remembered(db, early), {})
