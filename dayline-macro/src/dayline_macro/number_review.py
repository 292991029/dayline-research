"""Optional side-by-side number review for saved candidates and rejected model answers."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QPushButton, QSplitter, QVBoxLayout, QWidget)

from .core import MacroError, digest, encoded, text, utcnow, web_url
from .rules import CHINA


ACTION = 'numeric-review-feedback'
VERDICTS = {'matches': '一致', 'issue': '有问题', 'unclear': '证据不足'}


def _field(value, empty=''):
    return value if isinstance(value, str) and value else empty


def _entry(key, fact, documents, *, rejected=False):
    sources = []
    citations = fact.get('citations')
    for citation in citations if isinstance(citations, list) else []:
        if not isinstance(citation, dict) or not isinstance(citation.get('source_id'), str):
            continue
        document = documents.get(citation['source_id'])
        quote = _field(citation.get('quote'))
        if not document:
            sources.append({'title': '引用材料不在本轮输入中', 'quote': quote, 'body': '', 'url': '', 'published_at': ''})
            continue
        sources.append({'title': document['title'], 'quote': quote, 'body': document['body'] or '',
                        'url': document['url'], 'published_at': document.get('published_at')})
    return {'id': key, 'title': _field(fact.get('title'), '未提供标题'), 'statement': _field(fact.get('statement'), '未提供说法'),
            'value': _field(fact.get('value')), 'unit': _field(fact.get('unit')),
            'effective_at': _field(fact.get('effective_at')), 'sources': sources,
            'missing_time': rejected and fact.get('kind') in ('state', 'series') and not fact.get('effective_at')}


def saved_entries(store, scope):
    rows = store.facts(store.scopes(scope))[:200]
    documents = {}
    entries = []
    with store.connect() as conn:
        for row in rows:
            fact = json.loads(row['payload'])
            for citation in fact['citations']:
                ident = citation['source_id']
                if ident not in documents:
                    found = conn.execute('SELECT title,url,body,published_at FROM documents WHERE id=?', (ident,)).fetchone()
                    documents[ident] = dict(found) if found else None
            entries.append(_entry('fact:' + row['id'], fact, documents))
    return entries


def quarantined_entries(store, ident):
    if not re.fullmatch(r'[a-f0-9]{32}', ident):
        raise MacroError('任务编号无效。')
    task = store.task(ident)
    if task['kind'] not in {'extract', 'source-update', 'collect'}:
        raise MacroError('请选择一条 DS 整理或资料更新任务。')
    packets = json.loads(task['payload']).get('packets', [])
    directory = (store.root / 'quarantine' / ident).resolve()
    if not directory.is_relative_to(store.root):
        raise MacroError('任务输出目录无效。')
    entries, errors = [], []
    if packets:
        for packet in packets:
            candidates = []
            if directory.is_dir():
                prefix = packet['snapshot_id'][:16] + '-*.json'
                candidates.extend(sorted(directory.glob(prefix)))
                legacy = directory / (digest(packet['scope'])[:12] + '.json')
                if legacy.is_file() and legacy not in candidates:
                    candidates.append(legacy)
            documents = {d['id']: d for d in packet['documents']}
            for path in candidates:
                if not path.is_file() or not path.resolve().is_relative_to(directory):
                    continue
                try:
                    item = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError) as exc:
                    raise MacroError('无法读取这次整理保留的输出。') from exc
                if not isinstance(item, dict) or (item.get('snapshot_id'), item.get('scope')) != (packet['snapshot_id'], packet['scope']):
                    continue
                error = _field(item.get('validation_error'))
                if error:
                    errors.append(error)
                output = item.get('model_output')
                facts = output.get('facts') if isinstance(output, dict) else None
                if not isinstance(facts, list):
                    continue
                fingerprint = digest(output)
                for index, fact in enumerate(facts[:50]):
                    if isinstance(fact, dict):
                        key = 'quarantine:' + digest([ident, packet['scope'], fingerprint, index])
                        entries.append(_entry(key, fact, documents, rejected=True))
    elif directory.is_dir():
        documents = {}
        with store.connect() as conn:
            for path in sorted(directory.glob('*.json')):
                if not path.is_file() or not path.resolve().is_relative_to(directory):
                    continue
                try:
                    item = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError) as exc:
                    raise MacroError('无法读取这次整理保留的输出。') from exc
                if not isinstance(item, dict):
                    continue
                error = _field(item.get('validation_error'))
                if error:
                    errors.append(error)
                output = item.get('model_output')
                facts = output.get('facts') if isinstance(output, dict) else None
                if not isinstance(facts, list):
                    continue
                scope = _field(item.get('scope'), task['scope'])
                fingerprint = digest(output)
                for index, fact in enumerate(facts[:50]):
                    if not isinstance(fact, dict):
                        continue
                    citations = fact.get('citations')
                    for citation in citations if isinstance(citations, list) else []:
                        if not isinstance(citation, dict) or not isinstance(citation.get('source_id'), str):
                            continue
                        doc_id = citation['source_id']
                        if doc_id not in documents:
                            found = conn.execute(
                                'SELECT id,title,url,body,published_at FROM documents WHERE id=?', (doc_id,)
                            ).fetchone()
                            documents[doc_id] = dict(found) if found else None
                    key = 'quarantine:' + digest([ident, scope, fingerprint, index])
                    entries.append(_entry(key, fact, documents, rejected=True))
    return entries, list(dict.fromkeys(errors))


def _feedback(store, ident):
    rows = store.rows('SELECT detail,created_at FROM audits WHERE action=? AND target=? ORDER BY id DESC LIMIT 1',
                      (ACTION, ident))
    return json.loads(rows[0]['detail']) | {'time': rows[0]['created_at']} if rows else None


def _save_feedback(store, ident, verdict, note):
    if verdict not in VERDICTS:
        raise MacroError('请选择核对结果。')
    note = text(note, '反馈说明', 1000, empty=(verdict == 'matches'))
    with store.connect() as conn:
        conn.execute('INSERT INTO audits(action,target,detail,created_at) VALUES (?,?,?,?)',
                     (ACTION, ident, encoded({'verdict': verdict, 'note': note}), utcnow()))


def _context(body, quote):
    if not body:
        return '本地未保存可对照的输入正文。'
    start = body.find(quote) if quote else -1
    if start < 0 and quote:
        # Match citations that differ only in spaces without dropping nearby qualifiers.
        tokens = list(re.finditer(r'\S', body))
        compact = ''.join(token.group() for token in tokens)
        needle = re.sub(r'\s+', '', quote)
        offset = compact.find(needle) if needle else -1
        if offset >= 0:
            start = tokens[offset].start()
            end = tokens[offset + len(needle) - 1].end()
            return body[max(0, start - 250):end + 320].strip()
    if start < 0:
        return '未定位摘录。以下是本轮输入正文开头。\n\n' + body[:2200]
    return body[max(0, start - 250):start + len(quote) + 320].strip()


def _local_time(value):
    return datetime.fromisoformat(value).astimezone(CHINA).isoformat(timespec='seconds') if value else '未记录'


class NumberReview(QDialog):
    def __init__(self, parent, store, entries, *, rejected=False, errors=(), selected_id=None):
        super().__init__(parent)
        self.store, self.entries = store, entries
        self.setWindowTitle('数字核对')
        self.resize(1120, 640)
        self.setMinimumSize(820, 490)

        layout = QVBoxLayout(self)
        title = QLabel('未入库的模型输出' if rejected else '候选与历史事实')
        title.setObjectName('heading')
        layout.addWidget(title)
        hint = QLabel('逐条核对指标、数字、单位和期间。核对反馈会单独保存。')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        if errors:
            reason = QLabel('本轮校验拦截原因  ' + ' / '.join(errors))
            reason.setTextFormat(Qt.TextFormat.PlainText)
            reason.setWordWrap(True)
            layout.addWidget(reason)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.items = QListWidget()
        self.items.setMinimumWidth(188)
        self.items.setWordWrap(True)
        split.addWidget(self.items)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([240, 860])
        layout.addWidget(split, 1)

        evidence_bar = QHBoxLayout()
        self.source = QComboBox()
        self.source.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.source.setMinimumContentsLength(16)
        evidence_bar.addWidget(self.source, 1)
        self.open_source = QPushButton('打开原文网页')
        self.open_source.clicked.connect(self.open_page)
        evidence_bar.addWidget(self.open_source)
        right_layout.addLayout(evidence_bar)

        compare = QSplitter(Qt.Orientation.Horizontal)
        self.claim = QPlainTextEdit()
        self.original = QPlainTextEdit()
        for label, field in [('候选说法', self.claim), ('引用和输入原文', self.original)]:
            pane = QWidget()
            pane_layout = QVBoxLayout(pane)
            pane_layout.setContentsMargins(0, 0, 0, 0)
            pane_layout.addWidget(QLabel(label))
            field.setReadOnly(True)
            pane_layout.addWidget(field, 1)
            compare.addWidget(pane)
        compare.setSizes([350, 460])
        right_layout.addWidget(compare, 1)

        controls = QHBoxLayout()
        self.verdict = QComboBox()
        self.verdict.addItem('选择核对结果', None)
        for key, caption in VERDICTS.items():
            self.verdict.addItem(caption, key)
        self.note = QLineEdit()
        self.note.setMaxLength(1000)
        self.note.setPlaceholderText('写下正确数字、单位、期间或疑问')
        save = QPushButton('保存本条')
        save.clicked.connect(self.save)
        controls.addWidget(self.verdict)
        controls.addWidget(self.note, 1)
        controls.addWidget(save)
        right_layout.addLayout(controls)
        footer = QHBoxLayout()
        self.status = QLabel()
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        copy = QPushButton('复制已保存反馈')
        copy.clicked.connect(self.copy)
        close = QPushButton('收起')
        close.clicked.connect(self.close)
        footer.addWidget(copy)
        footer.addWidget(close)
        layout.addLayout(footer)
        start = 0
        for index, entry in enumerate(entries):
            item = QListWidgetItem()
            self.items.addItem(item)
            self.update_item(index)
            if entry['id'] == selected_id:
                start = index
        self.items.currentRowChanged.connect(self.show_entry)
        self.source.currentIndexChanged.connect(self.show_source)
        self.items.setCurrentRow(start)

    def entry(self):
        return self.entries[self.items.currentRow()]

    def update_item(self, index):
        entry = self.entries[index]
        feedback = _feedback(self.store, entry['id'])
        caption = VERDICTS[feedback['verdict']] if feedback else '待核对'
        self.items.item(index).setText(f"{entry['title']}\n{caption}")

    def show_entry(self, index):
        if index < 0:
            return
        entry = self.entries[index]
        lines = [entry['title'], '', entry['statement']]
        if entry['value'] or entry['unit']:
            lines += ['', '数值字段  ' + ' '.join((entry['value'], entry['unit'])),
                      '时点字段  ' + (entry['effective_at'] or '未填写')]
        if entry['missing_time']:
            lines += ['', '这条数值记录缺少校验所需的时点字段。']
        self.claim.setPlainText('\n'.join(lines))
        self.source.blockSignals(True)
        self.source.clear()
        for item in entry['sources']:
            self.source.addItem(item['title'], item)
        self.source.blockSignals(False)
        self.show_source()
        feedback = _feedback(self.store, entry['id'])
        self.verdict.setCurrentIndex(self.verdict.findData(feedback['verdict']) if feedback else 0)
        self.note.setText(feedback['note'] if feedback else '')
        self.status.setText('已保存  ' + _local_time(feedback['time']) if feedback else '本条待核对')

    def show_source(self):
        source = self.source.currentData()
        self.open_source.setEnabled(bool(source and source['url']))
        if not source:
            self.original.setPlainText('该条目没有原文引用。')
            return
        self.original.setPlainText('\n'.join([
            '来源发布时间  ' + _local_time(source['published_at']),
            source['url'], '', '引用的摘录', source['quote'] or '未提供', '',
            '输入原文上下文', _context(source['body'], source['quote']),
        ]))

    def open_page(self):
        source = self.source.currentData()
        if source and source['url']:
            try:
                QDesktopServices.openUrl(QUrl(web_url(source['url'])))
            except MacroError as exc:
                self.status.setText(str(exc))

    def save(self):
        index = self.items.currentRow()
        try:
            _save_feedback(self.store, self.entry()['id'], self.verdict.currentData(), self.note.text())
        except MacroError as exc:
            self.status.setText(str(exc))
            return
        except sqlite3.Error:
            self.status.setText('反馈保存失败，请稍后重试。')
            return
        self.update_item(index)
        self.status.setText('已保存本条反馈。')

    def copy(self):
        lines = []
        for entry in self.entries:
            feedback = _feedback(self.store, entry['id'])
            if not feedback:
                continue
            lines += [entry['title'] + ' · ' + VERDICTS[feedback['verdict']], entry['statement']]
            if feedback['note']:
                lines.append('反馈  ' + feedback['note'])
            lines.extend(dict.fromkeys(source['url'] for source in entry['sources'] if source['url']))
            lines.append('')
        if lines:
            QApplication.clipboard().setText('\n'.join(lines).strip())
            self.status.setText('已复制保存的反馈，可粘贴到聊天。')
        else:
            self.status.setText('保存一条核对结果后即可复制。')
