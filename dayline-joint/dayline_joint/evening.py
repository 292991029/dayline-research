
"""Assemble references from data that reached the joint desk before cutoff."""
from collections import defaultdict
import hashlib

from .evening_protocol import (ID, FIXED, NUMERIC_START, EVIDENCE_END, SAVE_END, boundary,
                               latest_calendar, schedule)
from .research import event
from .store import clock, digest, moment


def ingest(store, path, now=clock):
    key, added = store.import_bundle(path)
    receipt = dict(snapshot=key, completed_at=now().isoformat())
    try:
        store.put('evening_ingest', key, receipt)
    except ValueError:
        receipt, _ = store.get('evening_ingest', key)
    return dict(snapshot=key, added=added, **{'completed_at': receipt['completed_at']})


def eligible_snapshots(store, cutoff):
    receipts = {key: value for key, value, _ in store.records('evening_ingest')}
    result = []
    for key, body, imported in store.records('snapshot'):
        receipt = receipts.get(key)
        if receipt and (moment(body['as_of']) <= moment(receipt['completed_at']) and
                        moment(imported) <= moment(receipt['completed_at']) < cutoff):
            result.append((key, body, receipt['completed_at']))
    return result


def groups_for(body, protocol, session):
    ref = protocol['prepared']['model_ref']
    rows = body['records']
    if (len(rows) != 384 or {r['security'] for r in rows} != set(ref['members'])
            or any(r['session'] != session or r['horizon'] != 20 or
                   r['unit'] != 'return_fraction' or r['model_version'] != FIXED['model'] or
                   r['model_sha256'] != ref['weights_sha256'] or
                   r['source_kind'] != 'same_session_reference' for r in rows)
            or len({r['input_digest'] for r in rows}) != 1):
        raise ValueError('技术包与冻结模型、完整固定池或当日数据不一致')
    result = defaultdict(list)
    for row in rows:
        if row['status'] == 'available':
            group = row['group']
            if group != ref['members'][row['security']]:
                raise ValueError('股票归入了错误的原始分组')
            result[group].append(row)
    for group, members in result.items():
        if any(r['group_size'] != len(members) for r in members):
            raise ValueError(f'不完整的原组: {group}')
    return result


def candidates(rows):
    return sorted(rows, key=lambda r: (-r['value'], r['security']))[:FIXED['top_n']]


def coverage_for(store, protocol, session, key):
    body, _ = store.get('snapshot', key)
    groups = groups_for(body, protocol, session)
    previous = [value for _, value, _ in store.records('evening_coverage')
                if value['protocol_sha256'] == protocol['sha256'] and value['session'] == session]
    for manifest in previous:
        if manifest['technical_snapshot'] == key:
            return manifest
    manifest = dict(protocol_sha256=protocol['sha256'], session=session, technical_snapshot=key,
                    previous_manifest_id=digest(previous[-1]) if previous else None,
                    selected={str(i): [r['security'] for r in candidates(groups[i])]
                              for i in range(3)})
    store.put('evening_coverage', digest(manifest), manifest)
    return manifest


def macro_event(history, cutoff, calendar):
    first_received = {}
    signal = event(None, cutoff.isoformat(), calendar)
    for _, row, received in history:
        signal = event(row, cutoff.isoformat(), calendar, daily_cutoff=EVIDENCE_END,
                       event_sessions=FIXED['event_sessions'], threshold=FIXED['event_threshold'],
                       first_received=received)
        if signal['status'] in {'active', 'expired', 'not_yet_active'}:
            period = signal['period']
            first_received[period] = min(first_received.get(period, received), received, key=moment)
    if signal.get('period') in first_received:
        return event(history[-1][1], cutoff.isoformat(), calendar, daily_cutoff=EVIDENCE_END,
                     event_sessions=FIXED['event_sessions'], threshold=FIXED['event_threshold'],
                     first_received=first_received[signal['period']])
    return signal


def paper_plans(rows, signals, session):
    a = [r['security'] for r in candidates(rows)]
    b = [code for code in a if signals[code]['status'] != 'active']
    c = [r['security'] for r in sorted(rows, key=lambda r: (-r['momentum'], r['security']))[:FIXED['top_n']]]
    def salted(code):
        return hashlib.sha256(f"{FIXED['control_salt']}|{session}|{code}".encode()).hexdigest(), code
    drop = set(sorted(a, key=salted)[:len(a)-len(b)])
    return dict(A=a, B=b, C=c, D=[code for code in a if code not in drop])


def seal(store, protocol, session, now=clock):
    key = f'{ID}:{session}'
    try:
        return store.get('evening_seal', key)[0]
    except ValueError:
        pass
    calendar = latest_calendar(store, protocol)
    dates = schedule(protocol, calendar, session)
    cutoff = boundary(session, EVIDENCE_END)
    current = now()
    if not dates['is_session'] or current < cutoff:
        raise ValueError('证据封口须在目标交易日22:00以后运行')
    existing = eligible_snapshots(store, cutoff)
    numeric, macro = [], defaultdict(list)
    excluded = []
    for ident, body, imported in sorted(existing, key=lambda item: (
            moment(item[1]['as_of']), moment(item[2]), item[0])):
        stamp = moment(body['as_of'])
        if body['producer'] == 'technical' and stamp >= boundary(session, NUMERIC_START):
            try:
                groups = groups_for(body, protocol, session)
            except ValueError as exc:
                excluded.append({'snapshot': ident, 'reason': str(exc)})
            else:
                numeric.append((ident, groups, imported))
        if body['producer'] == 'macro':
            for row in body['records']:
                macro[row['security']].append((ident, row, imported))
    coverage = {value['technical_snapshot']: (ident, value) for ident, value, created in
                store.records('evening_coverage') if moment(created) < cutoff
                and value['protocol_sha256'] == protocol['sha256'] and value['session'] == session}
    selected_key, groups, imported = numeric[-1] if numeric else (None, {}, None)
    coverage_id, manifest = coverage.get(selected_key, (None, None))
    references = []
    holdings = [(ident, data) for ident, data, created in store.records('evening_holdings')
                if moment(created) < cutoff and data['position_as_of'] <= session]
    holdings_by_account = {data['account_alias']: (ident, data) for ident, data in holdings}
    held = {row['security'] for _, data in holdings_by_account.values()
            for row in data['positions'] if row['quantity'] > 0}
    inputs, group_outputs = [], []
    for group in range(3):
        rows = groups.get(group, [])
        top = candidates(rows)
        signal_map = {}
        for row in top:
            code = row['security']
            history = macro[code]
            macro_id, _, received = history[-1] if history else (None, None, None)
            signal = macro_event(history, cutoff, calendar['sessions'])
            signal_map[code] = signal
            references.append(dict(security=code, group=group, rank=row['rank'],
                                   code='thesis_review' if code in held and signal['status'] == 'active'
                                   else 'evidence_pending' if signal['status'] == 'unknown'
                                   else 'research_candidate',
                                   held=code in held, event=signal, macro_snapshot=macro_id))
            if macro_id:
                inputs.extend(dict(security=code, snapshot=mid, received=stamp)
                              for mid, _, stamp in history)
        valid = (manifest is not None and len(rows) >= FIXED['min_group'] and
                 all(isinstance(row['momentum'], (int, float)) for row in rows))
        status = 'frozen' if valid else ('selection_manifest_mismatch' if rows and not manifest
                                        else 'unavailable')
        references_for_group = dict(group=group, status=status, effective_n=len(rows),
                                    events=signal_map,
                                    plans=paper_plans(rows, signal_map, session) if valid
                                    else {name: [] for name in 'ABCD'})
        group_outputs.append(references_for_group)
    for code in sorted(held - {r['security'] for r in references}):
        history = macro[code]
        macro_id, _, received = history[-1] if history else (None, None, None)
        signal = macro_event(history, cutoff, calendar['sessions'])
        references.append(dict(security=code, group=None, rank=None, held=True,
                               code='thesis_review' if signal['status'] == 'active'
                               else 'evidence_pending' if signal['status'] == 'unknown'
                               else 'continue_observation', event=signal, macro_snapshot=macro_id))
        if macro_id:
            inputs.extend(dict(security=code, snapshot=mid, received=stamp)
                          for mid, _, stamp in history)
    body = dict(protocol_sha256=protocol['sha256'], session=session, cutoff=cutoff.isoformat(),
                sealed_at=current.isoformat(), technical_snapshot=selected_key,
                technical_received=imported, coverage_manifest=coverage_id, schedule=dates,
                calendar_sha256=digest(calendar), macro_inputs=inputs, excluded=excluded,
                holding_snapshots=sorted(ident for ident, _ in holdings_by_account.values()),
                groups=group_outputs, references=references)
    try:
        store.put('evening_seal', key, body)
    except ValueError:
        return store.get('evening_seal', key)[0]
    return body


def freeze_session(store, protocol, session, now=clock):
    key = f'{ID}:{session}'
    body = seal(store, protocol, session, now)
    dates = body['schedule']
    if not dates['is_batch']:
        return dict(status='daily_reference', reference=key, schedule=dates)
    try:
        item, _ = store.get('evening_decision', key)
    except ValueError:
        item = dict(protocol=ID, session=session, seal_sha256=digest(body),
                    entry=dates['entry'], maturity=dates['maturity'], groups=body['groups'],
                    calendar_sha256=body['calendar_sha256'])
        added, complete = store.put_observed('evening_decision', key, item, after=now)
        if added:
            store.put('evening_commit', key, dict(decision_sha256=digest(item),
                                                observed_at=complete.isoformat()))
        else:
            item, _ = store.get('evening_decision', key)
    return dict(decision=key, status=decision_status(store, key, item))


def decision_status(store, key, item):
    try:
        receipt, created = store.get('evening_commit', key)
    except ValueError:
        return 'commit_time_unproven'
    try:
        sealed, _ = store.get('evening_seal', key)
    except ValueError:
        return 'commit_time_unproven'
    if item['seal_sha256'] != digest(sealed):
        raise ValueError('决策引用的证据封口摘要不同')
    observed = moment(receipt['observed_at'])
    if receipt['decision_sha256'] != digest(item) or not (
            boundary(item['session'], EVIDENCE_END) <= observed < boundary(item['session'], SAVE_END)):
        return 'late_saved'
    if not item['entry']:
        return 'pending_calendar'
    return 'prospective_paper' if any(g['status'] == 'frozen' for g in item['groups']) else 'unavailable'
