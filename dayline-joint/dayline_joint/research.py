"""Point-in-time joins, event classification and frozen decision batches."""
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
from bisect import bisect_left, bisect_right
from urllib.parse import urlparse

from .store import CHINA, digest, moment

METRICS = {'归母净利润', '归属于母公司股东的净利润', '归属于上市公司股东的净利润'}
HOSTS = {'sse.com.cn', 'szse.cn', 'cninfo.com.cn'}
PUBLISHERS = ('https', 'http')


def known_source(source):
    url = urlparse(source['url'] or '')
    host = url.hostname or ''
    return (url.scheme in PUBLISHERS and source.get('coverage') != 'snippet'
            and source.get('quote') and source.get('content_hash')
            and any(host == root or host.endswith('.' + root) for root in HOSTS))


def source_time(source):
    published = source.get('published_at')
    fetched = source.get('fetched_at')
    if not published or not fetched:
        return None
    if len(published) == 10:
        # With date-only disclosure, conservatively wait until the next local day.
        from datetime import datetime, timedelta
        publication = datetime.combine(date.fromisoformat(published) + timedelta(days=1),
                                       datetime.min.time(), CHINA)
    else:
        publication = moment(published)
    return max(publication, moment(fetched))


def quarter(value):
    start, end = date.fromisoformat(value['start']), date.fromisoformat(value['end'])
    from calendar import monthrange
    return (start.year == end.year and start.month in (1, 4, 7, 10)
            and start.day == 1 and end.month == start.month + 2
            and end.day == monthrange(end.year, end.month)[1])


def event(macro, cutoff, calendar=(), *, daily_cutoff=None, event_sessions=20,
          threshold='-0.20', first_received=None):
    result = {'status': 'unknown', 'reason': '缺少已核验的可比单季数据', 'facts': []}
    if not macro:
        return result
    cutoff = moment(cutoff)
    facts = {fact['id']: fact for fact in macro['facts']}
    groups = {}
    replaced = set()
    for obs in macro['observations']:
        slot = obs['slot']
        fact = facts.get(obs['fact_id'])
        if (slot['scope'] != 'security:' + macro['security'] or slot['metric'] not in METRICS
                or slot['basis'] != 'single' or slot['consolidation'] != 'group'
                or not slot.get('currency') or not slot.get('unit') or not quarter(slot)
                or not fact or fact['status'] not in {'confirmed', 'superseded'}
                or not fact.get('confirmed_at')):
            continue
        try:
            times = [source_time(src) for src in fact['sources'] if known_source(src)]
            times = [x for x in times if x is not None]
            if not times:
                continue
            known = max(min(times), moment(fact['confirmed_at']), moment(obs['created_at']))
            value = Decimal(obs['value'])
        except (ValueError, InvalidOperation, TypeError):
            continue
        late = known >= cutoff if daily_cutoff else known > cutoff
        if late or not value.is_finite() or slot['end'] > cutoff.astimezone(CHINA).date().isoformat():
            continue
        replaced.update(obs.get('replaces', []))
        key = (slot['start'], slot['end'])
        groups.setdefault(key, {})[obs['id']] = (slot, value, known, fact['id'], fact['status'])
    historical = groups
    groups = {k: list(v for i, v in rows.items() if i not in replaced and v[4] == 'confirmed')
              for k, rows in groups.items()}
    groups = {k: v for k, v in groups.items() if v}
    if not groups:
        return result
    latest = max(groups)
    start, end = map(date.fromisoformat, latest)
    from calendar import monthrange
    prior = (start.replace(year=start.year - 1).isoformat(),
             end.replace(year=end.year - 1,
                         day=monthrange(end.year - 1, end.month)[1]).isoformat())
    previous = groups.get(prior)
    if not previous:
        return result
    current = groups[latest]
    signatures = {(tuple(sorted((k, v) for k, v in s.items() if k not in {'start', 'end'})), n)
                  for s, n, _, _, _ in current}
    previous_signatures = {(tuple(sorted((k, v) for k, v in s.items() if k not in {'start', 'end'})), n)
                           for s, n, _, _, _ in previous}
    if len(signatures) != 1 or len(previous_signatures) != 1:
        return result | {'reason': '数值或口径存在冲突'}
    s, n = next(iter(signatures))
    sp, np = next(iter(previous_signatures))
    if s != sp or np <= 0:
        return result | {'reason': '两期口径不同或上年同期值非正'}
    change = n / np - 1
    first = max(min(x[2] for x in current), min(x[2] for x in previous))
    evidence = sorted({x[3] for x in current + previous})
    result = dict(status='not_triggered', reason='未达阈值', facts=evidence,
                  first_known=first.isoformat(), period=end.isoformat(), change=str(change))
    if change > Decimal(threshold):
        return result
    # Corrections within a reporting period cannot restart an already observed
    # event window. Retain the earliest traceable qualifying pair.
    old_pairs = (
        max(a[2], b[2]) for a in historical[latest].values()
        for b in historical[prior].values()
        if b[1] > 0 and a[1] / b[1] - 1 <= Decimal(threshold)
        and all(a[0][k] == b[0][k] for k, _ in s)
    )
    first = min(first, min(old_pairs, default=first))
    if first_received:
        first = max(first, moment(first_received))
    result['first_known'] = first.isoformat()
    if not calendar:
        return result | {'status': 'unknown', 'reason': '缺少交易日历，不能判断有效期'}
    from datetime import datetime, time
    local = first.astimezone(CHINA)
    if local.date().isoformat() < calendar[0] or cutoff.astimezone(CHINA).date().isoformat() > calendar[-1]:
        return result | {'status': 'unknown', 'reason': '交易日历覆盖不足'}
    first_idx = bisect_left(calendar, local.date().isoformat())
    # Daily event boundary is 15:45, independent of export and rebuild time.
    beyond = local.time() >= daily_cutoff if daily_cutoff else local.time() > time(15, 45)
    if first_idx < len(calendar) and calendar[first_idx] == local.date().isoformat() and beyond:
        first_idx += 1
    index = bisect_right(calendar, cutoff.astimezone(CHINA).date().isoformat()) - 1
    if index < first_idx:
        return result | {'status': 'not_yet_active', 'reason': '等待首个可用决策日'}
    if index >= first_idx + event_sessions:
        return result | {'status': 'expired', 'reason': f'已过 {event_sessions} 个交易日'}
    return result | {'status': 'active', 'reason': '触发单季同比下降规则'}


def snapshot_rows(store, cutoff):
    limit = moment(cutoff)
    rows = {}
    for key, body, imported_at in store.records('snapshot'):
        stamp = moment(body['as_of'])
        if stamp > limit:
            continue
        for row in body['records']:
            index = (body['producer'], row['security'])
            entry = (stamp, key, row, imported_at)
            if index not in rows or entry[:2] > rows[index][:2]:
                rows[index] = entry
    return rows


def build_cards(store, cutoff, calendar=(), securities=None):
    rows = snapshot_rows(store, cutoff)
    macro_cache = {}
    codes = set(securities or {security for _, security in rows})
    output = []
    for code in sorted(codes):
        tech = rows.get(('technical', code))
        macro = rows.get(('macro', code))
        numeric = tech[2] if tech else None
        material = macro[2] if macro else None
        event_cutoff = cutoff
        if numeric:
            from datetime import datetime, time
            close = datetime.combine(date.fromisoformat(numeric['session']), time(15,45), CHINA)
            event_cutoff = min(moment(cutoff), close).isoformat()
        if macro and event_cutoff not in macro_cache:
            macro_cache[event_cutoff] = snapshot_rows(store, event_cutoff)
        timed_macro = macro_cache.get(event_cutoff, {}).get(('macro', code))
        signal = event(timed_macro[2] if timed_macro else None, event_cutoff, calendar)
        status, reason = 'insufficient_evidence', '缺少同期限已核验材料或可用数值'
        if numeric and numeric['status'] == 'available' and material:
            if numeric['horizon'] != 20:
                status, reason = 'horizon_mismatch', 'H30 概率与 H20 事件协议期限不同'
            elif signal['status'] == 'active':
                percent = numeric['rank'] / numeric['group_size']
                if percent <= .20:
                    status, reason = 'conflicting', '组内排名靠前，同时出现有效的负面事件'
                elif percent > .80:
                    status, reason = 'aligned', '组内排名靠后，同时出现有效的负面事件'
            elif signal['status'] == 'expired':
                status, reason = 'horizon_mismatch', '负面事件已过有效期'
            elif '冲突' in signal['reason'] or '口径不同' in signal['reason']:
                status, reason = 'not_comparable', signal['reason']
        identity = dict(security=code, technical=tech[1] if tech else None,
                        macro=macro[1] if macro else None, event_macro=timed_macro[1] if timed_macro else None,
                        event=signal, status=status, reason=reason)
        key = digest(identity)
        card = identity | dict(numeric=numeric, material=material)
        store.put('card', key, card)
        output.append({'id': key, **card})
    return output


def plans(rows, signals, session):
    if not rows or len(rows) != rows[0]['group_size']:
        raise ValueError('需要完整原组当天有效候选')
    if any(r['momentum'] is None for r in rows):
        raise ValueError('缺少同批动量，需重新执行固定池推断导出')
    a = [r['security'] for r in sorted(rows, key=lambda r: (-r['value'], r['security']))[:10]]
    b = [code for code in a if signals[code]['status'] != 'active']
    c = [r['security'] for r in sorted(rows, key=lambda r: (-r['momentum'], r['security']))[:10]]
    salt = lambda code: hashlib.sha256(f'20261113|{session}|{code}'.encode()).hexdigest()
    drop = set(sorted(a, key=lambda code: (salt(code), code))[:len(a) - len(b)])
    return dict(A=a, B=b, C=c, D=[code for code in a if code not in drop])
