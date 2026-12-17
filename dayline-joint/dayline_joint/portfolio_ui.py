"""Direct entry for the joint desk's dated holdings snapshots."""
import re

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from .evening_inputs import holdings_at, save_manual_holding
from .store import CHINA, clock


class HoldingDialog(QDialog):
    def __init__(self, parent, account, snapshot_date, row=None):
        super().__init__(parent)
        self.setObjectName('holdingEditor')
        self.setWindowTitle('修改持仓' if row else '登记持仓')
        self.setMinimumWidth(420)
        row = row or {}
        form = QFormLayout(self)
        form.setContentsMargins(22, 18, 22, 18)
        form.setVerticalSpacing(11)
        self.account = QLineEdit(account)
        self.account.setMaxLength(80)
        self.day = QDateEdit()
        self.day.setCalendarPopup(True)
        today = QDate.fromString(clock().astimezone(CHINA).date().isoformat(), 'yyyy-MM-dd')
        self.day.setMaximumDate(today)
        self.day.setDisplayFormat('yyyy-MM-dd')
        self.day.setDate(QDate.fromString(snapshot_date, 'yyyy-MM-dd') if row else today)
        market, _, symbol = row.get('security', '').partition('.')
        self.market = QComboBox()
        for name, code in (('选择市场', ''), ('沪市', 'sh'), ('深市', 'sz')):
            self.market.addItem(name, code)
        self.market.setCurrentIndex(self.market.findData(market))
        self.market.setEnabled(not row)
        self.security = QLineEdit(symbol)
        self.security.setPlaceholderText('六位代码，也可粘贴带市场的代码')
        self.security.setMaxLength(16)
        self.security.setReadOnly(bool(row))
        security_field = QWidget()
        security_line = QHBoxLayout(security_field)
        security_line.setContentsMargins(0, 0, 0, 0)
        security_line.addWidget(self.market)
        security_line.addWidget(self.security, 1)
        self.quantity = QLineEdit(str(row.get('quantity', '')))
        self.quantity.setPlaceholderText('数量填 0 可从该日持仓移除')
        self.cost = QLineEdit(str(row.get('average_cost') or ''))
        self.sellable = QLineEdit(str(row['sellable_quantity']) if row.get('sellable_quantity') is not None else '')
        for caption, field in (('账户', self.account), ('持仓日期', self.day), ('市场与证券代码', security_field),
                               ('持有数量', self.quantity), ('平均成本（元，可选）', self.cost),
                               ('当日可卖数量（可选）', self.sellable)):
            form.addRow(caption, field)
        self.feedback = QLabel('')
        self.feedback.setWordWrap(True)
        form.addRow(self.feedback)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText('保存持仓')
        buttons.button(QDialogButtonBox.StandardButton.Save).setProperty('daylinePrimary', True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setProperty('daylineLink', True)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        initial = self.quantity if row else self.security
        initial.setFocus()

    def save(self):
        code = self.security.text().strip().lower()
        if re.fullmatch(r'(sh|sz)\d{6}', code):
            code = f'{code[:2]}.{code[2:]}'
        elif '.' not in code:
            code = f'{self.market.currentData()}.{code}'
        try:
            save_manual_holding(self.parentWidget().store, self.account.text(), self.day.date().toString('yyyy-MM-dd'),
                                code, quantity=self.quantity.text(),
                                average_cost=self.cost.text(), sellable_quantity=self.sellable.text())
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        self.accept()


class PortfolioPanel(QWidget):
    changed = Signal()

    def __init__(self, joint):
        super().__init__()
        self.joint = joint
        self.store = joint.store
        self.snapshots = {}
        self.positions = []
        self.snapshot_date = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        toolbar = QHBoxLayout()
        self.account = QComboBox()
        self.account.setObjectName('ledgerAccount')
        self.account.setEditable(True)
        self.account.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.account.setMinimumWidth(120)
        self.account.lineEdit().setPlaceholderText('账户名称')
        self.account.currentTextChanged.connect(self.display)
        toolbar.addWidget(self.account)
        toolbar.addStretch(1)
        self.edit_button = QPushButton('修改所选')
        self.edit_button.setProperty('daylineLink', True)
        self.edit_button.setEnabled(False)
        self.edit_button.clicked.connect(self.edit)
        toolbar.addWidget(self.edit_button)
        layout.addLayout(toolbar)
        self.caption = QLabel()
        self.caption.setObjectName('ledgerCaption')
        layout.addWidget(self.caption)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName('ledgerTable')
        self.table.setHorizontalHeaderLabels(['证券', '持有数量', '平均成本', '可卖数量'])
        for column in range(self.table.columnCount()):
            direction = Qt.AlignmentFlag.AlignRight if column else Qt.AlignmentFlag.AlignLeft
            self.table.horizontalHeaderItem(column).setTextAlignment(direction | Qt.AlignmentFlag.AlignVCenter)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(135)
        self.table.setMaximumHeight(270)
        self.table.cellDoubleClicked.connect(lambda *_: self.edit())
        self.table.itemSelectionChanged.connect(lambda: self.edit_button.setEnabled(self.table.currentRow() >= 0))
        layout.addWidget(self.table)
        self.empty = QLabel('可直接登记券商当前持仓。已有明细时也可以导入 CSV。')
        self.empty.setWordWrap(True)
        self.empty.setObjectName('ledgerCaption')
        layout.addWidget(self.empty)
        self.account.setEditText('我的账户')
        self.refresh()

    def refresh(self):
        latest = holdings_at(self.store)
        if latest == self.snapshots:
            if not self.caption.text():
                self.display()
            return
        preferred = self.account.currentText().strip()
        first_load = not self.snapshots
        self.snapshots = latest
        self.account.blockSignals(True)
        self.account.clear()
        self.account.addItems(sorted(latest))
        self.account.setEditText(next(iter(latest)) if first_load and latest and preferred == '我的账户' else preferred)
        self.account.blockSignals(False)
        self.display()

    def display(self, *_):
        snapshot = self.snapshots.get(self.account.currentText().strip(), ('', {}))[1]
        self.snapshot_date = snapshot.get('position_as_of', '')
        self.positions = [row for row in snapshot.get('positions', []) if row['quantity']]
        caption = f'{self.snapshot_date}  ·  {len(self.positions)} 只证券' if self.snapshot_date else '暂无持仓记录'
        self.caption.setText(caption)
        self.empty.setVisible(not self.positions)
        self.table.setVisible(bool(self.positions))
        self.table.setRowCount(len(self.positions))
        self.edit_button.setEnabled(self.table.currentRow() >= 0 and bool(self.positions))
        for index, row in enumerate(self.positions):
            cost = row['average_cost']
            sellable = row['sellable_quantity']
            values = (row['security'], f"{row['quantity']:,}", str(cost) if cost is not None else '—',
                      f'{sellable:,}' if sellable is not None else '—')
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(index, column, item)

    def record(self, *, row=None):
        dialog = HoldingDialog(self, self.account.currentText().strip() or '我的账户', self.snapshot_date, row)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh()
            self.account.setEditText(dialog.account.text().strip())
            self.display()
            self.changed.emit()

    def edit(self):
        index = self.table.currentRow()
        if 0 <= index < len(self.positions):
            self.record(row=self.positions[index])
