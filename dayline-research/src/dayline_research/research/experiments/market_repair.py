"""Repair captured bars and audit them against independent exchange sessions."""
from collections import Counter
from datetime import date, datetime

import numpy as np

from dayline_research.adapters.tdx_daily import parse_package
from dayline_research.desktop import freshness
from dayline_research.research import data

from . import market_calendar, market_inputs, snapshot
from .contracts import NotReady, atomic, digest, inside, sha, sha_bytes

AUDIT_VERSION = 2
LOOKBACK = 20
MIN_COVERAGE = 0.8
REQUIRED = (*snapshot.INDICES, snapshot.BENCH)


def put_object(root, raw, hexdigest):
    obj = inside(root, f'objects/{hexdigest}')
    if not obj.exists():
        atomic(obj, raw)
    elif sha(obj) != hexdigest:
        raise ValueError('行情修补对象摘要不符')


def day_rows(raw):
    if len(raw) % data.DAY_DTYPE.itemsize:
        return np.empty(0, dtype=data.DAY_DTYPE)
    rows = np.frombuffer(raw, dtype=data.DAY_DTYPE)
    if (rows['date'][1:] <= rows['date'][:-1]).any():
        return np.empty(0, dtype=data.DAY_DTYPE)
    return rows


def observed_sessions(raw, cutoff):
    rows = day_rows(raw)
    if ((rows['low'] == 0) | (rows['high'] < rows['low'])
            | (rows['open'] > rows['high']) | (rows['close'] > rows['high'])
            | (rows['open'] < rows['low']) | (rows['close'] < rows['low'])
            | ~np.isfinite(rows['amount']) | (rows['amount'] < 0)).any():
        return rows['date'][:0]
    traded = (rows['amount'] > 0) | (rows['volume'] > 0)
    return rows['date'][traded & (rows['date'] <= cutoff)]


def added_rows(original, by_day):
    """Existing rows keep their exact bytes; no synthetic bar for an absent trade."""
    rows = day_rows(original)
    if not len(rows):
        return original, []
    stamps = set(rows['date'])
    new_days = sorted(by_day.keys() - stamps)
    if not new_days:
        return original, []
    supplement = np.frombuffer(b''.join(by_day[d] for d in new_days), dtype=data.DAY_DTYPE)
    combined = np.concatenate([rows, supplement])
    return combined[np.argsort(combined['date'])].tobytes(), new_days


def overlapping_quotes(code, original, by_day):
    """Compare the price fields for dates present in both captured sources."""
    rows = day_rows(original)
    if not len(rows) or not by_day:
        return Counter(), []
    stamps = np.intersect1d(rows['date'], list(by_day))
    if not len(stamps):
        return Counter(), []
    observed = rows[np.searchsorted(rows['date'], stamps)]
    packaged = np.frombuffer(b''.join(by_day[stamp] for stamp in stamps), dtype=data.DAY_DTYPE)
    price_fields = ['open', 'high', 'low', 'close']
    prices_differ = observed[price_fields] != packaged[price_fields]
    trade_differ = (observed['amount'] == 0) & (observed['volume'] == 0)
    conflicts = [dict(session=iso(day), market=code, reason='conflicting_quote_sources')
                 for day in stamps[prices_differ | trade_differ]]
    # The volume fields can use different encodings. Surface counts without
    # comparing unnormalised volumes as if they were equal units.
    counts = Counter(matched=len(stamps), ohlc_disagreements=int(prices_differ.sum()),
                     trade_presence_disagreements=int(trade_differ.sum()),
                     amount_field_differences=int((observed['amount'] != packaged['amount']).sum()),
                     volume_field_differences=int((observed['volume'] != packaged['volume']).sum()))
    return counts, conflicts


def missing_market_days(calendar, before, after, groups, packages):
    """Flag sharp gaps among the codes observed in the previous 20 sessions."""
    rows, _, _ = pool_coverage(calendar, before, after, groups, packages)
    return rows


def pool_coverage(calendar, before, after, groups, packages, event_states=None):
    event_states = event_states or {}
    rows = []
    daily, latest_absent = [], []
    session_names = [iso(d) for d in calendar]
    for market in ('sh', 'sz'):
        codes = [g['id'] for g in groups if g['id'].startswith(market + '.')]
        if not codes or not len(calendar):
            continue
        original = np.stack([np.isin(calendar, before.get(code, [])) for code in codes])
        repaired = np.stack([np.isin(calendar, after.get(code, [])) for code in codes])
        days = np.arange(len(calendar))
        cumulative = np.pad(repaired.cumsum(axis=1), ((0, 0), (1, 0)))
        recently_seen = (cumulative[:, days] - cumulative[:, np.maximum(days-LOOKBACK, 0)]) > 0
        checked_inactive = np.zeros_like(repaired)
        count_suspended = np.zeros(len(calendar), dtype=int)
        count_delisted = np.zeros(len(calendar), dtype=int)
        for index, code in enumerate(codes):
            for day_index, event in event_states.get(code, {}).items():
                if repaired[index, day_index]:
                    continue
                checked_inactive[index, day_index] = True
                counts = count_suspended if event == 'suspended' else count_delisted
                counts[day_index] += 1
        active = recently_seen & ~checked_inactive
        eligible = active.sum(axis=0)
        raw_count = (active & original).sum(axis=0)
        repaired_count = (active & repaired).sum(axis=0)
        all_raw, all_snapshot = original.sum(axis=0), repaired.sum(axis=0)
        total_active = len(codes) - count_suspended - count_delisted
        original_thin = (eligible > 0) & (raw_count < MIN_COVERAGE * eligible)
        raw_empty = (all_raw == 0) & (total_active > 0)
        snapshot_thin = (eligible > 0) & (repaired_count < MIN_COVERAGE * eligible)
        snapshot_empty = (all_snapshot == 0) & (total_active > 0)
        for i in np.flatnonzero(original_thin | raw_empty | snapshot_thin | snapshot_empty):
            session = session_names[i]
            rows.append(dict(session=session, market=market, recently_observed=int(eligible[i]),
                             original_bars=int(raw_count[i]), snapshot_bars=int(repaired_count[i]),
                             source_package_sha256=packages.get(session),
                             status='unresolved' if snapshot_empty[i] or snapshot_thin[i] else 'repaired'))
        for i, session in enumerate(session_names):
            daily.append(dict(session=session, market=market, requested=len(codes),
                              original_bars=int(all_raw[i]), snapshot_bars=int(all_snapshot[i]),
                              suspended=int(count_suspended[i]), delisted=int(count_delisted[i]),
                              unobserved=int(total_active[i] - all_snapshot[i]),
                              recently_observed=int(eligible[i]), recently_observed_bars=int(repaired_count[i])))
        for idx in np.flatnonzero(~repaired[:, -1]):
            code = codes[idx]
            latest_absent.append(dict(code=code, status=event_states.get(code, {}).get(days[-1], 'unexplained')))
    return sorted(rows, key=lambda row: (row['session'], row['market'])), daily, latest_absent


def iso(stamp):
    return date.fromisoformat(str(stamp)).isoformat()


def summarize(captured, before, after, training, scoring, packages, events, skipped, quote_conflicts=()):
    starts = [iso(after[code][0]) for code in REQUIRED if len(after[code])]
    first = date.fromisoformat(min(starts)) if starts else market_calendar.FIRST
    days = market_calendar.completed_sessions(captured, first)
    session_names = [day.isoformat() for day in days]
    expected_end = session_names[-1]
    expected = np.array([int(day.strftime('%Y%m%d')) for day in days])
    actual = np.intersect1d(*(after[code] for code in snapshot.INDICES))
    required, blockers = {}, list(quote_conflicts)
    for code in REQUIRED:
        missing = [iso(day) for day in np.setdiff1d(expected, after[code])]
        extra = [iso(day) for day in np.setdiff1d(after[code], expected)]
        required[code] = dict(original_end=iso(before[code][-1]) if len(before[code]) else None,
                              snapshot_end=iso(after[code][-1]) if len(after[code]) else None,
                              missing=missing, unexpected=extra)
        blockers.extend(dict(session=day, market=code, reason='required_bar_missing') for day in missing)
        blockers.extend(dict(session=day, market=code, reason='unexpected_session') for day in extra)
    pool_codes = {row['id'] for row in training + scoring}
    for code in sorted(pool_codes):
        actual_days = np.asarray(after.get(code, ()), dtype=np.int64)
        observed = actual_days[(actual_days >= expected[0]) & (actual_days <= expected[-1])]
        blockers.extend(dict(session=iso(day), market=code, reason='unexpected_session')
                        for day in np.setdiff1d(observed, expected))
    event_states = {}
    for event in events:
        code = event['code']
        if code not in pool_codes:
            continue
        states = event_states.setdefault(code, {})
        observed = set(after.get(code, ()))
        through = event['through'] or days[-1]
        for index, day in enumerate(days):
            if not event['first'] <= day <= through:
                continue
            if expected[index] in observed or (index in states and states[index] != event['state']):
                blockers.append(dict(session=day.isoformat(), market=code, reason='conflicting_security_evidence'))
                continue
            states[index] = event['state']
    audits, coverage, latest = {}, {}, {}
    for name, groups in (('training', training), ('scoring', scoring)):
        gaps, daily, absent = pool_coverage(expected, before, after, groups, packages, event_states)
        audits[name], coverage[name] = gaps, daily
        latest[name] = dict(requested=len(groups), valid_bars=len(groups) - len(absent), absent=absent)
        blockers.extend(dict(session=row['session'], market=row['market'], reason='market_coverage_gap')
                        for row in gaps if row['status'] == 'unresolved')
        blockers.extend(dict(session=expected_end, market=row['code'], reason='unexplained_latest_security')
                        for row in absent if row['status'] == 'unexplained')
    blockers = [dict(session=day, market=market, reason=reason)
                for day, market, reason in sorted({(r['session'], r['market'], r['reason']) for r in blockers})]
    audit = dict(schema_version=AUDIT_VERSION, status='incomplete' if blockers else 'no_unresolved_market_gaps',
                 calendar_version=market_calendar.VERSION, calendar_first=session_names[0],
                 expected_last_session=expected_end, snapshot_last_session=iso(actual[-1]) if len(actual) else None,
                 calendar_sessions=len(session_names), independent_calendar_sha256=digest(session_names),
                 historical_calendar_source=market_calendar.HISTORY_SOURCE,
                 historical_calendar_source_sha256=market_calendar.HISTORY_SHA256,
                 current_calendar_source=freshness.CALENDAR_SOURCE,
                 previous_sessions=LOOKBACK, alert_below_fraction=MIN_COVERAGE, required=required,
                 blockers=blockers, latest_coverage=latest, skipped_unverified_cache=skipped,
                 training=audits['training'], scoring=audits['scoring'])
    return audit, coverage


def archive_input(root, files, path, raw):
    hexdigest = sha_bytes(raw)
    put_object(root, raw, hexdigest)
    files[f'market_evidence_{hexdigest}'] = dict(sha256=hexdigest, size=len(raw), source=str(path))
    return hexdigest


def supplement(project, root, manifest, training_groups, scoring_groups, *,
               include_cache=True, include_local=True):
    captured = datetime.fromisoformat(manifest['captured_at'])
    completed = market_calendar.completed_through(captured)
    last_day = int(completed.strftime('%Y%m%d'))
    files = manifest['files']
    bar_names = sorted(name for name in files if name.endswith('.day'))
    identifiers = [name.removesuffix('.day') for name in bar_names]
    cache, by_code = {}, {code: {} for code in identifiers}
    packages, skipped = market_inputs.cache_inputs(project, captured, completed) if include_cache else ({}, [])
    extras, events, evidence = (
        market_inputs.local_inputs(project, captured, completed) if include_local else ({}, [], [])
    )
    for session, item in extras.items():
        if session in packages and packages[session].sha256 != item.sha256:
            raise NotReady(f'{session} 缓存与显式补包指纹冲突，需复核来源')
        packages[session] = item
    for path, raw in evidence:
        archive_input(root, files, path, raw)
    for session, item in sorted(packages.items()):
        raw, hexdigest, url = item.raw, item.sha256, item.url
        quotes = parse_package(raw, session)
        stamp = int(session.strftime('%Y%m%d'))
        for code in identifiers:
            quote = quotes.get(code)
            record = quote.day_record(1000 if code == snapshot.BENCH else 100, code in snapshot.INDICES) if quote else None
            if record is None:
                if code in REQUIRED:
                    raise ValueError(f'{session} 缓存盘后包缺少有效基准 {code}')
                continue
            by_code[code][stamp] = record
        name = f'package_{stamp}.zip'
        put_object(root, raw, hexdigest)
        receipt_sha = archive_input(root, files, item.receipt, item.receipt_raw)
        files[name] = dict(sha256=hexdigest, size=len(raw), source=str(item.path), url=url)
        cache[session.isoformat()] = dict(sha256=hexdigest, receipt_sha256=receipt_sha, url=url, inserted={})

    before, after = {}, {}
    overlaps, quote_conflicts = Counter(), []
    for code, name in zip(identifiers, bar_names):
        source = files[name]
        raw = data.read_stable(inside(root, f"objects/{source['sha256']}"))
        if sha_bytes(raw) != source['sha256']:
            raise ValueError(f'{code} 原始行情快照摘要不符')
        counts, conflicts = overlapping_quotes(code, raw, by_code[code])
        overlaps.update(counts)
        quote_conflicts.extend(conflicts)
        patched, dates = added_rows(raw, by_code[code])
        before[code] = observed_sessions(raw, last_day)
        after[code] = observed_sessions(patched, last_day)
        if not dates:
            continue
        hexdigest = sha_bytes(patched)
        put_object(root, patched, hexdigest)
        files[name] = source | dict(sha256=hexdigest, size=len(patched),
                                    original_sha256=source['sha256'], original_size=source['size'],
                                    inserted_sessions=dates)
        for stamp in dates:
            counts = cache[date.fromisoformat(str(stamp)).isoformat()]['inserted']
            market = code[:2]
            counts[market] = counts.get(market, 0) + 1

    sources = {session: info['sha256'] for session, info in cache.items()}
    audit, coverage = summarize(captured, before, after, training_groups, scoring_groups,
                               sources, events, skipped, quote_conflicts)
    event_values = [row | dict(first=row['first'].isoformat(),
                               through=row['through'].isoformat() if row['through'] else None)
                    for row in events]
    manifest['market_daily_coverage'] = coverage
    manifest['market_bar_audit'] = audit | dict(packages=cache, security_events=event_values,
                                               overlapping_quotes=dict(overlaps),
                                               daily_coverage_sha256=digest(coverage))


def require_complete(audit):
    if audit.get('status') == 'incomplete':
        rows = audit.get('blockers')
        if rows is None:
            rows = [row for row in audit['training'] + audit['scoring'] if row['status'] == 'unresolved']
        priority = {'required_bar_missing': 0, 'unexpected_session': 0, 'market_coverage_gap': 1,
                    'conflicting_quote_sources': 2, 'conflicting_security_evidence': 2,
                    'unexplained_latest_security': 3}
        ordered = sorted(rows, key=lambda row: (priority.get(row.get('reason'), 0),
                                               row['session'], row['market']))
        gaps = list(dict.fromkeys((row['session'], row['market']) for row in ordered))
        detail = '、'.join(f'{day} {market}' for day, market in gaps[:10])
        expected = audit.get('expected_last_session')
        scope = f'独立日历预期截至 {expected}，' if expected else ''
        raise NotReady(f'{scope}行情快照有 {len(gaps)} 个未解决的行情缺档或证据冲突'
                       f'（{detail}）。核对补包与证券状态后重新保存快照。')


def require_current(manifest, frozen_at):
    audit = manifest.get('market_bar_audit', {})
    require_complete(audit)
    if (audit.get('schema_version') != AUDIT_VERSION
            or audit.get('status') != 'no_unresolved_market_gaps'
            or audit.get('calendar_version') != market_calendar.VERSION):
        raise NotReady('草案行情快照缺少现行独立日历核验，请重新保存快照')
    expected = market_calendar.completed_sessions(frozen_at, date.fromisoformat(audit['calendar_first']))
    sessions = [day.isoformat() for day in expected]
    if audit['expected_last_session'] != sessions[-1]:
        raise NotReady(f'草案行情截至 {audit["expected_last_session"]}，独立日历预期截至'
                       f' {sessions[-1]}，请重新保存快照')
    if (manifest['calendar'] != sessions or audit['independent_calendar_sha256'] != digest(sessions)
            or audit['daily_coverage_sha256'] != digest(manifest['market_daily_coverage'])):
        raise ValueError('训练快照日历或逐日行情覆盖与独立核验不一致')
