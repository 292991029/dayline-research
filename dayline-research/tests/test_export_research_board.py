"""Regression tests for read-only technical research board export."""

from copy import deepcopy
from datetime import datetime
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

TOOL = Path(__file__).resolve().parents[1] / 'tools/export_research_board.py'
MODULE_SPEC = importlib.util.spec_from_file_location('export_research_board', TOOL)
board = importlib.util.module_from_spec(MODULE_SPEC)
MODULE_SPEC.loader.exec_module(board)

CUTOFF = '2026-12-11'
FROZEN = datetime.fromisoformat('2026-12-12T10:29:30+08:00')
H1 = '1' * 64
H2 = '2' * 64
H3 = '3' * 64
GROUPS = {'sh.600001': 0, 'sh.600002': 0, 'sh.600003': 0, 'sh.600004': 1}


class TechnicalBoardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_archive_repeated_content_existing_valid_change_kept(self):
        parts = {name: name.encode() for name in board.REQUIRED_MEMBERS}
        first = board.archive(self.root, 'test', CUTOFF, parts)
        duplicate = board.archive(self.root, 'test', CUTOFF, parts)
        changed = board.archive(self.root, 'test', CUTOFF, parts | {'board.csv': b'changed'})
        self.assertEqual(duplicate['status'], 'existing')
        self.assertEqual(first['manifest_sha256'], duplicate['manifest_sha256'])
        self.assertNotEqual(first['archive'], changed['archive'])
        self.assertEqual((Path(first['archive']) / 'board.csv').read_bytes(), b'board.csv')
        for version in (first, changed):
            self.assertEqual(board.verify_archive(Path(version['archive']), version['manifest_sha256'])['schema'],
                             board.SCHEMA)

    def test_tampered_board_rejected_even_when_reexporting(self):
        parts = {name: name.encode() for name in board.REQUIRED_MEMBERS}
        receipt = board.archive(self.root, 'test', CUTOFF, parts)
        target = Path(receipt['archive'])
        (target / 'board.csv').write_text('modified')
        with self.assertRaisesRegex(ValueError, '摘要不符'):
            board.verify_archive(target, receipt['manifest_sha256'])
        with self.assertRaisesRegex(ValueError, '摘要不符'):
            board.archive(self.root, 'test', CUTOFF, parts)
        self.assertEqual((target / 'board.csv').read_text(), 'modified')

    def test_resealed_manifest_does_not_match_external_anchor(self):
        parts = {name: name.encode() for name in board.REQUIRED_MEMBERS}
        receipt = board.archive(self.root, 'test', CUTOFF, parts)
        target = Path(receipt['archive'])
        manifest = board.verify_archive(target, receipt['manifest_sha256'])
        changed = b'changed'
        (target / 'board.csv').write_bytes(changed)
        manifest['members']['board.csv'] = board.sha_bytes(changed)
        (target / 'manifest.json').write_bytes(board.encode(manifest))
        with self.assertRaisesRegex(ValueError, '材料摘要不符'):
            board.verify_archive(target, receipt['manifest_sha256'])

    def protocol_fixture(self, template=board.TRAINING_TEMPLATE, state='frozen', freeze_event=True):
        exp = self.root / 'experiments' / 'test'
        exp.mkdir(parents=True)
        snapshot = {'folder': 'snapshots/seal', 'sha256': H2}
        spec = dict(schema_version=1, template=template, experiment_id='test', snapshot=snapshot,
                    frozen_at='2026-12-12T10:28:00+08:00')
        (exp / 'protocol.json').write_bytes(board.encode(spec))
        protocol_hash = board.sha(exp / 'protocol.json')
        db = self.root / 'experiments.sqlite3'
        with sqlite3.connect(db) as conn:
            conn.executescript('''
                CREATE TABLE experiments (id TEXT, state TEXT, protocol_hash TEXT, snapshot TEXT);
                CREATE TABLE events (seq INTEGER PRIMARY KEY, experiment TEXT, kind TEXT, at TEXT, payload TEXT);
            ''')
            conn.execute('INSERT INTO experiments VALUES (?,?,?,?)',
                         ('test', state, protocol_hash, board.encode(snapshot)))
            conn.execute('INSERT INTO events VALUES (1,?,?,?,?)',
                         ('test', 'snapshot', '2026-12-12T10:27:00+08:00', board.encode(snapshot)))
            if freeze_event:
                conn.execute('INSERT INTO events VALUES (2,?,?,?,?)',
                             ('test', 'frozen', FROZEN.isoformat(), board.encode({'sha256': protocol_hash})))
        conn.close()
        return protocol_hash

    def test_registry_access_preserves_database_and_no_sqlite_sidecars(self):
        hexdigest = self.protocol_fixture()
        before = (self.root / 'experiments.sqlite3').read_bytes()
        _, spec, frozen_event_at = board.read_protocol(self.root, 'test', hexdigest)
        self.assertEqual(frozen_event_at, FROZEN)
        self.assertEqual(spec['template'], board.TRAINING_TEMPLATE)
        self.assertEqual(before, (self.root / 'experiments.sqlite3').read_bytes())
        self.assertEqual({path.name for path in self.root.glob('experiments.sqlite3*')}, {'experiments.sqlite3'})

    def test_uncheckpointed_catalog_rejected_without_side_effects(self):
        hexdigest = self.protocol_fixture()
        wal = self.root / 'experiments.sqlite3-wal'
        wal.write_bytes(b'pending')
        with self.assertRaisesRegex(ValueError, 'WAL'):
            board.read_protocol(self.root, 'test', hexdigest)
        self.assertEqual(wal.read_bytes(), b'pending')

    def test_old_384_protocol_is_incompatible_even_with_valid_signature(self):
        hexdigest = self.protocol_fixture(template='h20_fixed_refit_v1')
        with self.assertRaisesRegex(ValueError, '768 训练'):
            board.read_protocol(self.root, 'test', hexdigest)

    def test_frozen_protocol_requires_event(self):
        hexdigest = self.protocol_fixture(freeze_event=False)
        with self.assertRaisesRegex(ValueError, '冻结事件'):
            board.read_protocol(self.root, 'test', hexdigest)

    def test_draft_or_wrong_anchor_fails(self):
        hexdigest = self.protocol_fixture(state='draft')
        for anchor in (hexdigest, H3):
            with self.subTest(anchor=anchor), self.assertRaisesRegex(ValueError, '尚未冻结'):
                board.read_protocol(self.root, 'test', anchor)

    def test_batch_receipt_needs_unique_day_and_is_not_first_received_time(self):
        source = {'sha256': H1, 'size': 12}
        row = {'session': CUTOFF, 'sha256': H1, 'bytes': 12}
        raw = board.encode({'checked_at': '2026-12-12T09:00:00+08:00', 'sessions': [row]})
        result = board.package_receipt(raw, CUTOFF, source, FROZEN)
        self.assertEqual(result['receipt_type'], 'manual_batch')
        self.assertEqual(set(result['receipt_times']), {'batch_checked_at'})
        duplicate = board.encode({'checked_at': FROZEN.isoformat(), 'sessions': [row, row]})
        with self.assertRaisesRegex(ValueError, '唯一日期'):
            board.package_receipt(duplicate, CUTOFF, source, FROZEN)

    def test_dated_receipt_rejects_late_and_wrong_source(self):
        source = {'sha256': H1, 'size': 12}
        late = board.encode({'received': '2026-12-12T10:30:00+08:00', 'hash': H1, 'bytes': 12})
        with self.assertRaisesRegex(ValueError, '晚于'):
            board.package_receipt(late, CUTOFF, source, FROZEN)
        wrong = board.encode({'hash': H2, 'bytes': 12, 'session': CUTOFF})
        with self.assertRaisesRegex(ValueError, '包摘要'):
            board.package_receipt(wrong, CUTOFF, source, FROZEN)

    def test_label_day_offsets_and_maturity(self):
        calendar = pd.bdate_range(end=CUTOFF, periods=25)
        dates = calendar.strftime('%Y-%m-%d').tolist()
        panel = pd.DataFrame({'date': calendar, 'entry_date': calendar.to_series().shift(-1).array,
                              'label_end': calendar.to_series().shift(-21).array, 'excess_return': float('nan')})
        panel.loc[0, 'excess_return'] = .03
        board.validate_dates(panel, dates)
        for column, value, error in (
                ('label_end', calendar[20], 'label_end'),
                ('entry_date', calendar[2], 'entry_date'),
                ('date', pd.Timestamp('2026-12-12'), '交易历外')):
            altered = panel.copy()
            altered.loc[0, column] = value
            with self.subTest(column=column), self.assertRaisesRegex(ValueError, error):
                board.validate_dates(altered, dates)
        panel.loc[20, 'excess_return'] = .01
        with self.assertRaisesRegex(ValueError, '未到期'):
            board.validate_dates(panel, dates)

    def candidate_fixture(self):
        panel = pd.DataFrame({'date': pd.to_datetime(['2026-11-12']), 'entry_date': pd.to_datetime(['2026-11-13']),
                              'label_end': pd.to_datetime([CUTOFF]), 'code': ['sh.600001'], 'group': [0],
                              'excess_return': [.01]})
        model = dict(kind='H', features=list(board.FEATURES), mean=[0] * 6, std=[1] * 6, ym=0., ys=.1,
                     coef=[.1] * 7, iterations=7)
        recipe = board.train.RECIPE
        metadata = dict(cutoff=20261211, rows=1, first_signal_fit=20261112, last_signal_fit=20261112,
                        last_label=20261211, days=1, issuers=1, groups={'0': 1}, model=model)
        candidate = dict(usage='research_only', promoted=False, roster=H1, scoring=H2, score_date=20261211,
                         rows=len(GROUPS), recipe=recipe, training=metadata)
        return panel, candidate, deepcopy(model), {'trainer_recipe': recipe}

    def test_matching_hashes_alone_cannot_accept_changed_model_parameters(self):
        panel, candidate, rebuilt, spec = self.candidate_fixture()
        with patch.object(board.train, 'fit', return_value=rebuilt):
            _, _, stats, errors = board.reproduce_candidate(candidate, panel, CUTOFF, GROUPS, H1, H2, spec)
            self.assertEqual(stats['last_label'], 20261211)
            self.assertEqual(errors['coef'], 0.)
            candidate['training']['model']['coef'][1] += .01
            with self.assertRaisesRegex(ValueError, '复拟不一致：coef'):
                board.reproduce_candidate(candidate, panel, CUTOFF, GROUPS, H1, H2, spec)

    def test_training_coverage_preserves_roster_rows_without_features_or_labels(self):
        panel, _, _, _ = self.candidate_fixture()
        roster = [{'id': code, 'group': group} for code, group in GROUPS.items()]
        coverage = board.training_coverage(panel, panel, roster, CUTOFF)
        self.assertEqual(len(coverage), 4)
        self.assertEqual(coverage[0]['mature_h20_rows'], 1)
        self.assertEqual(coverage[0]['last_label_end'], CUTOFF)
        self.assertEqual(coverage[1]['feature_rows'], 0)
        self.assertEqual(coverage[1]['mature_h20_rows'], 0)
        self.assertIsNone(coverage[1]['last_label_end'])

    def test_candidate_wrong_768_wrong_scoring_cutoff_features_and_maturity_fail(self):
        panel, candidate, rebuilt, spec = self.candidate_fixture()
        alternatives = [
            (candidate | {'roster': H3}, '训练名册'),
            (candidate | {'scoring': H1}, '评分名册'),
            (candidate | {'score_date': 20261209}, '评分日'),
            (candidate | {'training': candidate['training'] | {'last_label': 20261210}}, '标签时点'),
            (candidate | {'training': candidate['training'] | {
                'model': rebuilt | {'features': list(reversed(board.FEATURES))}}}, '特征顺序'),
            (candidate | {'promoted': True}, '离线研究候选'),
        ]
        with patch.object(board.train, 'fit', return_value=rebuilt):
            for changed, error in alternatives:
                with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                    board.reproduce_candidate(changed, panel, CUTOFF, GROUPS, H1, H2, spec)

    def exclusion_fixture(self):
        raw = b'published source evidence'
        (self.root / 'proof-test.csv').write_bytes(raw)
        proof = dict(schema=board.EXCLUSIONS_SCHEMA, score_date=CUTOFF, assessed_execution_date='2026-12-14',
                     scoring_roster_sha256=H1, as_of='2026-12-11T20:46:00+08:00',
                     source_files={'proof-test.csv': board.sha_bytes(raw)}, exclusions=[
                         dict(code='sh.600002', category='risk_warning', reason='已公告风险警示',
                              known_at='2026-12-11T20:42:00+08:00', source='proof-test.csv'),
                     ])
        return proof

    def test_exclusion_evidence_clock_scope_hash_and_allowed_categories(self):
        proof = self.exclusion_fixture()
        name = self.root / 'exclusions.json'
        exclusions, _, day = board.normalize_exclusions(board.encode(proof), name, CUTOFF, FROZEN, H1, GROUPS)
        self.assertEqual(day, '2026-12-14')
        self.assertEqual(set(exclusions), {'sh.600002'})
        for changed, error in (
                (proof | {'scoring_roster_sha256': H2}, '名册摘要'),
                (proof | {'assessed_execution_date': '2026-12-15'}, '下一交易日'),
                (proof | {'exclusions': [proof['exclusions'][0] | {'category': 'eligible'}]}, '排除原因'),
                (proof | {'exclusions': [proof['exclusions'][0] | {'known_at': FROZEN.isoformat()}]}, '晚于')):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                board.normalize_exclusions(board.encode(changed), name, CUTOFF, FROZEN, H1, GROUPS)
        (self.root / 'proof-test.csv').write_bytes(b'altered')
        with self.assertRaisesRegex(ValueError, '摘要不符'):
            board.normalize_exclusions(board.encode(proof), name, CUTOFF, FROZEN, H1, GROUPS)

    def test_full_rows_keep_scored_exclusion_unknown_and_no_operations_distinct(self):
        latest = {'requested': 4, 'valid_bars': 3, 'technical_feature_count': 2,
                  'technical_feature_groups': {'0': 2}, 'bar_without_technical_feature': ['sh.600003'],
                  'absent': [{'code': 'sh.600004', 'status': 'suspended'}]}
        technical = pd.DataFrame([
            {'code': code, 'group': 0, 'technical_group_rank': rank, 'technical_score': 1 / rank,
             **{feature: 0. for feature in board.FEATURES}}
            for rank, code in enumerate(('sh.600001', 'sh.600002'), 1)
        ])
        events = [dict(code='sh.600004', state='suspended', first=CUTOFF, through=CUTOFF,
                       evidence_sha256=H1, known_at='2026-12-11T20:00:00+08:00')]
        exclusions = {item['code']: item for item in self.exclusion_fixture()['exclusions']}
        rows = board.board_rows(technical, GROUPS, latest, events, CUTOFF, exclusions, '2026-12-14')
        self.assertEqual([row['technical_group_rank'] for row in rows], [1, 2, None, None])
        self.assertEqual([row['execution_status'] for row in rows], ['unknown', 'excluded', 'unknown', 'unknown'])
        self.assertEqual([row['no_score_reason'] for row in rows],
                         ['', '', 'bar_without_features', 'bar_missing_suspended'])
        self.assertTrue(all(row['execution_rank'] is None and row['account_action'] == 'not_generated'
                            for row in rows))
        with self.assertRaisesRegex(ValueError, '无分记录'):
            board.board_rows(technical, GROUPS, latest | {'bar_without_technical_feature': []},
                             events, CUTOFF, exclusions, '2026-12-14')
        with self.assertRaisesRegex(ValueError, '缺少同日'):
            board.board_rows(technical, GROUPS, latest, [], CUTOFF, exclusions, '2026-12-14')


if __name__ == '__main__':
    unittest.main()
