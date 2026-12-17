"""Display the verified offline research index within the existing desktop."""
import hashlib
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette, QTextBlockFormat, QTextCursor
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton,
                               QSplitter, QTextBrowser, QVBoxLayout, QWidget)
from . import training_index


def plain(text='', style=''):
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setText(text)
    if style:
        label.setStyleSheet(style)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class LocalReport(QTextBrowser):
    def loadResource(self, kind, url):
        # Render only the verified Markdown text, never fetch embedded assets.
        return None

    def show_markdown(self, text):
        self.setMarkdown(text)
        cursor = QTextCursor(self.document())
        cursor.beginEditBlock()
        block = self.document().begin()
        while block.isValid():
            cursor.setPosition(block.position())
            fmt = block.blockFormat()
            fmt.setLineHeight(126, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            if not cursor.currentTable():
                fmt.setBottomMargin(7)
                if fmt.headingLevel():
                    fmt.setTopMargin(12 if block.position() else 0)
            cursor.setBlockFormat(fmt)
            block = block.next()
        cursor.endEditBlock()
        self.moveCursor(QTextCursor.MoveOperation.Start)
        self.verticalScrollBar().setValue(0)


class OfflineReview(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.host = window
        self.setWindowTitle('离线研究记录')
        self.resize(1100, 730)
        self.setMinimumSize(780, 520)
        self.setStyleSheet("""
            QDialog {background: #f5f6f1; color: #223d35;}
            QLabel {color: #243e38;}
            QPushButton {border: 1px solid #a8bfb3; color: #235546; border-radius: 4px;
                         background: #ffffff; padding: 6px 12px;}
            QPushButton:hover {background: #e2eee7;}
            QPushButton:disabled {color: #8c9b95;}
        """)
        page = QVBoxLayout(self)
        page.setContentsMargins(20, 16, 20, 16)
        header = QHBoxLayout()
        header.addWidget(plain('离线研究记录', 'font-size: 20px; font-weight: bold;'), 1)
        reload = QPushButton('重新核验')
        reload.clicked.connect(self.refresh)
        header.addWidget(reload)
        page.addLayout(header)
        self.status = plain()
        page.addWidget(self.status)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        sidebar = QVBoxLayout(left)
        sidebar.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索标题、规则或日期')
        self.search.setClearButtonEnabled(True)
        self.search.setStyleSheet('QLineEdit {padding: 7px; background: white; color: #234139;'
                                  'border: 1px solid #c6d8ce; border-radius: 4px;}')
        sidebar.addWidget(self.search)
        self.list = QListWidget()
        self.list.setMinimumWidth(190)
        self.list.setWordWrap(True)
        self.list.setStyleSheet("""
            QListWidget {border: 1px solid #d7e0d9; color: #234139; background: #fcfdfb;}
            QListWidget::item {padding: 10px 7px; border-bottom: 1px solid #e6ede9;}
            QListWidget::item:hover:!selected {background: #ebf3eb;}
            QListWidget::item:selected {background: #145c4b; color: white;}
        """)
        sidebar.addWidget(self.list, 1)
        splitter.addWidget(left)
        right = QWidget()
        box = QVBoxLayout(right)
        box.setContentsMargins(12, 0, 0, 0)
        self.heading = plain('', 'color: #294833; font-size: 17px; font-weight: bold;')
        box.addWidget(self.heading)
        self.dates = plain()
        self.dates.setStyleSheet('background: #e8efdf; color: #294833; padding: 9px;')
        box.addWidget(self.dates)
        self.details = plain()
        box.addWidget(self.details)
        self.report = LocalReport()
        self.report.setOpenLinks(False)
        self.report.setOpenExternalLinks(False)
        self.report.anchorClicked.connect(self.follow_link)
        self.report.setStyleSheet('QTextBrowser {background: #fffefa; color: #222d27; padding: 13px;'
                                  'border: 1px solid #d7e0d9; font-size: 14px;}')
        palette = self.report.palette()
        palette.setColor(QPalette.ColorRole.Link, QColor('#106a5d'))
        self.report.setPalette(palette)
        box.addWidget(self.report, 1)
        self.open = QPushButton('打开结论所在目录')
        self.open.clicked.connect(self.open_folder)
        self.file = plain()
        foot = QHBoxLayout()
        foot.addWidget(self.file, 1)
        foot.addWidget(self.open)
        box.addLayout(foot)
        splitter.addWidget(right)
        splitter.setSizes([230, 820])
        splitter.setChildrenCollapsible(False)
        page.addWidget(splitter, 1)
        self.list.currentRowChanged.connect(self.show_study)
        self.search.textChanged.connect(self.filter_studies)
        self.refresh()

    def refresh(self):
        self.list.clear()
        self.show_study(-1)
        self.records, note = training_index.summary(self.host.project)
        self.status.setText((note or '暂无离线研究索引。') + '  只读查看，不改变正式模型或账户。')
        for i, row in enumerate(self.records):
            tag = row['source'][11:17]
            self.list.addItem(f"{row['as_of']}  第 {row['revision']} 版 · {tag}\n{row['title']}")
            self.list.item(i).setToolTip(row['source'])
        self.filter_studies(self.search.text())

    def filter_studies(self, query):
        terms = query.casefold().split()
        first = -1
        for i, row in enumerate(self.records):
            fields = ('title', 'as_of', 'scope', 'maturity', 'decision', 'id')
            text = ' '.join(row[key] for key in fields).casefold()
            found = all(term in text for term in terms)
            self.list.setRowHidden(i, not found)
            if found and first < 0:
                first = i
        current = self.list.currentRow()
        if current < 0 or self.list.isRowHidden(current):
            self.list.setCurrentRow(first)
        if first < 0 and terms:
            self.heading.setText('没有匹配的研究记录')
        elif first < 0:
            self.heading.clear()

    def show_study(self, i):
        self.open.setEnabled(False)
        for item in (self.report, self.heading, self.dates, self.details, self.file):
            item.clear()
        if i < 0:
            return
        row = self.records[i]
        try:
            file = training_index.local(self.host.project.resolve(), row['report'])
            content = file.read_bytes()
            if hashlib.sha256(content).hexdigest() != row['files'][row['report']]:
                raise ValueError('定稿内容已变化')
            text = content.decode('utf-8-sig')
        except (OSError, ValueError, RuntimeError) as exc:
            self.heading.setText(f'待复核。{exc}')
            return
        self.heading.setText(row['title'])
        labels = ('末个训练信号', '标签到期至', '评分截至')
        clocks = [f'{k}  {row[f]}' for k, f in zip(labels, training_index.DATES) if row[f]]
        self.dates.setText('    '.join(clocks) or f"研究日期  {row['as_of']}    第 {row['revision']} 版    ·    仅供研究复核")
        self.details.setText('\n'.join(row[k] for k in ('scope', 'maturity', 'decision')))
        self.report.show_markdown(text)
        self.file.setText(f"{row['report']}  ·  已核 {len(row['files'])} 份文件")
        self.file.setToolTip('\n'.join(f'{key}   {val}' for key, val in row['files'].items()))
        self.open.setEnabled(True)

    def follow_link(self, url):
        i = self.list.currentRow()
        if i < 0 or not self.open.isEnabled():
            return
        if not url.isRelative() or url.authority() or url.path().startswith(('/', '\\')):
            self.file.setText('离线模式下不打开外部地址。')
            return
        selected = self.records[i]
        try:
            root = self.host.project.resolve()
            origin = training_index.local(root, selected['report'])
            relative = (origin.parent / url.path()).resolve().relative_to(root).as_posix()
            path = training_index.local(root, relative)
            matched = [(j, item) for j, item in enumerate(self.records)
                       if item['source'] == selected['source'] and relative in item['files']]
            if not matched:
                self.file.setText(f'该引用未单独列入本版索引。可在结论目录查看 {path.name}')
                return
            for j, item in matched:
                if item['report'] == relative:
                    if i == j:
                        self.show_study(i)
                    else:
                        if self.list.isRowHidden(j):
                            self.search.clear()
                        self.list.setCurrentRow(j)
                    return
            if training_index.digest(path) != matched[0][1]['files'][relative]:
                raise ValueError('所选证据文件内容已变化')
            if path.suffix.lower() == '.pdf':
                self.file.setText(f'已核 {path.name}')
                self.host.open_local(path)
                return
            self.file.setText(f'已核 {path.name}，正在打开所在目录。')
            self.host.open_local(path.parent)
        except (OSError, ValueError, RuntimeError):
            self.file.setText('该引用超出本地文档目录、已变化或无法读取，请重新核验。')

    def open_folder(self):
        i = self.list.currentRow()
        if i >= 0 and self.open.isEnabled():
            try:
                path = training_index.local(self.host.project.resolve(), self.records[i]['report'])
                self.host.open_local(path.parent)
            except (OSError, ValueError, RuntimeError) as exc:
                self.status.setText(f'目录待复核。{exc}')
