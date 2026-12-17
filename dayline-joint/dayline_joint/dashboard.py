"""One desktop shell for technical, macro, and joint research."""
from contextlib import ExitStack
from datetime import date
from pathlib import Path
import sys
from threading import Event
import time

from PySide6.QtCore import QLockFile, QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from . import research_home, observation as obs
from .desk import PortfolioDesk, STYLE as DESK_STYLE, nav_icon
from .adapters import source_imports
from .portfolio_ui import PortfolioPanel
from .store import CHINA, clock

STYLE = """
QScrollArea#daylineScroll { border: none; }
QPushButton[daylineNav="true"] {background:transparent; text-align:left; border:1px solid transparent;}
QFrame#daylineRule {color:#e0eaea;}
QDialog#holdingEditor {background:white;}
QDialog#holdingEditor QLineEdit, QDialog#holdingEditor QComboBox, QDialog#holdingEditor QDateEdit {
    background:white; color:#163b40; border:1px solid #ccdcdc; border-radius:6px; padding:6px 9px;
}
QTableWidget#ledgerTable {border:none;}
QPushButton[daylineLink="true"], QPushButton[daylinePrimary="true"] {border-radius:7px; font-weight:600;}
"""


def label(text, name, *, wrap=False):
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    return widget


def button(text, callback, *, primary=False):
    widget = QPushButton(text)
    widget.setProperty('daylinePrimary' if primary else 'daylineLink', True)
    widget.clicked.connect(callback)
    return widget


class _ScanCancelled(Exception):
    pass


class _ScanSignals(QObject):
    progress = Signal(object, str)
    done = Signal(object, object, str, bool)


class _ScanWorker(QRunnable):
    def __init__(self, project, extras):
        super().__init__()
        self.project = project
        self.extras = extras
        self.title = '组合行情核验'
        self.started = time.monotonic()
        self.detail = '等待工作线程'
        self.cancel = Event()
        self.last_progress_at = 0.0
        self.signals = _ScanSignals()

    def report(self, message):
        if self.cancel.is_set():
            raise _ScanCancelled()
        now = time.monotonic()
        if now - self.last_progress_at >= 0.10:
            self.last_progress_at = now
            self.signals.progress.emit(self, str(message))

    def run(self):
        book, error, cancelled = {}, '', False
        try:
            if self.cancel.is_set():
                raise _ScanCancelled()
            self.signals.progress.emit(self, '正在读取本地行情')
            book = obs.scan(self.project, self.extras, self.report)
        except _ScanCancelled:
            cancelled = True
        except (ValueError, OSError, RuntimeError, KeyError, ArithmeticError) as exc:
            error = str(exc) or type(exc).__name__
        finally:
            self.signals.done.emit(self, book, error, cancelled)


class PageStack(QStackedWidget):
    """A hidden research tool must not widen the daily pages."""
    def minimumSizeHint(self):
        page = self.currentWidget()
        return page.minimumSizeHint().expandedTo(page.minimumSize()) if page else super().minimumSizeHint()

    def sizeHint(self):
        return self.minimumSizeHint()


class Dashboard(QMainWindow):
    def __init__(self, technical, macro, joint, *, macro_store=None, tech_project=None):
        super().__init__()
        self._technical_factory = technical if callable(technical) else None
        self._macro_factory = macro if callable(macro) else None
        self._technical = None if self._technical_factory else technical
        self._macro = None if self._macro_factory else macro
        self._macro_store = macro_store or (self._macro.store if self._macro is not None else None)
        self._tech_project = Path(tech_project) if tech_project else (
            self._technical.project if self._technical is not None else joint.project / 'dayline-research'
        )
        self.joint = joint
        self.sections = {}
        self.cards = {}
        self.nav = {}
        self.experiments = None
        self.closing = False
        self.activity_active = False
        self.setWindowTitle('Dayline 2.0 · 研究工作台')
        self.scanning = False
        self.scan_job = None
        self.scan_error = ''
        self.sync_state = None
        self.scan_pool = QThreadPool(self)
        self.scan_pool.setMaxThreadCount(1)
        self.resize(1440, 950)
        self.setMinimumSize(1030, 700)

        shell = QWidget()
        shell.setObjectName('daylineShell')
        self.setCentralWidget(shell)
        root = QHBoxLayout(shell)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.header())
        main = QVBoxLayout()
        main.setContentsMargins(24, 13, 20, 12)
        main.setSpacing(12)
        root.addLayout(main, 1)
        main.addWidget(self.activity_bar())

        self.stack = PageStack()
        self.stack.layout().setSizeConstraint(QVBoxLayout.SizeConstraint.SetNoConstraint)
        self.stack.currentChanged.connect(lambda *_: self.stack.updateGeometry())
        self.stack.setObjectName('daylineStack')
        main.addWidget(self.stack, 1)
        self.home = self.build_home()
        self.stack.addWidget(self.home)
        self.desk = PortfolioDesk(self)
        self.sections['组合'] = self.desk
        self.stack.addWidget(self.desk)
        if self._technical is not None:
            self.add_detail('技术详情', self._technical)
        if self._macro is not None:
            self.add_detail('宏观详情', self._macro)
        self.add_detail('联合详情', joint)
        self.nav['今日'].setChecked(True)
        self.setStyleSheet(STYLE + DESK_STYLE)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.portfolio.account.currentTextChanged.connect(lambda: self.sync(force=True))
        self.portfolio.changed.connect(lambda: self.sync(force=True))
        self._macro_summary = self._read_macro_summary()
        self.sync(force=True)
        self.refresh()

    @property
    def technical(self):
        return self._technical

    @property
    def macro(self):
        return self._macro

    def ensure_workbench(self, name):
        if name == '技术详情' and self._technical is None and self._technical_factory is not None:
            self._technical = self._technical_factory()
            self._technical_factory = None
            self.add_detail('技术详情', self._technical)
        elif name == '宏观详情' and self._macro is None and self._macro_factory is not None:
            self._macro = self._macro_factory()
            self._macro_factory = None
            self._macro_store = self._macro.store
            self.add_detail('宏观详情', self._macro)

    def header(self):
        frame = QFrame()
        frame.setObjectName('daylineHeader')
        frame.setFixedWidth(151)
        nav = QVBoxLayout(frame)
        nav.setContentsMargins(13, 22, 13, 16)
        nav.setSpacing(5)
        nav.addWidget(label(' Dayline', 'daylineTitle'))
        nav.addWidget(label('RESEARCH   /   2.0', 'brand'))
        nav.addSpacing(24)
        for name in ('今日', '组合', '持仓', '训练', '技术详情', '宏观详情', '联合详情'):
            if name == '技术详情':
                nav.addSpacing(17)
                nav.addWidget(label('研究工具', 'daylineSubtitle'))
            item = QPushButton({'今日':'今日概览','组合':'组合观察','持仓':'我的持仓','训练':'研究中心'}.get(name,name))
            item.setCursor(Qt.CursorShape.PointingHandCursor)
            item.setIcon(nav_icon(name))
            item.setProperty('daylineNav', True)
            item.setCheckable(True)
            item.setAutoExclusive(True)
            item.clicked.connect(lambda checked=False, target=name: self.navigate(target))
            self.nav[name] = item
            nav.addWidget(item)
        nav.addStretch()
        nav.addWidget(label('本地研究  ·  离线', 'daylineSubtitle'))
        return frame

    def panel(self, name, action=None):
        frame = QFrame()
        frame.setObjectName('daylineCard')
        box = QVBoxLayout(frame)
        box.setContentsMargins(17, 14, 17, 15)
        box.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(label(name, 'daylineSectionTitle'), 1)
        if action is not None:
            head.addWidget(action)
        box.addLayout(head)
        return frame, box

    def build_home(self):
        from .desk import Trend, text
        container = QWidget()
        container.setObjectName('daylinePage')
        outer = QVBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName('daylineScroll')
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        outer.addWidget(self.scroll, 1)
        page = QWidget()
        page.setObjectName('daylinePage')
        self.scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 5, 8, 12)
        layout.setSpacing(14)
        headline = QHBoxLayout()
        self.heading = label('今日概览', 'daylineHeading')
        headline.addWidget(self.heading)
        self.date_label = label(clock().astimezone(CHINA).date().isoformat(), 'daylineCardText')
        headline.addWidget(self.date_label)
        headline.addStretch()
        self.refresh_button = button('刷新行情', self.scan)
        headline.addWidget(self.refresh_button)
        headline.addWidget(button('组合测算  ›', lambda: self.open_desk(0), primary=True))
        layout.addLayout(headline)
        self.notice = text('等待本地行情 · 可点击刷新行情', 'warning', True)
        layout.addWidget(self.notice)
        self.home_notice = label('', 'daylineCardText', wrap=True)
        self.home_notice.hide()
        layout.addWidget(self.home_notice)
        self.metrics = QFrame()
        self.metrics.setObjectName('daylineCard')
        strip = QHBoxLayout(self.metrics)
        strip.setContentsMargins(21,15,20,15)
        self.figures = []
        for title in ('已登记市值 · 元','可比股票 / 3,000','最大行业占比','待复核证券'):
            cell = QVBoxLayout()
            cell.setSpacing(3)
            value = text('—','metric')
            hint = text('等待读取')
            cell.addWidget(text(title))
            cell.addWidget(value)
            cell.addWidget(hint)
            strip.addLayout(cell,1)
            self.figures.append((value,hint))
        layout.addWidget(self.metrics)
        self.overview = QWidget()
        bands = QHBoxLayout(self.overview)
        bands.setContentsMargins(0,0,0,0)
        bands.setSpacing(14)
        market, graph = self.panel('基准走势', text('60 个交易日 · 复权','counter'))
        self.trend = Trend()
        graph.addWidget(self.trend,1)
        bands.addWidget(market, 6)
        focus,box = self.panel('盘后关注', button('事件复核',lambda: self.open_desk(3)))
        self.focus = []
        for i in range(3):
            if i:
                box.addWidget(self.rule())
            title = text(('持仓风险','观察名单','晚间研究')[i],'daylineCardTitle')
            detail = text('等待读取','secondary',True)
            box.addWidget(title)
            box.addWidget(detail)
            self.focus.append(detail)
        bands.addWidget(focus,4)
        layout.addWidget(self.overview)
        work = QHBoxLayout()
        work.setSpacing(14)
        self.portfolio = PortfolioPanel(self.joint)
        self.portfolio_frame, positions = self.panel(
            '我的持仓',button('＋ 登记持仓',lambda: self.portfolio.record(),primary=True))
        positions.addWidget(self.portfolio)
        positions.addStretch()
        controls = QHBoxLayout()
        controls.addWidget(button('导入持仓 CSV',self.joint.import_holdings))
        controls.addWidget(button('成交对照',lambda: self.open_desk(4)))
        controls.addStretch()
        controls.addWidget(button('风险明细',lambda: self.open_desk(2)))
        positions.addLayout(controls)
        work.addWidget(self.portfolio_frame,6)
        self.training_frame, training = self.panel('策略跟踪', button('前向记录',lambda: self.open_desk(5)))
        self.observation_line = text('等待读取','secondary',True)
        self.official_line = text('等待读取','secondary',True)
        for title, detail, callback in (
            ('第九轮  ·  独立观察',self.observation_line,lambda: self.open_desk(1)),
            ('H20  ·  原组研究',self.official_line,self.daily)):
            line = QHBoxLayout()
            line.addWidget(text(title,'daylineCardValue'),1)
            line.addWidget(button('查看',callback))
            training.addLayout(line)
            training.addWidget(detail)
            training.addWidget(self.rule())
        training.addStretch()
        links = QHBoxLayout()
        links.addWidget(button('离线研究记录',self.open_offline_review))
        links.addWidget(button('模型实验',self.open_experiments))
        links.addStretch()
        training.addLayout(links)
        work.addWidget(self.training_frame,4)
        layout.addLayout(work)
        self.history, archive = self.panel('训练与复盘',button('历轮记录',self.open_training_archive))
        for status,name,summary,link in research_home.training_items(self.joint.project, self.joint.store):
            row = QHBoxLayout()
            row.addWidget(label(status,'daylineCardTitle'))
            row.addWidget(label(name,'daylineCardValue',wrap=True),1)
            if link:
                row.addWidget(button('查看', lambda checked=False,key=link: research_home.open_link(self.joint,key)))
            archive.addLayout(row)
            if summary:
                archive.addWidget(label(summary,'daylineCardText',wrap=True))
        layout.addWidget(self.history)
        self.history.hide()
        self.research_frame, rows = self.panel('研究工具')
        for name, destination in (('技术研究','技术详情'),('宏观研究','宏观详情'),('联合研究','联合详情')):
            row = QHBoxLayout()
            row.addWidget(label(name,'daylineCardValue'))
            detail = label('','daylineCardText',wrap=True)
            row.addWidget(detail,1)
            row.addWidget(button('打开详情',lambda checked=False,view=destination:self.navigate(view)))
            rows.addLayout(row)
            self.cards[name] = detail
        layout.addWidget(self.research_frame)
        self.research_frame.hide()
        layout.addStretch()
        self._macro_summary = None
        return container

    def daily(self):
        self.joint.tabs.setCurrentWidget(self.joint.daily_page)
        self.navigate('联合详情')

    def open_desk(self, tab):
        self.desk.tabs.setCurrentIndex(tab)
        self.navigate('组合')

    def scan(self):
        if self.scanning or self.closing:
            return
        self.scanning = True
        self.scan_error = ''
        self.refresh_button.setEnabled(False)
        self.desk.book = {}
        self.trend.load({})
        self.sync(force=True)
        extra = {r['security'] for _, snapshot in self.portfolio.snapshots.values()
                 for r in snapshot['positions'] if r['quantity']}
        for _, body, _ in self.joint.store.records('evening_executions'):
            extra.update(r['security'] for r in body['executions'])
        extra.update(r['security'] for r in self.desk.seal.get('references', []))
        worker = _ScanWorker(self.joint.project, extra)
        self.scan_job = worker
        worker.signals.progress.connect(self._scan_progress, Qt.ConnectionType.QueuedConnection)
        worker.signals.done.connect(self._scan_done, Qt.ConnectionType.QueuedConnection)
        self.scan_pool.start(worker)
        self.refresh()

    @Slot(object, str)
    def _scan_progress(self, worker, message):
        if worker is self.scan_job:
            worker.detail = message

    @Slot(object, object, str, bool)
    def _scan_done(self, worker, book, error, cancelled):
        if worker is self.scan_job:
            self.scan_job = None
        self.scanning = False
        self.refresh_button.setEnabled(True)
        if cancelled:
            self.desk.book = {}
            self.scan_error = '读取已取消，可点击刷新行情重新核验'
        else:
            self.desk.book = book
            self.scan_error = error
        self.trend.load(self.desk.book)
        if not self.closing:
            self.sync(force=True)
        self.refresh()

    def sync(self, force=False):
        from .desk import pct,money
        store = self.joint.store
        account = self.portfolio.account.currentText().strip()
        b = self.desk.book
        pos = {r['security']:r for r in self.portfolio.positions}
        now = clock().astimezone(CHINA)
        with store.connect() as conn:
            seq = conn.execute('SELECT MAX(seq) FROM records').fetchone()[0]
        state = (seq,account,self.portfolio.snapshot_date,now.date(),now.time()>=obs.NUMERIC_START,
                 self._macro_summary,self.desk.tier.currentIndex())
        if not force and self.sync_state==state:
            return
        self.sync_state = state
        self.desk.seal = seal = obs.last_seal(store)
        self.desk.records = records = obs.saved(store)
        if self.scanning:
            notice = '正在读取本地行情，核对交易日历和盘后补包…'
        elif not b:
            notice = self.scan_error or '等待本地行情 · 可点击刷新行情'
        else:
            stale = b['day'] != now.date().isoformat()
            notice = (f"行情截至 {b['day']}    ·    " +
                      ('历史测算，不能登记为今日观察' if stale else '当日收盘观察，仅供研究') +
                      f"    ·    已核 {b['packages']} 份盘后包")
            if pos and self.portfolio.snapshot_date != b['day']:
                notice += '    ·    持仓异日，暂停差额计算'
            if b['skipped']:
                notice += f"    ·    {b['skipped']} 份未核验"
            if b['eligible']<2400:
                notice += '    ·    覆盖不足 80%，暂停个股排名'
            cal_end = b.get('calendar_end')
            if cal_end:
                remaining = (date.fromisoformat(cal_end) - now.date()).days
                if remaining <= 15:
                    notice += f'    ·    交易日历将于 {cal_end} 到期，请及时更新'
        self.notice.setText(notice)
        self.notice.setToolTip('  ·  '.join(f'{k} {v}' for k,v in b.get('counts',{}).items()))
        q = b.get('quotes',{})
        ordered = b.get('ordered',[])
        same = self.portfolio.snapshot_date==b.get('day')
        _,total,sector,_ = obs.exposure(b,pos) if b and same else ({},None,None,None)
        review = [k for k in pos if k in b.get('issues',{}) or k not in q]
        watched = set(pos) | set([obs.BENCH] if b and self.desk.tier.currentIndex()==0 else ordered[:10])
        self.desk.events = obs.event_queue(self._macro_store, watched) if self._macro_store is not None else {}
        known = {r['security'] for r in seal.get('references',[]) if r['event'].get('status') == 'not_triggered'
                 and seal.get('session')==now.date().isoformat()}
        pending = len((watched-known) | set(self.desk.events or {})) if self.desk.events is not None else len(watched)
        values = (
            (money(total), f'{len(pos)} 只 · {self.portfolio.snapshot_date}' if pos else '尚未登记持仓'),
            (f"{b['eligible']:,}" if b else '—',f"{3000-b['eligible']} 只受限或缺数" if b else '固定观察池'),
            (pct(sector[1]) if sector else '—',sector[0] if sector else '待持仓与行情对齐'),
            (str(pending) if watched else '—','持仓与基准 ETF' if self.desk.tier.currentIndex()==0 else '持仓与前十观察股'),
        )
        for (widget,hint),(value,detail) in zip(self.figures,values):
            widget.setText(value)
            hint.setText(detail)
        self.focus[0].setText(('请核对 '+ '、'.join(review[:3])) if review else
                              ('持仓与行情异日' if not same else '查看行业占比和退出容量') if pos else '登记持仓后查看集中度与退出容量')
        previous = next((r for r in reversed(records) if r['day']<b.get('day','')),None)
        self.focus[1].setText((f"前 20 较 {previous['day']} 新进 {len(set(ordered[:20])-set(previous['ranks'][:20]))} 只"
                               if previous else '   ·   '.join(q[k]['name'] for k in ordered[:3]))
                              if ordered else '暂无可比较的完整截面')
        if self.desk.tier.currentIndex()==0:
            self.focus[1].setText('红利低波 ETF  ·  512890' if obs.BENCH in q else '等待 ETF 行情')
        self.focus[2].setText(f"最近封口 {seal['session']}  ·  {pending} 项待复核" if seal else '尚无封口记录，公告覆盖未知')
        if self.desk.events:
            self.focus[2].setText(f'{len(self.desk.events)} 只证券有关联事件，打开事件复核查看')
        self.observation_line.setText(f"{len(ordered)} 只通过股息筛选  ·  已登记 {len(records)} 期" if ordered else '等待固定池与股本资料')
        self.official_line.setText(research_home.h20_status(store))
        self.desk.render()

    @staticmethod
    def rule():
        line = QFrame()
        line.setObjectName('daylineRule')
        line.setFrameShape(QFrame.Shape.HLine)
        return line

    def add_detail(self, name, workbench):
        panel, contents = self.panel(name)
        contents.addWidget(workbench, 1)
        self.sections[name] = panel
        self.stack.addWidget(panel)

    def open_offline_review(self):
        from .offline_review import OfflineReview
        dialog = OfflineReview(self.joint)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def open_training_archive(self):
        self.joint.tabs.setCurrentWidget(self.joint.home)
        self.navigate('联合详情')

    def open_experiments(self):
        if self.experiments is None:
            from dayline_research.research.experiments.ui import Window
            project = self._tech_project
            self.experiments = Window(project, project / 'var/research/model_experiments',
                                      project / 'tools/model_experiments.py', embedded=True)
            self.add_detail('模型实验', self.experiments)
        self.navigate('模型实验')

    def activity_bar(self):
        self.activity = QFrame()
        self.activity.setObjectName('daylineActivity')
        bar = QHBoxLayout(self.activity)
        bar.setContentsMargins(13, 7, 11, 7)
        self.activity_text = label('', 'daylineActivityText', wrap=True)
        self.stop_button = QPushButton('停止可取消的任务')
        self.stop_button.setProperty('daylineLink', True)
        self.stop_button.clicked.connect(self.cancel_background)
        self.cancel_close_button = QPushButton('取消自动关闭')
        self.cancel_close_button.setProperty('daylineLink', True)
        self.cancel_close_button.clicked.connect(self.cancel_closing)
        self.cancel_close_button.setVisible(False)
        bar.addWidget(self.activity_text, 1)
        bar.addWidget(self.cancel_close_button)
        bar.addWidget(self.stop_button)
        return self.activity

    def cancel_closing(self):
        self.closing = False
        for _, view in self.workbenches():
            if hasattr(view, 'closing'):
                view.closing = False
        self.stack.setEnabled(True)
        self.refresh()

    def navigate(self, name):
        self.ensure_workbench(name)
        self.stack.setCurrentWidget(self.sections.get(name, self.home))
        if name in self.nav:
            self.nav[name].setChecked(True)
        elif name == '模型实验':
            self.nav['训练'].setChecked(True)
        if name in ('今日', '持仓', '训练', '组合'):
            self.portfolio.refresh()
            self._macro_summary = self._read_macro_summary()
            self.sync(force=True)
            self.refresh_cards()
        if name in ('今日', '持仓', '训练'):
            self.heading.setText(self.nav[name].text())
            self.metrics.setVisible(name != '训练')
            self.overview.setVisible(name == '今日')
            self.history.setVisible(name == '训练')
            self.portfolio_frame.setVisible(name in ('今日', '持仓'))
            self.training_frame.setVisible(name in ('今日', '训练'))
            self.research_frame.setVisible(name == '训练')
            self.scroll.verticalScrollBar().setValue(0)
            self.scroll.horizontalScrollBar().setValue(0)
        elif name == '组合' and hasattr(self.desk, 'scroll'):
            self.desk.scroll.verticalScrollBar().setValue(0)
            self.desk.scroll.horizontalScrollBar().setValue(0)
        self.stack.updateGeometry()
        self.stack.adjustSize()

    def workbenches(self):
        components = []
        if self._technical is not None:
            components.append(('技术', self._technical))
        if self._macro is not None:
            components.append(('宏观', self._macro))
        components.append(('联合', self.joint))
        if self.experiments is not None:
            components.append(('训练', self.experiments))
        return components

    def tasks(self):
        items = []
        if self.scan_job is not None:
            stopping = self.scan_job.cancel.is_set()
            items.append((
                '组合',
                self.scan_job.title,
                '正在取消，等待当前步骤返回' if stopping else self.scan_job.detail,
                self.scan_job.started,
                not stopping,
            ))
        items.extend(
            (prefix, *activity)
            for prefix, view in self.workbenches()
            for activity in view.background_tasks()
        )
        return items

    def cancel_background(self):
        if self.scan_job is not None:
            self.scan_job.cancel.set()
        for _, view in self.workbenches():
            view.cancel_background()
        self.refresh()

    @staticmethod
    def task_line(task):
        scope, title, state, started, _ = task
        elapsed = int(time.monotonic() - started)
        return f'{scope} · {title} · {state} · 已用 {elapsed // 60}:{elapsed % 60:02d}'

    def refresh(self):
        active = self.tasks()
        was_active = self.activity_active
        self.activity.setVisible(bool(active or self.closing))
        message = '\n'.join(map(self.task_line, active))
        if self.closing:
            message = '正在收尾，任务结束后自动关闭。\n' + message
        if not message:
            last = [view.last_task[:160] for _, view in self.workbenches() if getattr(view, 'last_task', '')]
            message = '任务中心 · 当前空闲' + ('\n' + '\n'.join(last) if last else '')
        self.activity_text.setText(message)
        self.stop_button.setVisible(any(task[-1] for task in active))
        self.cancel_close_button.setVisible(self.closing and bool(active))
        if self.activity_active != bool(active):
            self.activity_active = bool(active)
            self.activity.setProperty('active', self.activity_active)
            self.activity.style().unpolish(self.activity)
            self.activity.style().polish(self.activity)
        if self.closing and not active:
            self.close()
            return
        today_text = clock().astimezone(CHINA).date().isoformat()
        if self.date_label.text() != today_text:
            self.date_label.setText(today_text)
            self.sync(force=True)
        notice = self.joint.status.text().strip()
        show_notice = bool(notice) and any(
            marker in notice for marker in ('缺失', '失败', '异常', '需要', '暂无', '无法', '错误', '未找到')
        )
        self.home_notice.setVisible(show_notice)
        if show_notice and self.home_notice.text() != notice:
            self.home_notice.setText(notice)
        if was_active and not active:
            self.portfolio.refresh()
            self._macro_summary = self._read_macro_summary()
            self.sync()
        self.refresh_cards()

    def _read_macro_summary(self):
        if self._macro_store is None:
            return 0, 0, 0
        try:
            docs = self._macro_store.rows('SELECT COUNT(*) AS n FROM documents')[0]['n']
            facts = self._macro_store.rows('SELECT COUNT(*) AS n FROM facts')[0]['n']
            pending = self._macro_store.rows("SELECT COUNT(*) AS n FROM facts WHERE status='pending'")[0]['n']
            return docs, facts, pending
        except Exception:
            if self._macro is not None:
                pending = sum(row['status'] == 'pending' for row in self._macro.fact_rows)
                return self._macro.documents.rowCount(), self._macro.facts.rowCount(), pending
            return 0, 0, 0

    def refresh_cards(self):
        technical = self._technical
        if technical is not None:
            tech_value = f'{technical.watch_list.count()} 只关注证券'
            tech_detail = technical.source_version_label.text()
            if technical.current:
                tech_detail += '\n' + technical.name_label.text() + ' · ' + technical.rating.text()
        else:
            tech_value = '按需加载'
            tech_detail = '点击「技术详情」时启动本地技术台'
        docs, facts, pending = self._macro_summary or (0, 0, 0)
        macro_detail = f'全库 · {facts} 条事实记录 · {pending} 条待核对'
        cards = {card['security'] for card, _ in self.joint.cards.values()}
        updates = (
            ('技术研究', tech_value, tech_detail),
            ('宏观研究', f'{docs} 份研究材料', macro_detail),
            ('联合研究', f'{len(cards)} 只证券有研究卡', self.joint.batch_summary),
        )
        for name, value, detail in updates:
            text = f'{value}  ·  {detail}'
            if self.cards[name].text() != text:
                self.cards[name].setText(text)

    def closeEvent(self, event):
        active = self.tasks()
        if not active:
            self.timer.stop()
            self.scan_pool.waitForDone(2000)
            if self._technical is not None:
                self._technical.save_window_state()
            if self._macro is not None:
                self._macro.timer.stop()
            event.accept()
            return
        event.ignore()
        if self.closing:
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle('关闭 Dayline')
        dialog.setText('还有任务在执行。')
        dialog.setInformativeText('\n'.join(map(self.task_line, active)))
        wait = dialog.addButton('完成后关闭', QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton('停止可取消任务并关闭', QMessageBox.ButtonRole.DestructiveRole)
        dialog.addButton('返回工作台', QMessageBox.ButtonRole.RejectRole)
        dialog.exec()
        selected = dialog.clickedButton()
        if selected not in (wait, cancel):
            return
        self.closing = True
        for _, view in self.workbenches():
            if hasattr(view, 'closing'):
                view.closing = True
        self.stack.setEnabled(False)
        if selected is cancel:
            self.cancel_background()
        self.refresh()


def run(project, data, *, initial_page='今日', wait_lock_ms=0):
    project, data = Path(project).resolve(), Path(data).resolve()
    tech_project, macro_project = project / 'dayline-research', project / 'dayline-macro'

    with ExitStack() as stack:
        stack.enter_context(source_imports(tech_project, macro_project))
        from dayline_macro.config import Settings
        from dayline_macro.store import Store
        from dayline_macro.ui import STYLE as MACRO_STYLE, Window as MacroWindow, configure_app
        from dayline_research.desktop.ui import MainWindow as TechnicalWindow
        from .ui import Window as JointWindow

        app = QApplication.instance() or QApplication(sys.argv[:1])
        configure_app(app, standalone=False)
        settings = Settings.load(macro_project)
        tech_data = tech_project / 'var/desktop'
        for path in (data / 'dashboard.lock', tech_data / 'window.lock', settings.data / 'desktop.lock'):
            path.parent.mkdir(parents=True, exist_ok=True)
            lock = QLockFile(str(path))
            lock.setStaleLockTime(0)
            if not lock.tryLock(wait_lock_ms):
                QMessageBox.information(None, 'Dayline', '已有研究窗口使用同一数据目录。请先关闭旧窗口。')
                return 1
            stack.callback(lock.unlock)
        macro_store = Store(settings.data)

        def make_technical():
            return TechnicalWindow(tech_project, tech_data, embedded=True)

        def make_macro():
            widget = MacroWindow(settings, macro_store, embedded=True)
            widget.setStyleSheet(MACRO_STYLE)
            return widget

        window = Dashboard(
            make_technical,
            make_macro,
            JointWindow(project, data, home=True, embedded=True),
            macro_store=macro_store,
            tech_project=tech_project,
        )
        window.show()
        window.navigate(initial_page)
        QTimer.singleShot(0, window.scan)
        return app.exec()
