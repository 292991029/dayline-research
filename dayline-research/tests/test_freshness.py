"""Trading-day cutoffs, source-date trust and no repeated download decisions."""
import struct
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from datetime import date, datetime, timezone
from pathlib import Path

from dayline_research.desktop.freshness import (
    TZ, expected_session, inspect_source, read_version,
)


def at(day, clock='16:00'):
    return datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=TZ)


def write_days(path, *days):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b''.join(struct.pack('<I', int(day.replace('-', ''))) + bytes(28)
                              for day in days))


class FreshnessTests(unittest.TestCase):
    def test_cutoff_is_beijing_time_and_includes_1545(self):
        self.assertEqual(expected_session(at('2026-11-04', '15:44')), date(2026, 11, 3))
        self.assertEqual(expected_session(at('2026-11-04', '15:45')), date(2026, 11, 4))
        self.assertEqual(expected_session(datetime(2026, 11, 4, 7, 45, tzinfo=timezone.utc)), date(2026, 11, 4))
        with self.assertRaises(ValueError):
            expected_session(datetime(2026, 11, 4))

    def test_weekends_and_exchange_holidays_including_makeup_workdays(self):
        for today, target in [('2026-11-08', '2026-11-06'), ('2026-10-07', '2026-09-30'),
                              ('2026-10-10', '2026-10-09'), ('2026-02-23', '2026-02-13'),
                              ('2026-05-05', '2026-04-30'), ('2026-06-21', '2026-06-18')]:
            with self.subTest(today=today):
                self.assertEqual(expected_session(at(today)).isoformat(), target)

    def test_unknown_year_is_not_assumed_to_be_a_trading_day(self):
        with self.assertRaises(ValueError):
            expected_session(at('2027-01-05'))

    def test_versions_use_record_dates_and_exclude_provisional_today(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'index.day'
            write_days(path, '2026-11-03', '2026-11-04')
            result = read_version(path, date(2026, 11, 3), date(2026, 11, 4))
            self.assertEqual(result['latest'], '2026-11-04')
            self.assertEqual(result['available'], '2026-11-03')
            self.assertIsNone(result['error'])

    def test_missing_truncated_future_duplicate_and_holiday_records_are_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'index.day'
            self.assertIsNotNone(read_version(path, None, date(2026, 11, 4))['error'])
            for data in [bytes(33), struct.pack('<I', 20261105) + bytes(28),
                         struct.pack('<I', 20261001) + bytes(28),
                         (struct.pack('<I', 20261104) + bytes(28)) * 2]:
                path.write_bytes(data)
                self.assertIsNotNone(read_version(path, None, date(2026, 11, 4))['error'])

    def test_current_skips_download_and_lagging_security_is_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirs = {m: Path(tmp) / m for m in ('sh', 'sz')}
            for market, code in [('sh', '000001'), ('sz', '399001')]:
                write_days(dirs[market] / f'{market}{code}.day', '2026-11-03', '2026-11-04')
            write_days(dirs['sh'] / 'sh600000.day', '2026-11-03')
            result = inspect_source(dirs, [{'id': 'sh.600000'}], at('2026-11-04'))
            self.assertEqual(result['status'], 'current')
            self.assertFalse(result['download_due'])
            self.assertFalse(result['download_attempted'])
            self.assertEqual(result['attention'], ['sh.600000'])
            self.assertIn('停牌或缺数据', result['message'])

    def test_concurrent_writer_does_not_produce_a_fresh_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'index.day'
            write_days(path, '2026-11-03', '2026-11-04')
            with patch('dayline_research.desktop.freshness.os.fstat', side_effect=[
                    SimpleNamespace(st_size=64, st_mtime_ns=1),
                    SimpleNamespace(st_size=64, st_mtime_ns=2)]):
                result = read_version(path, date(2026, 11, 4), date(2026, 11, 4))
            self.assertIsNone(result['available'])
            self.assertIn('正在写入', result['error'])

    def test_stale_source_becomes_due_at_cutoff_without_claiming_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirs = {m: Path(tmp) / m for m in ('sh', 'sz')}
            for market, code in [('sh', '000001'), ('sz', '399001')]:
                write_days(dirs[market] / f'{market}{code}.day', '2026-11-03')
            before = inspect_source(dirs, now=at('2026-11-04', '15:44'))
            self.assertEqual(before['status'], 'current')
            self.assertFalse(before['download_due'])
            after = inspect_source(dirs, now=at('2026-11-04', '15:45'))
            self.assertEqual(after['status'], 'stale')
            self.assertTrue(after['download_due'])
            self.assertEqual(after['download_automation'], 'official-daily-package')
            self.assertFalse(after['download_attempted'])
            write_days(dirs['sh'] / 'sh000001.day', '2026-11-03', '2026-11-04')
            self.assertEqual(inspect_source(dirs, now=at('2026-11-04'))['status'], 'stale')
            write_days(dirs['sz'] / 'sz399001.day', '2026-11-03', '2026-11-04')
            self.assertEqual(inspect_source(dirs, now=at('2026-11-04'))['status'], 'current')

    def test_calendar_unknown_and_invalid_source_never_claim_freshness(self):
        with tempfile.TemporaryDirectory() as tmp:
            dirs = {m: Path(tmp) / m for m in ('sh', 'sz')}
            result = inspect_source(dirs, now=at('2026-11-04'))
            self.assertEqual(result['status'], 'invalid')
            self.assertFalse(result['download_due'])
            result = inspect_source(dirs, now=at('2027-01-05'))
            self.assertEqual(result['status'], 'calendar_unknown')
            self.assertFalse(result['download_due'])


if __name__ == '__main__':
    unittest.main()
