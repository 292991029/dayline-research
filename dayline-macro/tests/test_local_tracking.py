"""Isolated checks of historical evidence, migrations and deterministic research decisions."""
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from dayline_macro import migrations, rules
from dayline_macro.core import Cancelled, MacroError
from dayline_macro.local_reports import report
from dayline_macro.store import Store
from dayline_macro.tracking import Tracking


STOCK = {'id': 'sh.600000', 'market': 'sh', 'code': '600000', 'name': '验收虚构股票',
         'kind': 'stock', 'industry': 'test', 'industry_name': '验收行业', 'identity_source': '测试'}
SCOPE = 'security:' + STOCK['id']
URL = 'https://example.org/fictional-disclosure'
CURRENT = {'metric': '经营现金流', 'definition': '经营活动现金流量净额', 'currency': 'CNY',
           'basis': 'cumulative', 'consolidation': 'group', 'start': '2025-01-01', 'end': '2025-06-30'}
PAST = CURRENT | {'start': '2024-01-01', 'end': '2024-06-30'}


def test_directory():
    root = ROOT / 'var' / 'test-runs'
    root.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=root)


def observe_rule(meta=CURRENT, **changes):
    return {'kind': 'numeric_threshold', 'title': '现金流超过阈值',
            'left': rules.slot(meta | {'scope': SCOPE, 'unit': '万元'}), 'op': 'gt', 'threshold': '100'} | changes


class LocalTrackingTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(test_directory())
        self.store = Store(folder)
        self.store.add_instrument(STOCK)
        self.tracking = Tracking(self.store)

    def candidate(self, value, scope=SCOPE, unit='万元', effective_at=None):
        body = f'验收虚构材料：本期经营活动现金流量净额为{value}{unit}。'
        doc = self.store.add_document(scope, '虚构披露', URL, body, coverage='manual')
        fact = self.store.add_manual_fact(scope, doc, title=f'披露 {value}', statement=body, quote=body,
                                          value=value, unit=unit, effective_at=effective_at)
        return fact, doc

    def observation(self, value, meta=CURRENT, *, replaces=(), unit='万元'):
        fact, _ = self.candidate(value, unit=unit)
        self.store.confirm_fact(fact, True, reviewed=True)
        return self.tracking.record_observation(fact, meta, reviewed=True,
                                                replaces=replaces, reason='复核更正原文' if replaces else '')

    def hypothesis(self, *conditions):
        return self.tracking.save_hypothesis(
            SCOPE, {'title': '虚构研究假设', 'thesis': '验证是否改善', 'lifecycle': 'tracking',
                    'judgment': 'pending', 'opinion': '等待正式披露', 'reason': '建立检查',
                    'conditions': list(conditions)})

    def check(self):
        ident, _ = self.tracking.check(SCOPE)
        return self.tracking.run_detail(SCOPE, ident)

    def test_manual_candidate_requires_review_and_never_enters_request_ledger(self):
        fact, doc = self.candidate('0')
        row = self.store.facts()[0]
        self.assertEqual('manual_entry', self.store.task(row['task_id'])['kind'])
        self.assertEqual('pending', row['status'])
        with self.assertRaises(MacroError):
            self.tracking.record_observation(fact, CURRENT, reviewed=True)
        with self.assertRaises(MacroError):
            self.store.confirm_fact(fact, True)
        with self.assertRaises(MacroError):
            self.store.claim(row['task_id'], 30)
        self.store.confirm_fact(fact, True, reviewed=True)
        with self.assertRaises(MacroError):
            self.tracking.record_observation(fact, CURRENT, reviewed=False)
        self.assertEqual([], self.tracking.observations(SCOPE))
        self.tracking.record_observation(fact, CURRENT, reviewed=True)
        self.assertEqual('0', self.tracking.observations(SCOPE)[0]['value'])
        self.assertEqual([], self.store.rows('SELECT * FROM requests'))
        self.assertEqual([], self.store.rows('SELECT * FROM codex_runs'))
        self.store.verify_document(doc)
        with self.store.connect() as c:
            c.execute("UPDATE documents SET fetched_at='2023-01-01T00:00:00+00:00'")
        self.assertEqual([], self.store.cleanup_preview(1))

    def test_source_range_snippets_and_future_effective_facts_rejected(self):
        snippet = self.store.add_document(SCOPE, '虚构搜索摘要', URL, '虚构搜索摘要，正文不可用。', coverage='snippet')
        with self.assertRaises(MacroError):
            self.store.add_manual_fact(SCOPE, snippet, title='摘要', statement='摘要', quote='虚构搜索摘要')
        self.store.add_instrument(STOCK | {'id': 'sz.000001', 'code': '000001', 'market': 'sz'})
        _, doc = self.candidate('12')
        with self.assertRaises(MacroError):
            self.store.add_manual_fact('security:sz.000001', doc, title='异域', statement='异域', quote='经营活动现金流量净额')
        fact, _ = self.candidate('12', effective_at='2099-01-01T00:00:00+08:00')
        with self.assertRaises(MacroError):
            self.store.confirm_fact(fact, True, reviewed=True)

    def test_check_yoy_correction_snapshot_and_manual_decision(self):
        prior = self.observation('100', PAST)
        current = self.observation('120')
        rule = observe_rule(kind='numeric_compare', relation='year_over_year',
                            right=rules.slot(PAST | {'scope': SCOPE, 'unit': '万元'}))
        hyp = self.hypothesis(rule)
        with patch('dayline_macro.config.Settings.credentials', side_effect=AssertionError), \
             patch('dayline_macro.providers.HTTP', side_effect=AssertionError), \
             patch('dayline_macro.providers.DeepSeek', side_effect=AssertionError), \
             patch('dayline_macro.providers.Codex', side_effect=AssertionError):
            first = self.check()
            old_md = report(first)
            self.assertEqual('satisfied', first['snapshot']['results'][0]['status'])
            self.assertEqual((first['id'], False), self.tracking.check(SCOPE))
            corrected = self.observation('95', replaces=[current])
            second = self.check()
            self.assertEqual('not_satisfied', second['snapshot']['results'][0]['status'])
            self.assertEqual([corrected, prior], [r['id'] for r in second['snapshot']['results'][0]['inputs']])
            self.assertIn('检查结果变化', report(second, first))
            item = self.tracking.reviews(SCOPE)[0]
            row = self.tracking.hypotheses(SCOPE)[0]
            self.assertEqual('pending', row['payload']['judgment'])
            self.tracking.resolve(SCOPE, item['id'], 'revise', '更正公告显示现金流低于对照',
                                  expected=1, fields=row['payload'] | {'judgment': 'counter', 'opinion': '继续核对'})
            third = self.check()
            self.assertEqual((third['id'], False), self.tracking.check(SCOPE))
            self.assertEqual(1, len(self.tracking.reviews(SCOPE)))
            self.assertEqual(0, self.tracking.overview(SCOPE)[1])
            self.assertIn('修订判断', report(third, second))
        reopened = Tracking(Store(self.store.root))
        self.assertEqual(old_md, report(reopened.run_detail(SCOPE, first['id'])))
        self.assertEqual('pending', reopened.versions(hyp)[1]['payload']['judgment'])

    def test_conflict_needs_explicit_replacement_and_preserves_history(self):
        a, b = self.observation('100'), self.observation('130')
        self.hypothesis(observe_rule())
        conflict = self.check()
        self.assertEqual('conflict', conflict['snapshot']['results'][0]['status'])
        self.observation('125', replaces=[a, b])
        resolved = self.check()
        self.assertEqual('satisfied', resolved['snapshot']['results'][0]['status'])
        self.assertEqual(3, len(self.tracking.observations(SCOPE, active=False)))
        self.assertEqual(0, self.tracking.overview(SCOPE)[1])
        self.assertEqual(0, self.tracking.reviews(SCOPE)[0]['active'])

    def test_insufficient_then_verified_incompatible_and_valid(self):
        self.hypothesis(observe_rule())
        initial = self.check()
        self.assertEqual('insufficient_data', initial['snapshot']['results'][0]['status'])
        self.observation('120', unit='元')
        self.assertEqual('not_comparable', self.check()['snapshot']['results'][0]['status'])
        self.observation('120')
        self.assertEqual('satisfied', self.check()['snapshot']['results'][0]['status'])

    def test_due_uses_beijing_calendar_and_pause_keeps_history(self):
        date_rule = {'kind': 'date_due', 'title': '经营更新检查', 'date': '2030-01-02'}
        self.hypothesis(date_rule)
        with patch('dayline_macro.tracking.utcnow', return_value='2030-01-01T15:59:59+00:00'):
            self.assertEqual('not_due', self.check()['snapshot']['results'][0]['status'])
        with patch('dayline_macro.tracking.utcnow', return_value='2030-01-01T16:00:00+00:00'):
            self.assertEqual('due', self.check()['snapshot']['results'][0]['status'])
        row = self.tracking.hypotheses(SCOPE)[0]
        with patch('dayline_macro.tracking.utcnow', return_value='2030-01-01T16:01:00+00:00'):
            self.tracking.save_hypothesis(SCOPE, row['payload'] | {'lifecycle': 'paused', 'reason': '暂停复核'},
                                          row['id'], row['version'])
            self.assertEqual([], self.check()['snapshot']['results'])
        self.assertEqual(1, len(self.tracking.reviews(SCOPE)))
        self.assertEqual(0, self.tracking.overview(SCOPE)[1])

    def test_profile_stale_write_and_legacy_markdown_remain(self):
        path = self.store.root / 'worksheets' / 'security-sh.600000' / '证券档案.md'
        path.parent.mkdir(parents=True)
        path.write_text('原有档案', encoding='utf-8')
        fields = {'watch_reason': '研究原因', 'reason': '创建'}
        self.tracking.save_profile(SCOPE, fields, 0)
        self.tracking.save_profile(SCOPE, fields | {'watch_reason': '新原因', 'reason': '补充'}, 1)
        with self.assertRaises(MacroError):
            self.tracking.save_profile(SCOPE, fields, 1)
        self.assertEqual(['新原因', '研究原因'], [r['payload']['watch_reason'] for r in self.tracking.profiles(SCOPE)])
        self.assertEqual('原有档案', path.read_text(encoding='utf-8'))

    def test_check_transaction_rolls_back_after_cancellation(self):
        self.hypothesis(observe_rule())
        event = Event()
        real = rules.evaluate
        def cancel(*args):
            event.set()
            return real(*args)
        with patch('dayline_macro.rules.evaluate', side_effect=cancel):
            with self.assertRaises(Cancelled):
                self.tracking.check(SCOPE, event)
        self.assertEqual([], self.tracking.runs(SCOPE))
        self.assertEqual([], self.tracking.reviews(SCOPE))
        self.assertEqual([], self.store.rows('SELECT * FROM tracking_checks'))

    def test_clock_rollback_cannot_use_future_verification(self):
        self.observation('120')
        self.hypothesis(observe_rule())
        with patch('dayline_macro.tracking.utcnow', return_value='2020-01-01T00:00:00+00:00'):
            with self.assertRaisesRegex(MacroError, '早于已有资料'):
                self.tracking.check(SCOPE)
        self.assertEqual([], self.tracking.runs(SCOPE))

    def test_condition_comparability_and_decimal_precision(self):
        left = observe_rule()['left']
        right = left | PAST
        self.assertTrue(rules.comparable(left, right, 'year_over_year'))
        for different in ({'basis': 'single'}, {'consolidation': 'parent'}, {'currency': 'USD'},
                          {'unit': '元'}, {'start': '2024-04-01'}, {'end': '2024-03-31'}):
            self.assertFalse(rules.comparable(left, right | different, 'year_over_year'))
        now = datetime.fromisoformat('2026-11-12T00:00:00+00:00')
        result = rules.evaluate(observe_rule(threshold='-0.0000000000000000001'),
                                [{'slot': left, 'value': '-0.00000000000000000009'}], now)
        self.assertEqual('satisfied', result['status'])
        for value in ('NaN', 'Infinity', '1e3', '1,000'):
            with self.assertRaises(MacroError):
                rules.decimal_string(value)
        self.assertEqual('0', rules.decimal_string('-0.0'))


class MigrationTests(unittest.TestCase):
    def legacy(self, directory):
        with patch('dayline_macro.store.migrate'):
            old = Store(directory)
        task = old.enqueue('research', 'global', {'snapshot_id': 'fixture'})
        old.save_report(task, 'global', {'title': '旧报告'}, {'as_of': '2026-01-01T00:00:00+00:00'})
        return old

    def test_legacy_backup_includes_committed_wal_and_migration_is_idempotent(self):
        folder = self.enterContext(test_directory())
        old = self.legacy(folder)
        connection = sqlite3.connect(old.path)
        try:
            connection.execute('PRAGMA wal_autocheckpoint=0')
            connection.execute("INSERT INTO audits(action,target,detail,created_at) VALUES ('test','wal','WAL marker','2025')")
            connection.commit()
            migrated = Store(folder)
            self.assertEqual('旧报告', json.loads(migrated.rows('SELECT * FROM reports')[0]['payload'])['title'])
            backups = list((Path(folder) / 'migration-backups').glob('*.sqlite3'))
            self.assertEqual(1, len(backups))
            restored = sqlite3.connect(backups[0])
            try:
                self.assertEqual('WAL marker', restored.execute("SELECT detail FROM audits WHERE action='test'").fetchone()[0])
                self.assertIsNone(restored.execute("SELECT 1 FROM sqlite_master WHERE name='tracking_runs'").fetchone())
            finally:
                restored.close()
            self.assertEqual(1, len(Store(folder).rows('SELECT * FROM schema_migrations')))
            self.assertEqual(backups, list((Path(folder) / 'migration-backups').glob('*.sqlite3')))
        finally:
            connection.close()

    def test_failure_leaves_previous_database_usable(self):
        folder = self.enterContext(test_directory())
        old = self.legacy(folder)
        with patch('dayline_macro.migrations.STATEMENTS', migrations.STATEMENTS + ('INVALID SQL',)):
            with self.assertRaisesRegex(MacroError, '迁移前备份'):
                Store(folder)
        self.assertEqual([], old.rows("SELECT name FROM sqlite_master WHERE name IN ('tracking_runs','schema_migrations')"))
        self.assertEqual(1, len(old.rows('SELECT * FROM reports')))
        self.assertEqual(1, len(Store(folder).rows('SELECT * FROM schema_migrations')))
