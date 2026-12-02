from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import re
import time
import unicodedata


class ContractError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def checksum(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def phrase(value):
    normalized = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(normalized.split())


def terms(value):
    return tuple(dict.fromkeys(re.findall(r'[^\W_]+', phrase(value))))


def text(value, field, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ContractError('invalid_text', field)
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ContractError('invalid_text', field)
    return value.strip()


def key(value, name='key'):
    value = text(value, name, 96)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}', value):
        raise ContractError('invalid_key', name)
    return value


def integer(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ContractError('invalid_integer', name)
    return value


def number(value, name, lower, upper):
    if type(value) not in (float, int) or not lower <= value <= upper:
        raise ContractError('invalid_number', name)
    return float(value)


def choices(value, name, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ContractError('invalid_choice', name)
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise ContractError('invalid_boolean', name)
    return value


def strings(value, name, normalizer=text):
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        raise ContractError('invalid_list', name)
    return tuple(dict.fromkeys(normalizer(item, name) for item in value))


def instant(value, name):
    return integer(value, name, 0, 32_503_680_000)


def temporal(row):
    begin = instant(row.get('starts', 0), 'starts')
    end = row.get('ends')
    if end is not None and instant(end, 'ends') <= begin:
        raise ContractError('invalid_window', 'ends must be strictly later than starts')
    return begin, end


@dataclass(frozen=True, slots=True)
class BenchInquiry:
    query: str
    at: int
    actor: str
    scope: str
    limit: int
    repair_facts: dict
    thread: str | None

    @classmethod
    def parse(cls, raw, actor=None):
        unknown = raw.keys() - {'query', 'at', 'actor', 'scope', 'limit', 'facts', 'thread'}
        if unknown:
            raise ContractError('unknown_request_field', min(unknown))
        repair_facts = raw.get('facts', {})
        if not isinstance(repair_facts, dict) or len(repair_facts) > 24:
            raise ContractError('invalid_facts', 'facts must be an object with at most 24 fields')
        claimed_actor = raw.get('actor', actor or 'operator')
        if actor is not None and claimed_actor != actor:
            raise ContractError('actor_mismatch', 'the request actor is determined by the gateway')
        return cls(
            text(raw.get('query'), 'query', 480),
            instant(raw.get('at', int(time.time())), 'at'),
            key(claimed_actor, 'actor'),
            key(raw.get('scope', 'desk'), 'scope'),
            integer(raw.get('limit', 5), 'limit', 1, 20),
            validate_request_filters(repair_facts),
            key(raw['thread'], 'thread') if raw.get('thread') is not None else None,
        )


@dataclass(frozen=True, slots=True)
class RepairSlot:
    ref: str
    label: str
    group: str
    repair_facts: dict
    votes: tuple[tuple[str, float], ...] = ()

    @property
    def score(self):
        return math.fsum(weight for _, weight in self.votes)

    def vote(self, name, amount, **updates):
        return replace(self, votes=(*self.votes, (name, amount)), repair_facts=self.repair_facts | updates)

    def deliver(self, fields):
        result = {'ref': self.ref, 'label': self.label, 'group': self.group, 'score': round(self.score, 8),
                  'signals': {key: round(weight, 8) for key, weight in self.votes}}
        result.update({name: self.repair_facts[name] for name in fields if name in self.repair_facts})
        return result


@dataclass(slots=True)
class WorkshopReview:
    demand: BenchInquiry
    instrument_terms: tuple[str, ...] = ()
    available_benches: dict[str, RepairSlot] = field(default_factory=dict)
    turnaround_issues: Counter = field(default_factory=Counter)
    bench_profiles: dict = field(default_factory=dict)
    previous_service: dict = field(default_factory=dict)
    feedback: dict = field(default_factory=dict)
    internal: dict = field(default_factory=dict)
    indexed: set[str] | None = None
    withdrawn: set[str] = field(default_factory=set)
    bench_trace: dict = field(default_factory=dict)
    service_slots: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.instrument_terms = self.instrument_terms or terms(self.demand.query)

    def reject(self, reference, reason):
        if self.available_benches.pop(reference, None) is not None:
            self.turnaround_issues[reason] += 1

    def ordered(self):
        return sorted(self.available_benches.values(), key=lambda entry: (-entry.score, entry.ref))


def active(row, at):
    return row.starts <= at and (row.ends is None or at < row.ends)



def amount(raw, label, minimum, maximum, precision):
    measurement = number(raw, label, minimum, maximum)
    quantized = round(measurement, precision)
    if abs(quantized - measurement) > 1e-9:
        raise ContractError('invalid_precision', label)
    return quantized


def measurements(raw, name):
    if not isinstance(raw, (list,tuple)) or len(raw) != 3:
        raise ContractError('invalid_dimensions', name)
    return tuple(amount(edge, name, .1, 2000, 2) for edge in raw)


def validate_request_filters(submitted):
    checked = {}
    if 'report_at' in submitted:
        report_at = submitted['report_at']
        checked['report_at'] = instant(report_at, 'report_at')
    if 'certification' in submitted:
        certification = submitted['certification']
        checked['certification'] = (text(certification, 'certification', 96) if isinstance(certification, str) else strings(certification, 'certification'))
    if 'appointment_at' in submitted:
        appointment_at = submitted['appointment_at']
        checked['appointment_at'] = instant(appointment_at, 'appointment_at')
    if 'turnover_bias' in submitted:
        turnover_bias = submitted['turnover_bias']
        checked['turnover_bias'] = number(turnover_bias, 'turnover_bias', -1, 1)
    if 'min_service_experience' in submitted:
        min_service_experience = submitted['min_service_experience']
        checked['min_service_experience'] = amount(min_service_experience, 'min_service_experience', 0, 100, 0)
    if 'max_waiting_bookings' in submitted:
        max_waiting_bookings = submitted['max_waiting_bookings']
        checked['max_waiting_bookings'] = amount(max_waiting_bookings, 'max_waiting_bookings', 0, 10000, 0)
    if 'walk_to_bench_limit' in submitted:
        walk_to_bench_limit = submitted['walk_to_bench_limit']
        checked['walk_to_bench_limit'] = amount(walk_to_bench_limit, 'walk_to_bench_limit', 0, 10000, 2)
    if 'max_missing_fields' in submitted:
        max_missing_fields = submitted['max_missing_fields']
        checked['max_missing_fields'] = amount(max_missing_fields, 'max_missing_fields', 0, 10000, 0)
    if 'max_clock_bias' in submitted:
        max_clock_bias = submitted['max_clock_bias']
        checked['max_clock_bias'] = amount(max_clock_bias, 'max_clock_bias', 0, 10000, 2)
    if 'min_observed_repairs' in submitted:
        min_observed_repairs = submitted['min_observed_repairs']
        checked['min_observed_repairs'] = amount(min_observed_repairs, 'min_observed_repairs', 0, 10000, 0)
    if 'expected_report_quality' in submitted:
        expected_report_quality = submitted['expected_report_quality']
        checked['expected_report_quality'] = amount(expected_report_quality, 'expected_report_quality', 0, 10, 0)
    if 'min_reed_certificates' in submitted:
        min_reed_certificates = submitted['min_reed_certificates']
        checked['min_reed_certificates'] = amount(min_reed_certificates, 'min_reed_certificates', 0, 10000, 0)
    if 'expected_bore' in submitted:
        expected_bore = submitted['expected_bore']
        checked['expected_bore'] = amount(expected_bore, 'expected_bore', 0, 3000, 3)
    if 'max_tension' in submitted:
        max_tension = submitted['max_tension']
        checked['max_tension'] = amount(max_tension, 'max_tension', 0, 200000, 3)
    if 'min_license_tenure' in submitted:
        min_license_tenure = submitted['min_license_tenure']
        checked['min_license_tenure'] = amount(min_license_tenure, 'min_license_tenure', 0, 1200, 0)
    if 'max_return_queue' in submitted:
        max_return_queue = submitted['max_return_queue']
        checked['max_return_queue'] = amount(max_return_queue, 'max_return_queue', 0, 10000, 0)
    if 'min_closed_repairs' in submitted:
        min_closed_repairs = submitted['min_closed_repairs']
        checked['min_closed_repairs'] = amount(min_closed_repairs, 'min_closed_repairs', 0, 10000, 0)
    if 'reference_ratio' in submitted:
        reference_ratio = submitted['reference_ratio']
        checked['reference_ratio'] = amount(reference_ratio, 'reference_ratio', 0, 100, 3)
    if 'max_turnaround_p75' in submitted:
        max_turnaround_p75 = submitted['max_turnaround_p75']
        checked['max_turnaround_p75'] = amount(max_turnaround_p75, 'max_turnaround_p75', 0, 3000, 3)
    if 'min_sterilizers' in submitted:
        min_sterilizers = submitted['min_sterilizers']
        checked['min_sterilizers'] = amount(min_sterilizers, 'min_sterilizers', 0, 10000, 0)
    if 'max_unpack_time' in submitted:
        max_unpack_time = submitted['max_unpack_time']
        checked['max_unpack_time'] = amount(max_unpack_time, 'max_unpack_time', 0, 10000, 2)
    if 'min_standby_time' in submitted:
        min_standby_time = submitted['min_standby_time']
        checked['min_standby_time'] = amount(min_standby_time, 'min_standby_time', 0, 10000, 2)
    if 'min_call_slack' in submitted:
        min_call_slack = submitted['min_call_slack']
        checked['min_call_slack'] = amount(min_call_slack, 'min_call_slack', 0, 10000, 2)
    extras = submitted.keys() - checked.keys()
    if extras:
        raise ContractError('unknown_business_field', min(extras))
    return checked

def extract_measurements(row):
    resolved = {}
    if 'bench_experience' in row:
        bench_experience = row['bench_experience']
        resolved['bench_experience'] = amount(bench_experience, 'bench_experience', 0, 100, 0)
    if 'bookings_wait' in row:
        bookings_wait = row['bookings_wait']
        resolved['bookings_wait'] = amount(bookings_wait, 'bookings_wait', 0, 10000, 0)
    if 'reachable_minutes' in row:
        reachable_minutes = row['reachable_minutes']
        resolved['reachable_minutes'] = amount(reachable_minutes, 'reachable_minutes', 0, 10000, 2)
    if 'legacy_missing' in row:
        legacy_missing = row['legacy_missing']
        resolved['legacy_missing'] = amount(legacy_missing, 'legacy_missing', 0, 10000, 0)
    if 'station_clock_bias' in row:
        station_clock_bias = row['station_clock_bias']
        resolved['station_clock_bias'] = amount(station_clock_bias, 'station_clock_bias', 0, 10000, 2)
    if 'observed_repairs' in row:
        observed_repairs = row['observed_repairs']
        resolved['observed_repairs'] = amount(observed_repairs, 'observed_repairs', 0, 10000, 0)
    if 'quality_band' in row:
        quality_band = row['quality_band']
        resolved['quality_band'] = amount(quality_band, 'quality_band', 0, 10, 0)
    if 'reed_certs' in row:
        reed_certs = row['reed_certs']
        resolved['reed_certs'] = amount(reed_certs, 'reed_certs', 0, 10000, 0)
    if 'valve_bore' in row:
        valve_bore = row['valve_bore']
        resolved['valve_bore'] = amount(valve_bore, 'valve_bore', 0, 3000, 3)
    if 'pad_power' in row:
        pad_power = row['pad_power']
        resolved['pad_power'] = amount(pad_power, 'pad_power', 0, 200000, 3)
    if 'licensed_tenure' in row:
        licensed_tenure = row['licensed_tenure']
        resolved['licensed_tenure'] = amount(licensed_tenure, 'licensed_tenure', 0, 1200, 0)
    if 'return_queue' in row:
        return_queue = row['return_queue']
        resolved['return_queue'] = amount(return_queue, 'return_queue', 0, 10000, 0)
    if 'closed_repairs' in row:
        closed_repairs = row['closed_repairs']
        resolved['closed_repairs'] = amount(closed_repairs, 'closed_repairs', 0, 10000, 0)
    if 'measured_ratio' in row:
        measured_ratio = row['measured_ratio']
        resolved['measured_ratio'] = amount(measured_ratio, 'measured_ratio', 0, 100, 3)
    if 'turnaround_p75' in row:
        turnaround_p75 = row['turnaround_p75']
        resolved['turnaround_p75'] = amount(turnaround_p75, 'turnaround_p75', 0, 3000, 3)
    if 'sterilizers' in row:
        sterilizers = row['sterilizers']
        resolved['sterilizers'] = amount(sterilizers, 'sterilizers', 0, 10000, 0)
    if 'unpack_time' in row:
        unpack_time = row['unpack_time']
        resolved['unpack_time'] = amount(unpack_time, 'unpack_time', 0, 10000, 2)
    if 'standby_minutes' in row:
        standby_minutes = row['standby_minutes']
        resolved['standby_minutes'] = amount(standby_minutes, 'standby_minutes', 0, 10000, 2)
    if 'last_call_slack' in row:
        last_call_slack = row['last_call_slack']
        resolved['last_call_slack'] = amount(last_call_slack, 'last_call_slack', 0, 10000, 2)
    return resolved
