"""Regression checks for separate training and scoring stock pools."""
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from dayline_research.adapters.tdx_daily import DailyQuote
from dayline_research.research.experiments import market_repair, runner, snapshot, train, training_pool
from dayline_research.research.experiments.contracts import NotReady, digest, sha, sha_bytes, write
from dayline_research.research.experiments.registry import Registry, TEMPLATE, TRAINING_TEMPLATE


def roster_csv():
    return ('code,group\n' + ''.join(f'sh.{600000 + i},{i % 3}\n' for i in range(768))).encode()


class TrainingPoolTests(TestCase):
    def test_mainland_ordinary_share_identifiers(self):
        raw = roster_csv()
        for code in (b'sh.689009', b'bj.920001', b'sh.609000', b'sz.309000'):
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, '无效'):
                training_pool.parse_roster(raw.replace(b'sh.600000', code))
        groups = training_pool.parse_roster(raw.replace(b'sh.600000', b'sz.302132'))
        self.assertIn({'id': 'sz.302132', 'group': 0}, groups)

    def test_new_experiment_freezes_exact_roster_bytes(self):
        with TemporaryDirectory() as root:
            project = Path(root)
            reg = Registry(project / 'state')
            with self.assertRaises(NotReady):
                training_pool.read_config(project)
            config = project / training_pool.CONFIG
            config.parent.mkdir()
            raw = roster_csv()
            config.write_bytes(raw)
            reg.create('expanded', pool_source=training_pool.read_config(project))
            self.assertEqual(reg.creation('expanded')['template'], TRAINING_TEMPLATE)
            config.write_bytes(raw.replace(b'sh.600001', b'sh.600000'))
            with self.assertRaisesRegex(ValueError, '不同'):
                training_pool.read_config(project)
            groups, info = runner.draft_training_pool(reg, 'expanded')
            self.assertEqual(len(groups), 768)
            self.assertEqual(info['source_sha256'], sha_bytes(raw))
            self.assertEqual(info['groups_hash'], digest(groups))
            with self.assertRaises(NotReady):
                reg.create('missing_roster')
            self.assertFalse(reg.folder('missing_roster').exists())
            reg.create('legacy', template=TEMPLATE)
            self.assertEqual(reg.creation('legacy')['template'], TEMPLATE)
            self.assertEqual(runner.draft_training_pool(reg, 'legacy'), (None, None))
            (reg.folder('expanded') / training_pool.ARCHIVE).write_bytes(config.read_bytes())
            with self.assertRaisesRegex(ValueError, '摘要不符'):
                runner.draft_training_pool(reg, 'expanded')

    def test_training_loader_uses_separate_ranks_and_observed_issuer_count(self):
        class Market:
            calendar = ['2026-01-05', '2026-01-06', '2026-02-03']
            errors = {'sh.600767': '行情缺失'}

            def features(self, groups):
                return pd.DataFrame([{
                    'date': pd.Timestamp(self.calendar[0]), 'code': member['id'], 'group': member['group'],
                    **{feature: float(member['group']) for feature in snapshot.FEATURES},
                } for member in groups if member['id'] not in self.errors])

            def targets(self, code):
                return pd.DataFrame({'code': [code], 'date': [pd.Timestamp(self.calendar[0])],
                                     'entry_date': [pd.Timestamp(self.calendar[1])],
                                     'label_end': [pd.Timestamp(self.calendar[2])],
                                     'excess_return': [float('nan') if code == 'sh.600766' else 0.03],
                                     'label_status': ['missing_open_endpoint' if code == 'sh.600766' else '']})

        with TemporaryDirectory() as root:
            project = Path(root)
            reg = Registry(project / 'state')
            raw = roster_csv()
            reg.create('expanded', pool_source=raw)
            folder = reg.folder('expanded')
            groups, pool = runner.draft_training_pool(reg, 'expanded')
            scoring_groups = [{'id': f'sh.{600000 + i}', 'group': i // 128} for i in range(384)]
            capture = Mock(return_value={'missing': {'sh.600767.day': '本地来源缺失'}, 'market_bar_audit': {}})
            with patch.object(snapshot, 'capture', capture), patch.object(snapshot, 'FrozenMarket', return_value=Market()):
                with patch.object(market_repair, 'supplement'):
                    ref = training_pool.build_snapshot(project, reg.root, folder, {'groups': scoring_groups}, groups, pool)
            self.assertEqual(len(capture.call_args.args[2]), 768)
            spec = dict(snapshot=ref, template=TRAINING_TEMPLATE, training_pool=pool, groups_hash=digest(scoring_groups))
            scoring, _, _ = snapshot.load_snapshot(reg.root, folder, spec)
            panel, manifest, loaded_groups = runner.training_panel(reg, folder, spec)
            self.assertEqual((len(scoring), len(panel)), (384, 767))
            self.assertNotEqual(scoring.set_index('code').at['sh.600001', 'M'], panel.set_index('code').at['sh.600001', 'M'])
            frame = train.training_rows(panel, '2026-02-03')
            summary = training_pool.coverage(frame, panel, manifest, loaded_groups)
            self.assertEqual((summary['requested_issuers'], summary['effective_issuers']), (768, 766))
            self.assertEqual([g['effective_issuers'] for g in summary['groups']], [256, 255, 255])
            self.assertEqual(summary['excluded'], {'sh.600766': '训练截止前无成熟有效标签', 'sh.600767': '本地来源缺失'})

    def test_cache_inserts_only_missing_dates_and_lists_unresolved_market_gaps(self):
        def bar(day, price):
            return DailyQuote('sz.000001', date(2026, 12, day), price, price, price, price, 1000, 100, 0, 0).day_record(100)

        original = bar(1, 10) + bar(4, 11)
        patched, added = market_repair.added_rows(original, {20261202: bar(2, 12), 20261204: bar(4, 13)})
        self.assertEqual(added, [20261202])
        self.assertEqual(patched, bar(1, 10) + bar(2, 12) + bar(4, 11))
        groups = [{'id': 'sz.000001', 'group': 0}, {'id': 'sz.000002', 'group': 1}]
        dates = np.array([20261201, 20261202, 20261203, 20261204])
        before = {g['id']: market_repair.day_rows(original)['date'] for g in groups}
        after = {g['id']: market_repair.day_rows(patched)['date'] for g in groups}
        gaps = market_repair.missing_market_days(dates, before, after, groups, {'2026-12-02': 'cache'})
        self.assertEqual([(g['status'], g['original_bars'], g['snapshot_bars']) for g in gaps],
                         [('repaired', 0, 2), ('unresolved', 0, 0)])

    def test_incomplete_snapshot_stays_draft_and_can_be_replaced(self):
        with TemporaryDirectory() as root:
            project = Path(root)
            reg = Registry(project / 'state')
            reg.create('expanded', pool_source=roster_csv())
            folder = reg.folder('expanded')
            groups = [{'id': 'sh.600000', 'group': 0}]
            group_file = folder / 'reference/groups.json'
            write(group_file, groups)
            write(folder / 'reference.json', dict(groups=groups, files={'groups.json': sha(group_file)}))
            gap = dict(session='2026-12-03', market='sz', status='unresolved')
            audit = dict(status='incomplete', training=[gap], scoring=[])
            reg.set_snapshot('expanded', dict(folder='snapshots/incomplete', sha256='fixture', market_bar_audit=audit))
            with patch.object(runner, 'engine', return_value={}), patch.object(
                    runner, 'training_panel', return_value=(None, {'market_bar_audit': audit}, None)):
                with self.assertRaisesRegex(NotReady, '2026-12-03 sz'):
                    runner.freeze_experiment(project, reg, 'expanded')
            self.assertEqual(reg.experiment('expanded')['state'], 'draft')
            self.assertFalse((folder / 'protocol.json').exists())
            fixed = dict(folder='snapshots/fixed', sha256='fixed', market_bar_audit={'status': 'no_unresolved_market_gaps'})
            with patch.object(training_pool, 'build_snapshot', return_value=fixed):
                updated = runner.snapshot_experiment(project, reg, 'expanded')
            self.assertEqual(updated['sha256'], 'fixed')
            self.assertEqual(reg.experiment('expanded')['state'], 'draft')
