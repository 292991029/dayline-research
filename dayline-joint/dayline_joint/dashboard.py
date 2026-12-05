"""One scrollable desktop for technical, macro, and joint research."""
from pathlib import Path
import sys
import time

from PySide6.QtCore import QLockFile, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)


STYLE = """
QWidget#daylineShell, QWidget#daylinePage { background: #edf2f4; }
QScrollArea#daylineScroll { border: none; background: #edf2f4; }
QFrame#daylineHeader { background: #152f3d; border-radius: 15px; }
QLabel#daylineTitle { color: #ffffff; font-size: 30px; font-weight: 700; }
QLabel#daylineSubtitle { color: #b7ced8; font-size: 13px; }
QPushButton[daylineNav="true"] {
    color: #e5f4f7; background: #294654; padding: 9px 15px; border: 1px solid #436372;
    border-radius: 7px; font-weight: 600;
}
QPushButton[daylineNav="true"]:hover { background: #395e6e; }
QFrame#daylineActivity, QFrame#daylineCard, QFrame#daylineSection {
    background: #ffffff; border: 1px solid #d6e1e6; border-radius: 12px;
}
QFrame#daylineActivity[active="true"] { border-color: #63a494; background: #f1faf6; }
QLabel#daylineActivityText, QLabel#daylineCardText { color: #385560; font-size: 13px; }
QLabel#daylineSectionTitle { color: #163845; font-size: 21px; font-weight: 700; }
QLabel#daylineCardValue { color: #163845; font-size: 20px; font-weight: 650; }
QLabel#daylineCardTitle { color: #286f67; font-size: 13px; font-weight: 650; }
QPushButton[daylineLink="true"] {
    color: #146357; background: #edf7f4; border: 1px solid #d1ece5; border-radius: 6px;
    padding: 7px 12px; font-weight: 650;
}
QPushButton[daylineLink="true"]:hover { background: #dcefe9; }
"""


def label(text, name, *, wrap=False):
    widget = QLabel(text)
    widget.setObjectName(name)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    return widget


class Dashboard(QMainWindow):
    def __init__(self, technical, macro, joint):
        super().__init__()
        self.technical, self.macro, self.joint = technical, macro, joint
        self.sections = {}
        self.cards = {}
        self.closing = False
        self.activity_active = False
        self.setWindowTitle('Dayline · 研究工作台')
        self.resize(1440, 950)
        self.setMinimumSize(1030, 700)

        shell = QWidget()
        shell.setObjectName('daylineShell')
        self.setCentralWidget(shell)
        root = QVBoxLayout(shell)
        root.setContentsMargins(24, 15, 24, 14)
        root.setSpacing(10)
        root.addWidget(self.header())
        root.addWidget(self.activity_bar())

        self.scroll = QScrollArea()
        self.scroll.setObjectName('daylineScroll')
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(self.scroll, 1)
        page = QWidget()
        page.setObjectName('daylinePage')
        self.scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 10, 10)
        layout.setSpacing(14)

        overview = QHBoxLayout()
        overview.setSpacing(12)
        for name in ('技术研究', '宏观研究', '联合研究'):
            overview.addWidget(self.overview_card(name), 1)
        layout.addLayout(overview)
        for name, workbench in (
            ('技术研究', technical), ('宏观研究', macro), ('联合研究', joint),
        ):
            panel = QFrame()
            panel.setObjectName('daylineSection')
            section = QVBoxLayout(panel)
            section.setContentsMargins(14, 12, 14, 10)
            section.addWidget(label(name, 'daylineSectionTitle'))
            workbench.setMinimumHeight(740 if workbench is technical else 680)
            section.addWidget(workbench)
            layout.addWidget(panel)
            self.sections[name] = panel
        self.setStyleSheet(STYLE)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(750)
        self.refresh()

    def header(self):
        frame = QFrame()
        frame.setObjectName('daylineHeader')
        line = QHBoxLayout(frame)
        line.setContentsMargins(20, 12, 16, 12)
        title = QVBoxLayout()
        title.setSpacing(0)
        title.addWidget(label('Dayline', 'daylineTitle'))
        title.addWidget(label('技术行情  /  宏观证据  /  联合研究与复盘', 'daylineSubtitle'))
        line.addLayout(title, 1)
        for name in ('概览', '技术研究', '宏观研究', '联合研究'):
            button = QPushButton(name)
            button.setProperty('daylineNav', True)
            button.clicked.connect(lambda checked=False, target=name: self.navigate(target))
            line.addWidget(button)
        return frame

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

    def overview_card(self, name):
        frame = QFrame()
        frame.setObjectName('daylineCard')
        box = QVBoxLayout(frame)
        box.setContentsMargins(15, 11, 15, 12)
        box.setSpacing(6)
        box.addWidget(label(name, 'daylineCardTitle'))
        value = label('正在读取', 'daylineCardValue')
        detail = label('', 'daylineCardText', wrap=True)
        box.addWidget(value)
        box.addWidget(detail, 1)
        self.cards[name] = value, detail
        return frame

    def navigate(self, name):
        if name in self.sections:
            self.scroll.ensureWidgetVisible(self.sections[name], 0, 0)
            self.scroll.verticalScrollBar().setValue(self.sections[name].y())
        else:
            self.scroll.verticalScrollBar().setValue(0)

    def tasks(self):
        return [(prefix, *activity)
                for prefix, view in (('技术', self.technical), ('宏观', self.macro), ('联合', self.joint))
                for activity in view.background_tasks()]

    def cancel_background(self):
        for view in (self.technical, self.macro, self.joint):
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
            last = [view.last_task[:160] for view in (self.technical, self.macro, self.joint) if view.last_task]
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
            card_value, card_detail = self.cards[name]
            if card_value.text() != value:
                card_value.setText(value)
            if card_detail.text() != detail:
                card_detail.setText(detail)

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
