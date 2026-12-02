"""Convenience views over saved reports and explicit user watchlists."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QPushButton,QLineEdit,QComboBox,
    QTableWidget,QTableWidgetItem,QHeaderView,QLabel,QTextBrowser,QPlainTextEdit,QTabWidget,
    QInputDialog,QMessageBox,QFileDialog,QDialog,QFormLayout,QCheckBox,QDialogButtonBox,QSplitter)
from dayline_research.desktop.insights import rating_label,rating_summary,evidence,comparison,parse_codes
from dayline_research.desktop.paths import configure_source,diagnostics
from dayline_research.desktop.service import candidates
from dayline_research.desktop.scrolling import ChartRangeSelector


class SortItem(QTableWidgetItem):
    def __lt__(self,other):
        a,b=self.data(Qt.ItemDataRole.UserRole+1),other.data(Qt.ItemDataRole.UserRole+1)
        if a is not None and b is not None:return a<b
        return self.text()<other.text()


class ResearchWorkspace:
    def build_research_tools(self,side_layout,chart_heading,summary,top):
        self.watch_meta=self.store.setting('watch_metadata',{})
        self.note_context=None
        self.note_drafts=self.store.setting('note_drafts',{})
        self.search=QLineEdit()
        self.search.setPlaceholderText('搜索名称、代码或分组')
        self.search.textChanged.connect(self.filter_watches)
        self.group_filter=QComboBox()
        self.group_filter.addItem('全部分组','')
        self.group_filter.currentIndexChanged.connect(self.filter_watches)
        side_layout.insertWidget(3,self.search)
        side_layout.insertWidget(4,self.group_filter)
        row=QHBoxLayout()
        for label,fn in [('批量添加',self.batch_add),('置顶 / 分组',self.edit_watch_meta)]:
            button=QPushButton(label);button.clicked.connect(fn);row.addWidget(button)
        side_layout.insertLayout(5,row)
        self.chart_range=ChartRangeSelector()
        for label,value in [('近60根',60),('近120根',120),('近250根',250),('全部已存',500)]:self.chart_range.addItem(label,value)
        self.chart_range.setCurrentIndex(1)
        self.chart_range.setToolTip('光标在图表内时滚轮缩放，移出后滚动页面；左键拖动，双击回到近120根；旧报告以已保存数据为限')
        self.chart_range.currentIndexChanged.connect(lambda _:self.chart.set_range(self.chart_range.currentData()) if self.chart_range.currentData() is not None else None)
        self.chart.rangeChanged.connect(self.sync_chart_range)
        self.chart.setToolTip('图表内滚轮缩放 · 移出图表滚动页面 · 按住左键拖动 · 双击回到近120根')
        chart_heading.insertWidget(1,self.chart_range)
        self.evidence_button=QPushButton('评级依据')
        self.evidence_button.clicked.connect(self.show_evidence)
        summary.insertWidget(1,self.evidence_button)
        self.change_label.setMaximumWidth(420)
        self.change_label.setToolTip('在“研究笔记与对比”中可查看逐项变化和历史报告')
        self.overview=QTableWidget(0,9)
        self.overview.setHorizontalHeaderLabels(['证券','分组','趋势状态','20日涨跌','距MA20','行情日期','检查状态','本次变化','异常说明'])
        self.overview.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.overview.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.overview.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column,width in enumerate((175,60,80,85,85,100,85,205,130)):self.overview.setColumnWidth(column,width)
        self.overview.horizontalHeader().setStretchLastSection(True)
        self.overview.cellDoubleClicked.connect(self.open_overview_row)
        self.overview.setToolTip('单击表头排序；双击证券打开分析。日期、异常及变化均来自已保存结果。')
        self.tabs.addTab(self.overview,'关注总览')
        overview_button=QPushButton('关注总览')
        overview_button.clicked.connect(lambda:self.tabs.setCurrentWidget(self.overview))
        top.insertWidget(3,overview_button)
        self.tools_tabs=QTabWidget()
        compare_page=QWidget();layout=QVBoxLayout(compare_page)
        pick=QHBoxLayout()
        self.compare_old=QComboBox();self.compare_new=QComboBox()
        for label,widget in [('较早报告',self.compare_old),('较新报告',self.compare_new)]:pick.addWidget(QLabel(label));pick.addWidget(widget,1)
        compare_button=QPushButton('比较');compare_button.clicked.connect(self.compare_reports);pick.addWidget(compare_button)
        layout.addLayout(pick)
        self.compare_diff=QTextBrowser();self.compare_diff.setMaximumHeight(210);layout.addWidget(self.compare_diff)
        split=QSplitter()
        self.compare_left=QTextBrowser();self.compare_right=QTextBrowser()
        split.addWidget(self.compare_left);split.addWidget(self.compare_right);layout.addWidget(split,1)
        self.tools_tabs.addTab(compare_page,'日期对比')
        notes_page=QWidget();layout=QVBoxLayout(notes_page)
        self.note_label=QLabel('选择有效报告后记录当时想法；保存后以追加方式保留。');layout.addWidget(self.note_label)
        self.note_editor=QPlainTextEdit();self.note_editor.setPlaceholderText('记录判断、观察条件或复盘补充……')
        self.note_editor.setMaximumHeight(130);layout.addWidget(self.note_editor)
        self.note_editor.textChanged.connect(self.remember_note_draft)
        save=QPushButton('保存研究笔记');save.clicked.connect(self.save_research_note);layout.addWidget(save)
        self.notes_browser=QTextBrowser();layout.addWidget(self.notes_browser,1)
        self.tools_tabs.addTab(notes_page,'研究笔记')
        self.tabs.addTab(self.tools_tabs,'研究笔记与对比')
        settings_button=QPushButton('行情目录')
        settings_button.clicked.connect(self.select_source);top.addWidget(settings_button)

    def sync_chart_range(self,count):
        self.chart_range.blockSignals(True)
        self.chart_range.setPlaceholderText(f'已缩放 · {count}根')
        self.chart_range.setCurrentIndex(self.chart_range.findData(count))
        self.chart_range.blockSignals(False)

    def filter_watches(self,*args):
        query=self.search.text().strip().lower()
        group=self.group_filter.currentData() or ''
        for i in range(self.watch_list.count()):
            item=self.watch_list.item(i);w=item.data(Qt.ItemDataRole.UserRole)
            tag=self.watch_meta.get(w['id'],{}).get('group','')
            item.setHidden(bool((query and query not in (w['name']+' '+w['code']+' '+tag).lower()) or (group and tag!=group)))
        for row in range(self.overview.rowCount()):
            item=self.overview.item(row,0);ident=item.data(Qt.ItemDataRole.UserRole)
            tag=self.watch_meta.get(ident,{}).get('group','')
            self.overview.setRowHidden(row,bool((query and query not in (item.text()+' '+tag).lower()) or (group and tag!=group)))

    def refresh_overview(self):
        selected=self.group_filter.currentData()
        groups=sorted({v.get('group','') for v in self.watch_meta.values()}-{''})
        self.group_filter.blockSignals(True);self.group_filter.clear();self.group_filter.addItem('全部分组','')
        for group in groups:self.group_filter.addItem(group,group)
        self.group_filter.setCurrentIndex(max(0,self.group_filter.findData(selected)))
        self.group_filter.blockSignals(False)
        watches=self.store.watches()
        watches.sort(key=lambda w:(not self.watch_meta.get(w['id'],{}).get('pinned',False),w['added_at'],w['id']))
        table=self.overview;section=table.horizontalHeader().sortIndicatorSection();order=table.horizontalHeader().sortIndicatorOrder()
        was_sorting=table.isSortingEnabled();table.setSortingEnabled(False);table.setRowCount(len(watches))
        for row,w in enumerate(watches):
            report=self.cache.get(w['id']);p=report['payload'] if report else None
            meta=self.watch_meta.get(w['id'],{})
            values=[('★ ' if meta.get('pinned') else '')+w['name']+' '+w['code'],meta.get('group',''),
                    rating_label(p['rating']) if p else '尚无报告', f"{p['features']['r20']:+.2%}" if p else '—',
                    f"{p['features']['ma20_gap']:+.2%}" if p else '—',report['data_date'] if report else '—',w['status'],
                    self.brief_change(report) if report else '—','；'.join(p.get('warnings',[])) if p else w['detail']]
            for col,value in enumerate(values):
                item=SortItem(value);item.setToolTip(value if col!=6 else w['detail'])
                if col==0:item.setData(Qt.ItemDataRole.UserRole,w['id'])
                if col in (3,4):item.setData(Qt.ItemDataRole.UserRole+1,p['features']['r20' if col==3 else 'ma20_gap'] if p else float('-inf'))
                table.setItem(row,col,item)
        table.setSortingEnabled(True)
        if was_sorting:table.sortItems(section,order)
        self.filter_watches()

    def previous_report(self,report):
        if not report:return None
        for row in self.history_cache.get(report['instrument'],[]):
            if (row['data_date'],row['id']) < (report['data_date'],report['id']):
                return self.store.report(report['instrument'],row['id'])
        return None

    def brief_change(self,report):
        p=report['payload'];old=self.previous_report(report)
        if not old:return '首次记录'
        a=old['payload']
        if a.get('rating_method')!=p.get('rating_method'):
            return '方法已变更，标签不作趋势升降比较'
        return f"{rating_label(a['rating'])} → {rating_label(p['rating'])}；MA20偏离变化 {(p['features']['ma20_gap']-a['features']['ma20_gap'])*100:+.2f}百分点"

    def open_overview_row(self,row,column):
        ident=self.overview.item(row,0).data(Qt.ItemDataRole.UserRole)
        for i in range(self.watch_list.count()):
            if self.watch_list.item(i).data(Qt.ItemDataRole.UserRole)['id']==ident:
                self.watch_list.setCurrentRow(i);self.tabs.setCurrentIndex(0);break

    def edit_watch_meta(self):
        if not self.current:return
        dialog=QDialog(self);dialog.setWindowTitle('关注分组');form=QFormLayout(dialog)
        meta=self.watch_meta.get(self.current,{})
        pinned=QCheckBox('置顶此证券');pinned.setChecked(meta.get('pinned',False));form.addRow(pinned)
        group=QLineEdit(meta.get('group',''));group.setMaxLength(40);form.addRow('分组',group)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);form.addRow(buttons)
        if dialog.exec()!=QDialog.DialogCode.Accepted:return
        self.watch_meta[self.current]={'pinned':pinned.isChecked(),'group':group.text().strip()}
        self.store.set_setting('watch_metadata',self.watch_meta);self.refresh_watches()

    def choose_candidate(self,matches):
        item=matches[0]
        if len(matches)>1:
            labels=[f"{x['name']}（{x['kind']}）" for x in matches]
            label,ok=QInputDialog.getItem(self,'选择证券名称','请选择：',labels,0,False)
            if not ok:return None
            item=matches[labels.index(label)]
        if item['requires_confirmation'] and QMessageBox.question(self,'核实ETF品种',f"请确认 {item['name']} 确为境内股票ETF，非跨境、债券、黄金或货币产品。")!=QMessageBox.StandardButton.Yes:return None
        return item

    def batch_add(self):
        text,ok=QInputDialog.getMultiLineText(self,'批量添加关注','粘贴六位代码，以换行、空格或逗号分隔：')
        if not ok:return
        try:codes=parse_codes(text)
        except ValueError as exc:QMessageBox.information(self,'代码格式',str(exc));return
        def resolve(progress):
            values=[]
            for code in codes:
                try:values.append((code,candidates(self.project,code),None))
                except Exception as exc:values.append((code,[],str(exc)))
            return values
        def ready(values):
            errors=[];added=0
            for code,matches,error in values:
                if error:errors.append(code+'：'+error);continue
                item=self.choose_candidate(matches)
                if item:
                    self.store.add(item['id'],item['code'],item['name'],item['kind']);added+=1
            self.refresh_watches()
            self.status_label.setText(f'已加入 / 恢复 {added} 项关注；点击“更新全部分析”生成报告。')
            if errors:QMessageBox.information(self,'部分代码未加入','\n'.join(errors))
        self.submit(resolve,ready)

    def show_evidence(self):
        report=getattr(self,'displayed_report',None)
        if not report:return
        p=report['payload'];lines=[rating_summary(p)]
        if p.get('rating_method')=='trend_ma20_ma60_v1':
            lines.extend(f"{name}：{value}，{'满足' if met else '未满足'}" for name,value,met in evidence(p))
            lines.extend(['斜率、20日变化及偏离提示只作说明，不参与状态判定。', '均线状态与参考价位不对应买卖指令，不表示胜率。'])
        else:
            lines.append('历史方法：初始50分；以下加减分仅解释原记录。')
            lines.extend(f'{name}：{value}，{points:+d}分' for name,value,points in evidence(p))
            lines.append('历史阈值≥80偏强、≤30偏弱，其余中性；偏离MA20超过2×ATR时等待回落。未经对应留出检验。')
        lines.extend(p.get('warnings',[]));QMessageBox.information(self,'评级依据','\n'.join(lines))

    def refresh_research_tools(self,report):
        history=self.history_cache.get(self.current,[]) if self.current else []
        signature=(self.current,tuple(row['id'] for row in history))
        if signature!=getattr(self,'compare_signature',None):
            self.compare_signature=signature
            for combo in (self.compare_old,self.compare_new):
                combo.clear()
                for row in history:combo.addItem(f"{row['data_date']} · #{row['id']} · {row['version']}"+(' · 补算' if row['replay'] else ''),row['id'])
            if history:self.compare_old.setCurrentIndex(min(1,len(history)-1))
            self.compare_reports()
        context=f"{self.current}:{report['id']}" if report else None
        if context!=self.note_context:
            self.note_context=context
            self.note_editor.blockSignals(True);self.note_editor.setPlainText(self.note_drafts.get(context,''));self.note_editor.blockSignals(False)
        self.note_editor.setEnabled(report is not None)
        self.note_label.setText(f"笔记关联：行情 {report['data_date']} / 报告 #{report['id']}；保存后保留原文，修订请追加。" if report else '请先选择有效报告')
        self.refresh_notes()

    def compare_reports(self):
        if not self.current or self.compare_old.currentData() is None or self.compare_new.currentData() is None:
            for browser in (self.compare_diff,self.compare_left,self.compare_right):browser.clear()
            return
        reports=[self.store.report(self.current,combo.currentData()) for combo in (self.compare_old,self.compare_new)]
        if not all(reports):return
        a,b=sorted(reports,key=lambda r:(r['data_date'],r['id']))
        self.compare_diff.setPlainText('\n'.join(comparison(b['payload'],a['payload'])))
        for browser,r in [(self.compare_left,a),(self.compare_right,b)]:
            browser.setMarkdown(f"报告 #{r['id']} · 生成 {r['created_at']} · {'历史补算' if r['replay'] else '实际记录'}\n\n"+r['markdown'])

    def remember_note_draft(self):
        if self.note_context:
            self.note_drafts[self.note_context]=self.note_editor.toPlainText()

    def save_research_note(self):
        report=getattr(self,'displayed_report',None)
        if not report:return
        try:self.store.add_research_note(self.current,report['id'],self.note_editor.toPlainText())
        except ValueError as exc:QMessageBox.information(self,'研究笔记',str(exc));return
        self.note_editor.clear();self.store.set_setting('note_drafts',self.note_drafts);self.refresh_notes()
        self.status_label.setText('研究笔记已保存；备份与恢复会包含笔记。')

    def refresh_notes(self):
        notes=self.store.research_notes(self.current) if self.current else []
        self.notes_browser.setPlainText('\n\n'.join(f"行情 {n['data_date']} / 报告 #{n['report_id']} · 保存 {n['created_at']}\n{n['text']}" for n in notes) or '尚无研究笔记。')

    def select_source(self):
        if self.busy or self.jobs:self.status_label.setText('请等待后台任务结束后更换行情目录。');return
        root=QFileDialog.getExistingDirectory(self,'选择通达信根目录（包含vipdoc和T0002）')
        if not root:return
        try:configure_source(self.project,root)
        except (ValueError,OSError) as exc:QMessageBox.information(self,'目录未保存',str(exc));return
        self.store.set_setting('last_auto_signature',None)
        info=diagnostics(self.project)
        self.status_label.setText('行情目录已保存：'+info['source_root']+'；点击更新分析。')
