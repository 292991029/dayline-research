"""Regression checks for source versions, batch consistency and recovery."""
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from dayline_macro.akshare_import import import_evidence
from dayline_macro.config import Settings
from dayline_macro.core import MacroError
from dayline_macro.disclosures import original_attachment
from dayline_macro.service import Service
from dayline_macro.source_backup import backup, restore
from dayline_macro.source_cards import record_progress, snapshot
from dayline_macro.source_jobs import queue
from dayline_macro.store import Store
from test_local_tracking import STOCK, SCOPE, test_directory
from test_workflow import extraction


class SourceUpdates(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(test_directory()))
        self.store = Store(self.folder / 'active')
        self.store.add_instrument(STOCK)
        self.pack = self.folder / 'sample.json'
        self.item = {'kind': 'news_excerpt', 'title': '虚构公开资料',
                     'url': 'https://example.org/news', 'source_date': '2026-11-01',
                     'retrieved_at': '2026-11-02T08:00:00+08:00', 'sha256': 'a' * 64,
                     'detail': {'publisher': '测试媒体', 'excerpt': '本期经营活动现金流量净额为100万元。'}}

    def save(self, items, **extra):
        self.pack.write_text(json.dumps({'security': STOCK['id'], 'items': items, **extra}), 'utf-8')

    def test_content_revision_and_repeat_observations(self):
        self.save([self.item])
        first, = import_evidence(self.store, SCOPE, self.pack)
        changed_capture = self.item | {'retrieved_at': '2026-11-03T08:00:00+08:00', 'sha256': 'b' * 64}
        self.save([changed_capture])
        self.assertEqual([first], import_evidence(self.store, SCOPE, self.pack))
        self.assertEqual([first], import_evidence(self.store, SCOPE, self.pack))
        updated = changed_capture | {'detail': self.item['detail'] | {'excerpt': '本期更正为99万元。'}}
        self.save([updated])
        second, = import_evidence(self.store, SCOPE, self.pack)
        self.assertNotEqual(first, second)
        rows = self.store.rows('SELECT identity FROM source_materials')
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(3, len(self.store.rows('SELECT * FROM source_observations')))

    def test_bad_attachment_and_partial_write(self):
        attachment = self.folder / 'raw.json'
        attachment.write_bytes(b'raw')
        item = self.item | {'file': attachment.name, 'sha256': hashlib.sha256(b'raw').hexdigest()}
        for value in [item | {'file': '../raw.json'}, item | {'sha256': '0' * 64}]:
            self.save([item, value], schema_version=2)
            with self.assertRaises(MacroError):
                import_evidence(self.store, SCOPE, self.pack)
            self.assertEqual([], self.store.documents([SCOPE]))
        self.save([item, item | {'title': '虚构更正'}], schema_version=2)
        with patch.object(self.store, 'insert_document', side_effect=[None, sqlite3.OperationalError('injected')]):
            with self.assertRaises(sqlite3.Error):
                import_evidence(self.store, SCOPE, self.pack)
        self.assertEqual([], self.store.rows('SELECT * FROM source_packages'))

    def test_extraction_batches_commit_once_with_offsets(self):
        self.save([self.item, self.item | {'title': '第二份虚构材料'}])
        import_evidence(self.store, SCOPE, self.pack)
        service = Service(Settings.load(ROOT, self.store.root), self.store)
        task = self.store.enqueue('source-update', SCOPE, {})
        packet = service.packet(SCOPE, extraction=True)
        value = extraction(packet)
        self.store.save_extraction(task, SCOPE, value, packet=packet)
        self.store.save_extraction(task, SCOPE, copy.deepcopy(value), packet=packet)
        self.assertEqual(2, len(self.store.rows('SELECT * FROM processed_documents')))
        self.assertEqual(1, len(self.store.rows('SELECT * FROM extraction_batches')))
        self.assertEqual(1, len(self.store.facts([SCOPE])))

    def test_scope_and_queue_preserve_same_task(self):
        service = Service(Settings.load(ROOT, self.store.root), self.store)
        first = queue(service, [SCOPE], auto_extract=True)
        self.assertEqual(first, queue(service, [SCOPE], auto_extract=True))
        with self.assertRaises(MacroError):
            queue(service, ['global'], auto_extract=False)

    def test_revision_history_survives_isolated_restore(self):
        notice = self.item | {'kind': 'disclosure_link', 'detail': None, 'title': '虚构业务更正公告'}
        self.save([notice])
        index, = import_evidence(self.store, SCOPE, self.pack)
        pdf = self.store.add_document(SCOPE, '虚构业务更正公告', 'https://example.org/source',
                                      '公示虚构业务更正内容。', coverage='manual')
        args = dict(stage='更正', occurred='2026-11-01', effective='', note='已查看虚构原文', evidence_id=pdf)
        record_progress(self.store, SCOPE, index, version=0, **args)
        with self.assertRaises(MacroError):
            record_progress(self.store, SCOPE, index, version=0, **args)
        record_progress(self.store, SCOPE, index, version=1, **(args | {'note': '复核说明'}))
        backup(self.store, self.folder / 'backup')
        restore(self.folder / 'backup', self.folder / 'restored')
        reopened = Store(self.folder / 'restored')
        with reopened.connect() as conn:
            card, = snapshot(conn, SCOPE, [])['disclosures']
        self.assertEqual([1, 2], [r['version'] for r in card['revisions']])

    def test_cninfo_timestamp_does_not_break_attachment_url(self):
        url = ('http://www.cninfo.com.cn/new/disclosure/detail?stockCode=600000&announcementId=1234'
               '&announcementTime=2026-11-03%2019:44:10')
        self.assertEqual('https://static.cninfo.com.cn/finalpage/2026-11-03/1234.PDF', original_attachment(url))


if __name__ == '__main__':
    unittest.main()
