"""Independent trading-session and local evidence regression checks."""
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd

from dayline_research.adapters.tdx_daily import DailyQuote, URL_TEMPLATE
from dayline_research.research import data
from dayline_research.research.experiments import (
    market_calendar, market_inputs, market_repair, snapshot, training_pool,
)
from dayline_research.research.experiments.contracts import NotReady, digest, sha, write

CAPTURE = datetime.fromisoformat('2026-12-12T09:46:00+08:00')
SESSIONS = np.array([20261209, 20261210, 20261211])
IDS = [*snapshot.INDICES, snapshot.BENCH, 'sh.600001', 'sh.600002', 'sz.000001']
GROUPS = [{'id': code, 'group': 0} for code in IDS[3:]]


def audit(bars, events=(), before=None):
    return market_repair.summarize(CAPTURE, bars if before is None else before, bars,
                                  GROUPS, GROUPS, {}, events, [])


class MarketCalendarTests(TestCase):
    def test_single_stock_nontrading_bar_prevents_acceptance(self):
        bars = dict.fromkeys(IDS, np.array([20261204, 20261207, 20261208, *SESSIONS]))
        bars[IDS[-1]] = np.sort(np.append(bars[IDS[-1]], 20261206))
        report, _ = audit(bars)
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['blockers'], [
            dict(session='2026-12-06', market=IDS[-1], reason='unexpected_session')])

    def test_filter_stray_close_before_adjustment(self):
        observed = pd.to_datetime(['2026-12-04', '2026-12-06', '2026-12-07'])
        raw = pd.DataFrame(dict(close=[20, 10, 19], volume=100, amount=1000), index=observed)
        m = object.__new__(snapshot.FrozenMarket)
        m.actions = pd.DataFrame(columns=['market', 'code'])
        m.frames = {}
        m.index = observed[[0, 2]]
        m.manifest = dict(market_bar_audit=dict(expected_last_session='2026-12-07'))
        with patch.object(m, 'raw', return_value=raw), patch.object(
                data, 'apply_actions', side_effect=lambda frame, *_: frame):
            self.assertEqual(m.frame(IDS[-1]).close.tolist(), [20, 19])

    def test_close_weekend_holiday_and_calendar_expiry(self):
        endpoints = {
            '2026-12-11T15:44:59+08:00': date(2026, 12, 10),
            '2026-12-11T07:45:00+00:00': date(2026, 12, 11),
            '2026-12-12T15:46:00+08:00': date(2026, 12, 11),
            '2026-10-07T20:00:00+08:00': date(2026, 9, 30),
            '2026-10-08T15:44:59+08:00': date(2026, 9, 30),
            '2026-01-01T10:00:00+08:00': date(2025, 12, 31),
        }
        for cutoff, end in endpoints.items():
            with self.subTest(cutoff=cutoff):
                self.assertEqual(market_calendar.completed_sessions(datetime.fromisoformat(cutoff))[-1], end)
        with self.assertRaisesRegex(NotReady, '独立交易日历未覆盖 2027'):
            market_calendar.completed_sessions(datetime.fromisoformat('2027-01-01T10:00:00+08:00'))
        with self.assertRaisesRegex(NotReady, '必须包含时区'):
            market_calendar.completed_sessions(datetime.fromisoformat('2026-12-11T15:45:00'))

    def test_latest_and_common_interior_holes_do_not_disappear(self):
        for missing in (1, 2):
            with self.subTest(missing=missing):
                raw = {code: np.delete(SESSIONS, missing) for code in IDS}
                report, coverage = audit(raw)
                day = market_repair.iso(SESSIONS[missing])
                self.assertEqual(report['expected_last_session'], '2026-12-11')
                self.assertEqual(report['status'], 'incomplete')
                self.assertEqual(report['required'][snapshot.BENCH]['missing'], [day])
                self.assertEqual({row['market'] for row in report['blockers']
                                  if row['session'] == day and row['reason'] == 'market_coverage_gap'},
                                 {'sh', 'sz'})
                self.assertEqual(sum(row['snapshot_bars'] for row in coverage['training'] if row['session'] == day), 0)
                with self.assertRaisesRegex(NotReady, day):
                    market_repair.require_complete(report)

    def test_one_market_or_benchmark_hole_fails_with_other_bars_present(self):
        for code in (*snapshot.INDICES, snapshot.BENCH):
            with self.subTest(code=code):
                bars = dict.fromkeys(IDS, SESSIONS)
                bars[code] = np.delete(SESSIONS, 1)
                report, _ = audit(bars)
                self.assertEqual(report['status'], 'incomplete')
                self.assertIn(dict(session='2026-12-10', market=code, reason='required_bar_missing'),
                              report['blockers'])

    def test_last_day_single_missing_symbol_cannot_hide_in_high_coverage(self):
        bars = dict.fromkeys(IDS, SESSIONS)
        groups = GROUPS[:]
        for suffix in range(3, 10):
            code = f'sh.60000{suffix}'
            bars[code] = SESSIONS
            groups.append(dict(id=code, group=0))
        bars['sh.600001'] = SESSIONS[:2]
        report, _ = market_repair.summarize(CAPTURE, bars, bars, groups, groups, {}, [], [])
        self.assertEqual(report['blockers'], [
            dict(session='2026-12-11', market='sh.600001', reason='unexplained_latest_security'),
        ])

    def test_consistent_quote_sources_cannot_invent_a_session(self):
        monday = datetime.fromisoformat('2026-12-14T16:00:00+08:00')
        incorrect = np.array([20261209, 20261210, 20261211, 20261212, 20261214])
        bars = dict.fromkeys(IDS, incorrect)
        report, _ = market_repair.summarize(monday, bars, bars, GROUPS, GROUPS, {}, [], [])
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual({row['reason'] for row in report['blockers']}, {'unexpected_session'})
        self.assertEqual({row['session'] for row in report['blockers']}, {'2026-12-12'})

    def test_unknown_stock_halt_and_delisting_are_distinct(self):
        bars = dict.fromkeys(IDS, SESSIONS)
        bars['sh.600001'] = SESSIONS[:2]
        bars['sh.600002'] = SESSIONS[:1]
        report, _ = audit(bars)
        self.assertEqual({row['status'] for row in report['latest_coverage']['training']['absent']},
                         {'unexplained'})
        events = [
            dict(code='sh.600001', state='suspended', first=date(2026, 12, 11),
                 through=date(2026, 12, 11)),
            dict(code='sh.600002', state='delisted', first=date(2026, 12, 10), through=None),
        ]
        report, coverage = audit(bars, events)
        self.assertEqual(report['status'], 'no_unresolved_market_gaps')
        self.assertEqual(report['latest_coverage']['training']['absent'], [
            dict(code='sh.600001', status='suspended'), dict(code='sh.600002', status='delisted'),
        ])
        sh = next(row for row in coverage['scoring'] if row['market'] == 'sh' and row['session'] == '2026-12-11')
        self.assertEqual((sh['suspended'], sh['delisted'], sh['unobserved']), (1, 1, 0))
        conflict, _ = audit(dict.fromkeys(IDS, SESSIONS), events)
        self.assertEqual({row['reason'] for row in conflict['blockers']},
                         {'conflicting_security_evidence'})

    def test_corrupt_or_zero_volume_placeholder_does_not_count_as_observed(self):
        day = date(2026, 12, 11)
        valid = DailyQuote('sh.600001', day, 10, 10, 10, 10, 100, 100, 0, 0).day_record(100)
        rows = np.frombuffer(valid, dtype=data.DAY_DTYPE).copy()
        rows['amount'] = rows['volume'] = 0
        self.assertEqual(market_repair.observed_sessions(rows.tobytes(), 20261211).size, 0)
        rows['amount'] = np.nan
        self.assertEqual(market_repair.observed_sessions(rows.tobytes(), 20261211).size, 0)
        self.assertEqual(market_repair.observed_sessions(valid, 20261210).size, 0)

    def test_ohlc_conflict_blocks_and_raw_volume_encodings_are_reported(self):
        day = date(2026, 12, 11)
        code = 'sh.600001'
        raw = DailyQuote(code, day, 10, 10, 10, 10, 1000, 10, 0, 0).day_record(100)
        repeat = DailyQuote(code, day, 10, 10, 10, 10, 1000, 100, 0, 0).day_record(100)
        counts, conflicts = market_repair.overlapping_quotes(code, raw, {20261211: repeat})
        self.assertEqual((counts['matched'], counts['volume_field_differences']), (1, 1))
        self.assertEqual(conflicts, [])
        changed = DailyQuote(code, day, 10, 11, 10, 11, 1000, 100, 0, 0).day_record(100)
        _, conflicts = market_repair.overlapping_quotes(code, raw, {20261211: changed})
        bars = dict.fromkeys(IDS, SESSIONS)
        report, _ = market_repair.summarize(CAPTURE, bars, bars, GROUPS, GROUPS, {}, [], [], conflicts)
        self.assertEqual(report['status'], 'incomplete')
        self.assertEqual(report['blockers'], [
            dict(session='2026-12-11', market=code, reason='conflicting_quote_sources'),
        ])

    def test_fresh_freeze_rejects_old_or_modified_calendar_and_daily_coverage(self):
        report, coverage = audit(dict.fromkeys(IDS, SESSIONS))
        report['daily_coverage_sha256'] = digest(coverage)
        manifest = dict(market_bar_audit=report, market_daily_coverage=coverage,
                        calendar=[market_repair.iso(day) for day in SESSIONS])
        market_repair.require_current(manifest, CAPTURE)
        with self.assertRaisesRegex(NotReady, '独立日历预期截至 2026-12-14'):
            market_repair.require_current(manifest, datetime.fromisoformat('2026-12-14T15:46:00+08:00'))
        with self.assertRaisesRegex(NotReady, '缺少现行独立日历核验'):
            market_repair.require_current({'market_bar_audit': {'status': 'no_unresolved_market_gaps'}},
                                          CAPTURE)
        with self.assertRaisesRegex(ValueError, '覆盖'):
            market_repair.require_current(manifest | {'market_daily_coverage': {}}, CAPTURE)
        with self.assertRaisesRegex(ValueError, '日历'):
            market_repair.require_current(manifest | {'calendar': manifest['calendar'][:-1]}, CAPTURE)

    def test_incomplete_draft_is_diagnostic_only(self):
        bars = {code: SESSIONS[:2] for code in IDS}
        report, coverage = audit(bars)
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            manifest = dict(market_bar_audit=report, market_daily_coverage=coverage)
            with patch.object(snapshot, 'capture', return_value=manifest), patch.object(
                    market_repair, 'supplement'), patch.object(snapshot, 'FrozenMarket') as panel:
                result = training_pool.build_snapshot(project, project, project, {'groups': GROUPS}, GROUPS, {})
            panel.assert_not_called()
            generated = project / result['folder']
            self.assertEqual({p.name for p in generated.iterdir()}, {'manifest.json'})
            self.assertEqual(result['sha256'], sha(generated / 'manifest.json'))

    def test_archived_calendar_replays_without_live_clock(self):
        old = pd.DatetimeIndex(['2024-10-08', '2024-10-09'])
        raw = pd.DataFrame(index=old.append(pd.DatetimeIndex(['2024-10-10'])), data={'close': 100.})
        manifest = dict(schema_version=1, calendar=old.strftime('%Y-%m-%d').tolist(),
                        files={'gbbq': {}, 'gbbq.reference': {}})
        with patch.object(snapshot, 'datetime') as clock, patch.object(
                snapshot.FrozenMarket, 'object'), patch.object(snapshot.FrozenMarket, 'raw', return_value=raw), patch.object(
                snapshot.data, 'decrypt_gbbq'), patch.object(snapshot.FrozenMarket, 'frame', return_value=raw):
            market = snapshot.FrozenMarket('.', manifest)
        clock.now.assert_not_called()
        self.assertEqual(market.calendar, manifest['calendar'])


class MarketInputsTests(TestCase):
    def test_cache_timing_if_provided(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            package = project / market_inputs.CACHE / '20261211.zip'
            package.parent.mkdir(parents=True)
            package.write_bytes(b'timing')
            receipt = package.with_suffix('.json')
            row = dict(session='2026-12-11', url=URL_TEMPLATE.format(day='20261211'),
                       bytes=6, sha256=sha(package))
            for field in ('received', 'received_at', 'available_at', 'checked_at'):
                write(receipt, {**row, field: '2026-12-14T09:15:00+08:00'})
                self.assertEqual(market_inputs.cache_inputs(project, CAPTURE, date(2026, 12, 11)),
                                 ({}, ['2026-12-11']))
            for value in (None, '2026-12-11T14:59:00+08:00', '2026-12-11T17:00:00'):
                write(receipt, dict(row, received=value))
                with self.assertRaises(ValueError):
                    market_inputs.cache_inputs(project, CAPTURE, date(2026, 12, 11))
            for ok in (row, dict(row, received='2026-12-11T19:48:00+08:00')):
                write(receipt, ok)
                self.assertIn(date(2026, 12, 11), market_inputs.cache_inputs(project, CAPTURE, date(2026, 12, 11))[0])

    def test_status_row_must_match_exactly_once(self):
        header = b'code,state,effective_from,effective_through,known_at\n'
        line = b'sh.600001,suspended,2026-12-01,2026-12-11,2026-12-11T20:00:00+08:00\n'
        event = dict(code='sh.600001', state='suspended', effective_from='2026-12-01',
                     effective_through='2026-12-11', known_at='2026-12-11T20:00:00+08:00')
        market_inputs.verify_security_event(header + line, event)
        for blob in (header, header + line * 2, b'other\nwrong\n'):
            with self.assertRaises(ValueError):
                market_inputs.verify_security_event(blob, event)
        for wrong in (dict(code='sz.000001'), dict(state='delisted'), dict(effective_from='2026-11-30'),
                      dict(effective_through='2026-12-10'), dict(known_at='2026-12-11T19:00:00+08:00')):
            with self.assertRaises(ValueError):
                market_inputs.verify_security_event(header + line, dict(event, **wrong))

    def test_unreceipted_cache_is_skipped(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp)
            package = project / market_inputs.CACHE / '20261211.zip'
            package.parent.mkdir(parents=True)
            package.write_bytes(b'unverified')
            packages, skipped = market_inputs.cache_inputs(project, CAPTURE, date(2026, 12, 12))
            self.assertEqual(packages, {})
            self.assertEqual(skipped, ['2026-12-11'])

    def test_local_manifest_pins_package_receipt_and_point_in_time(self):
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            project = workspace / 'dayline-research'
            package, receipt = workspace / '20261211.zip', workspace / '20261211.json'
            descriptor = workspace / 'inputs.json'
            package.write_bytes(b'mock package')
            known = '2026-12-11T19:48:07+08:00'
            write(receipt, dict(hash=sha(package), bytes=package.stat().st_size,
                                received=known, http_status=200, url=URL_TEMPLATE.format(day='20261211')))
            row = dict(path=package.name, sha256=sha(package), bytes=package.stat().st_size,
                       session='2026-12-11', available_at=known, receipt=receipt.name,
                       receipt_sha256=sha(receipt))
            write(descriptor, dict(schema_version=1, packages=[row], security_events=[]))
            with patch.dict('os.environ', {market_inputs.INPUT_ENV: str(descriptor)}):
                early = datetime.fromisoformat('2026-12-11T16:00:00+08:00')
                self.assertEqual(market_inputs.local_inputs(project, early, date(2026, 12, 11))[0], {})
                packages, _, _ = market_inputs.local_inputs(project, CAPTURE, date(2026, 12, 12))
                self.assertEqual(packages[date(2026, 12, 11)].sha256, row['sha256'])
                package.write_bytes(b'changed')
                with self.assertRaisesRegex(ValueError, '摘要或字节数不符'):
                    market_inputs.local_inputs(project, CAPTURE, date(2026, 12, 12))
