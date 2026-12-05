"""One scrollable desktop for technical, macro, and joint research."""
from pathlib import Path
import sys
import time

from PySide6.QtCore import QLockFile, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from . import research_home
from .portfolio_ui import PortfolioPanel
from .store import CHINA, clock

STYLE = """
QWidget#daylineShell, QWidget#daylinePage, QStackedWidget#daylineStack { background: #f5f5f0; }
QScrollArea#daylineScroll { border: none; background: #f5f5f0; }
QFrame#daylineHeader { background: #1e2628; }
QLabel#daylineTitle { color: #f4f5ec; font-size: 26px; font-weight: 750; }
QLabel#daylineSubtitle { color: #a6b2ac; font-size: 12px; }
QPushButton[daylineNav="true"] {
    color: #dce4db; background: transparent; text-align: left; padding: 10px 12px;
    border: 1px solid transparent; border-radius: 7px; font-size: 13px;
}
QPushButton[daylineNav="true"]:hover { background: #303b3a; }
QPushButton[daylineNav="true"]:checked { color: #edffdd; background: #34453d; border-color: #46574b; }
QFrame#daylineActivity, QFrame#daylineCard, QFrame#daylineSection {
    background: #fffefa; border: 1px solid #dddfd5; border-radius: 12px;
}
QFrame#daylineActivity[active="true"] { border-color: #a4b98c; background: #f0f6e8; }
QLabel#daylineHeading { color: #202b27; font-size: 34px; font-weight: 750; }
QLabel#daylineSectionTitle { color: #202b27; font-size: 20px; font-weight: 730; }
QLabel#daylineCardValue { color: #253a2d; font-size: 15px; font-weight: 700; }
QLabel#daylineCardTitle { color: #50734e; font-size: 12px; font-weight: 740; }
QLabel#daylineActivityText, QLabel#daylineCardText, QLabel#ledgerCaption { color: #535f55; font-size: 13px; }
QFrame#daylineRule { color: #e5e8db; }
QDialog#holdingEditor { background: #fffefa; }
QComboBox#ledgerAccount, QDialog#holdingEditor QLineEdit, QDialog#holdingEditor QComboBox,
QDialog#holdingEditor QDateEdit {
    background: #fffefa; color: #27312b; border: 1px solid #d7dfd1; border-radius: 6px; padding: 6px 9px;
}
QTableWidget#ledgerTable { background: #fffefa; border: none; color: #27312b; selection-background-color: #e5eedb; selection-color: #263d28; }
QTableWidget#ledgerTable QHeaderView::section { background: #f1f3ea; color: #4c5b4e; padding: 8px; border: none; font-weight: 650; }
QTableWidget#ledgerTable::item { padding: 4px 7px; }
QPushButton[daylineLink="true"] {
    color: #314e37; background: #eef3e8; border: 1px solid #dde6d6; border-radius: 7px;
    padding: 7px 12px; font-weight: 650;
}
QPushButton[daylineLink="true"]:hover { background: #e1ecd6; }
QPushButton[daylineLink="true"]:disabled { color: #79837b; border-color: #e5e8df; background: #f4f5ef; }
QPushButton[daylinePrimary="true"] {
    color: white; background: #36563a; border: 1px solid #36563a; border-radius: 8px;
    padding: 9px 15px; font-weight: 700;
}
QPushButton[daylinePrimary="true"]:hover { background: #466a4a; }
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


class Dashboard(QMainWindow):
    def __init__(self, technical, macro, joint):
        super().__init__()
        self.technical, self.macro, self.joint = technical, macro, joint
        self.sections = {}
        self.cards = {}
        self.nav = {}
        self.experiments = None
        self.last_portfolio_refresh = 0.0
        self.closing = False
        self.activity_active = False
        self.setWindowTitle('Dayline · 研究工作台')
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

        self.scroll = QScrollArea()
        self.scroll.setObjectName('daylineScroll')
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        main.addWidget(self.scroll, 1)
        self.stack = QStackedWidget()
        self.stack.setObjectName('daylineStack')
        self.scroll.setWidget(self.stack)
        self.home = self.build_home()
        self.stack.addWidget(self.home)
        for name, workbench in (('技术详情', technical), ('宏观详情', macro), ('联合详情', joint)):
            self.add_detail(name, workbench)
        self.nav['今日'].setChecked(True)
        self.setStyleSheet(STYLE)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(750)
        self.refresh()

    def header(self):
        frame = QFrame()
        frame.setObjectName('daylineHeader')
        frame.setFixedWidth(164)
        nav = QVBoxLayout(frame)
        nav.setContentsMargins(13, 22, 13, 16)
        nav.setSpacing(5)
        nav.addWidget(label('Dayline', 'daylineTitle'))
        nav.addSpacing(24)
        for name in ('今日', '持仓', '训练', '技术详情', '宏观详情', '联合详情'):
            if name == '技术详情':
                nav.addSpacing(17)
                nav.addWidget(label('研究工具', 'daylineSubtitle'))
            item = QPushButton(name)
            item.setProperty('daylineNav', True)
            item.setCheckable(True)
            item.setAutoExclusive(True)
            item.clicked.connect(lambda checked=False, target=name: self.navigate(target))
            self.nav[name] = item
            nav.addWidget(item)
        nav.addStretch()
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
        page = QWidget()
        page.setObjectName('daylinePage')
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 8, 14)
        layout.setSpacing(16)
        headline = QHBoxLayout()
        headline.addWidget(label('今日研究', 'daylineHeading'), 1)
        headline.addWidget(label(clock().astimezone(CHINA).date().isoformat(), 'daylineCardText'),
                           alignment=Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(headline)

        work = QHBoxLayout()
        work.setSpacing(15)
        self.portfolio = PortfolioPanel(self.joint)
        self.portfolio_frame, positions = self.panel(
            '我的持仓', button('＋ 登记持仓', lambda: self.portfolio.record(), primary=True))
        positions.addWidget(self.portfolio)
        positions.addStretch()
        controls = QHBoxLayout()
        controls.addWidget(button('导入持仓 CSV', self.joint.import_holdings))
        controls.addStretch()
        positions.addLayout(controls)
        work.addWidget(self.portfolio_frame, 5)

        self.training_frame, training = self.panel('训练与复盘', button('模型实验', self.open_experiments))
        training_items = research_home.training_items(self.joint.project, self.joint.store)
        for status, name, summary, link in training_items:
            if training.count() > 1:
                training.addWidget(self.rule())
            row = QHBoxLayout()
            row.addWidget(label(status, 'daylineCardTitle'))
            row.addWidget(label(name, 'daylineCardValue', wrap=True), 1)
            if link:
                row.addWidget(button('查看', lambda checked=False, key=link: research_home.open_link(self.joint, key)))
            training.addLayout(row)
            if summary:
                training.addWidget(label(summary, 'daylineCardText', wrap=True))
        if not training_items:
            training.addWidget(label('暂无研究记录。可以进入模型实验查看或新建实验。', 'daylineCardText', wrap=True))
        training.addStretch()
        links = QHBoxLayout()
        links.addWidget(button('历轮记录', self.open_training_archive))
        links.addStretch()
        training.addLayout(links)
        work.addWidget(self.training_frame, 4)
        layout.addLayout(work)

        research, rows = self.panel('研究概览')
        for name, destination in (('技术研究', '技术详情'), ('宏观研究', '宏观详情'), ('联合研究', '联合详情')):
            if rows.count() > 1:
                rows.addWidget(self.rule())
            row = QHBoxLayout()
            title = label(name, 'daylineCardValue')
            title.setMinimumWidth(105)
            row.addWidget(title)
            detail = label('', 'daylineCardText', wrap=True)
            row.addWidget(detail, 1)
            row.addWidget(button('打开详情', lambda checked=False, view=destination: self.navigate(view)))
            rows.addLayout(row)
            self.cards[name] = detail
        layout.addWidget(research)
        layout.addStretch()
        return page

    @staticmethod
    def rule():
        line = QFrame()
        line.setObjectName('daylineRule')
        line.setFrameShape(QFrame.Shape.HLine)
        return line

    def add_detail(self, name, workbench):
        panel, contents = self.panel(name)
        workbench.setMinimumHeight(720)
        contents.addWidget(workbench, 1)
        self.sections[name] = panel
        self.stack.addWidget(panel)

    def open_training_archive(self):
        self.joint.tabs.setCurrentWidget(self.joint.home)
        self.navigate('联合详情')

    def open_experiments(self):
        if self.experiments is None:
            from dayline_research.research.experiments.ui import Window
            project = self.technical.project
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
        bar.addWidget(self.activity_text, 1)
        bar.addWidget(self.stop_button)
        return self.activity

    def navigate(self, name):
        self.stack.setCurrentWidget(self.sections.get(name, self.home))
        if name in self.nav:
            self.nav[name].setChecked(True)
        elif name == '模型实验':
            self.nav['训练'].setChecked(True)
        self.scroll.verticalScrollBar().setValue(0)
        if name in ('持仓', '训练'):
            target = self.portfolio_frame if name == '持仓' else self.training_frame
            self.scroll.verticalScrollBar().setValue(target.y())

    def workbenches(self):
        components = [('技术', self.technical), ('宏观', self.macro), ('联合', self.joint)]
        if self.experiments is not None:
            components.append(('训练', self.experiments))
        return components

    def tasks(self):
        return [(prefix, *activity)
                for prefix, view in self.workbenches()
                for activity in view.background_tasks()]

    def cancel_background(self):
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
        message = '\n'.join(map(self.task_line, active))
        if self.closing:
            message = '正在收尾，任务结束后自动关闭。\n' + message
        if not message:
            last = [view.last_task[:160] for _, view in self.workbenches() if view.last_task]
            message = '任务中心 · 当前空闲' + ('\n' + '\n'.join(last) if last else '')
        self.activity_text.setText(message)
        self.stop_button.setVisible(any(task[-1] for task in active))
        if self.activity_active != bool(active):
            self.activity_active = bool(active)
            self.activity.setProperty('active', self.activity_active)
            self.activity.style().unpolish(self.activity)
            self.activity.style().polish(self.activity)
        if self.closing and not active:
            self.close()
            return
        self.refresh_cards()
        now = time.monotonic()
        if now - self.last_portfolio_refresh >= 3:
            self.last_portfolio_refresh = now
            self.portfolio.refresh()

    def refresh_cards(self):
        technical = self.technical
        tech_detail = technical.source_version_label.text()
        if technical.current:
            tech_detail += '\n' + technical.name_label.text() + ' · ' + technical.rating.text()
        pending = sum(row['status'] == 'pending' for row in self.macro.fact_rows)
        scope = '全局' if self.macro.scope == 'global' else self.macro.scope.partition(':')[-1]
        macro_detail = f'{scope} · {self.macro.facts.rowCount()} 条事实记录 · {pending} 条待核对'
        cards = {card['security'] for card, _ in self.joint.cards.values()}
        updates = (
            ('技术研究', f'{technical.watch_list.count()} 只关注证券', tech_detail),
            ('宏观研究', f'{self.macro.documents.rowCount()} 份研究材料', macro_detail),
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
            self.technical.save_window_state()
            self.macro.timer.stop()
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
        self.closing = self.technical.closing = self.macro.closing = self.joint.closing = True
        self.scroll.setEnabled(False)
        if selected is cancel:
            self.cancel_background()
        self.refresh()


def run(project, data):
    project, data = Path(project).resolve(), Path(data).resolve()
    tech_project, macro_project = project / 'dayline-research', project / 'dayline-macro'
    sys.path[:0] = [str(tech_project / 'src'), str(macro_project / 'src')]
    from dayline_macro.config import Settings
    from dayline_macro.store import Store
    from dayline_macro.ui import STYLE as MACRO_STYLE, Window as MacroWindow, configure_app
    from dayline_research.desktop.ui import MainWindow as TechnicalWindow
    from .ui import Window as JointWindow

    app = QApplication.instance() or QApplication(sys.argv[:1])
    configure_app(app, standalone=False)
    settings = Settings.load(macro_project)
    tech_data = tech_project / 'var/desktop'
    locks = []
    try:
        for path in (data / 'dashboard.lock', tech_data / 'window.lock', settings.data / 'desktop.lock'):
            path.parent.mkdir(parents=True, exist_ok=True)
            lock = QLockFile(str(path))
            lock.setStaleLockTime(0)
            if not lock.tryLock(0):
                QMessageBox.information(None, 'Dayline', '已有研究窗口使用同一数据目录。请先关闭旧窗口。')
                return 1
            locks.append(lock)
        technical = TechnicalWindow(tech_project, tech_data, embedded=True)
        macro = MacroWindow(settings, Store(settings.data), embedded=True)
        macro.setStyleSheet(MACRO_STYLE)
        window = Dashboard(technical, macro, JointWindow(project, data, home=True, embedded=True))
        window.show()
        return app.exec()
    finally:
        for lock in reversed(locks):
            lock.unlock()
