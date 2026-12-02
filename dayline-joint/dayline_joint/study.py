"""Freeze decisions before entry, and evaluate only when the data have matured."""
from datetime import date, datetime, time
import json
from pathlib import Path

from .portfolio import simulate, verify
from .research import event, plans, snapshot_rows
from .store import CHINA, atomic, clock, digest, encode, moment


def freeze(store, source):
    path = Path(source)
    spec = json.loads(path.read_bytes())
    reference = json.loads((Path(__file__).parents[1] / 'protocol.json').read_bytes())
    if spec != reference:
        raise ValueError('本版本只支持附件冻结的 joint_event_v1 参数')
    try:
        old, _ = store.get('protocol', spec['id'])
    except ValueError:
        old = None
    if old:
        if old['spec'] != spec:
            raise ValueError('协议已冻结')
        return old
    stamp = clock()
    protocol = {'spec': spec, 'sha256': digest(spec), 'frozen_at': stamp.isoformat(),
                'frozen_at_beijing': stamp.astimezone(CHINA).isoformat()}
    try:
        store.put('protocol', spec['id'], protocol)
    except ValueError:
        old, _ = store.get('protocol', spec['id'])
        if old['spec'] != spec:
            raise
        return old
    return protocol


def boundary(day, at):
    return datetime.combine(date.fromisoformat(day), at, CHINA)


def freeze_decision(store, market, protocol_id, session, future_calendar=None):
    protocol, _ = store.get('protocol', protocol_id)
    spec = protocol['spec']
    key = f'{protocol_id}:{session}'
    try:
        existing, _ = store.get('decision', key)
        return existing['groups']
    except ValueError:
        pass
    calendar = market.calendar[:]
    calendar_source = None
    if future_calendar:
        value = json.loads(Path(future_calendar).read_bytes())
        if not isinstance(value['source'], str) or not value['source'].strip() or not value['sessions']:
            raise ValueError('交易日历须包含可核查来源及交易日列表')
        days = value['sessions']
        if days != sorted(set(days)) or any(date.fromisoformat(d).isoformat() != d for d in days):
            raise ValueError('交易日历日期必须唯一并按序排列')
        if calendar[-1] not in days or [d for d in days if d <= calendar[-1]] != [
                d for d in calendar if d >= days[0]]:
            raise ValueError('导入的日历须覆盖最近行情日，历史交集须相同')
        calendar.extend(d for d in days if d > calendar[-1])
        calendar_source = dict(source=value['source'], sha256=digest(value))
    index = calendar.index(session)
    now = clock()
    if index + 1 == len(calendar):
        raise ValueError('缺少有来源的下一交易日历，暂不能登记事前决策')
    entry = calendar[index + 1]
    end = boundary(entry, time(9,30))
    cutoff = boundary(session, time(15,45))
    if not (moment(protocol['frozen_at']) <= now and cutoff <= now < end):
        raise ValueError('当前不在该批次的事前保存窗口')
    records = [b for _, b, _ in store.records('decision') if b['protocol'] == protocol_id]
    if records:
        anchor = min(market.calendar.index(b['session']) for b in records)
        if index < anchor or (index - anchor) % spec['batch_sessions']:
            raise ValueError('不是冻结日程中的决策日')
    # Existing prediction records retain their original eligibility. This separate
    # record needs current-session provenance and a pre-entry local import.
    rows = snapshot_rows(store, now.isoformat())
    macro_rows = snapshot_rows(store, cutoff.isoformat())
    candidates = {g: [] for g in range(3)}
    for (producer, code), (stamp, snapshot_id, row, imported) in rows.items():
        if (producer != 'technical' or row['session'] != session or row['horizon'] != 20
                or row['model_version'] != spec['model'] or row['status'] != 'available'
                or row['source_kind'] != 'same_session_reference'
                or not cutoff <= stamp <= moment(imported) <= now < end):
            continue
        candidates[row['group']].append(row | {'snapshot': snapshot_id})
    payloads = []
    for group, rows in candidates.items():
        snapshots = {r['snapshot'] for r in rows}
        signals = {r['security']: event(
            macro_rows.get(('macro', r['security']), (None, None, None))[2],
            cutoff.isoformat(), calendar) for r in rows}
        available = len(snapshots) == 1 and len(rows) == rows[0]['group_size'] if rows else False
        status = 'frozen' if available and all(r['momentum'] is not None for r in rows) else 'unavailable'
        plan = plans(rows, signals, session) if status == 'frozen' else dict(A=[], B=[], C=[], D=[])
        payloads.append(dict(protocol=protocol_id, protocol_sha256=protocol['sha256'],
                             session=session, entry=entry, group=group, status=status, cutoff=cutoff.isoformat(),
                             mode='prospective_paper', saved_at=now.isoformat(), calendar=calendar_source,
                             candidates=rows, events=signals, plans=plan))
    # One atomic batch contains all groups, including unavailable groups.
    if not any(x['status'] == 'frozen' for x in payloads):
        raise ValueError('没有具备完整原组、动量和事前时间戳的候选')
    try:
        store.put('decision', key, {'protocol': protocol_id, 'session': session, 'groups': payloads})
    except ValueError:
        existing, _ = store.get('decision', key)
        return existing['groups']
    return payloads


def review_due(store, market, end):
    stop = market.calendar.index(end)
    reviews = []
    for key, record, _ in store.records('decision'):
        for batch in record['groups']:
            if batch['status'] != 'frozen':
                continue
            if batch['entry'] > end:
                continue
            entry = market.calendar.index(batch['entry'])
            maturity = entry + 20
            for code in batch['plans']['A']:
                status, label = 'pending', None
                if maturity <= stop:
                    label = market.label(code, batch['entry'], market.calendar[maturity])
                    status = 'matured' if label is not None else 'data_limited'
                result = dict(decision=key, group=batch['group'], security=code, status=status,
                              excluded=code not in batch['plans']['B'], label=label,
                              maturity=market.calendar[maturity] if maturity < len(market.calendar) else None)
                store.put('review', digest(result), result)
                reviews.append(result)
    return reviews


def evaluate(market, batches, spec, end):
    output = []
    benchmark = market.bars('sh.510300')
    for group in range(3):
        group_batches = [b for b in batches if b['group'] == group and b['entry'] <= end]
        valid = [b for b in group_batches if b['status'] == 'frozen']
        row = {'group': group, 'batches': len(valid), 'unavailable': len(group_batches) - len(valid)}
        if not valid:
            output.append(row | {'status': 'awaiting_forward_data'})
            continue
        accounts = {}
        cases = [('A',1), ('B',1), ('C',1), ('D',1), ('A',3), ('B',3)]
        for policy, stress in cases:
            account = simulate(market, valid, policy, spec, end, stress)
            verify(account, spec['initial_cash'])
            accounts[policy if stress == 1 else f'{policy}_stress'] = account
        a, b = accounts['A']['metrics'], accounts['B']['metrics']
        start = min(b['entry'] for b in valid)
        start_bar, end_bar = benchmark.get(start), benchmark.get(end)
        reference = None
        if start_bar and end_bar and start_bar.get('adj_open') and end_bar.get('adj_close'):
            reference = end_bar['adj_close'] / start_bar['adj_open'] - 1
        signals = [e for batch in valid for e in batch['events'].values()]
        active = sum(e['status'] == 'active' for e in signals)
        unique_events = {(code, e['period']) for batch in valid for code, e in batch['events'].items()
                         if e['status'] == 'active'}
        unknown = sum(e['status'] == 'unknown' for e in signals)
        invalid = any(x['status'] != 'proxy_limited' for x in accounts.values())
        status = ('data_limited' if invalid else
                  'insufficient_event_coverage' if not active else 'inconclusive')
        matured = sorted(market.calendar[market.calendar.index(b['entry']) + spec['horizon']]
                         for b in valid if market.calendar.index(b['entry']) + spec['horizon'] <=
                         market.calendar.index(end))
        checkpoints = {}
        for count in (3, 6, 12):
            if len(matured) < count:
                continue
            day = matured[count - 1]
            checkpoints[str(count)] = {'date': day, 'net_returns': {
                name: next(r['nav'] for r in account['equity'] if r['day'] == day) / spec['initial_cash'] - 1
                for name, account in accounts.items()}}
        output.append(row | dict(status=status, accounts=accounts, benchmark_return=reference,
                                 b_minus_a=b['net_return'] - a['net_return'],
                                 a_minus_benchmark=a['net_return'] - reference if reference is not None else None,
                                 b_minus_benchmark=b['net_return'] - reference if reference is not None else None,
                                 active=active, unknown=unknown, event_observations=len(signals),
                                 event_companies=len({code for code, _ in unique_events}),
                                 event_company_periods=len(unique_events),
                                 checkpoints=checkpoints, matured_batches=len(matured)))
    return output


def retrospective_batches(store, market, spec, start, end):
    by_session = {}
    for key, body, _ in store.records('snapshot'):
        if body['producer'] != 'technical':
            continue
        for r in body['records']:
            if r['model_version'] == spec['model'] and r['horizon'] == 20 and r['status'] == 'available':
                by_session.setdefault((r['session'], r['group']), {}).setdefault(key, []).append(r)
    first, last = market.calendar.index(start), market.calendar.index(end)
    if first >= last:
        raise ValueError('回放开始日须早于结束日')
    output = []
    for index in range(first, last, spec['batch_sessions']):
        session, entry = market.calendar[index:index + 2]
        cutoff = boundary(session, time(15,45)).isoformat()
        macro = snapshot_rows(store, cutoff)
        for group in range(3):
            options = by_session.get((session, group), {})
            eligible = [(key, rows) for key, rows in options.items() if len(rows) == rows[0]['group_size']
                        and all(r['momentum'] is not None for r in rows)]
            if not eligible:
                output.append(dict(session=session, entry=entry, group=group, status='unavailable'))
                continue
            # Earliest imported complete snapshot wins; later exports do not replace it.
            key, rows = eligible[0]
            signals = {r['security']: event(
                macro.get(('macro', r['security']), (None, None, None))[2], cutoff, market.calendar)
                for r in rows}
            output.append(dict(session=session, entry=entry, group=group, status='frozen',
                               cutoff=cutoff, mode='retrospective', events=signals,
                               technical_snapshot=key, plans=plans(rows, signals, session)))
    return output


def run_study(store, market, protocol_id, end, start=None):
    protocol, _ = store.get('protocol', protocol_id)
    if start:
        records = retrospective_batches(store, market, protocol['spec'], start, end)
        has_event = any(e['status'] == 'active' for b in records for e in b.get('events', {}).values())
        result = dict(protocol=protocol, end=end, start=start, mode='retrospective',
                      status='exploratory_only' if has_event else 'insufficient_event_coverage',
                      groups=evaluate(market, records, protocol['spec'], end) if has_event else [
                          dict(group=g, batches=0, status='insufficient_event_coverage') for g in range(3)],
                      reviews=[], decisions=records)
        return save_study(store, result)
    records = [group for _, rec, _ in store.records('decision') if rec['protocol'] == protocol_id
               for group in rec['groups']]
    recorded = {r['session'] for r in records}
    missed = []
    if recorded:
        first = market.calendar.index(min(recorded))
        stop = market.calendar.index(end)
        missed = [day for day in market.calendar[first:stop:protocol['spec']['batch_sessions']]
                  if day not in recorded]
    result = {'protocol': protocol, 'end': end, 'mode': 'prospective_paper', 'missed_sessions': missed,
              'groups': evaluate(market, records, protocol['spec'], end),
              'reviews': review_due(store, market, end)}
    return save_study(store, result)


def save_study(store, result):
    key = digest(result)
    store.put('study', key, result)
    report = store.root / 'studies' / key / 'result.json'
    atomic(report, encode(result))
    return key, result


def report_summary(result):
    mature = [r for r in result['reviews'] if r['status'] == 'matured']
    return {'protocol': result['protocol']['spec']['id'], 'end': result['end'],
            'mode': result.get('mode', 'prospective_paper'),
            'missed_sessions': result.get('missed_sessions', []),
            'groups': [{k: v for k, v in g.items() if k != 'accounts'} |
                       {'metrics': {name: a['metrics'] for name, a in g.get('accounts', {}).items()}}
                       for g in result['groups']],
            'matured_reviews': len(mature),
            'event_exclusions': {
                'observed': sum(r['excluded'] for r in mature),
                'positive_excess_opportunities': sum(r['excluded'] and r['label'] > 0 for r in mature),
                'negative_excess_exclusions': sum(r['excluded'] and r['label'] < 0 for r in mature)}}
