"""Model versions, current reference outputs and preserved research evidence."""
from pathlib import Path
import json
import sys
from PySide6.QtCore import QProcess,QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QVBoxLayout,QHBoxLayout,QLabel,QComboBox,QPushButton,
    QTabWidget,QTextBrowser,QTableWidget,QTableWidgetItem,QHeaderView)
from dayline_research.desktop.maintenance_ui import TaskPage
from dayline_research.research.alpha.runtime import (
    LEGACY,home,read,registry,load_release,activate,infer,
)

class ModelConsole(TaskPage):
    task_title = '处理模型验证与参考'

    def __init__(self,host):
        super().__init__(host)
        layout=QVBoxLayout(self)
        self.summary=QLabel();self.summary.setWordWrap(True);layout.addWidget(self.summary)
        row=QHBoxLayout();self.versions=QComboBox();row.addWidget(self.versions,1)
        self.adopt=QPushButton('设为当前模型');self.adopt.clicked.connect(self.select_version);row.addWidget(self.adopt)
        self.run_button=QPushButton('计算本次模型参考');self.run_button.clicked.connect(self.run_current);row.addWidget(self.run_button)
        self.refresh_button=QPushButton('刷新');self.refresh_button.clicked.connect(self.refresh_status);row.addWidget(self.refresh_button)
        self.experiment_button=QPushButton('模型实验');self.experiment_button.clicked.connect(self.open_experiments);row.addWidget(self.experiment_button)
        layout.addLayout(row)
        tip=QLabel('新模型：20日相对510300的收益估计，非赚钱概率、非扣费收益承诺。'
                   '固定384只股票作组内比较；池外股票与ETF保留原H30概率。均线与个人持仓方案独立保存。')
        tip.setWordWrap(True);layout.addWidget(tip)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        self.predictions=QTableWidget(0,8)
        self.predictions.setHorizontalHeaderLabels(['证券','数据日期','输出口径','数值','组内排名','组内有效数','记录性质','状态/原因'])
        self.predictions.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.predictions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.predictions.horizontalHeader().setStretchLastSection(True)
        for i,w in enumerate([105,100,140,85,75,85,130,240]):self.predictions.setColumnWidth(i,w)
        self.tabs.addTab(self.predictions,'本次参考')
        self.evidence=QTextBrowser();self.evidence.setOpenExternalLinks(False)
        self.tabs.addTab(self.evidence,'研究结果与限制')
        self.history=QTextBrowser();self.tabs.addTab(self.history,'版本与记录')
        self.open_button=QPushButton('打开当前模型材料目录');self.open_button.clicked.connect(self.open_materials)
        layout.addWidget(self.open_button);layout.addWidget(self.notice)
        self.refresh_status()

    def refresh_status(self):
        try:
            r=registry(self.host.project);active=r['active'];selected=self.versions.currentData()
            self.versions.clear();self.versions.addItem('原H30概率模型（可回退）',LEGACY)
            releases=sorted((home(self.host.project)/'releases').glob('alpha_h20_*'))
            for p in releases:
                if (p/'manifest.json').is_file():self.versions.addItem(p.name,p.name)
            self.versions.setCurrentIndex(max(0,self.versions.findData(selected or active)))
            if active==LEGACY:
                self.summary.setText('当前股票模型：原H30概率模型；ETF继续使用原H30模型。')
                self.evidence.setPlainText('已回退原模型。重新计算不会使用新H20模型的排名或预测。')
            else:
                bundle=load_release(self.host.project);m=bundle['metadata']
                phase3=m.get('phase3_experiment')
                evidence=('采用：经实验中心审阅并明确选择。前向证据与模拟账户限制见该实验。' if phase3 else
                    '采用：用户指定正式参考版本；证据：有排序线索；历史审阅：暂缓候选资格；真实前向证据：尚无。')
                self.summary.setText(f"当前股票模型：{active} · {m['chosen']} · H20 · 标签成熟截至 {m['final_label_end']}\n"+evidence)
                self.evidence.document().setBaseUrl(QUrl.fromLocalFile(str(bundle['folder'])+'/'))
                self.evidence.setMarkdown((bundle['folder']/'research_report.md').read_text('utf8')+('' if phase3 else
                    '\n\n## 本次正式接入\n\n用户明确授权采用；未修改上述历史审阅结论。'
                    f"最近固定验证窗选择{m['chosen']}，内层IC={next(t['ic'] for t in m['trials'] if t['kind']==m['chosen']):.5f}。"
                    '正式重拟合不是新的样本外成绩。'))
            self.run_button.setEnabled(not self.host.busy)
            self.history.setPlainText(json.dumps(r,ensure_ascii=False,indent=2)+'\n\n'+self.observation_history())
            self.clear_if_other_model(active)
        except (ValueError,OSError,KeyError) as exc:
            self.summary.setText('模型不可用：'+str(exc));self.predictions.setRowCount(0);self.run_button.setEnabled(False)

    def clear_if_other_model(self,active):
        if getattr(self,'shown_model',active)!=active:
            self.predictions.setRowCount(0);self.shown_model=active

    def open_experiments(self):
        dashboard = getattr(self.host.window(), 'open_experiments', None)
        if dashboard is not None:
            dashboard()
            return
        path=self.host.project/'tools/model_experiments.py'
        ok,_=QProcess.startDetached(sys.executable,['-X','utf8','-B',str(path),'gui'],str(self.host.project))
        if not ok: self.notice.setText('无法启动模型实验中心。')

    def observation_history(self):
        folder=self.host.store.root/'alpha_observations'
        records=[]
        for p in folder.glob('*.json'):
            r=read(p);records.append((r['as_of'],r['model_version'],r['record_kind'],r['generated_at'],len(r['rows'])))
        return '保存的模型记录（同输入重复计算不增加样本）：\n'+'\n'.join(str(r) for r in sorted(records,reverse=True)[:100])

    def select_version(self):
        version=self.versions.currentData()
        def work(_):return activate(self.host.project,version,'用户通过研究控制台选择当前参考版本')
        def done(_):
            self.refresh_status();self.notice.setText('当前模型已切换；原报告与历史预测保留。')
        self.execute(work,done,exclusive=True)

    def run_current(self):
        watches=self.host.store.watches()
        if not watches:
            self.notice.setText('先添加需要研究的证券；研究池不会自动加入关注列表。');return
        self.predictions.setRowCount(0)
        self.execute(lambda progress:infer(self.host.project,[w['id'] for w in watches],progress,
                     data_root=self.host.store.root),self.show_result,exclusive=True)

    def show_result(self,result):
        self.shown_model=result['model_version'];rows=result['rows'];self.predictions.setRowCount(len(rows))
        kind='历史补算（非前向）' if result['record_kind']=='historical_replay' else '当日参考（非成交）'
        for i,r in enumerate(rows):
            probability=r.get('is_probability',result['is_probability'])
            metric='H30正收益概率' if probability else 'H20估计超额'
            values=[r['code'],result['as_of'],metric,f"{r['score']:+.2%}" if r.get('score') is not None else '—',
               str(r.get('rank') or '—'),str(r.get('group_size') or '—'),kind,r.get('reason',r.get('validation','可计算'))]
            for j,v in enumerate(values):
                item=QTableWidgetItem(v);item.setToolTip(v);self.predictions.setItem(i,j,item)
        self.notice.setText(f"已保存 {len(rows)} 项参考，行情截至 {result['as_of']}。仅推断，不训练；不计作真实前向成交证据。")
        self.host.status_label.setText(self.notice.text())
        self.history.setPlainText(json.dumps(registry(self.host.project),ensure_ascii=False,indent=2)+'\n\n'+self.observation_history())

    def open_materials(self):
        try:
            b=load_release(self.host.project);p=b['folder']
        except ValueError:p=Path(self.host.project)/'var/research/longonly_v1'
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
