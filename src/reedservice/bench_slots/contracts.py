from collections import defaultdict
from dataclasses import dataclass
from math import log1p

from ..schema import ContractError, amount, extract_measurements, instant, integer, key, number, phrase, strings, temporal, terms, text


@dataclass(frozen=True, slots=True)
class WorkshopSlot:
    ref: str
    label: str
    group: str
    field: str
    keywords: tuple[str, ...]
    starts: int
    ends: int | None
    quality: float
    repair_facts: dict

    @classmethod
    def parse(cls, row):
        row = append_supplier_record(row)
        unexpected = row.keys() - {'ref', 'label', 'group', 'field', 'keywords', 'starts', 'ends', 'quality'} - ROW_FIELDS.keys()
        if unexpected:
            raise ContractError('unknown_listing_field', min(unexpected))
        starts, ends = temporal(row)
        label = text(row.get('label'), 'label', 160)
        field = text(row.get('field', label), 'field', 700)
        keywords = strings(row.get('keywords', []), 'keywords', lambda v, n: phrase(text(v, n)))
        repair_facts = {name: check(row[name], name) for name, check in ROW_FIELDS.items() if name in row}
        repair_facts.update(extract_measurements(row))
        missing = REQUIRED - repair_facts.keys()
        if missing:
            raise ContractError('missing_listing_field', min(missing))
        return cls(key(row.get('ref'), 'ref'), label, key(row.get('group'), 'group'), field, keywords,
                   starts, ends, number(row.get('quality', .5), 'quality', 0, 1), repair_facts)

    def dump(self):
        return dict(ref=self.ref, label=self.label, group=self.group, field=self.field, keywords=list(self.keywords),
                    starts=self.starts, ends=self.ends, quality=self.quality, **self.repair_facts)

    def token_weights(self):
        exact = terms(self.label)
        alias = {token for field in self.keywords for token in terms(field)}
        notes = set(terms(self.field))
        weighted = {token: .35 for token in notes}
        weighted.update({token: 1.15 for token in alias})
        weighted.update({token: 2.0 for token in exact})
        return weighted


def string_tags(value, name):
    return strings(value, name, lambda part, field: phrase(text(part, field, 72)))

def metric_sample(value, name):
    if not isinstance(value, dict) or value.keys() != {'major', 'unit', 'value', 'time'}:
        raise ContractError('unknown_feature_shape', name)
    return {
        'major': integer(value['major'], name + '.major', 1, 32),
        'unit': key(value['unit'], name + '.unit'),
        'value': number(value['value'], name + '.value', 0, 1_000_000),
        'time': instant(value['time'], name + '.time'),
    }

ROW_FIELDS = {
    'source_trace': lambda value, name: validate_supplier_trace(value, name),
    'search_hint': string_tags,
    'location_code': key,
    'display_note': key,
    'queue_depth': lambda value, name: integer(value, name, 0, 86_400),
    'available_units': lambda value, name: integer(value, name, 0, 86_400),
    'received_at': instant,
    'source_marker': key,
    'secondary_aliases': string_tags,
    'turnover_report': metric_sample,
    'certificates': string_tags,
    'return_ratio': lambda value, name: number(value, name, 0, 1),
    'booking_from': instant,
    'booking_until': instant,
    'bench_experience': lambda value, name: number(value, name, 0, 1_000_000),
    'bookings_wait': lambda value, name: number(value, name, 0, 1_000_000),
    'reachable_minutes': lambda value, name: number(value, name, 0, 1_000_000),
    'legacy_missing': lambda value, name: number(value, name, 0, 1_000_000),
    'station_clock_bias': lambda value, name: number(value, name, 0, 1_000_000),
    'observed_repairs': lambda value, name: number(value, name, 0, 1_000_000),
    'quality_band': lambda value, name: number(value, name, 0, 1_000_000),
    'reed_certs': lambda value, name: number(value, name, 0, 1_000_000),
    'valve_bore': lambda value, name: number(value, name, 0, 1_000_000),
    'pad_power': lambda value, name: number(value, name, 0, 1_000_000),
    'licensed_tenure': lambda value, name: number(value, name, 0, 1_000_000),
    'return_queue': lambda value, name: number(value, name, 0, 1_000_000),
    'closed_repairs': lambda value, name: number(value, name, 0, 1_000_000),
    'measured_ratio': lambda value, name: number(value, name, 0, 1_000_000),
    'turnaround_p75': lambda value, name: number(value, name, 0, 1_000_000),
    'sterilizers': lambda value, name: number(value, name, 0, 1_000_000),
    'unpack_time': lambda value, name: number(value, name, 0, 1_000_000),
    'standby_minutes': lambda value, name: number(value, name, 0, 1_000_000),
    'last_call_slack': lambda value, name: number(value, name, 0, 1_000_000),
}


def supplier_value(value, label):
    if not isinstance(value,dict) or value.keys() != {'quantity','unit'}:
        raise ContractError('invalid_supplier_observation', label)
    quantity = number(value['quantity'], label, 0, 1_000_000)
    unit = text(value['unit'], label, 24)
    return quantity, unit


def decode_bench_experience(panel):
    bench_experience_series = panel.get('RDS:bench-experience')
    if bench_experience_series is None:
        return ()
    reported_bench_experience, declared_unit = supplier_value(bench_experience_series, 'RDS:bench-experience')
    if declared_unit == 'years':
        converted = reported_bench_experience
    elif declared_unit == 'decades':
        converted = round(reported_bench_experience * 10, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:bench-experience')
    indexed_bench_experience = amount(converted, 'bench_experience', 0, 100, 0)
    return ('bench_experience', indexed_bench_experience, 'years')



def decode_bookings_wait(panel):
    bookings_wait_series = panel.get('RDS:bookings-wait')
    if bookings_wait_series is None:
        return ()
    reported_bookings_wait, declared_unit = supplier_value(bookings_wait_series, 'RDS:bookings-wait')
    if declared_unit == 'count':
        converted = reported_bookings_wait
    elif declared_unit == 'count':
        converted = round(reported_bookings_wait * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:bookings-wait')
    indexed_bookings_wait = amount(converted, 'bookings_wait', 0, 10000, 0)
    return ('bookings_wait', indexed_bookings_wait, 'count')



def decode_reachable_minutes(panel):
    reachable_minutes_series = panel.get('RDS:reachable-minutes')
    if reachable_minutes_series is None:
        return ()
    reported_reachable_minutes, declared_unit = supplier_value(reachable_minutes_series, 'RDS:reachable-minutes')
    if declared_unit == 'min':
        converted = reported_reachable_minutes
    elif declared_unit == 's':
        converted = round(reported_reachable_minutes * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:reachable-minutes')
    indexed_reachable_minutes = amount(converted, 'reachable_minutes', 0, 10000, 2)
    return ('reachable_minutes', indexed_reachable_minutes, 'min')



def decode_legacy_missing(panel):
    legacy_missing_series = panel.get('RDS:legacy-missing')
    if legacy_missing_series is None:
        return ()
    reported_legacy_missing, declared_unit = supplier_value(legacy_missing_series, 'RDS:legacy-missing')
    if declared_unit == 'count':
        converted = reported_legacy_missing
    elif declared_unit == 'count':
        converted = round(reported_legacy_missing * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:legacy-missing')
    indexed_legacy_missing = amount(converted, 'legacy_missing', 0, 10000, 0)
    return ('legacy_missing', indexed_legacy_missing, 'count')



def decode_station_clock_bias(panel):
    station_clock_bias_series = panel.get('RDS:station-clock-bias')
    if station_clock_bias_series is None:
        return ()
    reported_station_clock_bias, declared_unit = supplier_value(station_clock_bias_series, 'RDS:station-clock-bias')
    if declared_unit == 'min':
        converted = reported_station_clock_bias
    elif declared_unit == 's':
        converted = round(reported_station_clock_bias * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:station-clock-bias')
    indexed_station_clock_bias = amount(converted, 'station_clock_bias', 0, 10000, 2)
    return ('station_clock_bias', indexed_station_clock_bias, 'min')



def decode_observed_repairs(panel):
    observed_repairs_series = panel.get('RDS:observed-repairs')
    if observed_repairs_series is None:
        return ()
    reported_observed_repairs, declared_unit = supplier_value(observed_repairs_series, 'RDS:observed-repairs')
    if declared_unit == 'count':
        converted = reported_observed_repairs
    elif declared_unit == 'count':
        converted = round(reported_observed_repairs * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:observed-repairs')
    indexed_observed_repairs = amount(converted, 'observed_repairs', 0, 10000, 0)
    return ('observed_repairs', indexed_observed_repairs, 'count')



def decode_quality_band(panel):
    quality_band_series = panel.get('RDS:quality-band')
    if quality_band_series is None:
        return ()
    reported_quality_band, declared_unit = supplier_value(quality_band_series, 'RDS:quality-band')
    if declared_unit == 'grade':
        converted = reported_quality_band
    elif declared_unit == 'grade':
        converted = round(reported_quality_band * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:quality-band')
    indexed_quality_band = amount(converted, 'quality_band', 0, 10, 0)
    return ('quality_band', indexed_quality_band, 'grade')



def decode_reed_certs(panel):
    reed_certs_series = panel.get('RDS:reed-certs')
    if reed_certs_series is None:
        return ()
    reported_reed_certs, declared_unit = supplier_value(reed_certs_series, 'RDS:reed-certs')
    if declared_unit == 'count':
        converted = reported_reed_certs
    elif declared_unit == 'count':
        converted = round(reported_reed_certs * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:reed-certs')
    indexed_reed_certs = amount(converted, 'reed_certs', 0, 10000, 0)
    return ('reed_certs', indexed_reed_certs, 'count')



def decode_valve_bore(panel):
    valve_bore_series = panel.get('RDS:valve-bore')
    if valve_bore_series is None:
        return ()
    reported_valve_bore, declared_unit = supplier_value(valve_bore_series, 'RDS:valve-bore')
    if declared_unit == 'mm':
        converted = reported_valve_bore
    elif declared_unit == 'cm':
        converted = round(reported_valve_bore * 10, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:valve-bore')
    indexed_valve_bore = amount(converted, 'valve_bore', 0, 3000, 3)
    return ('valve_bore', indexed_valve_bore, 'mm')



def decode_pad_power(panel):
    pad_power_series = panel.get('RDS:pad-power')
    if pad_power_series is None:
        return ()
    reported_pad_power, declared_unit = supplier_value(pad_power_series, 'RDS:pad-power')
    if declared_unit == 'N':
        converted = reported_pad_power
    elif declared_unit == 'kN':
        converted = round(reported_pad_power * 1000, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:pad-power')
    indexed_pad_power = amount(converted, 'pad_power', 0, 200000, 3)
    return ('pad_power', indexed_pad_power, 'N')



def decode_licensed_tenure(panel):
    licensed_tenure_series = panel.get('RDS:licensed-tenure')
    if licensed_tenure_series is None:
        return ()
    reported_licensed_tenure, declared_unit = supplier_value(licensed_tenure_series, 'RDS:licensed-tenure')
    if declared_unit == 'months':
        converted = reported_licensed_tenure
    elif declared_unit == 'years':
        converted = round(reported_licensed_tenure * 12, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:licensed-tenure')
    indexed_licensed_tenure = amount(converted, 'licensed_tenure', 0, 1200, 0)
    return ('licensed_tenure', indexed_licensed_tenure, 'months')



def decode_return_queue(panel):
    return_queue_series = panel.get('RDS:return-queue')
    if return_queue_series is None:
        return ()
    reported_return_queue, declared_unit = supplier_value(return_queue_series, 'RDS:return-queue')
    if declared_unit == 'count':
        converted = reported_return_queue
    elif declared_unit == 'count':
        converted = round(reported_return_queue * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:return-queue')
    indexed_return_queue = amount(converted, 'return_queue', 0, 10000, 0)
    return ('return_queue', indexed_return_queue, 'count')



def decode_closed_repairs(panel):
    closed_repairs_series = panel.get('RDS:closed-repairs')
    if closed_repairs_series is None:
        return ()
    reported_closed_repairs, declared_unit = supplier_value(closed_repairs_series, 'RDS:closed-repairs')
    if declared_unit == 'count':
        converted = reported_closed_repairs
    elif declared_unit == 'count':
        converted = round(reported_closed_repairs * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:closed-repairs')
    indexed_closed_repairs = amount(converted, 'closed_repairs', 0, 10000, 0)
    return ('closed_repairs', indexed_closed_repairs, 'count')



def decode_measured_ratio(panel):
    measured_ratio_series = panel.get('RDS:measured-ratio')
    if measured_ratio_series is None:
        return ()
    reported_measured_ratio, declared_unit = supplier_value(measured_ratio_series, 'RDS:measured-ratio')
    if declared_unit == 'percent':
        converted = reported_measured_ratio
    elif declared_unit == 'fraction':
        converted = round(reported_measured_ratio * 100, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:measured-ratio')
    indexed_measured_ratio = amount(converted, 'measured_ratio', 0, 100, 3)
    return ('measured_ratio', indexed_measured_ratio, 'percent')



def decode_turnaround_p75(panel):
    turnaround_p75_series = panel.get('RDS:turnaround-p75')
    if turnaround_p75_series is None:
        return ()
    reported_turnaround_p75, declared_unit = supplier_value(turnaround_p75_series, 'RDS:turnaround-p75')
    if declared_unit == 'h':
        converted = reported_turnaround_p75
    elif declared_unit == 'minutes':
        converted = round(reported_turnaround_p75 * 0.016666666666666666, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:turnaround-p75')
    indexed_turnaround_p75 = amount(converted, 'turnaround_p75', 0, 3000, 3)
    return ('turnaround_p75', indexed_turnaround_p75, 'h')



def decode_sterilizers(panel):
    sterilizers_series = panel.get('RDS:sterilizers')
    if sterilizers_series is None:
        return ()
    reported_sterilizers, declared_unit = supplier_value(sterilizers_series, 'RDS:sterilizers')
    if declared_unit == 'count':
        converted = reported_sterilizers
    elif declared_unit == 'count':
        converted = round(reported_sterilizers * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:sterilizers')
    indexed_sterilizers = amount(converted, 'sterilizers', 0, 10000, 0)
    return ('sterilizers', indexed_sterilizers, 'count')



def decode_unpack_time(panel):
    unpack_time_series = panel.get('RDS:unpack-time')
    if unpack_time_series is None:
        return ()
    reported_unpack_time, declared_unit = supplier_value(unpack_time_series, 'RDS:unpack-time')
    if declared_unit == 'min':
        converted = reported_unpack_time
    elif declared_unit == 's':
        converted = round(reported_unpack_time * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:unpack-time')
    indexed_unpack_time = amount(converted, 'unpack_time', 0, 10000, 2)
    return ('unpack_time', indexed_unpack_time, 'min')



def decode_standby_minutes(panel):
    standby_minutes_series = panel.get('RDS:standby-minutes')
    if standby_minutes_series is None:
        return ()
    reported_standby_minutes, declared_unit = supplier_value(standby_minutes_series, 'RDS:standby-minutes')
    if declared_unit == 'min':
        converted = reported_standby_minutes
    elif declared_unit == 's':
        converted = round(reported_standby_minutes * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:standby-minutes')
    indexed_standby_minutes = amount(converted, 'standby_minutes', 0, 10000, 2)
    return ('standby_minutes', indexed_standby_minutes, 'min')



def decode_last_call_slack(panel):
    last_call_slack_series = panel.get('RDS:last-call-slack')
    if last_call_slack_series is None:
        return ()
    reported_last_call_slack, declared_unit = supplier_value(last_call_slack_series, 'RDS:last-call-slack')
    if declared_unit == 'min':
        converted = reported_last_call_slack
    elif declared_unit == 's':
        converted = round(reported_last_call_slack * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'RDS:last-call-slack')
    indexed_last_call_slack = amount(converted, 'last_call_slack', 0, 10000, 2)
    return ('last_call_slack', indexed_last_call_slack, 'min')


WORKSHEET_NAME = 'partner_bench_sheet'


def append_supplier_record(row):
    shipment = row.get(WORKSHEET_NAME)
    if shipment is None:
        return row
    if not isinstance(shipment,dict) or shipment.keys() != {'work_order','signed_at','observations'}:
        raise ContractError('invalid_supplier_document', WORKSHEET_NAME)
    signer = key(shipment['work_order'], 'work_order')
    signed = instant(shipment['signed_at'], 'signed_at')
    panel = shipment['observations']
    if isinstance(panel,dict) is False or not panel:
        raise ContractError('empty_supplier_observations', WORKSHEET_NAME)
    previous_stamp = row.get('received_at', signed)
    if instant(previous_stamp, 'received_at') < signed:
        raise ContractError('future_supplier_document', signer)
    raw = {key: value for key, value in row.items() if key!=WORKSHEET_NAME}
    converters = (
        ('RDS:bench-experience', decode_bench_experience),
        ('RDS:bookings-wait', decode_bookings_wait),
        ('RDS:reachable-minutes', decode_reachable_minutes),
        ('RDS:legacy-missing', decode_legacy_missing),
        ('RDS:station-clock-bias', decode_station_clock_bias),
        ('RDS:observed-repairs', decode_observed_repairs),
        ('RDS:quality-band', decode_quality_band),
        ('RDS:reed-certs', decode_reed_certs),
        ('RDS:valve-bore', decode_valve_bore),
        ('RDS:pad-power', decode_pad_power),
        ('RDS:licensed-tenure', decode_licensed_tenure),
        ('RDS:return-queue', decode_return_queue),
        ('RDS:closed-repairs', decode_closed_repairs),
        ('RDS:measured-ratio', decode_measured_ratio),
        ('RDS:turnaround-p75', decode_turnaround_p75),
        ('RDS:sterilizers', decode_sterilizers),
        ('RDS:unpack-time', decode_unpack_time),
        ('RDS:standby-minutes', decode_standby_minutes),
        ('RDS:last-call-slack', decode_last_call_slack),
    )
    roster = {name for name,_ in converters}
    invalid = panel.keys() - roster
    if invalid:
        raise ContractError('unknown_supplier_metric', min(invalid))
    worksheet = {'batch':signer,'signed_at':signed,'unit_map':{},'kind':'booking_advice'}
    for header, decoder in converters:
        verified = decoder(panel)
        if not verified:
            continue
        measurement, net_value, unit = verified
        if measurement in raw and raw[measurement] != net_value:
            raise ContractError('supplier_value_disagrees', header)
        raw[measurement] = net_value
        worksheet['unit_map'][measurement] = unit
    raw['source_trace'] = worksheet
    raw['received_at'] = previous_stamp
    return raw


def validate_supplier_trace(published, name):
    if not isinstance(published,dict) or published.keys() != {'batch','signed_at','unit_map','kind'}:
        raise ContractError('invalid_supplier_trace',name)
    if published['kind'] != 'booking_advice':
        raise ContractError('unexpected_supplier_source',name)
    units = published['unit_map']
    unit_reference = {'bench_experience': 'years', 'bookings_wait': 'count', 'reachable_minutes': 'min', 'legacy_missing': 'count', 'station_clock_bias': 'min', 'observed_repairs': 'count', 'quality_band': 'grade', 'reed_certs': 'count', 'valve_bore': 'mm', 'pad_power': 'N', 'licensed_tenure': 'months', 'return_queue': 'count', 'closed_repairs': 'count', 'measured_ratio': 'percent', 'turnaround_p75': 'h', 'sterilizers': 'count', 'unpack_time': 'min', 'standby_minutes': 'min', 'last_call_slack': 'min'}
    if not isinstance(units,dict) or not units or any(unit_reference.get(field) != unit for field,unit in units.items()):
        raise ContractError('unmapped_supplier_trace',name)
    return {'batch':key(published['batch']), 'signed_at':instant(published['signed_at'],name),
             'unit_map':units, 'kind':'booking_advice'}

REQUIRED = frozenset(())


def verify(row, existing):
    for starts, stops in (('booking_from', 'booking_until'),):
        begin, end = row.repair_facts.get(starts), row.repair_facts.get(stops)
        if (begin is None) != (end is None) or (begin is not None and begin >= end):
            raise ContractError('invalid_listing_window', row.ref)
    if not row.token_weights():
        raise ContractError('empty_search_index', row.ref)
    earlier = existing.get(row.ref)
    observed = row.repair_facts.get('received_at')
    if earlier and observed is not None and earlier.get('received_at', 0) > observed:
        raise ContractError('late_listing_update', row.ref)
