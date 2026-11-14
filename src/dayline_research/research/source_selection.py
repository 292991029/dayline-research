"""Resolve completed A-share daily bars in an independent research view."""
from datetime import datetime
import hashlib
import json
import math
import re
import tomllib

import pandas as pd

from dayline_research.desktop.freshness import CALENDAR_VERSION, expected_session, is_session
from dayline_research.desktop.paths import market_paths
from dayline_research.research.data import read_day, read_names


FIELDS = ('open', 'high', 'low', 'close', 'volume', 'amount')


def records(path):
    raw = path.read_bytes()
    result = json.loads(raw)
    result['sha256'] = hashlib.sha256(raw).hexdigest()
    if result['status'] != 'ok':
        return result, []
    data = json.loads(result['data'])
    return result, [dict(zip(data['columns'], row, strict=True)) for row in data['data']]


def valid_bar(row):
    values = {field: float(row[field]) for field in FIELDS}
    if not all(math.isfinite(v) for v in values.values()) or min(values.values()) < 0:
        raise ValueError('日线价格及量额必须为非负的有限数字')
    if min(values['volume'], values['amount']) == 0:
        raise ValueError('零成交量额，须核实停牌或数据异常')
    if not 0 < values['low'] <= min(values['open'], values['close']) <= max(values['open'], values['close']) <= values['high']:
        raise ValueError('开高低收关系异常')
    return values


def differences(first, second, tolerance):
    conflicts = {}
    for field in FIELDS:
        options = ({'rel_tol': tolerance[field + '_relative'], 'abs_tol': 0.0}
                   if field in ('volume', 'amount') else
                   {'rel_tol': 0.0, 'abs_tol': tolerance['price_absolute']})
        if not math.isclose(first[field], second[field], **options):
            conflicts[field] = {'selected': first[field], 'other': second[field]}
    return conflicts


def resolve_daily(project, security, start, end, snapshots, now):
    if not re.fullmatch(r'(sh|sz)\.\d{6}', security):
        raise ValueError('需要沪深 A 股证券 ID')
    if start > end:
        raise ValueError('开始日期须早于或等于结束日期')
    config = tomllib.loads((project/'config/research-sources.toml').read_text('utf8'))
    if config['daily_priority'] != ['vipdoc', 'akshare']:
        raise ValueError('日线来源优先顺序必须为 vipdoc、akshare')
    root, dirs = market_paths(project)
    market, code = security.split('.')
    prefixes = {'sh': ('600', '601', '603', '605', '688', '689'),
                'sz': ('000', '001', '002', '003', '300', '301')}
    if (market not in prefixes or not code.startswith(prefixes[market]) or
            code not in read_names(root, market)):
        raise ValueError('本入口支持本地证券目录中的沪深 A 股')
    path = dirs[market]/f'{market}{code}.day'
    cutoff = min(end, expected_session(now))
    sessions = [d.date() for d in pd.date_range(start, cutoff) if is_session(d.date())]
    local = {}
    vipdoc_sha256 = None
    if path.is_file():
        # Whole-file parse errors remain visible so invalid primary data cannot be silently hidden.
        before = path.stat()
        frame = read_day(path, 100)
        vipdoc_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        after = path.stat()
        if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
            raise ValueError('vipdoc 行情读取期间发生变化，请重新核验。')
        local = {index.date(): row for index, row in frame.loc[str(start):str(cutoff)].iterrows()}
    sources = {day: [] for day in sessions}
    issues = []
    for feed in config['daily_secondary']:
        for snapshot in sorted(snapshots, reverse=True):
            candidate = snapshot/f'{feed}.json'
            if not candidate.is_file():
                continue
            try:
                source, rows = records(candidate)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                issues.append({'file': str(candidate), 'error': str(exc)})
                continue
            params = source.get('parameters', {})
            if (source['status'] != 'ok' or source.get('feed') != feed or
                    source.get('requested_security') != security or
                    params.get('symbol') != security.replace('.', '') or params.get('adjust') != ''):
                continue
            try:
                retrieved = datetime.fromisoformat(source['retrieved_at'])
                available_end = expected_session(retrieved)
            except (ValueError, KeyError, TypeError) as exc:
                issues.append({'file': str(candidate), 'error': str(exc)})
                continue
            if retrieved > now:
                continue
            bars = {}
            duplicates = set()
            for row in rows:
                try:
                    day = pd.Timestamp(row['date']).date()
                except (ValueError, TypeError, KeyError) as exc:
                    issues.append({'feed': feed, 'error': str(exc)})
                    continue
                if day not in sources or day > available_end:
                    continue
                if day in bars or day in duplicates:
                    duplicates.add(day)
                    bars.pop(day, None)
                    issues.append({'date': str(day), 'feed': feed, 'error': '重复日线日期'})
                    continue
                try:
                    bars[day] = valid_bar(row)
                except (ValueError, TypeError, KeyError) as exc:
                    issues.append({'date': str(day), 'feed': feed, 'error': str(exc)})
            for day, bar in bars.items():
                if not any(item['feed'] == feed for item in sources[day]):
                    sources[day].append({'feed': feed, 'bar': bar, 'file': str(candidate),
                                         'sha256': source['sha256'], 'retrieved_at': source['retrieved_at']})
    result = []
    for day in sessions:
        candidates = sources[day]
        base = {'date': str(day), 'candidates': candidates}
        if day in local:
            try:
                bar = valid_bar(local[day])
            except (ValueError, TypeError, KeyError) as exc:
                result.append(dict(base, source=None, status='vipdoc_invalid', bar=None, error=str(exc)))
                continue
            conflicts = {item['feed']: mismatch for item in candidates
                         if (mismatch := differences(bar, item['bar'], config['comparison']))}
            status = 'conflict_vipdoc_selected' if conflicts else 'verified' if candidates else 'vipdoc_only'
            result.append(dict(base, source='vipdoc', status=status, bar=bar, conflicts=conflicts))
        elif candidates:
            bar = candidates[0]['bar']
            conflicts = {item['feed']: mismatch for item in candidates[1:]
                         if (mismatch := differences(bar, item['bar'], config['comparison']))}
            result.append(dict(base, source=None if conflicts else 'akshare',
                               status='secondary_conflict' if conflicts else 'supplement',
                               bar=None if conflicts else bar, conflicts=conflicts))
        else:
            result.append(dict(base, source=None, status='missing', bar=None))
    return {'security': security, 'as_of': now.isoformat(), 'vipdoc': str(path), 'vipdoc_sha256': vipdoc_sha256,
            'calendar_version': CALENDAR_VERSION, 'adjustment': 'none',
            'units': {'price': 'CNY', 'volume': 'shares', 'amount': 'CNY'},
            'completed_through': str(cutoff),
            'comparison': config['comparison'], 'issues': issues, 'rows': result}
