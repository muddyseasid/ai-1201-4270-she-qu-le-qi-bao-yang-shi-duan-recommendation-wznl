from .journal import WorkshopRegister
from .schema import ContractError, BenchInquiry, WorkshopReview, boolean, checksum, encode, instant, integer, key, text

from .instrument_terms import service as instrument_terms
from .bench_slots import service as bench_slots
from .booking_feature_map import service as booking_feature_map
from .repair_skillband import service as repair_skillband
from .bench_turnover import service as bench_turnover
from .capacity_calendar import service as capacity_calendar
from .appointment_options import service as appointment_options

ORDER = (instrument_terms, bench_slots, booking_feature_map, repair_skillband, bench_turnover, capacity_calendar, appointment_options)
OPERATORS = {module.STAGE: module for module in ORDER}
LEXICON, INVENTORY, *RULES, DELIVERY = ORDER
PROTECTED = ()


def parse_operations(raw):
    commands = raw.get('operations', {})
    if not isinstance(commands, dict) or set(commands) - OPERATORS.keys():
        raise ContractError('unknown_stage', 'operation keys must identify known stages')
    for stage, items in commands.items():
        if not isinstance(items, list) or len(items) > 1000:
            raise ContractError('invalid_patch', stage)
    return commands


def parse_blocks(raw):
    items = raw.get('withdrawals', {})
    if not isinstance(items, dict) or len(items) > 1000:
        raise ContractError('invalid_withdrawals', 'withdrawals must be keyed by reference')
    return {key(ref, 'reference'): boolean(block, ref) for ref, block in items.items()}


def parse_release(raw):
    unexpected = raw.keys() - {'command', 'expected', 'reason', 'operations', 'withdrawals', 'restore'}
    if unexpected:
        raise ContractError('unknown_release_field', min(unexpected))
    identifier = key(raw.get('command'), 'command')
    expected = integer(raw.get('expected'), 'expected', 0, 2**63 - 1)
    restore = raw.get('restore')
    if restore is not None:
        restore = integer(restore, 'restore', 0, 2**63 - 1)
    return identifier, expected, text(raw.get('reason'), 'reason'), restore


class BenchDesk:
    def __init__(self, filename):
        self.journal = WorkshopRegister(filename)

    def publish(self, delta):
        nonce, base_revision, summary, reference = parse_release(delta)
        stages = parse_operations(delta)
        hard_stops = parse_blocks(delta)
        if reference is not None and (stages or hard_stops):
            raise ContractError('mixed_restore','a rollback requires its own publication id')
        command_hash = checksum(delta)
        with self.journal.transaction(change=True) as transaction:
            previous_receipt = self.journal.load_replay(transaction,nonce,command_hash)
            if previous_receipt is not None:
                return previous_receipt | {'replayed':True}
            observed = self.journal.head(transaction)
            if observed != base_revision:
                raise ContractError('revision_conflict', f'client={base_revision}, ledger={observed}')
            active = self.journal.read_profiles(transaction,observed)
            packages = self.select_parent(transaction,active,reference)
            next_revision = observed + 1
            changes = {}
            issues = {}
            staged = self.patch_plan(stages,active,next_revision,issues)
            for name, source, edition, converted in staged:
                factory = OPERATORS[name]
                token_export = getattr(factory,'index_rows',None)
                self.journal.build_profile(transaction,name,next_revision,(edition,source),converted,token_export)
                packages[name] = next_revision
                changes[name] = {'before':len(source),'after':len(converted)}
            real_change = bool(staged or hard_stops) or reference is not None
            actual = next_revision if real_change else observed
            if real_change:
                self.journal.commit_release(transaction,actual,observed,reference,summary,packages,hard_stops)
            evidence = {'revision':actual,'parent':observed,'restored_from':reference,'profiles':packages,
                        'changes':changes,'rejected':issues,'withdrawal_changes':len(hard_stops),'replayed':False}
            transaction.execute('INSERT INTO commands VALUES (?,?,?)',(nonce,command_hash,encode(evidence)))
            return evidence

    def select_parent(self, transaction, active, reference):
        if reference is None:
            return {key:profile[0] for key,profile in active.items()}
        historical = transaction.execute('SELECT 1 FROM releases WHERE revision=?',[reference]).fetchone()
        if not historical:
            raise ContractError('unknown_release',str(reference))
        previous_service = self.journal.read_profiles(transaction,reference)
        selection = {stage:profile[0] for stage,profile in previous_service.items()}
        selection.update({stage:active[stage][0] for stage in PROTECTED if stage in active})
        return selection

    @staticmethod
    def patch_plan(changes, active, edition, issues):
        validated = []
        for name, operations in changes.items():
            cache_version, _, source = active.get(name,(0,'',[]))
            check = OPERATORS[name].apply_patch
            packed, refused = check(source,operations,edition)
            if refused:
                issues[name] = refused
            if source != packed:
                validated.append((name,source,cache_version,packed))
        return validated

    def lookup(self, raw, actor=None):
        demand = BenchInquiry.parse(raw, actor)
        with self.journal.transaction(change=True) as db:
            revision = self.journal.head(db)
            source = self.journal.read_profiles(db, revision)
            frame = WorkshopReview(demand, previous_service=self.journal.remembered(db, demand),
                          withdrawn=self.journal.withdrawal_refs(db))

            for module in ORDER:
                profile, digest, rows = source.get(module.STAGE, (0, '', []))
                frame.bench_profiles[module.STAGE] = {'version': profile, 'digest': digest[:16]}
                if module is INVENTORY:
                    frame.indexed = self.journal.find_refs(db, module.STAGE, profile, frame.instrument_terms)
                module.evaluate(frame, rows)
            exposure = self.journal.record_lookup(db, demand, revision, frame.bench_trace.get('remember'),
                                                  len(frame.service_slots), frame.bench_trace.pop('allocation', None))
        for private_field in ('remember',):
            frame.bench_trace.pop(private_field, None)
        return {'revision': revision, 'request': exposure, 'profiles': frame.bench_profiles, 'result': frame.service_slots,
                'context': frame.bench_trace, 'reasons': dict(sorted(frame.turnaround_issues.items()))}

    def feedback(self, raw, actor=None):
        raise ContractError('unsupported_feedback', 'this workflow does not allocate exposures')

    def status(self):
        with self.journal.transaction() as db:
            parent = self.journal.head(db)
            current = self.journal.read_profiles(db, parent)
            history = [dict(row) for row in db.execute('SELECT * FROM releases ORDER BY revision DESC LIMIT 15')]
            return {'revision': parent, 'history': history,
                    'withdrawn': sorted(self.journal.withdrawal_refs(db)),
                    'profiles': {stage: {'version': ver, 'rows': len(rows), 'digest': digest[:16]}
                                 for stage, (ver, digest, rows) in current.items()}}
