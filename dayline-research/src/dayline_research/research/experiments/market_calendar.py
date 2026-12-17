"""Bounded mainland exchange sessions, independent of captured quote dates."""
from datetime import date, timedelta

from dayline_research.desktop import freshness

from .contracts import NotReady

FIRST = date(2021, 1, 1)
HISTORY_SOURCE = 'Sina exchange calendar, AkShare local calendar.json'
HISTORY_SHA256 = 'f1f1ce33c5cceb5c530c3271fc951405cb5624d2f30becec85dc7a85fd47e656'
VERSION = 'sina-2021-25/' + freshness.CALENDAR_VERSION

# Closed weekdays derived from the pinned calendar above. 2026 uses the
# existing exchange-notice-based calendar shared with daily source checking.
HOLIDAYS = {
    2021: '01-01 02-11 02-12 02-15 02-16 02-17 04-05 05-03 05-04 05-05 '
          '06-14 09-20 09-21 10-01 10-04 10-05 10-06 10-07',
    2022: '01-03 01-31 02-01 02-02 02-03 02-04 04-04 04-05 05-02 05-03 '
          '05-04 06-03 09-12 10-03 10-04 10-05 10-06 10-07',
    2023: '01-02 01-23 01-24 01-25 01-26 01-27 04-05 05-01 05-02 05-03 '
          '06-22 06-23 09-29 10-02 10-03 10-04 10-05 10-06',
    2024: '01-01 02-09 02-12 02-13 02-14 02-15 02-16 04-04 04-05 05-01 '
          '05-02 05-03 06-10 09-16 09-17 10-01 10-02 10-03 10-04 10-07',
    2025: '01-01 01-28 01-29 01-30 01-31 02-03 02-04 04-04 05-01 05-02 '
          '05-05 06-02 10-01 10-02 10-03 10-06 10-07 10-08',
}


def is_session(day):
    if day.year in HOLIDAYS:
        return day.weekday() < 5 and day.isoformat()[5:] not in HOLIDAYS[day.year].split()
    return freshness.is_session(day)


def completed_through(captured):
    if captured.tzinfo is None or captured.utcoffset() is None:
        raise NotReady('行情校验时间必须包含时区')
    local = captured.astimezone(freshness.TZ)
    try:
        is_session(local.date())
    except ValueError as exc:
        raise NotReady(f'独立交易日历未覆盖 {local.date()}，请先核验并更新日历') from exc
    return local.date() - timedelta(days=int(local.time() < freshness.READY_AT))


def completed_sessions(captured, first=FIRST):
    end = completed_through(captured)
    if first < FIRST:
        raise NotReady(f'独立交易日历未覆盖快照起始日 {first}')
    sessions = []
    for offset in range((end - first).days + 1):
        day = first + timedelta(days=offset)
        if is_session(day):
            sessions.append(day)
    if not sessions:
        raise NotReady(f'独立交易日历无已完成交易日（截至 {end}）')
    return sessions
