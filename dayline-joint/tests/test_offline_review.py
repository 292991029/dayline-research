"""Read-only index checks independent of the user's live training registry."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import unittest
from unittest.mock import Mock
from PySide6.QtCore import QUrl

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QWidget
from dayline_joint import training_index as index
from dayline_joint.offline_review import OfflineReview


class OfflineIndex(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / index.DIRECTORY
        self.folder.mkdir(parents=True)
        self.note = self.root / '文档/定稿.md'
        self.note.write_text('# 离线报告\n这是定稿。', encoding='utf8')
        self.proof = self.root / '文档/记录.csv'
        self.proof.write_bytes(b'a,b\n1,2\n')
        self.row = {'id':'r1', 'title':'本轮比较', 'scope':'本地模拟',
                    'last_signal':'2026-10-30','label_end':'2026-11-30','score_end':'2026-12-09',
                    'maturity':'待观察','decision':'不升级','report':'文档/定稿.md',
                    'files':{'文档/定稿.md': index.digest(self.note),'文档/记录.csv':index.digest(self.proof)}}
        self.record = dict(version=1, research_only=True, as_of='2026-12-12', studies=[self.row])

    def write(self):
        data = json.dumps(self.record, ensure_ascii=False).encode()
        p = self.folder / index.filename(self.record['as_of'], data)
        p.write_bytes(data)
        return p

    def test_without_receipt_no_new_files(self):
        before = list(self.root.rglob('*'))
        self.assertEqual(index.summary(self.root), ([], ''))
        self.assertEqual(before, list(self.root.rglob('*')))

    def test_valid_receipt_and_changed_source(self):
        self.write()
        rows = index.read(self.root)
        self.assertEqual(rows[0]['score_end'], '2026-12-09')
        self.proof.write_bytes(b'changed')
        self.assertIn('已变化', index.summary(self.root)[1])
        self.proof.unlink()
        self.assertIn('缺失', index.summary(self.root)[1])

    def test_tampered_file(self):
        p = self.write()
        p.write_bytes(p.read_bytes()+b' ')
        self.assertIn('摘要不符',index.summary(self.root)[1])

    def test_dates_scope_and_paths(self):
        for version in (True, 0, '1', -1):
            with self.assertRaises(ValueError):
                index.validate(self.root,dict(self.record,revision=version))
        for field, value in [('last_signal','2026-11-30'),('label_end','2026-12-10'),
                             ('score_end','2026-12-13'),('label_end',None),('title','')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                index.validate(self.root, dict(self.record,studies=[dict(self.row,**{field:value})]))
        for name in ('文档/../定稿.md','文档/' + 'C:' + '/定稿.md','文档/..\\定稿.md','/文档/定稿.md'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                index.local(self.root,name)
        with self.assertRaises(ValueError):
            index.validate(self.root,dict(self.record,studies=[self.row,self.row]))
        with self.assertRaises(ValueError):
            index.validate(self.root,dict(self.record,research_only=False))

    def test_revision_precedence_and_isolated_failure(self):
        older = self.write()
        self.record['revision'] = 2
        newer = self.write()
        self.assertEqual([x['source'] for x in index.read(self.root)], [newer.name, older.name])
        older.write_bytes(b'{}')
        with self.assertRaises(ValueError):
            index.read(self.root)
        rows, status = index.summary(self.root)
        self.assertEqual([x['source'] for x in rows], [newer.name])
        self.assertIn(older.name, status)
        self.assertIn('待复核', status)

    def test_link_switches_verified_report_or_opens_evidence_folder_only(self):
        app = QApplication.instance() or QApplication([])
        note2 = self.note.parent / '补验.md'
        note2.write_text('# 补验正文', encoding='utf8')
        brief = self.note.parent / '简报.pdf'
        brief.write_bytes(b'%PDF-test')
        files = {'文档/补验.md':index.digest(note2),'文档/记录.csv':index.digest(self.proof),
                 '文档/简报.pdf':index.digest(brief)}
        self.record['studies'].append(dict(self.row, id='r2', report='文档/补验.md', files=files))
        self.write()
        host = QWidget()
        host.project = self.root
        host.open_local = Mock()
        dialog = OfflineReview(host)
        try:
            dialog.search.setText('r2  本地')
            self.assertTrue(dialog.list.isRowHidden(0))
            self.assertEqual(dialog.list.currentRow(), 1)
            dialog.search.setText('无命中')
            self.assertFalse(dialog.open.isEnabled())
            self.assertEqual(dialog.report.toPlainText(), '')
            dialog.search.setText('r1')
            self.assertTrue(dialog.list.isRowHidden(1))
            dialog.follow_link(QUrl('补验.md'))
            self.assertEqual(dialog.search.text(), '')
            self.assertEqual(dialog.list.currentRow(), 1)
            self.assertIn('补验正文', dialog.report.toPlainText())
            dialog.follow_link(QUrl('https://example.com'))
            dialog.follow_link(QUrl('../outside.md'))
            host.open_local.assert_not_called()
            dialog.follow_link(QUrl('记录.csv'))
            host.open_local.assert_called_once_with(self.proof.parent.resolve())
            self.proof.write_bytes(b'changed')
            dialog.follow_link(QUrl('记录.csv'))
            self.assertEqual(host.open_local.call_count, 1)
            self.assertIn('重新核验', dialog.file.text())
            dialog.follow_link(QUrl('简报.pdf'))
            host.open_local.assert_called_with(brief.resolve())
            brief.write_bytes(b'changed')
            dialog.follow_link(QUrl('简报.pdf'))
            self.assertEqual(host.open_local.call_count, 2)
        finally:
            dialog.close()
            host.close()
            app.processEvents()

    def test_ui_recheck_and_folder(self):
        app = QApplication.instance() or QApplication([])
        self.write()
        host = QWidget()
        host.project = self.root
        host.open_local = Mock()
        dialog = OfflineReview(host)
        dialog.show()
        try:
            app.processEvents()
            self.assertIn('末个训练信号', dialog.dates.text())
            self.assertIn('离线报告', dialog.report.toPlainText())
            self.assertIn('本轮比较', dialog.heading.text())
            dialog.open.click()
            host.open_local.assert_called_once_with(self.note.parent.resolve())
            self.note.write_bytes(b'changed')
            dialog.show_study(0)
            self.assertIn('待复核', dialog.heading.text())
            self.assertFalse(dialog.report.toPlainText())
            dialog.refresh()
            self.assertIn('待复核', dialog.status.text())
            self.assertEqual(dialog.report.toPlainText(), '')
            self.assertFalse(dialog.open.isEnabled())
        finally:
            dialog.close()
            host.close()
            app.processEvents()
