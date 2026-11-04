"""Read-only source-date checks; never infer successful downloads from file mtime.

The supported calendar is deliberately bounded. An unknown year cannot be
silently treated as a Monday-Friday calendar. No network or file access occurs
at import time. Downloads use official dated HTTP packages, not UI control.
"""
from __future__ import annotations

import os
import struct
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path


TZ = timezone(timedelta(hours=8))
READY_AT = time(15, 45)
CALENDAR_VERSION = 'SSE-2026-20251222'
CALENDAR_SOURCE = 'https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml'
HOLIDAY_RANGES = {
    2026: (('01-01', '01-03'), ('02-15', '02-23'), ('04-04', '04-06'),
           ('05-01', '05-05'), ('06-19', '06-21'), ('09-25', '09-27'),
           ('10-01', '10-07')),
}


def is_session(day: date) -> bool:
    if day.year not in HOLIDAY_RANGES:
        raise ValueError(f'{day.year}年交易日历尚未核验')
    value = day.strftime('%m-%d')
    return day.weekday() < 5 and not any(start <= value <= end
        for start, end in HOLIDAY_RANGES[day.year])


def expected_session(now: datetime) -> date:
    if now.tzinfo is None:
        raise ValueError('检查时间必须包含时区')
    local = now.astimezone(TZ)
    day = local.date()
    if local.time() < READY_AT:
        day -= timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


def read_version(path: Path, target: date | None, today: date) -> dict:
    """Read only the last two fixed-width records, including a provisional bar.

    This checks date/version only, not the integrity of all historical OHLCV.
    A concurrent write, partial record or future date is never reported fresh.
    """
    result = {'path': str(path), 'latest': None, 'available': None, 'error': None}
    try:
        with path.open('rb') as stream:
            before = os.fstat(stream.fileno())
            if before.st_size < 32 or before.st_size % 32:
                raise ValueError('日线为空或记录长度不是32字节的整数倍')
            stream.seek(max(0, before.st_size - 64))
            data = stream.read(64)
            after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError('日线正在写入，等待下次检查')
        dates = []
        for offset in range(0, len(data), 32):
            value = struct.unpack_from('<I', data, offset)[0]
            day = date(value // 10000, value // 100 % 100, value % 100)
            if day > today:
                raise ValueError('日线包含未来日期，请核对系统时间和文件')
            if day.year in HOLIDAY_RANGES and not is_session(day):
                raise ValueError('日线日期不在已核验的交易日历内')
            if dates and day <= dates[-1]:
                raise ValueError('日线末尾日期未严格递增')
            dates.append(day)
        result['latest'] = dates[-1].isoformat()
        available = [day for day in dates if target is None or day <= target]
        if available:
            result['available'] = available[-1].isoformat()
    except (OSError, ValueError, struct.error) as exc:
        result['error'] = str(exc)
    return result


def inspect_source(directories: dict, watches=(), now: datetime | None = None) -> dict:
    now = now if now is not None else datetime.now(TZ)
    if now.tzinfo is None:
        raise ValueError('检查时间必须包含时区')
    local = now.astimezone(TZ)
    calendar_error = None
    try:
        target = expected_session(local)
    except ValueError as exc:
        target = None
        calendar_error = str(exc)
    indices = {ident: read_version(Path(directories[market]) / filename, target, local.date())
        for ident, market, filename in (
            ('sh.000001', 'sh', 'sh000001.day'), ('sz.399001', 'sz', 'sz399001.day'))}
    securities = {}
    for watch in watches:
        ident = watch['id']
        market, code = ident.split('.')
        if market not in ('sh', 'sz') or len(code) != 6 or not code.isascii() or not code.isdigit():
            raise ValueError(f'不支持的关注证券ID：{ident}')
        securities[ident] = read_version(Path(directories[market]) / f'{market}{code}.day', target, local.date())
    target_text = target.isoformat() if target else None
    if calendar_error:
        status = 'calendar_unknown'
    elif any(item['error'] for item in indices.values()):
        status = 'invalid'
    elif all(item['available'] == target_text for item in indices.values()):
        status = 'current'
    else:
        status = 'stale'
    attention = {ident: item for ident, item in securities.items()
        if item['error'] or (target_text is not None and item['available'] != target_text)}
    due = status == 'stale' and local.time() >= READY_AT
    result = {
        'checked_at': local.isoformat(timespec='seconds'), 'status': status,
        'expected_session': target_text, 'calendar_version': CALENDAR_VERSION,
        'calendar_source': CALENDAR_SOURCE, 'calendar_error': calendar_error,
        'indices': indices, 'securities': securities, 'attention': list(attention),
        'needs_incremental': status == 'stale', 'download_due': due,
        'download_automation': 'official-daily-package', 'download_attempted': False,
    }
    dates = ' / '.join(f"{'沪' if ident.startswith('sh.') else '深'} {item['available'] or item['latest'] or '无法读取'}"
                       for ident, item in indices.items())
    if status == 'calendar_unknown':
        message = f'行情日期待核验：{calendar_error}；{dates}'
    elif status == 'invalid':
        message = f'行情文件检查失败；{dates}；详见检查结果'
    elif status == 'current':
        message = f'市场日线已到应有日期 {target_text}；{dates}；无需重复下载'
    else:
        message = f'市场日线待补至 {target_text}；{dates}'
        message += '；已过15:45，启动时尝试官方单日增量' if due else '；15:45后重新启动时检查盘后增量'
    if attention:
        message += f'；{len(attention)}只关注证券需核对（可能停牌或缺数据）'
    if status == 'current' and local.time() < READY_AT:
        message += '；今日数据15:45后检查'
    result['message'] = message
    return result


def inspect_project(project: Path, watches=(), now: datetime | None = None) -> dict:
    from dayline_research.desktop.paths import market_paths
    _, directories = market_paths(project)
    return inspect_source(directories, watches, now)
