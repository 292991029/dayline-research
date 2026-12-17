"""Native Qt widgets. Saved reports are cached; computation stays off UI thread."""
from __future__ import annotations

import json
import os
import time
from datetime import date,datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject,QRunnable,QThreadPool,Signal,Slot,Qt,QRectF,QPointF,QTimer,QUrl
from PySide6.QtGui import QColor,QPainter,QPen,QFont,QFontDatabase,QDesktopServices,QPalette
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QHBoxLayout,QLabel,
    QPushButton,QLineEdit,QListWidget,QListWidgetItem,QSplitter,QTabWidget,QTextBrowser,
    QComboBox,QTableWidget,QTableWidgetItem,QHeaderView,QDialog,QFormLayout,QDateEdit,
    QSpinBox,QDoubleSpinBox,QDialogButtonBox,QMessageBox,QInputDialog,QFileDialog,QFrame,QScrollArea,QCheckBox)

from dayline_research.desktop.charts import CandleChart
from dayline_research.desktop.store import Store
from dayline_research.desktop.service import Engine,candidates
from dayline_research.desktop.positions import position
from dayline_research.desktop.themes import LIGHT,PALETTES,stylesheet,system_theme
from dayline_research.desktop.workspace import ResearchWorkspace
from dayline_research.desktop.insights import rating_label,rating_summary,comparison
from dayline_research.desktop.auxiliary_view import AuxiliaryView
from dayline_research.desktop.task_control import TaskCancelled


class Signals(QObject):
    done=Signal(object, object, str)
    progress=Signal(object, str)


class Worker(QRunnable):
    def __init__(self,fn,done,title,operation,cancellable):
        super().__init__()
        self.fn=fn
        self.callback=done
        self.title=title
        self.operation=operation
        self.cancellable=cancellable
        self.started=time.monotonic()
        self.detail='等待工作线程'
        self.cancel=Event()
        self.last_progress_at=0.0
        self.signals=Signals()

    def report(self,message):
        if self.cancel.is_set():
            raise TaskCancelled()
        now=time.monotonic()
        if now-self.last_progress_at>=0.10:
            self.last_progress_at=now
            self.signals.progress.emit(self,str(message))

    def run(self):
        result, error = None, ''
        try:
            if self.cancel.is_set():raise TaskCancelled()
            self.signals.progress.emit(self,'已开始')
            result=self.fn(self.report)
        except TaskCancelled:
            pass
        except Exception as exc:
            error=str(exc) or type(exc).__name__
        finally:
            self.signals.done.emit(self,result,error)




class MetricCard(QFrame):
    def __init__(self,title):
        super().__init__()
        self.setObjectName('metric')
        self.colors=LIGHT
        self.direction=None
        layout=QVBoxLayout(self)
        layout.setContentsMargins(12,9,12,9)
        layout.setSpacing(3)
        label=QLabel(title)
        label.setObjectName('muted')
        self.value=QLabel('—')
        self.value.setObjectName('metricValue')
        layout.addWidget(label)
        layout.addWidget(self.value)

    def set_value(self,text,direction=None):
        self.value.setText(text)
        self.direction=direction
        color=self.colors['text'] if direction is None or direction==0 else self.colors['up' if direction>0 else 'down']
        style=f'color:{color};'
        if self.value.styleSheet()!=style:self.value.setStyleSheet(style)

    def set_colors(self,colors):
        self.colors=colors
        self.set_value(self.value.text(),self.direction)


class TradeDialog(QDialog):
    def __init__(self,parent,row=None):
        super().__init__(parent)
        self.setWindowTitle('修改持仓记录' if row else '新增持仓记录')
        self.resize(380,300)
        layout=QFormLayout(self)
        self.side=QComboBox()
        self.side.addItem('买入记账','buy')
        self.side.addItem('卖出记账','sell')
        self.day=QDateEdit()
        self.day.setDisplayFormat('yyyy-MM-dd')
        self.day.setCalendarPopup(True)
        from PySide6.QtCore import QDate
        self.day.setDate(QDate.currentDate())
        self.qty=QSpinBox()
        self.qty.setRange(1,1000000000)
        self.qty.setValue(100)
        self.price=QDoubleSpinBox()
        self.price.setDecimals(4)
        self.price.setRange(.0001,1000000)
        self.fees=QDoubleSpinBox()
        self.fees.setDecimals(2)
        self.fees.setRange(0,1000000)
        self.note=QLineEdit()
        for label,widget in [('记录类型',self.side),('实际日期',self.day),('数量（股/份）',self.qty),('成交单价',self.price),('实际费用',self.fees),('备注',self.note)]:layout.addRow(label,widget)
        tip=QLabel('仅用于手工记账，不连接券商或发出交易。\n成本包含录入的买入费用，卖出采用移动平均成本。')
        tip.setWordWrap(True)
        layout.addRow(tip)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        if row:
            self.side.setCurrentIndex(0 if row['side']=='buy' else 1)
            self.day.setDate(QDate.fromString(row['day'],'yyyy-MM-dd'))
            self.qty.setValue(row['quantity'])
            self.price.setValue(float(row['price']))
            self.fees.setValue(float(row['fees']))
            self.note.setText(row['note'])
    def values(self):
        return {'day':self.day.date().toString('yyyy-MM-dd'),'side':self.side.currentData(),'quantity':self.qty.value(),
                'price':str(self.price.value()),'fees':str(self.fees.value()),'note':self.note.text()}





class MainWindow(ResearchWorkspace,QMainWindow):
    def __init__(self,project: Path,data_root: Path|None=None,*,embedded=False):
        super().__init__()
        self.embedded=embedded
        self.closing=False
        if embedded:self.setWindowFlags(Qt.WindowType.Widget)
        # Offscreen Qt has no Windows font database. Load installed fonts in
        # memory only; never redistribute or install system font files.
        if 'Microsoft YaHei UI' not in QFontDatabase.families():
            # BEGIN PATH-REDACTED: WINDIR; see docs/PATH_REDACTION.md
            font=Path(os.environ.get('WINDIR','%WINDIR%'))/'Fonts/msyh.ttc'
            # END PATH-REDACTED: WINDIR
            if font.exists():
                fid=QFontDatabase.addApplicationFont(str(font))
                family=QFontDatabase.applicationFontFamilies(fid)
                if family:QApplication.setFont(QFont(family[0],10))
        self.project=Path(project)
        def open_dayline():
            import sys
            from PySide6.QtCore import QProcess
            script = self.project.parent / 'dayline.py'
            if not script.is_file():
                return
            if self.background_tasks():
                QMessageBox.information(self, '日线研究台', '请先等待当前后台任务结束，再切换到 Dayline 首页。')
                return
            if QProcess.startDetached(sys.executable, ['-B', str(script), '--wait-lock']):
                self.close()
        if not embedded:self.menuBar().addAction('Dayline 首页', open_dayline)
        self.store=Store(data_root or self.project/'var/desktop')
        self.cache={}
        self.history_cache={}
        self.position_cache={}
        self.jobs=set()
        self.last_task=''
        self.busy=False
        self.generation=0
        self.current=None
        self.switch_ms=[]
        self.pool=QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.setWindowTitle('日线研究台 · 20交易日技术研究')
        self.resize(1440,960)
        self.setMinimumSize(1020,720)
        self.theme_preference=self.store.setting('theme','system')
        if self.theme_preference not in ('system','light','dark'):self.theme_preference='system'
        self.build()
        self.apply_theme()
        QApplication.styleHints().colorSchemeChanged.connect(self.system_theme_changed)
        geometry=self.store.setting('geometry')
        if geometry and not embedded:self.resize(*geometry)
        self.refresh_watches()
        QTimer.singleShot(0,self.warm_cache)
        QTimer.singleShot(1500,self.startup_check)

    def build(self):
        root=QWidget()
        outer=QVBoxLayout(root)
        outer.setContentsMargins(24,20,24,12)
        outer.setSpacing(12)
        self.setCentralWidget(root)
        top=QHBoxLayout()
        brand=QLabel('日线研究台')
        brand.setObjectName('title')
        if not self.embedded:top.addWidget(brand)
        top.addStretch()
        self.code_input=QLineEdit()
        self.code_input.setPlaceholderText('六位证券代码，如 600519')
        self.code_input.setMaxLength(6)
        self.code_input.setMinimumWidth(0)
        self.code_input.returnPressed.connect(self.add_watch)
        add=QPushButton('添加关注')
        add.clicked.connect(self.add_watch)
        self.update_button=QPushButton('更新全部分析')
        self.update_button.setObjectName('primary')
        self.update_button.clicked.connect(self.update_all)
        top.addWidget(self.update_button)
        source_button=QPushButton('检查及补日线')
        source_button.clicked.connect(lambda: self.startup_check(download=True))
        top.addWidget(source_button)
        self.auto_box=QCheckBox('启动时检查本地更新')
        self.auto_box.setChecked(self.store.setting('auto_check',True))
        self.auto_box.toggled.connect(lambda value:self.store.set_setting('auto_check',value))
        top.addSpacing(8)
        self.theme_select=QComboBox()
        self.theme_select.setAccessibleName('界面主题')
        self.theme_select.setToolTip('切换外观；跟随系统会响应 Windows 应用颜色设置')
        for label,value in [('跟随系统','system'),('深色','dark'),('浅色','light')]:self.theme_select.addItem(label,value)
        self.theme_select.setCurrentIndex(self.theme_select.findData(self.theme_preference))
        self.theme_select.currentIndexChanged.connect(self.change_theme)
        top.addWidget(self.theme_select)
        self.theme_select.setVisible(not self.embedded)
        for label,handler in [('备份',self.backup),('恢复',self.restore),('数据目录',self.open_data)]:
            button=QPushButton(label)
            button.clicked.connect(handler)
            top.addWidget(button)
        outer.addLayout(top)
        sub=QLabel('本地日线 · 单边做多参考 · 20日观察 / 30日计划上限 · 手工持仓记录')
        sub.setObjectName('muted')
        outer.addWidget(sub)
        self.source_version_label=QLabel('行情日期：等待启动检查')
        self.source_version_label.setWordWrap(True)
        self.source_version_label.setObjectName('muted')
        self.source_version_label.setAccessibleName('本地行情数据版本')
        outer.addWidget(self.source_version_label)
        self.splitter=QSplitter()
        outer.addWidget(self.splitter,1)
        side=QWidget()
        side.setObjectName('sidebar')
        side.setMinimumWidth(220)
        side_layout=QVBoxLayout(side)
        side_layout.setContentsMargins(14,14,14,14)
        side_layout.setSpacing(10)
        side_title=QLabel('关注证券 / WATCHLIST')
        side_title.setObjectName('section')
        side_layout.addWidget(side_title)
        side_layout.addWidget(self.code_input)
        side_layout.addWidget(add)
        self.watch_list=QListWidget()
        self.watch_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.watch_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.watch_list.currentItemChanged.connect(self.selection_changed)
        side_layout.addWidget(self.watch_list,1)
        controls=QHBoxLayout()
        remove=QPushButton('移出关注')
        remove.clicked.connect(self.archive)
        recover=QPushButton('已归档')
        recover.clicked.connect(self.recover_watch)
        controls.addWidget(remove)
        controls.addWidget(recover)
        side_layout.addWidget(self.auto_box)
        side_layout.addLayout(controls)
        self.splitter.addWidget(side)
        main=QWidget()
        content=QVBoxLayout(main)
        content.setContentsMargins(8,0,0,0)
        content.setSpacing(10)
        heading=QHBoxLayout()
        self.name_label=QLabel('从左侧选择证券')
        self.name_label.setObjectName('title')
        heading.addWidget(self.name_label)
        heading.addStretch()
        self.date_select=QComboBox()
        self.date_select.setMinimumWidth(180)
        self.date_select.currentIndexChanged.connect(self.history_selected)
        heading.addWidget(self.date_select)
        self.open_report=QPushButton('打开文本报告')
        self.open_report.clicked.connect(self.open_current_report)
        heading.addWidget(self.open_report)
        content.addLayout(heading)
        self.date_label=QLabel('尚未生成报告；添加后点击“更新全部分析”')
        self.date_label.setObjectName('muted')
        content.addWidget(self.date_label)
        self.notice=QLabel('行情由你手动更新；无新数据时保留原报告。评级为试行规则参考，不是校准胜率。')
        self.notice.setWordWrap(True)
        self.notice.setObjectName('notice')
        content.addWidget(self.notice)
        self.tabs=QTabWidget()
        content.addWidget(self.tabs,1)
        analysis=QWidget()
        analysis.setObjectName('analysisSurface')
        a=QVBoxLayout(analysis)
        a.setContentsMargins(18,16,18,16)
        a.setSpacing(10)
        summary=QHBoxLayout()
        self.rating=QLabel('等待分析')
        self.rating.setObjectName('rating')
        summary.addWidget(self.rating)
        summary.addStretch()
        self.change_label=QLabel('')
        self.change_label.setWordWrap(True)
        summary.addWidget(self.change_label)
        a.addLayout(summary)
        metrics=QHBoxLayout()
        metrics.setSpacing(8)
        self.quote_cards={}
        for key,label in [('close','收盘价'),('r5','5日涨跌'),('r20','20日涨跌'),('ma20_gap','价格 / MA20'),('atr14','ATR14 波动')]:
            card=MetricCard(label)
            metrics.addWidget(card,1)
            self.quote_cards[key]=card
        a.addLayout(metrics)
        self.fact_label=QLabel('均线、量价、波动与关键价位将在有效日线分析后显示。')
        self.fact_label.setWordWrap(True)
        self.fact_label.setObjectName('muted')
        a.addWidget(self.fact_label)
        auxiliary_row=QHBoxLayout()
        self.auxiliary_summary=QLabel('技术辅助：等待新版本分析')
        self.auxiliary_summary.setWordWrap(True)
        self.auxiliary_summary.setObjectName('muted')
        auxiliary_row.addWidget(self.auxiliary_summary,1)
        self.auxiliary_button=QPushButton('量价与筹码')
        self.auxiliary_button.clicked.connect(lambda:self.tabs.setCurrentWidget(self.auxiliary_view))
        auxiliary_row.addWidget(self.auxiliary_button)
        a.addLayout(auxiliary_row)
        chart_heading=QHBoxLayout()
        chart_title=QLabel('日K走势')
        chart_title.setObjectName('section')
        chart_heading.addWidget(chart_title)
        chart_heading.addStretch()
        self.reference_toggle=QCheckBox('显示参考价位与持仓均价')
        chart_heading.addWidget(self.reference_toggle)
        a.addLayout(chart_heading)
        self.chart=CandleChart(scroll_workbench=self.embedded)
        if self.embedded:self.chart.setToolTip('滚轮浏览工作台，Ctrl + 滚轮缩放 K 线')
        self.reference_toggle.toggled.connect(self.chart.set_references)
        a.addWidget(self.chart,1)
        self.level_label=QLabel('支撑 —   压力 —   参考止损 —   参考止盈 —')
        self.level_label.setObjectName('card')
        self.level_label.setWordWrap(True)
        a.addWidget(self.level_label)
        self.holding_label=QLabel('持仓以统一工作台「我的持仓」为准（本页不重复记账）。' if self.embedded else '暂无持仓记录；可在“持仓记账”录入成本、日期和数量。')
        self.holding_label.setObjectName('card')
        self.holding_label.setWordWrap(True)
        a.addWidget(self.holding_label)
        self.plan_label=QLabel('原参考方案独立保存，之后的报告不会覆盖；发生企业行为时需核对价格坐标。')
        self.plan_label.setWordWrap(True)
        self.plan_label.setObjectName('muted')
        a.addWidget(self.plan_label)
        analysis_scroll=QScrollArea()
        analysis_scroll.setWidgetResizable(True)
        analysis_scroll.setWidget(analysis)
        self.tabs.addTab(analysis_scroll,'技术与K线')
        self.auxiliary_view=AuxiliaryView()
        self.tabs.addTab(self.auxiliary_view,'技术辅助')
        self.report_browser=QTextBrowser()
        self.report_browser.setOpenExternalLinks(False)
        self.tabs.addTab(self.report_browser,'完整分析报告')
        ledger=QWidget()
        ll=QVBoxLayout(ledger)
        info=QLabel('手工记账：移动平均成本含买入费用，部分卖出不改变剩余平均成本。同日按录入顺序计算。日期按市场日历校验；不连接交易账户。')
        info.setWordWrap(True)
        ll.addWidget(info)
        self.trade_table=QTableWidget(0,7)
        self.trade_table.setHorizontalHeaderLabels(['日期','类型','数量','单价','费用','备注','记录ID'])
        self.trade_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.trade_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.trade_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        ll.addWidget(self.trade_table,1)
        buttons=QHBoxLayout()
        for label,fn in [('新增记录',lambda:self.edit_trade()),('修改选中',lambda:self.edit_trade(True)),('删除选中',self.delete_trade),('清除全部持仓记录',self.clear_trades),('撤销上次记账操作',self.undo_trades)]:
            b=QPushButton(label)
            b.clicked.connect(fn)
            buttons.addWidget(b)
        ll.addLayout(buttons)
        checks=QHBoxLayout()
        for label,fn in [('已核对企业行为后的成本/份额',self.reconcile_position),('以当前报告另存参考方案',self.renew_plan)]:
            b=QPushButton(label)
            b.clicked.connect(fn)
            checks.addWidget(b)
        checks.addStretch()
        ll.addLayout(checks)
        if not self.embedded:
            self.tabs.addTab(ledger,'持仓记账')
        self.review_browser=QTextBrowser()
        self.tabs.addTab(self.review_browser,'历史与复盘')
        self.splitter.addWidget(main)
        self.splitter.setSizes([245,1160])
        self.splitter.setCollapsible(0,False)
        self.splitter.setCollapsible(1,False)
        self.splitter.setStretchFactor(1,1)
        self.status_label=QLabel('就绪：先添加你希望研究的六位代码')
        self.status_label.setObjectName('muted')
        outer.addWidget(self.status_label)
        self.build_research_tools(side_layout,chart_heading,summary,top)
        from dayline_research.desktop.maintenance_ui import ReviewPage,BackupPage
        self.review_page=ReviewPage(self);self.backup_page=BackupPage(self)
        self.tabs.addTab(self.review_page,'待复核')
        self.tabs.addTab(self.backup_page,'备份与恢复')
        from dayline_research.desktop.model_console import ModelConsole
        self.model_console=ModelConsole(self)
        self.tabs.insertTab(2,self.model_console,'研究控制台')
        self.tabs.setUsesScrollButtons(True)
        self.tabs.currentChanged.connect(self.maintenance_tab_changed)

    def change_theme(self,index):
        preference=self.theme_select.itemData(index)
        if preference not in ('system','light','dark'):return
        self.theme_preference=preference
        self.store.set_setting('theme',preference)
        self.apply_theme()

    def system_theme_changed(self,scheme):
        if self.theme_preference=='system':self.apply_theme()

    def apply_theme(self):
        self.resolved_theme='light' if self.embedded else (
            system_theme() if self.theme_preference=='system' else self.theme_preference)
        colors=PALETTES[self.resolved_theme]
        if self.embedded:
            colors=colors | {'background':'#f5f5f0','accent':'#36563a','accent_hover':'#294330',
                             'primary':'#36563a','primary_hover':'#294330',
                             'selected':'#eef3e8','selection':'#dbe8d6'}
        palette=QPalette(self.palette())
        roles={'Window':'background','WindowText':'text','Base':'surface','AlternateBase':'raised',
               'Text':'text','Button':'raised','ButtonText':'text','Highlight':'selection',
               'HighlightedText':'text','Link':'accent','PlaceholderText':'muted',
               'ToolTipBase':'surface','ToolTipText':'text','Light':'control_border',
               'Mid':'border','Dark':'border','BrightText':'text'}
        for role,key in roles.items():palette.setColor(getattr(QPalette.ColorRole,role),QColor(colors[key]))
        for role in ('Text','WindowText','ButtonText'):
            palette.setColor(QPalette.ColorGroup.Disabled,getattr(QPalette.ColorRole,role),QColor(colors['muted']))
        self.setPalette(palette)
        self.setStyleSheet(stylesheet(colors))
        for card in self.quote_cards.values():card.set_colors(colors)
        self.chart.set_colors(colors)
        self.auxiliary_view.set_colors(colors)
        self.update()

    def submit(self,fn,done,operation=False,*,title='读取本地研究记录',cancellable=False):
        if self.closing:return
        job=Worker(fn,done,title,operation,cancellable)
        self.jobs.add(job)
        job.signals.done.connect(self.finish_job, Qt.ConnectionType.QueuedConnection)
        job.signals.progress.connect(self.job_progress, Qt.ConnectionType.QueuedConnection)
        self.pool.start(job)

    @Slot(object, str)
    def job_progress(self,job,message):
        if job in self.jobs:
            job.detail=message
            if not job.cancel.is_set():self.status_label.setText(message)

    @Slot(object, object, str)
    def finish_job(self,job,value,error):
        self.jobs.discard(job)
        if job.operation:
            self.busy=False
            self.update_button.setEnabled(True)
        cancelled=job.cancel.is_set()
        if cancelled or error:
            detail = '已停止，已完成的写入保留' if cancelled else f'未完成：{error}'
            if cancelled and isinstance(value,dict):detail=value.get('message',detail)
            self.last_task=f'{job.title} · {detail}'
            self.status_label.setText(self.last_task)
            if not self.closing and job.operation:self.check_source_version()
        else:
            if job.operation or job.title=='持仓记录备份':
                detail=value.get('message') if isinstance(value,dict) else None
                self.last_task=f'{job.title} · {detail or "已完成"}'
            if not self.closing:job.callback(value)
        if self.closing and not self.embedded and not self.jobs:
            QTimer.singleShot(0,self.close)

    def background_tasks(self):
        return [(job.title, '正在取消，等待当前步骤返回' if job.cancel.is_set() else job.detail,
                 job.started, job.cancellable and not job.cancel.is_set())
                for job in sorted(self.jobs,key=lambda item:item.started)]

    def cancel_background(self):
        for job in self.jobs:
            if job.cancellable:job.cancel.set()

    def refresh_watches(self):
        selected=self.current or self.store.setting('selected')
        self.watch_list.blockSignals(True)
        self.watch_list.clear()
        watches=self.store.watches()
        watches.sort(key=lambda w:(not self.watch_meta.get(w['id'],{}).get('pinned',False),w['added_at'],w['id']))
        for w in watches:
            latest=self.cache.get(w['id'])
            date_label=latest['data_date'] if latest else '尚无报告'
            meta=self.watch_meta.get(w['id'],{})
            prefix='★ ' if meta.get('pinned') else ''
            group=(' · '+meta['group']) if meta.get('group') else ''
            item=QListWidgetItem(f"{prefix}{w['name']}  {w['code']}{group}\n{date_label} · {w['status']}")
            item.setData(Qt.ItemDataRole.UserRole,w)
            item.setToolTip(w['detail'])
            self.watch_list.addItem(item)
            if w['id']==selected:self.watch_list.setCurrentItem(item)
        self.watch_list.blockSignals(False)
        if self.watch_list.currentRow()<0 and self.watch_list.count():self.watch_list.setCurrentRow(0)
        elif self.watch_list.currentItem():self.selection_changed(self.watch_list.currentItem(),None)
        elif not self.watch_list.count():
            self.current=None
            self.display(None)
        self.refresh_overview()

    def warm_cache(self):
        generation=self.generation
        def load(progress):
            return {w['id']:(self.store.report(w['id']),self.store.history(w['id'])) for w in self.store.watches()}
        def ready(values):
            if generation!=self.generation:return
            for ident,(report,history) in values.items():
                self.cache[ident]=report
                self.history_cache[ident]=history
            self.refresh_watches()
        self.submit(load,ready,title='预读关注证券和历史报告',cancellable=True)

    def selection_changed(self,item,old):
        if not item:return
        start=time.perf_counter()
        w=item.data(Qt.ItemDataRole.UserRole)
        self.current=w['id']
        self.name_label.setText(f"{w['name']}  {w['code']}")
        self.store.set_setting('selected',self.current)
        self.notice.setText(f"{w['status']} · {w['detail']}\n规则评级不是胜率；当日新买证券不能当日卖出。")
        ident=self.current
        if ident not in self.cache:
            self.display(None)
            generation=self.generation
            self.submit(lambda _: (self.store.report(ident),self.store.history(ident)),lambda value:self.loaded(ident,value) if generation==self.generation else None,
                        title='读取所选证券历史',cancellable=True)
        else:
            self.set_history(self.history_cache.get(ident,[]))
            self.display(self.cache[ident])
        self.load_trades()
        self.switch_ms.append((time.perf_counter()-start)*1000)

    def loaded(self,ident,value):
        self.cache[ident],self.history_cache[ident]=value
        if self.current==ident:
            self.set_history(value[1])
            self.display(value[0])
        self.refresh_overview()

    def set_history(self,rows):
        self.date_select.blockSignals(True)
        self.date_select.clear()
        for row in rows:
            tag=' · 补算' if row['replay'] else ''
            self.date_select.addItem(f"{row['data_date']} · #{row['id']}{tag}",row['id'])
        self.date_select.blockSignals(False)

    def history_selected(self,index):
        if not self.current or index<0:return
        ident=self.current
        rid=self.date_select.itemData(index)
        latest=self.cache.get(ident)
        if latest and latest['id']==rid:self.display(latest)
        else:
            self.submit(lambda _:self.store.report(ident,rid),lambda r:self.display(r) if self.current==ident and self.date_select.currentData()==rid else None,
                        title='读取历史报告',cancellable=True)

    def display(self,report):
        self.displayed_report=report
        self.refresh_research_tools(report)
        self.auxiliary_view.set_payload(report['payload'] if report else None)
        aux=report['payload'].get('auxiliary') if report else None
        self.auxiliary_summary.setText('技术辅助：'+(aux['summary'] if aux else '尚无辅助数据，更新分析后另存新版本'))
        if report is None:
            self.rating.setText('等待有效日线分析')
            self.date_label.setText('尚无有效报告；更新全部分析后生成，缺数据时不使用演示结果。')
            self.change_label.clear()
            for card in self.quote_cards.values():card.set_value('—')
            self.fact_label.setText('请先添加关注证券，再更新全部分析。')
            self.chart.set_data([],{})
            self.report_browser.setPlainText('尚未生成报告。')
            self.review_browser.setPlainText('尚无研究记录。')
            self.level_label.setText('支撑 —   压力 —   参考止损 —   参考止盈 —')
            self.holding_label.setText('暂无行情估值；持仓记录仍可保存，需先取得市场日历。')
            self.plan_label.clear()
            return
        p=report['payload']
        watch=next((w for w in self.store.watches()+self.store.watches(True) if w['id']==report['instrument']),None)
        blocked=bool(watch and watch['status'] in {'待核查','处理失败','检查失败','行情未更新','无有效成交'})
        self.rating.setText(('当前行情待核查 · 历史状态：' if blocked else '')+rating_summary(p))
        from datetime import timezone,timedelta
        generated=datetime.fromisoformat(report['created_at']).astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')
        self.date_label.setText(f"行情日期 {report['data_date']}   |   生成 {generated} 北京时间   |   版本 {report['version']}"+(' · 历史补算' if report['replay'] else ''))
        self.change_label.setText(self.brief_change(report))
        previous=self.previous_report(report)
        self.change_label.setToolTip('\n'.join(comparison(p,previous['payload'] if previous else None)))
        f=p['features']
        self.quote_cards['close'].set_value(f"{p['close']:.3f}")
        for key in ('r5','r20','ma20_gap'):
            self.quote_cards[key].set_value(f"{f[key]:+.2%}",f[key])
        self.quote_cards['atr14'].set_value(f"{f['atr14']:.2%}")
        self.fact_label.setText(('当前行情待核查：'+watch['detail']+'；以下为保存的历史报告。' if blocked else '')+('；'.join(p['warnings']) or '观察窗口 20 个交易日 · 持仓接近 30 日时复核计划'))
        num=lambda x:'暂无可靠参考' if x is None else f'{x:.3f}'
        levels=p['levels']
        self.level_label.setText(f"支撑 {num(levels['support'])}    压力 {num(levels['resistance'])}\n参考止损 {num(levels['stop'])}    参考止盈 {num(levels['target'])}   （当前行情日坐标，非成交保证）")
        self.report_browser.setMarkdown(('> 当前行情待核查。以下为原样保留的历史报告，不能视为本次有效结论。\n\n' if blocked else '')+report['markdown'])
        if blocked:self.level_label.setText('历史报告参考价位（当前行情待核查）\n'+self.level_label.text())
        try:
            rows=self.store.trades(self.current)
            pos=position(rows,p['calendar'],p['data_date'],p['close'])
            reconciled=self.store.setting('reconciled:'+self.current,'')
            unverified_actions=pos['quantity'] and any(max(pos['first_day'],reconciled)<d<=p['data_date'] for d in p['action_dates'])
            value='企业行为后待核对' if unverified_actions else ('待新行情' if pos['unrealized'] is None else f"{pos['unrealized']:+,.2f}")
            realized='待核对' if unverified_actions else f"{pos['realized']:+,.2f}"
            self.holding_label.setText(f"持仓 {pos['quantity']:,} 股/份    平均成本 {pos['average_cost']:.4f}    账面成本 {pos['book_cost']:,.2f}\n浮动盈亏 {value}    已实现盈亏 {realized}    可卖参考（行情日）{pos['eligible_quantity']:,}\n最早剩余买入 {pos['first_day'] or '—'}    已持有 {pos['holding_sessions']} 市场交易日；估值日期 {p['data_date']}（当前手工记录，非历史持仓快照）")
            cost=pos['average_cost'] if pos['quantity'] and not unverified_actions else None
            plans=self.store.plans(self.current)
            if plans and pos['quantity']:
                plan=plans[0]['payload']
                saved_events={e['event']:e['data_date'] for e in self.store.plan_events(plans[0]['id'],p['data_date'])}
                corporate='corporate' in saved_events or any(plan['data_date']<d<=p['data_date'] for d in p['action_dates'])
                state=''
                if corporate:
                    state='发生企业行为：请人工核对成本、数量和旧方案；暂停跨坐标比较。'
                    cost=None
                else:
                    window=[r for r in p['chart'] if r['date']>=max(pos['first_day'],plan['data_date'])]
                    sl,tp=plan['levels']['stop'],plan['levels']['target']
                    hit_stop='stop' in saved_events or any(r['low']<=sl for r in window if r['date']>plan['data_date'])
                    hit_target='target' in saved_events or any(r['high']>=tp for r in window if r['date']>plan['data_date'])
                    state=f"原止损{'曾触及' if hit_stop else '未触及'}；原止盈{'曾触及' if hit_target else '未触及'}。"
                    if 'both' in saved_events or any(r['low']<=sl and r['high']>=tp for r in window if r['date']>plan['data_date']):state+='同日双触发，先后不确定。'
                self.plan_label.setText(f"冻结参考 #{plans[0]['id']} · {plans[0]['basis_display']} · 行情 {plan['data_date']}\n原止损 {plan['levels']['stop']:.3f} / 原止盈 {plan['levels']['target']:.3f}；{state}")
            else:self.plan_label.setText('首次录入买入记录时附带一份已有参考方案；以后报告不会覆盖原方案。')
            if pos['holding_sessions']>=25:self.plan_label.setText(self.plan_label.text()+'\n持仓已接近或超过30市场交易日，请复核。')
            self.chart.set_data(p['chart'],levels,cost)
        except ValueError as exc:
            self.holding_label.setText('持仓记录需核对：'+str(exc))
            self.chart.set_data(p['chart'],levels)
        outcomes=self.store.outcomes(self.current)
        lines=['# 历史与复盘','',f"已保存 {len(self.history_cache.get(self.current,[]))} 份报告；成熟观察 {len(outcomes)} 条。",'',
               '研究结果使用固定20日窗口代理，不等于实际账户盈亏。历史补算不计作当时发出的预测。','']
        lines.extend(['## 按状态分组的成熟观察', '按原方法版本与实际记录/历史补算分组，同日同版本仅取最新修订。窗口相互重叠，比例不是独立交易胜率，也不是上线验证。', ''])
        for group in self.store.rating_outcomes(self.current):
            lines.append(f"- {group['version']} / {rating_label(group['rating'])} / {'历史补算' if group['replay'] else '实际记录'}：{group['n']}条，正收益比例 {group['positive_rate']:.1%}，平均成本后代理 {group['mean_net_proxy']:+.2%}，平均最大不利变化 {group['mean_max_adverse']:.2%}")
        lines.extend(['', '## 逐条结果', ''])
        for item in outcomes[:100]:
            o=item['payload']
            lines.append(f"- {item['data_date']} → {o['label_end']}：成本后代理 {o['net_proxy']:+.2%}，最大不利变化 {o['max_adverse']:.2%}；"+('同日止损止盈先后未知' if o['same_day_order_unknown'] else '独立记录触及状态')+('；历史补算' if item['replay'] else ''))
        if not outcomes:lines.append('观察窗口尚未成熟，继续等待；保存报告不会自动训练或更换权重。')
        lines.extend(['','## 冻结参考方案版本','旧版不会因另存新方案被删除；以下价位使用各自报告日坐标。',''])
        for record in self.store.plans(self.current)[:50]:
            plan=record['payload']
            events=self.store.plan_events(record['id'],p['data_date'])
            if plan['data_date']<=p['data_date']:
                lines.append(f"- 方案 #{record['id']} / 行情 {plan['data_date']}：止损 {plan['levels']['stop']:.3f}，止盈 {plan['levels']['target']:.3f}；{record['basis_display']}。触及记录："+(', '.join(e['event']+' '+e['data_date'] for e in events) or '暂无记录'))
        self.review_browser.setMarkdown('\n'.join(lines))

    def add_watch(self):
        code=self.code_input.text().strip()
        if len(code)!=6 or not code.isascii() or not code.isdigit():
            QMessageBox.information(self,'代码格式','请输入六位数字代码，保留前导零。')
            return
        def selected(matches):
            item=matches[0]
            if len(matches)>1:
                labels=[f"{x['name']}（{x['kind']}）" for x in matches]
                label,ok=QInputDialog.getItem(self,'选择证券名称','同码存在多个候选，请按名称选择：',labels,0,False)
                if not ok:return
                item=matches[labels.index(label)]
            if item['requires_confirmation']:
                answer=QMessageBox.question(self,'核实ETF品种',f"{item['name']}尚未确认分类。请核实它确为境内股票ETF，且非跨境、债券、黄金或货币产品。\n是否确认？")
                if answer!=QMessageBox.StandardButton.Yes:return
            self.store.add(item['id'],item['code'],item['name'],item['kind'])
            self.current=item['id']
            self.code_input.clear()
            self.refresh_watches()
            self.status_label.setText('已添加；点击“更新全部分析”生成首份报告。')
            if self.auto_box.isChecked():QTimer.singleShot(0,self.auto_check)
        self.submit(lambda _:candidates(self.project,code),selected,title='识别证券代码',cancellable=True)

    def update_all(self):
        if self.busy or self.closing:return
        self.busy=True
        self.update_button.setEnabled(False)
        self.status_label.setText('后台检查全部关注证券；仍可切换查看已有报告。')
        def finished(summary):
            self.busy=False
            self.update_button.setEnabled(True)
            self.generation+=1
            self.cache.clear()
            self.history_cache.clear()
            if 'quality_review' in summary:self.review_page.loaded(summary['quality_review'])
            if 'model_reference' in summary:self.model_console.show_result(summary['model_reference'])
            self.warm_cache()
            self.status_label.setText(f"本次完成：更新 {summary.get('updated',0)}，跳过 {summary.get('skipped',0)}，失败 {summary.get('failed',0)}。报告与快照已保存。")
            if 'model_reference_error' in summary:
                self.model_console.predictions.setRowCount(0)
                self.model_console.notice.setText('模型参考未更新：'+summary['model_reference_error'])
                self.status_label.setText(self.status_label.text()+' 模型参考未更新：'+summary['model_reference_error'])
        self.submit(lambda progress:Engine(self.project,self.store).run(progress),finished,operation=True,
                    title='更新关注证券及模型参考',cancellable=True)

    def check_source_version(self):
        from dayline_research.desktop.freshness import inspect_project
        from dayline_research.desktop.store import atomic_text
        try:
            result=inspect_project(self.project,self.store.watches())
            message = result['message']
            if self.embedded:
                message = message.replace('启动时尝试官方单日增量','可点「检查及补日线」')
            self.source_version_label.setText(message)
            self.source_version_label.setToolTip(json.dumps(result,ensure_ascii=False,indent=2))
            atomic_text(self.store.root/'source_version.json',json.dumps(result,ensure_ascii=False,indent=2))
            return result
        except (ValueError,OSError,KeyError,IndexError) as exc:
            self.source_version_label.setText('行情日期检查失败：'+str(exc))
            return None

    def startup_check(self,*,download=False):
        if self.closing:return
        result=self.check_source_version()
        if not result or not result['download_due']:
            self.auto_check()
            return
        if not download and (self.embedded or not self.auto_box.isChecked()):
            self.source_version_label.setText(f"{result['message'].split('；已过15:45',1)[0]}；可点「检查及补日线」")
            return
        if self.busy:
            self.source_version_label.setText(result['message']+'；分析任务进行中，本次未并发下载')
            return
        from dayline_research.desktop.source_update import update_source
        watches=self.store.watches()
        self.busy=True
        self.update_button.setEnabled(False)
        self.source_version_label.setText('启动检查发现缺日线，后台下载官方单日增量……')
        def finished(summary):
            self.busy=False
            self.update_button.setEnabled(True)
            self.check_source_version()
            text=summary['message']+'；'+self.source_version_label.text()
            if summary['issues']:text+=f"；{len(summary['issues'])}项待核对，详见 source_download.json"
            self.source_version_label.setText(text)
            self.auto_check()
        self.submit(lambda progress:update_source(self.project,watches,self.store.root,progress),finished,operation=True,
                    title='补通达信盘后日线',cancellable=True)

    def auto_check(self):
        if self.closing or not self.auto_box.isChecked() or self.busy or self.jobs or not self.store.watches():return
        from dayline_research.desktop.paths import market_paths
        from datetime import timezone,timedelta
        try:source,directories=market_paths(self.project)
        except (ValueError,OSError,KeyError) as exc:
            self.status_label.setText('请检查行情目录配置：'+str(exc));return
        paths=[directories['sh']/'sh000001.day',directories['sz']/'sz399001.day',source/'T0002/hq_cache/gbbq']
        for watch in self.store.watches():paths.append(directories[watch['id'][:2]]/f"{watch['id'].replace('.','')}.day")
        now=datetime.now(timezone(timedelta(hours=8)))
        signature=[str(now.date()),'close' if (now.hour,now.minute)>=(15,45) else 'preclose']
        signature.extend(f'{p}:{p.stat().st_mtime_ns}:{p.stat().st_size}' if p.exists() else f'{p}:missing' for p in paths)
        if signature==self.store.setting('last_auto_signature'):return
        self.store.set_setting('last_auto_signature',signature)
        self.update_all()

    def load_trades(self):
        rows=self.store.trades(self.current) if self.current else []
        self.trade_table.setRowCount(len(rows))
        for i,r in enumerate(rows):
            values=[r['day'],'买入' if r['side']=='buy' else '卖出',r['quantity'],r['price'],r['fees'],r['note'],r['id']]
            for j,v in enumerate(values):self.trade_table.setItem(i,j,QTableWidgetItem(str(v)))

    def selected_trade(self):
        row=self.trade_table.currentRow()
        if row<0:return None
        ident=int(self.trade_table.item(row,6).text())
        return next((r for r in self.store.trades(self.current) if r['id']==ident),None)

    def commit_trades(self,rows,action):
        latest=self.cache.get(self.current)
        if not latest:raise ValueError('请先更新分析，取得有效行情和市场日历')
        p=latest['payload']
        position(rows,p['calendar'],p['data_date'],p['close'])
        ids=self.store.save_trades(self.current,rows,action)
        self.store.set_setting('reconciled:'+self.current,'')
        for ident in ids:
            record=next(r for r in self.store.trades(self.current) if r['id']==ident)
            if record['side']=='buy':self.store.attach_plan(ident,self.current)
        self.load_trades()
        self.display(self.displayed_report)
        self.status_label.setText('记账已保存；误填可修改、删除或撤销。技术报告未被改写。')
        backup=self.store.root/'backups'/f'{datetime.now():%Y%m%d_%H%M%S_%f}_记账备份.zip'
        self.submit(lambda _:str(self.store.backup(backup)),lambda _:None,title='持仓记录备份')

    def edit_trade(self,edit=False):
        if not self.current:return
        old=self.selected_trade() if edit else None
        if edit and old is None:return
        dialog=TradeDialog(self,old)
        if dialog.exec()!=QDialog.DialogCode.Accepted:return
        rows=self.store.trades(self.current)
        new=dialog.values()
        if old:new['id']=old['id'];rows=[new if r['id']==old['id'] else r for r in rows]
        else:rows.append(new)
        try:self.commit_trades(rows,'edit' if edit else 'add')
        except ValueError as exc:QMessageBox.information(self,'记录未保存',str(exc))

    def delete_trade(self):
        old=self.selected_trade()
        if old is None:return
        try:self.commit_trades([r for r in self.store.trades(self.current) if r['id']!=old['id']],'delete')
        except ValueError as exc:QMessageBox.information(self,'不能删除这笔记录',str(exc)+'；请先修正依赖它的后续卖出记录。')

    def clear_trades(self):
        if self.current:
            try:self.commit_trades([],'clear')
            except ValueError as exc:QMessageBox.information(self,'未清除',str(exc))

    def undo_trades(self):
        if self.current:
            self.store.undo_trades(self.current)
            self.load_trades()
            self.display(self.displayed_report)

    def reconcile_position(self):
        report=self.cache.get(self.current)
        if not report:return
        self.store.set_setting('reconciled:'+self.current,report['data_date'])
        self.display(self.displayed_report)
        self.status_label.setText('已记录人工核对；不会自动修改输入的成本或数量，旧方案仍保留。')

    def renew_plan(self):
        if not self.current:return
        buys=[r for r in self.store.trades(self.current) if r['side']=='buy']
        latest=self.cache.get(self.current)
        if not buys or not latest:return
        with self.store.connect() as c:
            payload={'basis':'用户另存的当前参考（旧版保留）','data_date':latest['data_date'],'levels':latest['payload']['levels'],'rating':latest['payload']['rating']}
            from dayline_research.desktop.store import now_iso
            c.execute('INSERT INTO plans(trade_id,instrument,report_id,created_at,payload) VALUES (?,?,?,?,?)',(buys[-1]['id'],self.current,latest['id'],now_iso(),json.dumps(payload,ensure_ascii=False)))
        self.display(self.displayed_report)
        self.status_label.setText('另存了参考方案；旧版与已触及记录继续保留。')

    def archive(self):
        if not self.current:return
        self.store.archive(self.current)
        self.current=None
        self.refresh_watches()

    def recover_watch(self):
        archived=self.store.watches(True)
        if not archived:return
        labels=[f"{w['name']} {w['code']}" for w in archived]
        label,ok=QInputDialog.getItem(self,'恢复关注','历史报告和记账一直保留：',labels,0,False)
        if ok:
            w=archived[labels.index(label)]
            self.store.add(w['id'],w['code'],w['name'],w['kind'])
            self.current=w['id']
            self.refresh_watches()

    def maintenance_tab_changed(self,index):
        page=self.tabs.widget(index)
        self.notice.setVisible(page is not self.model_console)
        self.date_label.setVisible(page is not self.model_console)
        if page is self.review_page:self.review_page.refresh()
        elif page is self.backup_page:self.backup_page.refresh_status()
        elif page is self.model_console:self.model_console.refresh_status()

    def backup(self):
        self.tabs.setCurrentWidget(self.backup_page)
        self.backup_page.create()

    def restore(self):
        self.tabs.setCurrentWidget(self.backup_page)
        self.backup_page.choose_archive()

    def maintenance_restored(self):
        self.generation+=1
        self.cache.clear();self.history_cache.clear()
        self.watch_meta=self.store.setting('watch_metadata',{})
        self.note_drafts=self.store.setting('note_drafts',{})
        self.note_context=None;self.compare_signature=None
        self.review_page.events=[];self.review_page.selected=None
        self.review_page.table.setRowCount(0);self.review_page.details.clear()
        self.warm_cache()
        self.status_label.setText('已恢复桌面记录；恢复前数据另有备份，实验与模型未替换。')

    def open_data(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.root)))

    def open_current_report(self):
        report=getattr(self,'displayed_report',None)
        if not report:return
        name=f"{report['data_date']}_{report['version']}_{report['input_hash'][:12]}.md"
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.root/'reports'/report['instrument']/name)))

    def closeEvent(self,event):
        if self.jobs:
            if not self.closing:
                tasks='\n'.join(f'{name} · {detail} · 已用 {int(time.monotonic()-started)} 秒'
                                for name,detail,started,_ in self.background_tasks())
                if QMessageBox.question(self,'关闭日线研究台',tasks+'\n\n取消可停止的任务，其余任务收尾后自动关闭？') == QMessageBox.StandardButton.Yes:
                    self.closing=True
                    self.cancel_background()
                    self.status_label.setText('正在收尾，任务结束后自动关闭。')
            event.ignore()
            return
        self.save_window_state()
        super().closeEvent(event)

    def save_window_state(self):
        self.closing=True
        if not self.embedded:self.store.set_setting('geometry',[self.width(),self.height()])
        self.store.set_setting('note_drafts',self.note_drafts)
