"""A separate native window. All network/model work runs outside the GUI thread."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from threading import Event

from PySide6.QtCore import QLockFile, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QFontDatabase
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from .catalog import candidates
from .config import Settings
from .core import MacroError, encoded
from .review import source_hint
from .service import Service, report_text
from .worksheets import create_worksheet, ensure_profile, save_markdown, worksheet_dir, worksheet_files


LABELS = {'pending': '待执行', 'running': '执行中', 'cancel_requested': '正在取消',
          'completed': '已完成', 'failed': '失败待重试', 'cancelled': '已取消',
          'confirmed': '已确认', 'rejected': '已否决', 'superseded': '已被新值替代', 'archived': '事件已归档',
          'collect': '采集', 'source-update': '研究资料更新', 'extract': 'DS整理', 'research': 'Codex研究', 'manual_entry': '本地事实录入',
          'event': '事件', 'state': '状态值', 'series': '日序列',
          'full': '网页正文', 'snippet': '摘要线索', 'manual': '手动导入'}


def label(value):
    return LABELS.get(value, value)


def display_time(value):
    if not value:
        return '未知'
    from datetime import datetime
    return datetime.fromisoformat(value).astimezone().strftime('%m-%d %H:%M')


class TaskThread(QThread):
    done = Signal(str)

    def __init__(self, service, ident, parent):
        super().__init__(parent)
        self.service, self.ident = service, ident
        self.cancel_event = Event()

    def run(self):
        try:
            message = self.service.run(self.ident, self.cancel_event)
        except MacroError as exc:
            message = str(exc)
        except Exception as exc:
            message = f'本地运行异常（{type(exc).__name__}）。'
        self.done.emit(message)


def table(headers):
    value = QTableWidget(0, len(headers))
    value.setHorizontalHeaderLabels(headers)
    value.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    value.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    value.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    value.setAlternatingRowColors(True)
    value.verticalHeader().hide()
    value.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    value.horizontalHeader().setStretchLastSection(True)
    value.setWordWrap(False)
    return value


def selected(value):
    row = value.currentRow()
    return value.item(row, 0).data(Qt.ItemDataRole.UserRole) if row >= 0 and value.item(row, 0) else None


def fill(value, rows):
    previous = selected(value)
    value.blockSignals(True)
    value.setRowCount(len(rows))
    for r, (ident, cells) in enumerate(rows):
        for c, cell in enumerate(cells):
            item = QTableWidgetItem(str(cell))
            item.setToolTip(str(cell))
            item.setData(Qt.ItemDataRole.UserRole, ident)
            value.setItem(r, c, item)
        if ident == previous:
            value.selectRow(r)
    if previous is None and rows:
        value.selectRow(0)
    value.blockSignals(False)


class Form(QDialog):
    def __init__(self, title, fields, parent):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        layout = QFormLayout(self)
        self.fields = {}
        for name, caption, widget in fields:
            self.fields[name] = widget
            layout.addRow(caption, widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)


class FactReview(QDialog):
    def __init__(self, review, parent):
        super().__init__(parent)
        self.setWindowTitle('核对事实与原文')
        self.resize(820, 630)
        layout = QVBoxLayout(self)
        fact = review['fact']
        candidate = QLabel(f"{fact['title']}\n{fact['statement']}")
        candidate.setTextFormat(Qt.TextFormat.PlainText)
        candidate.setWordWrap(True)
        layout.addWidget(candidate)
        if review['structured']:
            result = '已找到数值与单位' if review['number_match'] else '数值与单位未对应'
            numeric = QLabel(f"候选值 {fact['value']} {fact['unit']}  ·  生效或报价时间 "
                             f"{fact['effective_at'] or '未知'}\n摘录比对结果  {result}")
            numeric.setTextFormat(Qt.TextFormat.PlainText)
            numeric.setWordWrap(True)
            layout.addWidget(numeric)
        if review['blocker']:
            blocker = QLabel(review['blocker'])
            blocker.setWordWrap(True)
            layout.addWidget(blocker)

        references = review['references']
        bar = QHBoxLayout()
        options = QComboBox()
        for index, reference in enumerate(references, 1):
            options.addItem(f"{index}  {reference['title']}")
        bar.addWidget(options, 1)
        open_original = QPushButton('打开所选原文')
        open_original.setEnabled(bool(references))
        bar.addWidget(open_original)
        layout.addLayout(bar)
        detail = QPlainTextEdit()
        detail.setReadOnly(True)
        layout.addWidget(detail, 1)

        def show_reference(index):
            if index < 0:
                detail.setPlainText('当前没有可打开的引用材料。')
                return
            entry = references[index]
            lines = [
                entry['title'], entry['url'],
                f"渠道提示  {entry['hint']}  ·  {label(entry['coverage'])}",
                f"发布时间  {entry['published_at'] or '未知'}  ·  获取时间  {entry['fetched_at']}",
                '', '引用原文', entry['quote'],
            ]
            if entry['context'] and entry['context'] != entry['quote']:
                lines += ['', '摘录附近的正文', entry['context']]
            detail.setPlainText('\n'.join(lines))

        options.currentIndexChanged.connect(show_reference)
        show_reference(options.currentIndex())
        def open_selected_reference():
            index = options.currentIndex()
            if 0 <= index < len(references):
                url = references[index]['url']
                if isinstance(url, str) and url.startswith(('http://', 'https://')):
                    QDesktopServices.openUrl(QUrl(url))

        open_original.clicked.connect(open_selected_reference)

        publisher = QCheckBox('我已核对实际发布主体和原始披露')
        definition = QCheckBox('我已核对适用对象、统计期、指标口径、数字及单位')
        layout.addWidget(publisher)
        layout.addWidget(definition)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        approve = buttons.addButton('确认入库', QDialogButtonBox.ButtonRole.AcceptRole)
        approve.setEnabled(False)

        def update_button():
            approve.setEnabled(not review['blocker'] and publisher.isChecked() and definition.isChecked())

        publisher.toggled.connect(update_button)
        definition.toggled.connect(update_button)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class Window(QMainWindow):
    def __init__(self, settings, store, *, embedded=False):
        super().__init__()
        self.embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        self.settings, self.store = settings, store
        def open_dayline():
            import sys
            from PySide6.QtCore import QProcess
            script = self.settings.project.parent / 'dayline.py'
            if not script.is_file():
                return
            if self.worker and self.worker.isRunning():
                QMessageBox.information(self, '宏观研究台', '请先等待当前后台任务结束，再切换到 Dayline 首页。')
                return
            if QProcess.startDetached(sys.executable, ['-B', str(script), '--wait-lock']):
                self.close()
        if not embedded:
            self.menuBar().addAction('Dayline 首页', open_dayline)
        self.service = Service(settings, store)
        self.worker = None
        self.task_started = 0.0
        self.task_name = ''
        self.last_task = ''
        self.closing = False
        self.scope = 'global'
        self.setWindowTitle('宏观研究台 · 独立资料与研究')
        self.resize(1320, 860)
        self.setMinimumSize(960, 660)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 16)
        heading = QLabel('宏观研究台')
        heading.setObjectName('heading')
        subtitle = QLabel('资料持续积累，研究按需进行。技术计算在另一套工程中独立运行。')
        subtitle.setObjectName('muted')
        if not embedded:
            layout.addWidget(heading)
            layout.addWidget(subtitle)
        toolbar = QHBoxLayout()
        self.action_buttons = []
        for caption, callback in [('本地检查', self.start_local),
                                  ('更新资料', lambda: self.start('collect')),
                                  ('更新研究资料', self.start_source_update),
                                  ('DS 整理材料', lambda: self.start('extract')),
                                  ('Codex 深度研究', lambda: self.start('research'))]:
            button = QPushButton(caption)
            if caption == '本地检查':
                button.setObjectName('primary')
            button.clicked.connect(callback)
            self.action_buttons.append(button)
            toolbar.addWidget(button)
        self.auto_extract = QCheckBox('更新后用 DS 整理')
        toolbar.addWidget(self.auto_extract)
        toolbar.addStretch()
        reload_button = QPushButton('配置与状态')
        reload_button.clicked.connect(self.configure)
        toolbar.addWidget(reload_button)
        layout.addLayout(toolbar)
        body = QSplitter()
        sidebar = QWidget()
        left = QVBoxLayout(sidebar)
        left.setContentsMargins(0, 8, 12, 0)
        left.addWidget(QLabel('研究范围'))
        self.scopes = QListWidget()
        self.scopes.itemClicked.connect(self.change_scope)
        left.addWidget(self.scopes)
        add = QPushButton('＋ 添加证券')
        add.clicked.connect(self.add_instrument)
        left.addWidget(add)
        self.provider_label = QLabel()
        self.provider_label.setWordWrap(True)
        self.provider_label.setObjectName('muted')
        left.addWidget(self.provider_label)
        body.addWidget(sidebar)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs)
        body.setStretchFactor(1, 1)
        body.setSizes([230, 1040])
        layout.addWidget(body, 1)

        self.overview = QPlainTextEdit()
        self.overview.setReadOnly(True)
        overview_page = QWidget()
        overview_layout = QVBoxLayout(overview_page)
        open_review = QPushButton('查看待复核')
        open_review.clicked.connect(self.open_tracking_reviews)
        overview_layout.addWidget(open_review, alignment=Qt.AlignmentFlag.AlignLeft)
        overview_layout.addWidget(self.overview, 1)
        self.tabs.addTab(overview_page, '状态与变化')
        from .tracking_ui import TrackingPanel
        self.tracking_panel = TrackingPanel(self)
        self.tabs.addTab(self.tracking_panel, '研究跟踪')
        self.sources = table(['来源', '类型', '状态', '最近成功', '详情'])
        self.source_detail = QPlainTextEdit()
        self.source_detail.setReadOnly(True)
        self.sources.itemSelectionChanged.connect(self.show_source)
        self.add_table_tab('来源', self.sources, self.source_detail,
                           [('添加来源', self.add_source), ('启用 / 停用', self.toggle_source)])
        self.documents = table(['标题', '材料类型', '发布时间', '获取时间', '核验'])
        self.document_detail = QPlainTextEdit()
        self.document_detail.setReadOnly(True)
        self.documents.itemSelectionChanged.connect(self.show_document)
        self.add_table_tab('材料', self.documents, self.document_detail,
                           [('导入文本', self.import_document), ('导入 AKShare', self.import_akshare),
                            ('行业与事件', self.show_source_cards), ('登记事件进展', self.edit_source_event),
                            ('录入事实', self.enter_fact),
                            ('标记核验完成', self.verify_document),
                            ('预览正文清理', self.cleanup)])
        self.facts = table(['标题', '类型', '状态', '数值 / 单位', '生效或报价时间'])
        self.fact_detail = QPlainTextEdit()
        self.fact_detail.setReadOnly(True)
        self.facts.itemSelectionChanged.connect(self.show_fact)
        self.facts_page = self.add_table_tab('事实候选与历史', self.facts, self.fact_detail,
                           [('数字核对', lambda: self.open_number_review()),
                            ('核对并确认', lambda: self.confirm_fact(True)),
                            ('核对数值口径', self.enter_observation),
                            ('否决候选', lambda: self.confirm_fact(False)), ('结束并归档事件', self.archive_event)])
        self.tasks = table(['任务', '类型', '范围', '状态', '详情'])
        self.task_detail = QPlainTextEdit()
        self.task_detail.setReadOnly(True)
        self.tasks.itemSelectionChanged.connect(self.show_task)
        self.tasks_page = self.add_table_tab('待处理任务', self.tasks, self.task_detail,
                           [('执行 / 重试所选任务', self.run_selected), ('取消所选任务', self.cancel_selected),
                            ('核对未入库输出', self.review_task_output)])
        self.reports = table(['报告', '范围', '生成时间', '材料截止'])
        self.report_detail = QPlainTextEdit()
        self.report_detail.setReadOnly(True)
        self.reports.itemSelectionChanged.connect(self.show_report)
        self.add_table_tab('独立研究报告', self.reports, self.report_detail,
                           [('导出报告', self.export_report)])
        self.worksheets = table(['本地底稿'])
        self.worksheet_detail = QPlainTextEdit()
        self.worksheet_detail.setReadOnly(True)
        self.worksheets.itemSelectionChanged.connect(self.show_worksheet)
        self.worksheets.itemDoubleClicked.connect(self.edit_worksheet)
        self.worksheet_page = self.add_table_tab('研究底稿', self.worksheets, self.worksheet_detail,
                                                 [('生成本轮底稿', self.new_worksheet), ('填写选中底稿', self.edit_worksheet),
                                                  ('填写证券档案', self.edit_profile), ('打开目录', self.open_worksheets)],
                                                 split_sizes=(130, 460))
        self.status = QLabel('就绪。尚未发起网络请求；所有任务均由本机明确触发。')
        self.status.setWordWrap(True)
        self.status.setObjectName('status')
        layout.addWidget(self.status)
        self._last_recover = 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll_refresh)
        self.timer.start(1500)
        self.tabs.currentChanged.connect(self.refresh_worksheets)
        self.tabs.currentChanged.connect(self.refresh_tracking)
        self.refresh(recover=True)

    def add_table_tab(self, title, grid, detail, buttons, *, split_sizes=(350, 250)):
        page = QWidget()
        layout = QVBoxLayout(page)
        bar = QHBoxLayout()
        for caption, callback in buttons:
            button = QPushButton(caption)
            button.clicked.connect(callback)
            bar.addWidget(button)
        bar.addStretch()
        layout.addLayout(bar)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(grid)
        split.addWidget(detail)
        split.setSizes(list(split_sizes))
        layout.addWidget(split)
        self.tabs.addTab(page, title)
        return page

    def error(self, exc):
        QMessageBox.information(self, '宏观研究台', str(exc))

    def change_scope(self, item):
        self.scope = item.data(Qt.ItemDataRole.UserRole)
        self.refresh()

    def open_tracking_reviews(self):
        self.tabs.setCurrentWidget(self.tracking_panel)
        self.tracking_panel.pages.setCurrentIndex(2)

    def refresh_tracking(self):
        if self.tabs.currentWidget() is self.tracking_panel:
            self.tracking_panel.refresh()

    def enter_fact(self):
        row = self._row(self.documents, self.document_rows)
        if row:
            self.tracking_panel.manual_fact(row)
        else:
            self.error('请先选择一份原始材料。')

    def enter_observation(self):
        row = self._row(self.facts, self.fact_rows)
        if row:
            self.tracking_panel.record_observation(row)
        else:
            self.error('请先选择已核验的数值事实。')

    def start_local(self):
        if self.worker and self.worker.isRunning():
            self.error('请等待当前任务完成。')
            return
        from .tracking_ui import LocalCheckThread
        self.tabs.setCurrentWidget(self.tracking_panel)
        self.tracking_panel.pages.setCurrentIndex(3)
        self.worker = LocalCheckThread(self.tracking_panel.tracking, self.scope, self)
        self.task_started = time.monotonic()
        self.task_name = '核对本地证据'
        self.worker.done.connect(self.local_done)
        self.worker.finished.connect(self.after_finished)
        for button in self.action_buttons:
            button.setEnabled(False)
        self.status.setText('正在执行本地检查。')
        self.worker.start()

    def cancel_local(self):
        if self.worker and self.worker.ident is None and self.worker.isRunning():
            self.worker.cancel_event.set()
            self.status.setText('已请求取消本地检查。')

    def local_done(self, scope, ident, message):
        self.task_done(message)
        if ident and scope == self.scope and self.tabs.currentWidget() is self.tracking_panel:
            self.tracking_panel.select_run(ident)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def _poll_refresh(self):
        running = bool(self.worker and self.worker.isRunning())
        if not self.isVisible() and not running:
            return
        self.refresh(recover=running)

    def refresh(self, *, recover=False):
        now = time.monotonic()
        if recover or now - self._last_recover >= 30.0:
            self.store.recover()
            self._last_recover = now
        instruments = self.store.instruments()
        scopes = [('global', '全局环境')]
        industries = {}
        for item in instruments:
            scopes.append(('security:' + item['id'], item['code'] + '  ' + item['name']))
            if item['industry']:
                industries['industry:' + item['industry']] = item['industry_name']
        scopes += [(key, '行业 · ' + name) for key, name in sorted(industries.items())]
        self.scopes.blockSignals(True)
        self.scopes.clear()
        for scope, caption in scopes:
            item = QListWidgetItem(caption)
            item.setData(Qt.ItemDataRole.UserRole, scope)
            item.setToolTip(caption + '\n' + scope)
            self.scopes.addItem(item)
            if scope == self.scope:
                self.scopes.setCurrentItem(item)
        self.scopes.blockSignals(False)
        try:
            related = self.store.scopes(self.scope)
        except MacroError:
            self.scope = 'global'
            related = self.store.scopes(self.scope)
        placeholders = ','.join('?' for _ in related)
        self.source_rows = self.store.rows(f'SELECT * FROM sources WHERE scope IN ({placeholders}) ORDER BY id', related)
        fill(self.sources, [(r['id'], [r['label'], '网页' if r['kind'] == 'direct' else 'DS搜索',
                                    r['status'] if r['enabled'] else '已停用', display_time(r['success_at']), r['detail']]) for r in self.source_rows])
        self.document_rows = self.store.documents(related)
        fill(self.documents, [(r['id'], [r['title'], label(r['coverage']) if r['body'] else '正文已清理',
                                       display_time(r['published_at']), display_time(r['fetched_at']),
                                       '受保护' if r['protected'] else ('已核验' if r['verified_at'] else '待核验')]) for r in self.document_rows])
        self.fact_rows = self.store.facts(related)
        fact_items = []
        for r in self.fact_rows:
            p = json.loads(r['payload'])
            fact_items.append((r['id'], [p['title'], label(r['kind']), label(r['status']),
                                         p['value'] + ' ' + p['unit'], display_time(p['effective_at'])]))
        fill(self.facts, fact_items)
        self.task_rows = self.store.rows('SELECT * FROM tasks ORDER BY created_at DESC,id DESC LIMIT 100')
        fill(self.tasks, [(r['id'], [r['id'][:8], label(r['kind']), r['scope'], label(r['state']), r['detail']]) for r in self.task_rows])
        self.report_rows = self.store.rows(f'SELECT * FROM reports WHERE scope IN ({placeholders}) ORDER BY created_at DESC', related)
        fill(self.reports, [(r['task_id'], [json.loads(r['payload'])['title'], r['scope'], display_time(r['created_at']),
                                          display_time(json.loads(r['snapshot'])['as_of'])]) for r in self.report_rows])
        self.provider_label.setText(('DS：已启用' if self.settings.deepseek['enabled'] else 'DS：未启用') +
                                   '\nCodex：' + self.settings.codex['model'] + '\n不自动调用 Codex\n没有创建定时任务')
        month = self.store.rows("SELECT COUNT(*) AS n,COALESCE(SUM(input_tokens),0) AS i,COALESCE(SUM(output_tokens),0) AS o FROM requests WHERE provider='deepseek' AND created_at LIKE strftime('%Y-%m','now')||'%'")[0]
        confirmed = [r for r in self.fact_rows if r['status'] == 'confirmed']
        pending = [r for r in self.fact_rows if r['status'] == 'pending']
        tracking_status, outstanding = self.tracking_panel.tracking.overview(self.scope)
        lines = ['当前范围：' + self.scope, '', f'{tracking_status} · 待复核 {outstanding}', '',
                 f'材料 {len(self.document_rows)} 份  ·  已确认事实 {len(confirmed)} 项  ·  候选事实 {len(pending)} 项',
                 f"本月 DS 请求尝试 {month['n']} 次；已返回输入 {month['i']} / 输出 {month['o']} tokens。",
                 '次数预算不是人民币费用上限；Codex账号用量另计。', '', '来源状态：']
        for r in self.source_rows:
            lines += [f"• {r['label']}：{r['status']}；最近成功 {display_time(r['success_at'])}"]
        if not self.source_rows:
            lines += ['尚未添加来源。可以先导入公开材料，或在“来源”页添加地址/搜索词。']
        lines += ['', '已核验披露与事件（含历史）：']
        seen_events = set()
        for r in confirmed[:40]:
            event_key = (r['scope'], r['fact_key'])
            if r['kind'] == 'event' and event_key in seen_events:
                continue
            seen_events.add(event_key)
            p = json.loads(r['payload'])
            lines += ['• ' + p['title'] + '：' + p['statement']]
        analyses = self.store.rows(f'SELECT * FROM analyses WHERE scope IN ({placeholders}) ORDER BY created_at DESC LIMIT 5', related)
        for r in analyses:
            p = json.loads(r['payload'])
            lines += ['', 'DS分析观点（不作为已确认事实）：'] + ['• ' + a['statement'] for a in p['analysis']]
            lines += ['待核实问题：'] + ['• ' + q for q in p['questions']]
        if self.overview.toPlainText() != '\n'.join(lines):
            self.overview.setPlainText('\n'.join(lines))
        for show in [self.show_source, self.show_document, self.show_fact, self.show_task, self.show_report]:
            show()
        self.refresh_worksheets()
        self.refresh_tracking()

    def _row(self, grid, rows, key='id'):
        ident = selected(grid)
        return next((r for r in rows if r[key] == ident), None)

    def _detail(self, widget, value):
        if widget.toPlainText() != value:
            widget.setPlainText(value)

    def show_source(self):
        row = self._row(self.sources, getattr(self, 'source_rows', []))
        self._detail(self.source_detail, json.dumps(row, ensure_ascii=False, indent=2) if row else '')

    def show_document(self):
        row = self._row(self.documents, getattr(self, 'document_rows', []))
        value = '' if not row else (row['title'] + '\n材料编号：' + row['id'] + '\n' + row['url']
                                    + '\n渠道提示：' + source_hint(row['url']) + '\n\n'
                                    + (row['body'] or '正文已清理，来源及事实摘录保留。'))
        if row:
            observations = self.store.rows('SELECT payload FROM source_observations WHERE document_id=? AND scope=?',
                                           (row['id'], self.scope))
            metadata = self.store.rows('SELECT payload FROM source_materials WHERE document_id=?', (row['id'],))
            items = metadata + observations[-5:]
            if items:
                value += '\n\n采集出处与版本\n' + '\n'.join(json.dumps(json.loads(item['payload']), ensure_ascii=False)
                                                            for item in items)
        self._detail(self.document_detail, value)

    def show_source_cards(self):
        from .source_cards import markdown, snapshot

        confirmed = [dict(row, payload=json.loads(row['payload']))
                     for row in self.store.facts([self.scope], 'confirmed')]
        with self.store.connect() as conn:
            conn.execute('BEGIN')
            value = snapshot(conn, self.scope, confirmed)
        view = QPlainTextEdit('\n'.join(markdown(value)) or '当前范围暂无行业或事件材料。')
        view.setReadOnly(True)
        view.setMinimumSize(680, 420)
        dialog = Form('行业与事件', [('cards', '', view)], self)
        dialog.exec()

    def edit_source_event(self):
        from .source_cards import STAGES, record_progress, snapshot

        ident = selected(self.documents)
        with self.store.connect() as conn:
            cards = snapshot(conn, self.scope, [])
        card = next((item for item in cards.get('disclosures', []) if item['id'] == ident), None)
        if card is None:
            self.error('请先选择一条公告或分红线索。')
            return
        latest = card['revisions'][-1] if card['revisions'] else {}
        stage = QComboBox()
        stage.addItems(STAGES)
        stage.setCurrentText(card['stage'])
        occurred = QLineEdit(latest.get('occurred_date') or '')
        effective = QLineEdit(latest.get('effective_date') or '')
        evidence = QLineEdit(latest.get('evidence_id') or (card['originals'][-1]['id'] if card['originals'] else ''))
        note = QLineEdit(latest.get('note', ''))
        related = QLineEdit(latest.get('related_document') or '')
        dialog = Form('登记事件进展', [('stage', '核查阶段', stage), ('occurred', '发生日期', occurred),
                      ('effective', '生效日期', effective), ('evidence', '核对过的原文材料编号', evidence),
                      ('related', '关联公告材料编号（可选）', related), ('note', '核查依据或备注', note)], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                record_progress(self.store, self.scope, ident, version=latest.get('version', 0),
                                stage=stage.currentText(), occurred=occurred.text().strip(),
                                effective=effective.text().strip(), note=note.text(), evidence_id=evidence.text().strip(),
                                related_document=related.text().strip())
                self.refresh()
            except MacroError as exc:
                self.error(exc)

    def show_fact(self):
        row = self._row(self.facts, getattr(self, 'fact_rows', []))
        self._detail(self.fact_detail, json.dumps(dict(row, payload=json.loads(row['payload'])), ensure_ascii=False, indent=2) if row else '')

    def review_task_output(self):
        ident = selected(self.tasks)
        if ident:
            self.open_number_review(task_id=ident)
        else:
            self.error('请先选择一条保留了输出的 DS 整理任务。')

    def open_number_review(self, *, task_id=None):
        from .number_review import NumberReview, quarantined_entries, saved_entries
        try:
            if task_id:
                entries, errors = quarantined_entries(self.store, task_id)
                initial = None
            else:
                entries, errors = saved_entries(self.store, self.scope), []
                ident = selected(self.facts)
                initial = 'fact:' + ident if ident else None
            if not entries:
                raise MacroError('这里还没有可以逐条核对的说法。')
        except MacroError as exc:
            self.error(exc)
            return
        dialog = NumberReview(self, self.store, entries, rejected=bool(task_id), errors=errors, selected_id=initial)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def show_task(self):
        row = self._row(self.tasks, getattr(self, 'task_rows', []))
        if row:
            packet = json.loads(row['payload'])
            value = f"任务：{row['id']}\n状态：{label(row['state'])}\n{row['detail']}\n创建：{row['created_at']}\n范围：{row['scope']}\n资料版本：{packet.get('snapshot_id', '分批采集/整理')}\n\n任务保存在本地，失败后可重试；已完成报告保留原资料版本。"
            if row['kind'] == 'source-update':
                for stage in self.store.rows('SELECT scope,stage,payload FROM source_updates WHERE task_id=? ORDER BY scope,stage',
                                             (row['id'],)):
                    data = json.loads(stage['payload'])
                    if stage['stage'] == 'import':
                        data['documents'] = len(data['documents'])
                    value += f"\n\n{stage['scope']} · {stage['stage']}\n" + json.dumps(data, ensure_ascii=False, indent=2)
        else:
            value = ''
        self._detail(self.task_detail, value)

    def show_report(self):
        row = self._row(self.reports, getattr(self, 'report_rows', []), 'task_id')
        value = report_text(row) if row else ''
        if row:
            snap = json.loads(row['snapshot'])
            current = {d['id'] for d in self.document_rows}
            if current - {d['id'] for d in snap['documents']}:
                value = '提示：当前资料库还有本报告未覆盖的材料，报告不代表已核查全部最新变化。\n\n' + value
        self._detail(self.report_detail, value)

    def refresh_worksheets(self):
        if self.tabs.currentWidget() != self.worksheet_page:
            return
        paths = worksheet_files(self.store, self.scope)
        valid = {str(path) for path in paths}
        if selected(self.worksheets) not in valid:
            self.worksheets.setCurrentItem(None)
        fill(self.worksheets, [(str(path), [path.name]) for path in paths])
        self.show_worksheet()

    def show_worksheet(self):
        path = selected(self.worksheets)
        value = '更新资料或导入原文后，点击「生成本轮底稿」。底稿会带入已有资料，可继续填写。'
        if path:
            try:
                value = Path(path).read_text('utf-8')
            except (OSError, UnicodeError):
                value = '无法读取该底稿。请检查文件是否已移走，或是否使用 UTF-8 编码。'
        self._detail(self.worksheet_detail, value)

    def new_worksheet(self):
        try:
            path = create_worksheet(self.store, self.scope)
            self.refresh_worksheets()
            for row in range(self.worksheets.rowCount()):
                item = self.worksheets.item(row, 0)
                if item.data(Qt.ItemDataRole.UserRole) == str(path):
                    self.worksheets.selectRow(row)
                    break
            self.status.setText(f'已生成本轮底稿，可打开填写。{path.name}')
        except (MacroError, OSError) as exc:
            self.error(exc)

    def edit_worksheet(self):
        path = selected(self.worksheets)
        if path:
            self.edit_markdown(Path(path))

    def edit_profile(self):
        try:
            self.edit_markdown(ensure_profile(self.store, self.scope))
        except (MacroError, OSError) as exc:
            self.error(exc)

    def edit_markdown(self, path):
        try:
            original = path.read_text('utf-8')
        except (OSError, UnicodeError):
            self.error('无法读取文件。请检查路径和 UTF-8 编码。')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(path.name)
        dialog.resize(840, 650)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit(original)
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        layout.addWidget(buttons)
        buttons.rejected.connect(dialog.reject)

        def save():
            try:
                if path.read_text('utf-8') != original:
                    self.error('底稿已在外部修改。请先复制本次填写内容，再重新打开底稿合并。')
                    return
                if editor.toPlainText() != original:
                    save_markdown(path, editor.toPlainText())
            except (OSError, UnicodeError):
                self.error('保存失败，填写内容仍在编辑窗口。')
                return
            dialog.accept()

        buttons.accepted.connect(save)
        if dialog.exec():
            self.status.setText(f'已保存 {path.name}')
            self.refresh_worksheets()

    def open_worksheets(self):
        try:
            folder = worksheet_dir(self.store, self.scope)
            folder.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                self.error(f'无法打开目录。{folder}')
        except OSError as exc:
            self.error(exc)

    def add_instrument(self):
        code, ok = QInputDialog.getText(self, '添加证券', '输入六位代码：')
        if not ok:
            return
        try:
            choices = candidates(self.settings.tdx, code.strip())
            if choices:
                captions = [f"{r['name']}  ·  {r['market']}  ·  {r['code']}" for r in choices]
                caption, ok = QInputDialog.getItem(self, '确认证券身份', '本地名称目录候选；请选择：', captions, 0, False)
                if not ok:
                    return
                item = choices[captions.index(caption)]
            else:
                market = QComboBox()
                market.addItems(['请选择市场', 'sh', 'sz', 'bj'])
                name = QLineEdit()
                dialog = Form('手动确认身份（本地目录无匹配）', [('market', '市场', market), ('name', '证券名称', name)], self)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                if market.currentIndex() == 0 or not name.text().strip():
                    raise MacroError('请明确市场和证券名称。')
                item = {'id': market.currentText() + '.' + code.strip(), 'code': code.strip(),
                        'market': market.currentText(), 'name': name.text().strip(), 'kind': 'unverified',
                        'industry': '', 'industry_name': '', 'identity_source': '用户手动确认，待公开资料核实'}
            kind, ok = QInputDialog.getItem(self, '证券品种', '名称目录不保证品种，请确认：', ['待核实', '股票', 'ETF'], 0, False)
            if not ok:
                return
            item['kind'] = {'待核实': 'unverified', '股票': 'stock', 'ETF': 'etf'}[kind]
            ident = self.service.add_instrument(item)
            self.scope = 'security:' + ident
            self.refresh()
        except (MacroError, OSError) as exc:
            self.error(exc)

    def add_source(self):
        kind = QComboBox()
        kind.addItems(['公开网页 / RSS / 文本', 'DS 搜索'])
        name, target = QLineEdit(), QLineEdit()
        dialog = Form('添加到当前范围：' + self.scope,
                      [('kind', '类型', kind), ('label', '来源名称', name), ('target', '网页地址或搜索词', target)], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                self.store.add_source(self.scope, 'direct' if kind.currentIndex() == 0 else 'search', target.text(), name.text())
                self.refresh()
            except MacroError as exc:
                self.error(exc)

    def toggle_source(self):
        ident = selected(self.sources)
        if ident is not None:
            with self.store.connect() as c:
                c.execute('UPDATE sources SET enabled=1-enabled WHERE id=?', (ident,))
            self.refresh()

    def import_document(self):
        title, url, date = QLineEdit(), QLineEdit(), QLineEdit()
        date.setPlaceholderText('可留空；例如 2026-11-03T16:00:00+08:00')
        body = QPlainTextEdit()
        body.setPlaceholderText('粘贴公告、新闻或公开资料原文；保留数字和日期。')
        body.setMinimumHeight(250)
        file_button = QPushButton('从 TXT / Markdown 读取')
        def read():
            filename, _ = QFileDialog.getOpenFileName(self, '选择文本', '', 'Text (*.txt *.md)')
            if filename:
                try:
                    raw = Path(filename).read_bytes()
                    if len(raw) > 1_000_000:
                        raise MacroError('文本文件过大，请先选取相关内容。')
                    body.setPlainText(raw.decode('utf-8-sig'))
                    if not title.text():
                        title.setText(Path(filename).stem)
                except (OSError, UnicodeError, MacroError) as exc:
                    self.error(exc)
        file_button.clicked.connect(read)
        dialog = Form('导入公开材料', [('title', '标题', title), ('url', '原始来源链接', url),
                                   ('date', '发布时间', date), ('file', '', file_button), ('body', '正文', body)], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                self.store.add_document(self.scope, title.text(), url.text(), body.toPlainText(), date.text() or None, 'manual')
                self.refresh()
            except MacroError as exc:
                self.error(exc)

    def import_akshare(self):
        from .akshare_import import import_evidence

        if not self.scope.startswith('security:'):
            self.error('请先选择证据包对应的证券。')
            return
        filename, _ = QFileDialog.getOpenFileName(self, '选择 AKShare 证据包', '', 'JSON (*.json)')
        if not filename:
            return
        try:
            ids = import_evidence(self.store, self.scope, filename)
            self.refresh()
            self.error(f'已读取 {len(ids)} 条 AKShare 线索（重复材料复用）。可点击“DS整理材料”。')
        except MacroError as exc:
            self.error(exc)

    def verify_document(self):
        ident = selected(self.documents)
        if not ident:
            return
        protected = QCheckBox('作为重大、争议或仍活跃证据长期保护')
        dialog = Form('确认此材料的事实提取与核验已完成', [('protect', '证据保护', protected)], self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.store.verify_document(ident, protected.isChecked())
            self.refresh()

    def confirm_fact(self, approve):
        ident = selected(self.facts)
        if not ident:
            return
        try:
            if approve:
                dialog = FactReview(self.store.fact_review(ident), self)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
            self.store.confirm_fact(ident, approve, reviewed=approve)
            self.refresh()
        except MacroError as exc:
            self.error(exc)

    def archive_event(self):
        ident = selected(self.facts)
        if ident:
            try:
                self.store.archive_event(ident)
                self.refresh()
            except MacroError as exc:
                self.error(exc)

    def cleanup(self):
        if self.worker and self.worker.isRunning():
            self.error('请等待当前任务结束后再清理。')
            return
        days = self.settings.retention['ordinary_body_days']
        rows = self.store.cleanup_preview(days)
        if not rows:
            self.error('没有可清理的普通正文；未核验或受保护的材料会保留。')
            return
        answer = QMessageBox.question(self, '清理预览', f'将清理{len(rows)}份已核验且超过{days}天的普通正文。\n来源、证据摘录、历史事实和报告保留。\n是否执行？')
        if answer == QMessageBox.StandardButton.Yes:
            count = self.store.cleanup(days)
            self.status.setText(f'已清理{count}份普通正文，操作已记入日志。')
            self.refresh()

    def configure(self):
        try:
            if not self.worker or not self.worker.isRunning():
                self.settings = Settings.load(self.settings.project, self.settings.data)
                self.service = Service(self.settings, self.store)
                self.refresh()
            dialog = QMessageBox(self)
            dialog.setWindowTitle('配置与状态')
            dialog.setText('配置文件：' + str(self.settings.project / 'config/settings.toml') +
                           '\n\nDS：设置 enabled=true，并配置 DEEPSEEK_API_KEY 环境变量，或在独立的 deepseek.local.toml 填写 api_key。'
                           '\nCodex：使用本机CLI已有登录；只在点击研究或执行相应任务时调用。'
                           '\n修改后再次点击本按钮即可重新加载。没有创建定时任务。')
            open_button = dialog.addButton('打开配置目录', QMessageBox.ButtonRole.ActionRole)
            dialog.addButton(QMessageBox.StandardButton.Close)
            dialog.exec()
            if dialog.clickedButton() == open_button:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.settings.project / 'config')))
        except MacroError as exc:
            self.error(exc)

    def start_source_update(self):
        from .source_jobs import queue

        if self.worker and self.worker.isRunning():
            self.error('已有任务运行；可在任务页取消。')
            return
        securities = QLineEdit(self.scope.removeprefix('security:') if self.scope.startswith('security:') else '')
        securities.setPlaceholderText('sh.600519, sz.300750')
        minutes = QCheckBox('同时采集 1 分钟和 5 分钟数据')
        organize = QCheckBox('用 DeepSeek 整理新材料（每任务最多 3 次）')
        organize.setChecked(self.auto_extract.isChecked())
        budget = QLabel('初次回看30日，后续回看7日。优先复用有效缓存。\n'
                        '单任务最多60次 HTTP 请求，公告正文回查最多6次。')
        budget.setWordWrap(True)
        dialog = Form('更新研究资料', [('securities', '关注股票（最多10只，逗号分隔）', securities),
                                    ('minutes', '分钟存档', minutes), ('organize', '模型整理', organize),
                                    ('budget', '范围与预算', budget)], self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        scopes = ['security:' + key.strip() for key in securities.text().replace('，', ',').split(',') if key.strip()]
        try:
            ident = queue(self.service, scopes, auto_extract=organize.isChecked(), minutes=minutes.isChecked())
            self.run_task(ident)
        except MacroError as exc:
            self.error(exc)

    def start(self, kind):
        try:
            if self.worker and self.worker.isRunning():
                raise MacroError('已有任务运行；可在任务页取消。')
            ident = self.service.queue(kind, self.scope, auto_extract=self.auto_extract.isChecked())
            if self.store.task(ident)['state'] == 'completed':
                self.status.setText('该批资料已经处理过，已有结果保留；新资料到来后再研究。')
                self.refresh()
                return
            self.run_task(ident)
        except MacroError as exc:
            self.error(exc)

    def run_task(self, ident):
        if self.worker and self.worker.isRunning():
            raise MacroError('已有任务运行。')
        self.worker = TaskThread(self.service, ident, self)
        self.task_started = time.monotonic()
        self.task_name = label(self.store.task(ident)['kind'])
        self.worker.done.connect(self.task_done)
        self.worker.finished.connect(self.after_finished)
        for button in self.action_buttons:
            button.setEnabled(False)
        self.status.setText('任务已启动；可在“待处理任务”查看状态或取消。')
        self.worker.start()
        self.refresh()

    def run_selected(self):
        ident = selected(self.tasks)
        if not ident:
            return
        try:
            row = self.store.task(ident)
            if row['state'] in {'failed', 'cancelled'}:
                self.store.retry(ident)
            elif row['state'] != 'pending':
                raise MacroError('所选任务不是待执行状态。')
            self.run_task(ident)
        except MacroError as exc:
            self.error(exc)

    def cancel_selected(self):
        ident = selected(self.tasks)
        if ident:
            self.store.cancel(ident)
            if self.worker and self.worker.ident == ident:
                self.worker.cancel_event.set()
            self.status.setText('已请求取消。正在进行的HTTP请求会在超时返回后停止。')
            self.refresh()

    def task_done(self, message):
        self.last_task = f'{self.task_name} · {message}'
        self.status.setText(message)
        self.refresh()

    def after_finished(self):
        for button in self.action_buttons:
            button.setEnabled(True)
        if self.closing and not self.embedded:
            self.close()

    def background_tasks(self):
        worker = self.worker
        if not worker or not worker.isRunning():
            return []
        stopping = worker.cancel_event.is_set()
        detail = '正在核对已保存的材料'
        if worker.ident is not None:
            row = self.store.task(worker.ident)
            duration = self.settings.budget['run_timeout_seconds']
            remaining = max(0, duration - int(time.monotonic() - self.task_started))
            detail = f"{row['detail']} · 距运行时限约 {remaining} 秒"
        if stopping:
            detail = '已请求取消，等待当前步骤返回'
        return [(self.task_name, detail, self.task_started, not stopping)]

    def cancel_background(self):
        worker = self.worker
        if worker and worker.isRunning():
            worker.cancel_event.set()
            if worker.ident is not None:
                self.store.cancel(worker.ident)
            self.status.setText('已请求取消，等待当前步骤返回。')

    def export_report(self):
        row = self._row(self.reports, self.report_rows, 'task_id')
        if not row:
            return
        filename, _ = QFileDialog.getSaveFileName(self, '导出报告', '宏观研究报告.md', 'Markdown (*.md)')
        if filename:
            try:
                Path(filename).write_text(report_text(row), 'utf-8')
            except OSError as exc:
                self.error(f'导出失败（{type(exc).__name__}）。')

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            self.closing = True
            self.cancel_background()
            self.status.setText('正在停止后台任务，结束后关闭窗口。')
            event.ignore()
        else:
            event.accept()


STYLE = '''
QWidget { font-family: "Microsoft YaHei", "Microsoft YaHei UI", "Segoe UI"; font-size: 13px; color: #24322f; }
QMainWindow, QDialog { background: #f5f7f5; }
QLabel#heading { font-size: 27px; font-weight: 650; color: #183e35; padding-bottom: 2px; }
QLabel#muted { color: #687970; padding-bottom: 10px; }
QPushButton { background: #ffffff; border: 1px solid #cfdad3; border-radius: 6px; padding: 9px 13px; }
QPushButton:hover { background: #e9f0eb; border-color: #91b5a4; }
QPushButton:disabled { color: #98a39d; background: #edf0ed; }
QPushButton#primary { background: #246b55; color: white; border-color: #246b55; }
QPushButton#primary:hover { background: #1a5542; }
QLineEdit, QComboBox { background: white; border: 1px solid #cfdad3; border-radius: 4px; padding: 7px; }
QListWidget, QPlainTextEdit, QTableWidget { background: white; border: 1px solid #dce3de; border-radius: 5px; selection-background-color: #dcece3; selection-color: #133e30; }
QListWidget::item { padding: 11px 7px; border-bottom: 1px solid #f0f3f0; }
QListWidget::item:selected { background: #dcece3; color: #174e39; border-radius: 4px; }
QPlainTextEdit { padding: 12px; }
QTableWidget { alternate-background-color: #f7faf7; gridline-color: #edf1ee; }
QHeaderView::section { background: #edf3ee; border: none; padding: 9px 7px; font-weight: 600; }
QTabWidget::pane { border: 1px solid #dce3de; background: white; }
QTabBar::tab { background: #edf1ed; border: none; padding: 11px 15px; margin-right: 2px; }
QTabBar::tab:selected { background: white; color: #21634c; border-top: 2px solid #246b55; }
QLabel#status { background: #e9f0eb; color: #355746; padding: 10px; border-radius: 5px; }
'''


def configure_app(app, *, standalone=True):
    # Explicit registration also works in sandbox/offscreen sessions lacking font enumeration.
    # BEGIN PATH-REDACTED: WINDIR; see docs/PATH_REDACTION.md
    fonts_dir = Path(os.environ.get('WINDIR', '%WINDIR%')) / 'Fonts'
    # END PATH-REDACTED: WINDIR
    for path in [fonts_dir / 'msyh.ttc', fonts_dir / 'msyhbd.ttc']:
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))
    app.setFont(QFont('Microsoft YaHei', 10))
    app.setStyle('Fusion')
    if standalone:
        app.setStyleSheet(STYLE)


def launch(settings, store, *, review_task=None):
    app = QApplication.instance() or QApplication(sys.argv[:1])
    configure_app(app)
    lock = QLockFile(str(settings.data / 'desktop.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(50):
        QMessageBox.information(None, '宏观研究台', '这个数据目录已有窗口运行，请使用已打开的窗口。')
        return 1
    window = Window(settings, store)
    window.show()
    if review_task:
        window.tabs.setCurrentWidget(window.tasks_page)
        QTimer.singleShot(0, lambda: window.open_number_review(task_id=review_task))
    result = app.exec()
    lock.unlock()
    return result
