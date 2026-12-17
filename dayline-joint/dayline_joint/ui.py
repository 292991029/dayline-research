"""Desktop view for the independent joint database."""
import html
import json
from pathlib import Path
import sys
import time

from PySide6.QtCore import QProcess, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMainWindow, QMenu, QMessageBox,
    QPushButton, QSplitter, QTabWidget, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from .store import Store
from .study import report_summary
from . import research_home

LABELS = {'insufficient_evidence': '证据不足', 'horizon_mismatch': '期限不匹配',
          'aligned': '方向一致', 'conflicting': '方向冲突', 'not_comparable': '口径不可比'}
WORKBENCHES = (
    ('技术研究台', 'dayline-research/tools/desktop_app.py'),
    ('宏观研究台', 'dayline-macro/tools/macro_app.py'),
)
TASK_LABELS = {
    'run-daily': '运行每日研究', 'export-technical': '导出技术快照',
    'export-macro': '导出宏观快照', 'import': '校验并导入快照', 'build-cards': '更新研究卡',
    'review-due': '复盘到期批次', 'run-study': '评价模拟账户',
    'freeze-decision': '登记研究批次', 'freeze-protocol': '冻结研究协议',
    'protocol-prepare': '准备晚间研究协议', 'import-holdings': '核对持仓导入',
    **research_home.TASK_LABELS,
}


def escaped(value):
    return html.escape(str(value if value is not None else '未知'))


class Window(QMainWindow):
    def __init__(self, project, data, *, home=False, embedded=False):
        super().__init__()
        self.embedded = embedded
        if embedded:
            self.setWindowFlags(Qt.WindowType.Widget)
        self.project = Path(project)
        self.data = Path(data)
        self.store = Store(data)
        self.setWindowTitle('Dayline 研究工作台')
        self.resize(1280, 800)
        self.child = None
        self.jobs = []
        self.errors = []
        self.cancelled = False
        self.closing = False
        self.last_task = ''
        page = QWidget()
        self.setCentralWidget(page)
        layout = QVBoxLayout(page)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        self.buttons = []
        if not embedded:
            for title, entry in WORKBENCHES:
                button = QPushButton(title)
                button.clicked.connect(lambda checked=False, script=entry: self.launch_workbench(script))
                toolbar.addWidget(button)
        toolbar.addStretch()
        self.cancel = QPushButton('取消')
        self.cancel.setVisible(not embedded)
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.stop)
        toolbar.addWidget(self.cancel)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.home = QTextBrowser()
        self.home.document().setDocumentMargin(24)
        self.home.document().setDefaultStyleSheet(
            'h1, h2 { color: #18344f; } a { color: #195a96; } '
            'th { background-color: #e8eef4; } td { background-color: #f5f8fb; }')
        self.home.setOpenLinks(False)
        self.home.anchorClicked.connect(self.open_home_link)
        self.tabs.addTab(self.home, '训练与复盘')

        self.daily = QTextBrowser()
        self.daily_page = self.add_page('每日研究', self.daily, (
            ('运行今日研究', lambda: self.start([['run-daily']])),
            ('评价晚间批次', self.review_evening), ('导入持仓', self.import_holdings),
        ), (('准备晚间协议', self.prepare_evening), ('冻结晚间协议', self.freeze_evening)))

        self.summary, self.detail, self.review, self.comparison = (QTextBrowser() for _ in range(4))
        cards = QSplitter(Qt.Orientation.Horizontal)
        cards.addWidget(self.summary)
        cards.addWidget(self.detail)
        cards.setSizes([480, 720])
        self.summary_page = self.add_page('研究总览', cards, (
            ('更新两端快照', self.refresh_sources), ('导入快照', self.choose_bundle),
        ))

        results = QSplitter(Qt.Orientation.Vertical)
        results.addWidget(self.review)
        results.addWidget(self.comparison)
        results.setSizes([180, 420])
        self.add_page('批次复盘', results, (('更新复盘', self.reviews),), (
            ('冻结原版协议', lambda: self.start([['freeze-protocol']])),
            ('登记本批', self.decide),
        ))
        for browser in (self.summary, self.detail):
            browser.setOpenLinks(False)
            browser.anchorClicked.connect(self.open_link)
        self.refresh()
        self.tabs.setCurrentWidget(self.home if home else self.summary_page)

    def add_page(self, title, content, actions, protocol=()):
        page = QWidget()
        layout = QVBoxLayout(page)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        for title_text, action in actions:
            button = QPushButton(title_text)
            button.clicked.connect(action)
            toolbar.addWidget(button)
            self.buttons.append(button)
        if protocol:
            button = QToolButton()
            button.setText('协议与登记' if title == '批次复盘' else '协议设置')
            menu = QMenu(button)
            for title_text, action in protocol:
                menu.addAction(title_text, action)
            button.setMenu(menu)
            button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            toolbar.addWidget(button)
            self.buttons.append(button)
        toolbar.addStretch()
        layout.addWidget(content)
        self.tabs.addTab(page, title)
        return page

    def launch_workbench(self, entry):
        script = (self.project / entry).resolve()
        if not script.is_file() or not QProcess.startDetached(
                sys.executable, ['-B', str(script)], str(script.parents[1]))[0]:
            self.status.setText(f'无法打开 {script.name}')

    def open_home_link(self, url):
        key = url.toString()
        if key == 'daily':
            self.tabs.setCurrentWidget(self.daily_page)
        elif key.startswith('jump:'):
            self.home.scrollToAnchor(key.removeprefix('jump:'))
        else:
            research_home.open_link(self, key)

    def open_local(self, path):
        if not path.exists() or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):
            self.status.setText(f'无法打开 {path}')

    def prepare_evening(self):
        path, _ = QFileDialog.getOpenFileName(self, '选择含来源的交易日历', filter='JSON (*.json)')
        if path:
            self.start([['protocol-prepare', '--calendar', path, '--output',
                         str(self.data / 'evening-prepared.json')]])

    def freeze_evening(self):
        self.start([['freeze-protocol', '--spec', str(self.data / 'evening-prepared.json')]])

    def review_evening(self):
        from .evening_protocol import ID
        self.start([['run-study', '--protocol', ID]])

    def import_holdings(self):
        from .store import CHINA, clock
        path, _ = QFileDialog.getOpenFileName(self, '选择持仓文件', filter='CSV (*.csv)')
        if not path:
            return
        account, good = QInputDialog.getText(self, '账户', '账户别名')
        if not good:
            return
        day, good = QInputDialog.getText(self, '持仓日期', 'YYYY-MM-DD',
                                        text=clock().astimezone(CHINA).date().isoformat())
        if good:
            self.start([['import-holdings', '--file', path, '--account', account, '--as-of', day,
                         '--preview']])

    def refresh_evening(self):
        from .evening import decision_status
        runs = {key: value for key, value, _ in self.store.records('evening_run_result')}
        text = []
        protocols = self.store.records('evening_protocol')
        if protocols:
            protocol = protocols[-1][1]
            text.append(f"晚间协议已冻结。第一批 {protocol['anchor']} · 每20个市场交易日")
        else:
            text.append('请选择有来源的日历，准备并冻结晚间协议。')
        text.append('15:45起接收当日技术结果 · 22:00证据封口 · 22:15决策保存截止')
        for key, run, _ in self.store.records('evening_run')[-5:]:
            item = runs.get(key)
            text.append(f"{run['session']} · " + (
                f"{item['status']} · {item.get('reason') or ''}" if item else '未记录完成'))
        seals = self.store.records('evening_seal')
        if seals:
            _, seal, _ = seals[-1]
            text.append(f"\n{seal['session']} · 封口参考")
            for row in seal['references']:
                label = {'thesis_review':'复核持仓理由', 'evidence_pending':'证据待核查',
                         'research_candidate':'研究候选', 'continue_observation':'继续观察'}
                group = f"原组{row['group'] + 1} · 排名{row['rank']}" if row['group'] is not None else '持仓'
                text.append(f"{row['security']} · {group} · {label[row['code']]} · {row['event']['reason']}")
        decisions = self.store.records('evening_decision')
        self.batch_summary = text[0]
        if decisions:
            key, item, _ = decisions[-1]
            self.batch_summary = f"最近实验批次 {item['session']} · {decision_status(self.store, key, item)}"
            text.append('\n'+self.batch_summary)
        evaluations = self.store.records('evening_evaluation')
        if evaluations:
            _, body, _ = evaluations[-1]
            text.append(f"\n账户评价至 {body['end']} · {body['status']}")
            for row in body['groups']:
                text.append(f"原组{row['group'] + 1} · {row['valid_batches']}个有效批次 · "
                            f"B−A {row['b_minus_a']:.2%} · B−D {row['b_minus_d']:.2%}")
        self.daily.setPlainText('\n'.join(text))

    def refresh(self):
        self.home.setHtml(research_home.render(self.project, self.store))
        self.refresh_evening()
        self.cards = {key: (value, stamp) for key, value, stamp in self.store.records('card')}
        latest = {}
        for key, (card, _) in self.cards.items():
            latest[card['security']] = (key, card)
        rows = []
        for code, (key, card) in sorted(latest.items()):
            n = card['numeric'] or {}
            metric = ('H20 预估超额' if n.get('horizon') == 20 else
                      'H30 正收益概率' if n.get('horizon') == 30 else '暂无')
            date_label = escaped(n.get('session'))
            if n.get('source_kind') == 'historical_replay':
                date_label += ' · 历史'
            rows.append(f'<tr><td><a href="{key}">{escaped(code)}</a></td>'
                        f'<td>{date_label}</td><td>{metric}</td>'
                        f'<td>{escaped(LABELS.get(card["status"]))}</td>'
                        f'<td>{escaped(card["event"]["reason"])}</td></tr>')
        self.summary.setHtml(
            '<table cellspacing="8"><tr><th>证券</th><th>行情日</th><th>口径</th>'
            '<th>关联</th><th>事件</th></tr>' + ''.join(rows) + '</table>'
            if rows else '尚无研究卡。更新两端快照或导入已有快照。')
        if not rows or not self.detail.toPlainText():
            self.detail.setPlainText('请选择研究总览中的证券。')
        reviews = {}
        for _, item, _ in self.store.records('review'):
            reviews[(item['decision'], item['group'], item['security'])] = item
        if reviews:
            self.review.setPlainText('\n'.join(
                f"{r['security']} · {r['status']} · {r['maturity'] or '等待交易日历'}"
                + (f" · H20 实现超额 {r['label']:.2%}" if r['label'] is not None else '')
                for r in reviews.values()))
        else:
            self.review.setPlainText('尚无到期记录。已冻结的决策将在行情覆盖到期日后复盘。')
        runs = self.store.records('study')
        if runs:
            result = report_summary(runs[-1][1])
            mode = '历史探索' if result['mode'] == 'retrospective' else '前向纸面模拟'
            content = [f'<p>{mode} · 行情截止 {escaped(result["end"])} · '
                       f'已到期且有收益记录 {result["matured_reviews"]} 条</p>']
            for group in result['groups']:
                group_num = group['group'] + 1
                labels = {'awaiting_forward_data': '等待前向记录', 'data_limited': '数据或执行约束受限',
                          'insufficient_event_coverage': '事件覆盖不足', 'inconclusive': '研究结论待积累'}
                content.append(f'<h3>原组 {group_num} · {labels[group["status"]]}</h3>')
                metrics = group['metrics']
                if not metrics:
                    continue
                content.append(f'<p>有效批次 {group["batches"]} · 未知事件 {group["unknown"]}'
                               f'/{group["event_observations"]} · B−A {group["b_minus_a"]:.2%}</p>')
                content.append('<table cellspacing="8"><tr><th>方案</th><th>净收益</th>'
                               '<th>最大回撤</th><th>平均仓位</th><th>费用</th></tr>')
                for name, values in metrics.items():
                    content.append(f'<tr><td>{escaped(name)}</td><td>{values["net_return"]:.2%}</td>'
                                   f'<td>{values["max_drawdown"]:.2%}</td><td>{values["mean_exposure"]:.2%}</td>'
                                   f'<td>{values["fees"]:,.2f}</td></tr>')
                content.append('</table>')
            self.comparison.setHtml(''.join(content))
        else:
            self.comparison.setPlainText('尚无实验结果。冻结协议并登记批次后，可更新账户比较。')

    def open_link(self, url):
        value = url.toString()
        if value.startswith('note:') and value[5:] in self.cards:
            key = value[5:]
            text, ok = QInputDialog.getMultiLineText(self, '补充研究意见', '意见')
            if ok:
                try:
                    self.store.note(key, text)
                except ValueError as exc:
                    self.status.setText(str(exc))
                self.show_card(key)
        elif value in self.cards:
            self.show_card(value)
        elif url.scheme() in ('http', 'https'):
            QDesktopServices.openUrl(url)

    def show_card(self, key):
        card, stamp = self.cards[key]
        n = card['numeric'] or {}
        numeric_value = f'{n["value"]:.2%}' if n.get('value') is not None else '不可计算'
        material = card['material'] or {}
        facts = []
        for fact in material.get('facts', []):
            sources = []
            for source in fact.get('sources', []):
                url = source.get('url') or ''
                link = (f'<a href="{escaped(url)}">{escaped(source.get("title"))}</a>'
                        if url.startswith(('http://', 'https://')) else escaped(source.get('title')))
                sources.append(f'{link}<br>{escaped(source.get("quote"))}')
            facts.append(f'<li>{escaped(fact["payload"].get("statement") or fact["payload"].get("title"))}'
                         f' · {escaped(fact["status"])}<br>' + '<br>'.join(sources) + '</li>')
        hypotheses = []
        for h in material.get('hypotheses', []):
            p = h['payload']
            conditions = '<br>'.join(escaped(c.get('title')) + ' ' + escaped(c.get('date') or '')
                                      for c in p.get('conditions', []))
            hypotheses.append(f'<li>{escaped(p.get("title"))}<br>{escaped(p.get("thesis"))}'
                              f'<br>意见 {escaped(p.get("opinion"))}<br>{conditions}</li>')
        history = ' '.join(f'<a href="{k}">{escaped(t)}</a>' for k, (old, t) in self.cards.items()
                           if old['security'] == card['security'] and k != key)
        notes = [f'<p>{escaped(note["created_at"])}<br>{escaped(note["text"])}</p>'
                 for _, note, _ in self.store.records('note') if note['card'] == key]
        sources = material.get('source_research', {})
        leads = [f"<li>{escaped(item['title'])} · {escaped(item['stage'])} · "
                 f"{'已有正文' if item.get('originals') else '待补原文'}</li>"
                 for item in sources.get('disclosures', [])[-15:]]
        coverage = [f'<li>{escaped(str(stage))}</li>' for stage in sources.get('coverage', [])]
        self.detail.setHtml(
            f'<h2>{escaped(card["security"])}</h2><p>{escaped(card["reason"])}</p>'
            f'<h3>模型</h3><p>{escaped(n.get("model_version"))} · {escaped(n.get("metric"))}'
            f' · {numeric_value} · 排名 {escaped(n.get("rank"))}/{escaped(n.get("group_size"))}'
            f'<br>{escaped(n.get("reason") or "")}</p>'
            f'<h3>事件</h3><p>{escaped(card["event"]["reason"])}</p>'
            + ('<h3>宏观资料覆盖</h3><ul>' + ''.join(leads + coverage) + '</ul>' if leads or coverage else '') +
            '<h3>事实和原文</h3><ul>' + (''.join(facts) or '<li>暂无</li>') + '</ul>'
            '<h3>假设和复核条件</h3><ul>' + (''.join(hypotheses) or '<li>暂无</li>') + '</ul>'
            f'<h3>补充意见</h3><a href="note:{key}">追加意见</a>' + ''.join(notes) +
            f'<h3>历史版本</h3><p>{history or "暂无"}</p>')
        self.tabs.setCurrentWidget(self.summary_page)

    def choose_bundle(self):
        root = QFileDialog.getExistingDirectory(self, '选择包含 manifest.json 的快照目录')
        if root:
            self.start([['import', root], ['build-cards']])

    def decide(self):
        from .store import CHINA, clock
        path, _ = QFileDialog.getOpenFileName(self, '选择含未来交易日的日历 JSON', filter='JSON (*.json)')
        if path:
            self.start([['freeze-decision', clock().astimezone(CHINA).date().isoformat(),
                         '--calendar', path]])

    def refresh_sources(self):
        self.start([['export-technical'], ['export-macro'], ['build-cards']])

    def reviews(self):
        self.start([['review-due'], ['run-study']])

    def start(self, jobs):
        if self.child or self.closing:
            self.status.setText('等当前任务完成后再运行。')
            return
        self.jobs = jobs[:]
        self.errors = []
        self.cancelled = False
        for button in self.buttons:
            button.setEnabled(False)
        self.cancel.setEnabled(True)
        self.next_job()

    def next_job(self):
        if not self.jobs or self.cancelled:
            for button in self.buttons:
                button.setEnabled(True)
            self.cancel.setEnabled(False)
            message = '已取消' if self.cancelled else ' | '.join(self.errors) or '已完成'
            self.last_task = f"{TASK_LABELS.get(self.task[0], self.task[0])} · {message}"
            self.status.setText(message)
            self.refresh()
            if self.closing and not self.embedded:
                QTimer.singleShot(0, self.close)
            return
        self.task = self.jobs.pop(0)
        self.task_started = time.monotonic()
        self.status.setText('正在处理 ' + TASK_LABELS.get(self.task[0], self.task[0]))
        self.cancel.setEnabled(self.task[0] != 'run-daily')
        self.child = QProcess(self)
        self.child.finished.connect(self.finished)
        self.child.errorOccurred.connect(self.process_error)
        script = str(Path(__file__).parents[1] / 'joint_research.py')
        self.child.start(sys.executable, ['-X', 'utf8', '-B', script,
                                         '--project', str(self.project), '--data', str(self.data), *self.task])

    def finished(self, code, status):
        child, self.child = self.child, None
        if code and not self.cancelled:
            message = bytes(child.readAllStandardError()).decode('utf-8', 'replace').strip()
            data = bytes(child.readAllStandardOutput()).decode('utf-8', 'replace')
            if not message and data.strip():
                try:
                    result = json.loads(data)
                    message = result.get('reason') or result.get('status') or ''
                except ValueError:
                    pass
            self.errors.append(message.splitlines()[-1] if message else f'{self.task[0]} 失败')
        elif (not self.cancelled and not self.closing and self.task[0] == 'import-holdings'
              and '--preview' in self.task):
            try:
                result = json.loads(bytes(child.readAllStandardOutput()).decode('utf-8'))
                sample = '\n'.join(f"{row['security']} · {row['quantity']}股" for row in result['rows'])
                question = f"将导入 {result['count']} 条持仓记录。\n\n{sample}"
                expected_id = result['id']
            except (ValueError, KeyError, TypeError):
                self.errors.append('持仓预览输出格式异常')
            else:
                if QMessageBox.question(self, '确认持仓导入', question) == QMessageBox.StandardButton.Yes:
                    self.jobs.insert(0, self.task[:-1] + ['--commit', '--expected-id', expected_id])
        elif not self.cancelled and self.task[0] in {'export-technical', 'export-macro'}:
            try:
                result = json.loads(bytes(child.readAllStandardOutput()).decode('utf-8'))
                bundles = result.get('bundles') or ([result['bundle']] if 'bundle' in result else [])
            except (ValueError, KeyError, TypeError, AttributeError):
                self.errors.append(f'{self.task[0]} 输出格式异常')
            else:
                if bundles:
                    self.jobs.insert(0, ['import', *bundles])
                elif result.get('status') == 'no_tracking_snapshots':
                    self.errors.append('宏观库暂无可导出的跟踪快照')
        child.deleteLater()
        self.next_job()

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.errors.append('无法启动后台进程')
            self.child.deleteLater()
            self.child = None
            self.next_job()

    def stop(self):
        if self.child and self.task[0] != 'run-daily':
            self.cancelled = True
            proc = self.child
            proc.terminate()
            QTimer.singleShot(1500, lambda p=proc: p.kill() if p is self.child and p.state() != QProcess.ProcessState.NotRunning else None)

    def background_tasks(self):
        if self.child is None:
            return []
        can_stop = self.task[0] != 'run-daily' and not self.cancelled
        detail = '执行中 · 暂无可靠预计'
        if self.cancelled:
            detail = '正在取消'
        elif self.task[0] == 'run-daily':
            detail = '正在检查行情、推断或封口 · 单个子步骤限时 180 秒'
        elif self.jobs:
            detail = f'执行中 · 后续还有 {len(self.jobs)} 步'
        return [(TASK_LABELS.get(self.task[0], self.task[0]), detail, self.task_started, can_stop)]

    cancel_background = stop

    def closeEvent(self, event):
        if self.child:
            self.closing = True
            self.stop()
            self.status.setText('正在收尾，任务结束后自动关闭。')
            event.ignore()
            return
        super().closeEvent(event)


def run(project, data, *, home=False):
    if home:
        from .dashboard import run as run_dashboard

        return run_dashboard(project, data, initial_page='训练')
    from PySide6.QtCore import QLockFile

    app = QApplication.instance() or QApplication(sys.argv[:1])
    lock_path = Path(data).resolve() / 'dashboard.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(lock_path))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None, '联合研究', '已有研究窗口使用同一数据目录。请先关闭旧窗口。')
        return 1
    try:
        window = Window(project, data)
        window.show()
        return app.exec()
    finally:
        lock.unlock()
