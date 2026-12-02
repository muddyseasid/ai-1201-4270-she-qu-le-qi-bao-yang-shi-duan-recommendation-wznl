from heapq import heappop, heappush
import json
import re

from ..schema import ContractError, active, number, phrase, terms, validate_request_filters

def resolve_glossary(rows, scope, at):
    applicable = [row for row in rows if active(row, at) and row.scope in ('global', scope)]
    applicable.sort(key=lambda row: (-(row.scope == scope), -row.priority, -row.starts, row.ref))
    references = {}
    for row in applicable:
        references.setdefault(row.form, row)
    return references


def resolve_terms(query, glossary, matches, expansion_limit=18):
    visited = set()
    queued = []
    for row in glossary.values():
        if matches(query, row.form):
            heappush(queued, (-len(row.form), -row.priority, row.ref, row.form, (row.form,)))
    expanded = []
    ancestry = []
    cycles = set()
    while queued and len(expanded) < expansion_limit:
        _, _, _, current, path = heappop(queued)
        if current in visited:
            continue
        visited.add(current)
        rule = glossary[current]
        ancestry.append(rule.ref)
        for target in rule.expansions:
            if target in path:
                cycles.add(target)
                continue
            if target not in expanded:
                expanded.append(target)
            if target in glossary and len(path) < 6:
                next_row = glossary[target]
                heappush(queued, (-len(target), -next_row.priority, next_row.ref, target, (*path, target)))
            if len(expanded) >= expansion_limit:
                break
    return expanded, ancestry, cycles


def bounded_phrase(query, form):
    return re.search(r'(?<!\w)' + re.escape(form) + r'(?!\w)', query) is not None


def rewrite(frame, rows):
    normalized = normalize(frame.demand)
    cleaned = strip_facets(frame, normalized)
    dictionary = resolve_glossary(rows, frame.demand.scope, frame.demand.at)
    expansions, triggered, cycles = resolve_terms(cleaned, dictionary, matcher)
    named = instrument_clue(cleaned)
    prior = prior_clue(frame)
    fresh = tuple(token for token in named if token not in prior)
    repeated = tuple(token for token in named if token in prior)
    # Any instrument the earlier turn never named replaces the old clue, whether
    # or not this turn books anything. Repeating the old name, or only talking
    # about time or the repair job, keeps the previous instrument.
    switched = bool(prior) and bool(fresh) and not repeated
    carried = () if switched else prior
    subject = fresh if switched else (carried or named)
    # Re-expand the instrument the caller kept talking about against the current
    # glossary instead of replaying last turn's expansion, so an updated alias
    # cannot book the bench the old expansion used to point at.
    if carried:
        renewed, _, _ = resolve_terms(' '.join(carried), dictionary, matcher)
        expansions = tuple(dict.fromkeys((*expansions, *renewed)))
        frame.bench_trace['clue_reused'] = True
    spoken = (*terms(cleaned), *(token for form in expansions for token in terms(form)))
    # Only prepend the remembered or replacement instrument; an ordinary first
    # turn keeps the original token order so its ranking does not shift.
    answer = tuple(dict.fromkeys((*subject, *spoken))) if carried or switched else tuple(dict.fromkeys(spoken))
    frame.instrument_terms = answer[:40]
    frame.bench_trace['remember'] = json.dumps(subject, ensure_ascii=False)
    frame.bench_trace['rewritten'] = cleaned
    frame.bench_trace['glossary_rules'] = triggered
    if cycles:
        frame.turnaround_issues['alias_cycle_stopped'] += len(cycles)
    annotate(frame, normalized, expansions)


# Words that describe when or how a booking happens, or the repair job itself. A
# follow-up made only of these still refers to the instrument named earlier.
NEUTRAL = frozenset(terms(
    '时间 档期 时段 日期 日程 明天 后天 今天 昨天 上午 下午 晚上 早上 中午 白天 这周 本周 下周 周末 '
    '周 点 号 日 天 有空 空 空档 安排 预约 一下 再 重排 改 改到 改约 改成 改为 调整 换 换到 换成 更换 '
    '另换 另一 别的 其他 其它 新乐器 帮忙 麻烦 请问 看看 查查 能否 可以 是否 还有 哪个 哪些 有没有 '
    '推荐 的 吧 吗 呢 个 和 与 及 就 要 想 请 帮 看 查 有 没 '
    '还是 就是 回头 另外 顺便 这家 那家 那个 这个 不用 不要 别 原来 刚才 之前 同款 老 这台 那台 '
    '管体 簧片 簧片保养 维修台 返保 返修 维修 保养 维护 清理 检查 消毒 校准 维修项目 配件 按键 '
    '垫片 皮垫 软木 笛头 哨片 弯管 喇叭口 音孔 弹簧 连杆 调音管 划痕 漏气 杂音 卡键 换垫 '
    'time slot window date schedule tomorrow today tonight morning afternoon evening week weekend '
    'next this available availability book booking reschedule move repair service maintenance '
    'pad key spring leak tune clean check still same keep original')) | frozenset((
    '明天下午', '明天上午', '今天下午', '今天上午', '后天下午', '后天上午', '明早', '今晚',
    '早上', '上午', '下午', '晚上', '今夜', '周末', '这周末', '下周末', '下班', '本周', '这周'))
TIME_CHARS = frozenset('点号日天周月年时上午晚早中下前后左右期星礼一二三四五六七八九十两拜')
# Characters that only ever appear inside booking or repair phrases; a token made
# solely from these plus TIME_CHARS never names an instrument.
REPAIR_CHARS = frozenset('到在于是把给换改修调整检片垫皮簧圈套螺丝焊补抛光清洁润洗擦吹嘴头哨弯轴')


RELATION = frozenset(terms(
    '换 改 改到 改约 改成 改为 调整 换到 换成 更换 另换 另一 别的 其他 其它 新乐器 换回 改回 回到 '
    'switch another other instead change move reschedule back'))
# The longer relation phrases are only stripped when they stand alone; a single
# character may legitimately sit inside an instrument name ("长号").
RELATION_GLUE = frozenset(terms('换回 改回 回到 换到 换成 改到 改成 改为 换用 改用'))


def keeps(token):
    if token.isdigit() or token in NEUTRAL:
        return False
    compact = token.replace(' ', '')
    if compact in NEUTRAL or len(compact) == 1:
        return False
    # A token that can be spelled entirely from booking words and date/time
    # characters ("明天的返保", "下周二") only narrows when and what, never which
    # instrument, so it must not start a new instrument.
    return not neutral_cover(compact)


def neutral_cover(compact):
    allowed = TIME_CHARS | REPAIR_CHARS
    reachable = [False] * (len(compact) + 1)
    reachable[0] = True
    words = tuple(word for word in NEUTRAL if word)
    for end in range(1, len(compact) + 1):
        if not reachable[end - 1]:
            continue
        if compact[end - 1] in allowed or compact[end - 1].isdigit():
            reachable[end] = True
        for word in words:
            if compact.startswith(word, end - 1):
                reachable[end - 1 + len(word)] = True
    return reachable[-1]


def instrument_clue(cleaned):
    # Split a form the glossary can resolve ("换回 单簧管") so the instrument and
    # not the relation word becomes the clue; fall back to the raw token only when
    # no glossary entry covers it.
    return tuple(token for token in _unfold(cleaned) if keeps(token) and token not in RELATION)


def _unfold(text_value):
    tokens = []
    for token in terms(text_value):
        if not re.fullmatch(r'[一-鿿]+', token) or token in RELATION_GLUE:
            tokens.append(token)
            continue
        # Break long CJK runs at a relation phrase so "改成长笛" yields "改成",
        # "长笛" while an ordinary instrument name is left intact.
        for marker in sorted(RELATION_GLUE, key=len, reverse=True):
            if marker in token and token != marker:
                head, _, tail = token.partition(marker)
                tokens.extend(_unfold(head) if head else [])
                tokens.append(marker)
                tokens.extend(_unfold(tail) if tail else [])
                break
        else:
            tokens.append(token)
    return tokens


def prior_clue(frame):
    # Clues are replayed per reception identity and work order: the journal only
    # returns rows for the same actor, thread and scope that were observed no later
    # than this query.
    remembered = frame.previous_service.get('clue')
    if not remembered:
        return ()
    try:
        prior = json.loads(remembered)
    except (TypeError, ValueError):
        return ()
    if not isinstance(prior, list):
        return ()
    return tuple(token for token in prior if isinstance(token, str) and keeps(token))


def normalize(demand):
    return phrase(re.sub(r'(?<=\d)\s*min\b', ' 分钟', demand.query, flags=re.I))


def matcher(query, form):
    return bounded_phrase(query, form)


def annotate(frame, cleaned, expansions):
    if triggered := frame.bench_trace.get('glossary_rules'):
        frame.bench_trace['expansion_count'] = len(expansions)


UNIT_TOKENS = {'件': ('件','units'), 'count': ('count','pcs'), 'h': ('h','小时'), 'mm': ('mm','毫米'),
               'Nm3/h': ('nm3/h','标方每小时'), 'kPa': ('kpa','千帕'), 'percent': ('%','％'),
               'Nm': ('nm','牛米'), 'grade': ('grade','级'), 'legs': ('legs','段'), 'days': ('d','天'),
               'records': ('records','条'), 'm': ('m','米'), 'deg': ('°','度'), 'Hz': ('hz','赫兹'),
               'parts': ('parts','份'), 'ratio': ('ratio','倍'), '册': ('册',), 'km': ('km','千米'),
               '张': ('张',), 'kW': ('kw','千瓦'), 'm/s': ('m/s','米每秒'), 'min': ('min','分钟'),
               'C': ('c','℃','摄氏度'), 'cm': ('cm','厘米'), 'kg': ('kg','千克'), 'kg/m3': ('kg/m3','千克每立方米'),
               '元': ('元',), '千元': ('千元',), '百人': ('百人',), '行': ('行',), '个': ('个',),
               '人': ('人',), '处': ('处',), 's': ('s','秒'), 'lph': ('l/h','升每小时'), 'years': ('y','年'),
               'months': ('months','月'), 'N': ('n','牛'), 'ms': ('ms','毫秒'), 'minutes': ('min','分钟'),
               'dB': ('db','分贝'), 'chars': ('chars','字符'), '晚': ('晚','夜')}


def decode_quantity(raw, unit):
    source = phrase(raw)
    accepted = sorted(UNIT_TOKENS[unit], key=len, reverse=True)
    for suffix in accepted:
        if source.endswith(suffix):
            source = source[:-len(suffix)].strip()
            break
    if not re.fullmatch(r'(?:[0-9]{1,7})(?:\.[0-9]{1,4})?', source):
        raise ContractError('invalid_query_measurement', raw)
    return number(float(source), unit, 0, 1_000_000)


MEASUREMENT_FIELDS = {
    'min_service_experience': 'years',
    'max_waiting_bookings': 'count',
    'walk_to_bench_limit': 'min',
    'max_missing_fields': 'count',
    'max_clock_bias': 'min',
    'min_observed_repairs': 'count',
    'expected_report_quality': 'grade',
    'min_reed_certificates': 'count',
    'expected_bore': 'mm',
    'max_tension': 'N',
    'min_license_tenure': 'months',
    'max_return_queue': 'count',
    'min_closed_repairs': 'count',
    'reference_ratio': 'percent',
    'max_turnaround_p75': 'h',
    'min_sterilizers': 'count',
    'max_unpack_time': 'min',
    'min_standby_time': 'min',
    'min_call_slack': 'min',
}


def strip_facets(frame, normalized):
    markers = re.compile(r'(?<!\w)([a-z][a-z0-9_]{2,63})\s*[=:]\s*([^ \t,;，；]+)')
    configured = {}
    parts = []
    previous = 0
    for marker in markers.finditer(normalized):
        name, raw = marker.group(1, 2)
        if name not in MEASUREMENT_FIELDS:
            continue
        if name in configured:
            raise ContractError('duplicate_query_measurement', name)
        configured[name] = decode_quantity(raw, MEASUREMENT_FIELDS[name])
        parts.append(normalized[previous:marker.start()])
        previous = marker.end()
    parts.append(normalized[previous:])
    for name, inferred in configured.items():
        if name in frame.demand.repair_facts and frame.demand.repair_facts[name] != inferred:
            raise ContractError('conflicting_query_measurement', name)
    if configured:
        from dataclasses import replace
        effective = validate_request_filters(configured | frame.demand.repair_facts)
        frame.demand = replace(frame.demand, repair_facts=effective)
        frame.bench_trace['quantities'] = configured
    return phrase(' '.join(parts))
