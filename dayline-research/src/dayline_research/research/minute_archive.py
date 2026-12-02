"""Build a versioned view of minute data with explicit coverage and daily checks."""
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
import math

from dayline_research.desktop.freshness import is_session
from .source_selection import records


CHINA = timezone(timedelta(hours=8))


def expected_minutes(period):
    if period not in (1, 5):
        raise ValueError('只支持1分钟与5分钟')
    start = datetime(2000, 1, 1, 9, 30)
    afternoon = datetime(2000, 1, 1, 13)
    offsets = range(period, 121, period)
    result = {(base + timedelta(minutes=offset)).time() for base in (start, afternoon) for offset in offsets}
    if period == 1:
        result.difference_update({time(14, 58), time(14, 59)})
    return result


def archive(security, snapshots, daily=None):
    output = {}
    daily = {row['date']: row for row in (daily or {}).get('rows', [])}
    for period in (1, 5):
        by_day = defaultdict(dict)
        issues = []
        expected = expected_minutes(period)
        for folder in sorted(snapshots):
            file = folder / f'minute{period}-sina.json'
            if not file.is_file():
                continue
            try:
                source, rows = records(file)
                if source['requested_security'] != security:
                    continue
                if source['status'] != 'ok':
                    issues.append({'file': str(file), 'status': source['status']})
                    continue
                fetched = datetime.fromisoformat(source['retrieved_at']).astimezone(CHINA)
                seen = set()
                for row in rows:
                    stamp = datetime.fromisoformat(row['day'])
                    stamp = stamp.astimezone(CHINA) if stamp.tzinfo else stamp.replace(tzinfo=CHINA)
                    label = stamp.isoformat()
                    day = stamp.date().isoformat()
                    if stamp > fetched or not is_session(stamp.date()) or stamp.time() not in expected:
                        issues.append({'time': label, 'status': 'outside_expected_session'})
                        continue
                    if label in seen:
                        issues.append({'time': label, 'status': 'duplicate_in_snapshot'})
                        continue
                    seen.add(label)
                    bar = {key: float(row[key]) for key in ('open', 'high', 'low', 'close', 'volume', 'amount')}
                    if (not all(math.isfinite(v) for v in bar.values()) or
                        not 0 < bar['low'] <= min(bar['open'], bar['close']) <= max(bar['open'], bar['close']) <= bar['high']
                        or min(bar['volume'], bar['amount']) < 0):
                        issues.append({'time': label, 'status': 'invalid_bar'})
                        continue
                    versions = by_day[day].setdefault(label, [])
                    if not versions or versions[-1]['bar'] != bar:
                        versions.append({'bar': bar, 'sha256': source['sha256'],
                                         'retrieved_at': source['retrieved_at'], 'file': str(file)})
            except (KeyError, TypeError, ValueError, OSError) as exc:
                issues.append({'file': str(file), 'status': 'parse_failed', 'error': type(exc).__name__})
        days = []
        for day, minutes in sorted(by_day.items()):
            missing = sorted(expected - {datetime.fromisoformat(label).time() for label in minutes})
            bars = [versions[-1]['bar'] for _, versions in sorted(minutes.items())]
            earliest = datetime.fromisoformat(min(minutes)).time()
            status = ('complete' if not missing else 'leading_fragment'
                      if all(stamp < earliest for stamp in missing) else 'incomplete')
            comparison = None
            source = daily.get(day, {})
            if not missing and source.get('bar'):
                volume = sum(bar['volume'] for bar in bars)
                amount = sum(bar['amount'] for bar in bars)
                comparison = {'source': source['source'], 'close_difference': bars[-1]['close'] - source['bar']['close'],
                              'volume_difference': volume - source['bar']['volume'],
                              'amount_difference': amount - source['bar']['amount'],
                              'volume_unit': 'shares', 'amount_unit': 'CNY', 'adjustment': 'none'}
            days.append({'date': day, 'status': status, 'bars': len(minutes),
                         'missing': [v.strftime('%H:%M') for v in missing],
                         'comparison': comparison, 'versions': minutes})
        output[str(period)] = {'days': days, 'issues': issues, 'expected_bars': len(expected)}
    return {'schema_version': 1, 'security': security, 'frequencies': output}
