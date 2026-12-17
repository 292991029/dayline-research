"""Compact Qt views over the joint ledger and optional local closing observations."""
from PySide6.QtCore import Qt, QPointF
from PySide6.QtGui import QColor, QPainter, QPen, QPainterPath, QLinearGradient, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDoubleSpinBox, QFileDialog, QFrame,
    QHeaderView, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget, QSizePolicy,
)
from . import observation as obs
from .evening_inputs import import_records
from .store import clock, CHINA

STYLE = """
QWidget#daylineShell, QWidget#daylinePage, QStackedWidget#daylineStack, QScrollArea#daylineScroll {background:#f1f5f5;}
QFrame#daylineHeader { background:#102e32; }
QLabel#daylineTitle { color:#f5fffc; font: 700 26px 'Segoe UI'; }
QLabel#daylineSubtitle { color:#93b4b4; font-size:12px; padding:5px 7px; }
QPushButton[daylineNav="true"] { color:#d6e6e6; padding:12px 13px; font-size:14px; border-radius:7px; }
QPushButton[daylineNav="true"]:checked {background:#235156; border:1px solid #306063; color:#a1f3dc;}
QPushButton[daylineNav="true"]:hover {background:#21454a;}
QFrame#daylineActivity, QFrame#daylineCard, QFrame#daylineSection {
    background:#ffffff; border:1px solid #dce6e7; border-radius:12px;
}
QFrame#daylineActivity[active="true"] {background:#ddf2ee; border-color:#addad2;}
QLabel#daylineHeading {font-size:26px; color:#102f34; font-weight:700;}
QLabel#daylineSectionTitle {font-size:17px; color:#11353c; font-weight:700;}
QLabel#daylineCardValue {font-size:14px; color:#173e40;}
QLabel#daylineCardTitle {font-size:13px; color:#067968;}
QLabel#daylineActivityText, QLabel#daylineCardText, QLabel#ledgerCaption, QLabel#muted {
    font-size:13px; color:#587179;
}
QLabel#warning { color:#925118; background:#fff3dc; border-radius:6px; padding:8px 11px; font-size:13px;}
QLabel#metric {font: 650 23px 'Segoe UI'; color:#123b40;}
QLabel#numeric {font: 650 15px 'Segoe UI'; color:#076d64;}
QLabel#brand {font: 650 12px 'Segoe UI'; color:#88decd; padding-left:7px;}
QLabel#secondary {font-size:13px; color:#31545b;}
QLabel#counter {color:#007260; background:#e5f6f2; padding:5px 9px; border-radius:6px; font-size:12px;}
QPushButton[daylineLink="true"] {background:#f2f8f7; color:#11675e; border:1px solid #d7e9e7; padding:7px 11px;}
QPushButton[daylineLink="true"]:hover {background:#e1f1ee;}
QPushButton[daylinePrimary="true"] {background:#007569; border-color:#007569; padding:8px 14px; color:white;}
QPushButton[daylinePrimary="true"]:hover {background:#006057;}
QPushButton[daylinePrimary="true"]:disabled, QPushButton[daylineLink="true"]:disabled {background:#eff3f3; border-color:#e4eaea; color:#839397;}
QComboBox#ledgerAccount, QComboBox#deskInput, QDoubleSpinBox#deskInput {
    color:#153b40; background:#fff; border:1px solid #ccdcdc; border-radius:6px; padding:7px;
}
QTableWidget#ledgerTable {background:white; color:#163b40; font-size:13px; selection-background-color:#ddf3ef; selection-color:#075953;}
QTableWidget#ledgerTable QHeaderView::section {background:#f1f6f6; color:#536e76; padding:8px 4px; border:none; font-size:12px;}
QTableWidget#ledgerTable::item {padding:3px 2px;}
QTabWidget#deskTabs::pane {background:white; border:0; border-top:1px solid #dde9e9;}
QTabWidget#deskTabs QTabBar::tab {padding:11px 14px; background:white; color:#527077; border-bottom:2px solid transparent; font-size:14px;}
QTabWidget#deskTabs QTabBar::tab:selected {color:#006f63; border-bottom:2px solid #008775; font-weight:bold;}
QTabWidget#deskTabs QTabBar::tab:hover {background:#f1f8f7;}
"""


def nav_icon(name):
    paths = {
        '今日': ('M3 3H9V9H3Z M13 3H19V9H13Z M3 13H9V19H3Z M13 13H19V19H13Z'),
        '组合': 'M10 3V12H19C19 22 2 23 2 12C2 7 5 3 10 3Z M13 2V9H20C20 5 17 2 13 2Z',
        '持仓': 'M3 6H19V19H3Z M7 6V3H15V6 M3 11H19 M10 10V13H12V10',
        '训练': 'M3 3H9L11 5L13 3H19V18H13L11 20L9 18H3Z M11 5V19',
        '技术详情': 'M3 17L8 10L12 14L19 5 M13 5H19V11',
        '宏观详情': 'M2 11C2 -1 20 -1 20 11C20 23 2 23 2 11Z M2 11H20 M11 2C5 7 5 15 11 20C17 15 17 7 11 2',
        '联合详情': 'M9 7L12 4C17 -1 23 6 18 10L14 14 M13 15L10 18C5 23 -1 16 4 12L8 8 M7 15L15 7',
    }
    from PySide6.QtSvg import QSvgRenderer
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 22 22">'
           f'<path d="{paths[name]}" stroke="#b6ded9" stroke-width="1.65" '
           'stroke-linejoin="round" stroke-linecap="round" fill="none"/></svg>')
    pix = QPixmap(40,40)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(pix)


def text(value='', style='muted', wrap=False):
    w = QLabel(value)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setObjectName(style)
    w.setWordWrap(wrap)
    return w


def action(title, callback, primary=False):
    w = QPushButton(title)
    w.setProperty('daylinePrimary' if primary else 'daylineLink', True)
    w.clicked.connect(callback)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    return w


def money(number):
    return '—' if number is None else f'{number:,.2f}'


def pct(number):
    return '—' if number is None else f'{number:.2%}'


def rank_change(previous, code, rank):
    if not previous:
        return '—'
    if code not in previous:
        return '新进'
    delta = previous.index(code)+1-rank
    return ('↑' if delta>0 else '↓')+str(abs(delta)) if delta else '持平'


class Trend(QWidget):
    """Actual adjusted close paths, same base and axis. No synthetic placeholders."""
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(146)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.series = []
        self.dates = []
        self.setMouseTracking(True)
        self.hover = None

    def load(self, book):
        self.dates = book.get('dates', [])
        self.series = []
        for k, name, color in ((obs.BENCH,'红利低波 512890','#087d70'),(obs.BROAD,'沪深300 510300','#667bb9')):
            if k in book.get('quotes',{}):
                line = [0.]
                for v in book['quotes'][k]['ret']:
                    line.append((1+line[-1])*(1+v)-1)
                self.series.append((name,color,line))
        self.update()

    def mouseMoveEvent(self, event):
        last = len(self.dates) - 1
        if last <= 0:
            self.hover = None
            return
        self.hover = max(0, min(last, round((event.position().x() - 8) * last / max(1, self.width() - 68))))
        self.setToolTip(self.dates[self.hover])
        self.update()

    def leaveEvent(self, event):
        self.hover = None
        self.setToolTip('')
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont('Microsoft YaHei UI')
        font.setPixelSize(12)
        p.setFont(font)
        p.setPen(QColor('#587179'))
        last = len(self.dates) - 1
        if not self.series or last <= 0 or any(len(ys) <= last for _, _, ys in self.series):
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, '等待完整的基准行情')
            p.end()
            return
        w, h = self.width() - 68, self.height() - 62
        bound = max(.01, max(abs(v) for _, _, ys in self.series for v in ys) * 1.08)
        x = lambda i: 8 + i * w / last
        y = lambda v: 33 + h * (1 - v / bound) / 2
        index = min(self.hover, last) if self.hover is not None else last
        for v in (bound, 0, -bound):
            p.setPen(QPen(QColor('#dae5e7' if v == 0 else '#edf2f3'), 1))
            p.drawLine(QPointF(8, y(v)), QPointF(w + 8, y(v)))
            p.setPen(QColor('#6b8187'))
            p.drawText(QPointF(w + 14, y(v) + 4), f'{v:.1%}')
        ticks = sorted({round(last * k / 4) for k in range(5)})
        for i in ticks:
            p.drawText(QPointF(max(0, x(i) - 17), self.height() - 5), self.dates[i][5:])
        if self.hover is not None:
            p.setPen(QPen(QColor('#a1b7b7'), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x(index), 29), QPointF(x(index), h + 35))
        for j, (name, color, ys) in enumerate(self.series):
            pen = QColor(color)
            start = j * max(170, min(215, self.width() // 2))
            p.setPen(pen)
            p.drawText(QPointF(start, 16), f'●  {name}   {ys[index]:+.2%}')
            path = QPainterPath(QPointF(x(0), y(0)))
            for i, v in enumerate(ys[1:], 1):
                path.lineTo(x(i), y(v))
            if not j:
                fill = QPainterPath(path)
                fill.lineTo(x(last), y(-bound))
                fill.lineTo(x(0), y(-bound))
                grad = QLinearGradient(0, 33, 0, h + 33)
                grad.setColorAt(0, QColor(9, 150, 128, 42))
                grad.setColorAt(1, QColor(9, 150, 128, 0))
                p.fillPath(fill, grad)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(pen, 2 if j == 0 else 1.6))
            p.drawPath(path)
            p.setBrush(pen)
            p.drawEllipse(QPointF(x(index), y(ys[index])), 2.7, 2.7)
        p.end()


def table(headers):
    w = QTableWidget(0,len(headers))
    w.setObjectName('ledgerTable')
    w.setHorizontalHeaderLabels(headers)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    w.horizontalHeader().setMinimumSectionSize(68)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(38)
    w.setShowGrid(False)
    w.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    w.setMinimumHeight(294)
    w.setFrameShape(QFrame.Shape.NoFrame)
    return w


def fill(w, rows):
    w.setRowCount(len(rows))
    for i,row in enumerate(rows):
        for j,v in enumerate(row):
            s = '—' if v is None else str(v)
            item = QTableWidgetItem(s)
            item.setToolTip(s)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if j==0:
                item.setForeground(QColor('#086c61'))
            w.setItem(i,j,item)


class PortfolioDesk(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.store = host.joint.store
        self.book = {}
        self.seal = {}
        self.records = []
        self.events = {}
        self.history = obs.historical_comparisons(host.joint.project)
        self.setObjectName('daylinePage')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName('daylineScroll')
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        outer.addWidget(self.scroll, 1)
        content = QWidget()
        content.setObjectName('daylinePage')
        self.scroll.setWidget(content)
        page = QVBoxLayout(content)
        page.setContentsMargins(0, 7, 8, 12)
        page.setSpacing(14)
        top = QHBoxLayout()
        top.addWidget(text('组合观察','daylineHeading'))
        self.account = action('', lambda: host.navigate('持仓'))
        top.addWidget(self.account)
        top.addStretch()
        top.addWidget(action('刷新行情',host.scan))
        self.save = action('登记今日观察',self.freeze,True)
        self.save.setToolTip('仅登记当日收盘的第九轮信号篮子与同日可用对照，不记录此页的资金或成交。')
        top.addWidget(self.save)
        page.addLayout(top)
        self.status = text('', 'warning', True)
        page.addWidget(self.status)
        self.conditions,box = host.panel('测算条件')
        page.addWidget(self.conditions)
        controls = QHBoxLayout()
        self.tier = QComboBox()
        self.tier.addItems(['3 万 · ETF','30 万 · 两批','300 万 · 四批'])
        self.tier.setCurrentIndex(1)
        self.capital = QDoubleSpinBox()
        self.capital.setRange(1,999999999)
        self.capital.setValue(300000)
        self.cash = QDoubleSpinBox()
        self.cash.setRange(-1,999999999)
        self.cash.setSpecialValueText('未填写')
        self.cash.setValue(-1)
        self.stress = QComboBox()
        self.stress.addItems(['10 bp','30 bp','50 bp'])
        for name,w in [('资金档',self.tier),('总预算（元）',self.capital),('可用现金（元）',self.cash),('滑点',self.stress)]:
            w.setObjectName('deskInput')
            if isinstance(w,QDoubleSpinBox):
                w.setGroupSeparatorShown(True)
                w.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
                w.setKeyboardTracking(False)
            cell = QVBoxLayout()
            cell.addWidget(text(name))
            cell.addWidget(w)
            controls.addLayout(cell,1)
        box.addLayout(controls)
        self.summary = text('', 'daylineCardValue', True)
        box.addWidget(self.summary)
        self.reference = text('', 'muted', True)
        box.addWidget(self.reference)
        wrap = QFrame()
        wrap.setObjectName('daylineCard')
        body = QVBoxLayout(wrap)
        body.setContentsMargins(12,5,12,12)
        page.addWidget(wrap,1)
        self.tabs = QTabWidget()
        self.tabs.setObjectName('deskTabs')
        body.addWidget(self.tabs)
        self.grids, self.notes = [], []
        for title,headers in (
            ('调仓测算','证券 目标权重 持有 目标股数 本批差额 税费估算 滑点估算 说明'),
            ('选股观察','排名 证券 简称 行业 股息率 下行波动 换手60 名次变化'),
            ('持仓风险','证券 简称 已登记市值 仓内占比 风险贡献 退出天数 复核'),
            ('事件复核','证券 简称 来源 证据日期 核验情况'),
            ('成交对照','成交日 证券 方向 股数 成交价 当日开盘 偏差bp 实付税费'),
            ('前向记录','信号日 已过交易日 观察篮子 512890 H20原组 相对ETF'),
        ):
            panel = QWidget()
            tab = QVBoxLayout(panel)
            tab.setContentsMargins(5,11,5,3)
            note = text('', 'secondary', True)
            self.notes.append(note)
            tab.addWidget(note)
            grid = table(headers.split())
            self.grids.append(grid)
            tab.addWidget(grid,1)
            self.tabs.addTab(panel,title)
            if title=='成交对照':
                tab.addWidget(action('导入成交 CSV',self.import_trades),0,Qt.AlignmentFlag.AlignLeft)
            elif title=='事件复核':
                tab.addWidget(action('打开宏观详情',lambda: host.navigate('宏观详情')),0,Qt.AlignmentFlag.AlignLeft)
            elif title=='前向记录':
                tab.addWidget(action('查看 H20 批次与模拟账户',host.daily),0,Qt.AlignmentFlag.AlignLeft)
        self.grids[3].horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for j in range(4):
            self.grids[3].horizontalHeader().setSectionResizeMode(j, QHeaderView.ResizeMode.ResizeToContents)
        self.tier.currentIndexChanged.connect(self.change_tier)
        self.stress.currentIndexChanged.connect(self.render)
        self.cash.valueChanged.connect(self.render)
        self.capital.valueChanged.connect(self.render)
        self.tabs.currentChanged.connect(self.render)
        self.save.setEnabled(False)
        self.current_account = ''

    def change_tier(self, i):
        self.capital.setValue((30000,300000,3000000)[i])
        self.host.sync(force=True)

    def freeze(self):
        try:
            obs.freeze(self.store,self.book,obs.last_seal(self.store))
            self.host.sync(force=True)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self,'无法登记',str(exc))

    def import_trades(self):
        account = self.host.portfolio.account.currentText().strip()
        if not account:
            QMessageBox.warning(self,'导入成交','请先在持仓页选择账户')
            return
        path,_ = QFileDialog.getOpenFileName(self,'选择成交明细',filter='CSV (*.csv)')
        if not path:
            return
        try:
            preview = import_records(self.store,path,account,None,commit=False,executions=True)
            sample = '\n'.join(f"{r['execution_date']}  {r['security']}  {r['side']}  {r['quantity']} 股  {r['price']} 元"
                               for r in preview['rows'])
            if QMessageBox.question(self,'核对成交',f"{account}  ·  {preview['count']} 笔，展示前 5 笔\n{sample}\n仅记录成交，不改变持仓。确认导入？") != QMessageBox.StandardButton.Yes:
                return
            import_records(self.store,path,account,None,commit=True,executions=True,expected_id=preview['id'])
            self.host.scan()
            self.render()
        except (ValueError,OSError) as exc:
            QMessageBox.warning(self,'无法导入',str(exc))

    def render(self,*_):
        panel = self.host.portfolio
        account = panel.account.currentText().strip()
        if self.current_account != account:
            self.current_account = account
            self.cash.blockSignals(True)
            self.cash.setValue(-1)
            self.cash.blockSignals(False)
        self.account.setText((account or '选择账户')[:16]+'  ›')
        pos = {r['security']:r for r in panel.positions}
        b = self.book
        tab = self.tabs.currentIndex()
        self.conditions.setVisible(tab==0)
        rows = []
        self.status.setText(self.host.notice.text())
        self.reference.hide()
        if not b and tab != 4:
            self.save.setEnabled(False)
            self.summary.setText('等待本地行情。测算不会修改持仓。')
            for grid in self.grids:
                grid.setRowCount(0)
            for note in self.notes:
                note.clear()
            return
        if not b:
            b = dict(quotes={},dates=[],day='',issues={},ordered=[])
        now = clock().astimezone(CHINA)
        done = any(r['day']==b['day'] for r in self.records)
        self.save.setText('已登记今日观察' if done and b['day']==now.date().isoformat() else '登记今日观察')
        self.save.setEnabled(not done and b['day']==now.date().isoformat() and now.time()>=obs.NUMERIC_START
                             and len(b['ordered'])>=20 and obs.BENCH in b['quotes'])
        q = b['quotes']
        batches = (1,2,4)[self.tier.currentIndex()]
        bp = (10,30,50)[self.stress.currentIndex()]
        cap = self.capital.value()
        self.cash.setEnabled(bool(pos))
        cash = self.cash.value() if self.cash.value() >= 0 else None
        plan, left = obs.plan(b, pos, cap, batches, bp, cash, panel.snapshot_date) if tab in (0, 2) else ([], None)
        if tab == 0:
            fees, slip = (sum(r[k] for r in plan) for k in ('fees', 'slip'))
            self.summary.setText(
                f"本批估算  ·  税费 {money(fees)} 元    滑点 {money(slip)} 元    买入后余款 {money(left)} 元    "
                f"受限 {sum(not r['change'] and r['reason'] != '维持' for r in plan)} 项"
                if plan else '可用样本不足，暂停生成目标组合。'
            )
            scenario = (30000,300000,3000000)[self.tier.currentIndex()]
            result = self.history.get((scenario,bp))
            if result and cap == scenario:
                annual,dd,closed,paths = result
                label = ('512890','TR2','TR4')[self.tier.currentIndex()]
                self.reference.setText(f'第九轮原实验 · {label} / {bp} bp    费后年化中位 {annual:.2f}%    '
                                       f'回撤中位 {dd:.2f}%    清算 {closed}/{paths}    仅作历史对照')
                self.reference.show()
        prior = next((r['ranks'] for r in reversed(self.records) if r['day']<b['day']),[])
        if tab==0:
            note = ('仅按已登记持仓，未预支卖款。' if pos else '空仓情景，使用总预算。')
            if pos and batches>1:
                note += '本批双向合计限预算 20%。'
            note += (f'收盘价测算首批差额，容量代理为近 20 日均额的 {0.02 if cap>=3000000 else 0.05}%。'
                     '不做撮合，未计红利税，次日开盘状态待核。')
            rows = [(q.get(r['code'],{}).get('name') or r['code'],pct(r['weight']),r['held'],r['target'],f"{r['change']:+,}" if r['change'] else '—',
                     money(r['fees']),money(r['slip']),r['reason']) for r in plan]
        elif tab==1:
            note = (f"第九轮观察版 · 固定 3,000 股，{b['eligible']:,} 只可比较。股息、下行低波、低换手分别占 35%、35%、30%。"
                    '显示前 20 及 10 只候补，变化对照上次登记。')
            if not b['ordered']:
                note += ' 有效覆盖不足或缺少合格样本。'
            rows = [(i,k,q[k]['name'],q[k]['sector'],pct(q[k]['dy']),pct(q[k]['down']),pct(q[k]['turn']),
                     rank_change(prior,k,i)) for i,k in enumerate(b['ordered'][:30],1)]
        elif tab==2:
            aligned = panel.snapshot_date == b['day']
            risk,total,top,corr = obs.exposure(b,pos) if aligned else ({},None,None,None)
            days = {r['code']:r['days'] for r in plan}
            note = (f"最大行业 · {top[0]} {pct(top[1])}    60 日平均相关性 {f'{corr:.2f}' if corr is not None else '—'}。"
                    f"风险贡献按当前权重和历史协方差计算，退出天数按日均额的 {0.02 if cap>=3000000 else 0.05}% 估算下限。" if top else
                    '持仓定价不完整，暂停计算组合指标。' if pos else '在持仓页登记或导入持仓后显示行业集中度与风险贡献。')
            for k in pos:
                a = risk.get(k,{})
                rows.append((k,q.get(k,{}).get('name'),money(a.get('value')),pct(a.get('weight')),
                             pct(a.get('contribution')),days.get(k) if aligned else None,b['issues'].get(k,'待核' if k not in q else q[k]['sector'])))
        elif tab==3:
            note = '联合台单季业绩与宏观库重点事件。日期为封口日，悬停查看完整标题与生效日期。'
            if self.events is None:
                note += ' 宏观库读取失败，事件覆盖未知。'
            events = {r['security']:r['event'] for r in self.seal.get('references',[])}
            for k in dict.fromkeys([*pos,*([obs.BENCH] if batches==1 else b['ordered'][:10])]):
                ev = events.get(k)
                day = self.seal.get('session') if ev else None
                status = '缺少证据' if not ev else ev.get('reason') or '待核'
                if ev and ev.get('status')=='active':
                    status = '优先复核 · '+status
                if day and day!=now.date().isoformat():
                    status = '过期待核 · '+status
                items = (self.events or {}).get(k,[])
                rows.append((k,q.get(k,{}).get('name'),'持仓' if k in pos else '观察',day,
                             '  /  '.join([*items,status])))
        elif tab==4:
            trades,bad = obs.executions(self.store,account)
            for r in trades:
                ref,diff = obs.shortfall(b,r)
                rows.append((r['execution_date'],r['security'],'买入' if r['side']=='buy' else '卖出',
                             r['quantity'],r['price'],ref,f'{diff:+.1f}' if diff is not None else None,r['fees']))
            matched = [(float(r['price'])*r['quantity'],obs.shortfall(b,r)[1]) for r in trades]
            matched = [(amount,d) for amount,d in matched if d is not None]
            avg = sum(a*d for a,d in matched)/sum(a for a,_ in matched) if matched else None
            avg_text = '—' if avg is None else f'{avg:+.1f} bp'
            note = (f'已匹配开盘价 {len(matched)} / {len(trades)} 笔    按金额加权偏差 {avg_text}    '
                    f'排除 {bad} 个冲突编号。正偏差表示相对开盘多付或少收，成交不回写持仓。')
        else:
            note = '收盘信号的 20 日复权毛收益。登记时一并保存已到期的对照。无同日 H20、缺行情或未保存且超出 60 日窗口时留空。'
            for rec in reversed(self.records):
                n,vals = obs.forward(b,rec)
                a,bench,h = vals or [None]*3
                rows.append((rec['day'],n,pct(a),pct(bench),pct(h),pct(a-bench) if a is not None and bench is not None else None))
            if not rows:
                note += ' 暂无登记。'
        self.notes[tab].setText(note)
        fill(self.grids[tab],rows)
        if tab==0:
            for index,r in enumerate(plan):
                self.grids[0].item(index,0).setToolTip(r['code'])
                self.grids[0].item(index,0).setText(f"{rows[index][0]}\n{r['code']}" if rows[index][0]!=r['code'] else r['code'])
                self.grids[0].setRowHeight(index,48)
                if not r['change'] and r['reason']!='维持':
                    self.grids[0].item(index,7).setForeground(QColor('#975b19'))
