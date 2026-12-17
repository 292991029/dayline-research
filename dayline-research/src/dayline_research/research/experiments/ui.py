"""Desktop experiment center backed by the same CLI and on-disk registry."""
from datetime import datetime
import json
from pathlib import Path
import sys
import time

from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication,QComboBox,QFileDialog,QHBoxLayout,QInputDialog,
                              QLabel,QMainWindow,QMessageBox,QPlainTextEdit,QPushButton,
                              QTabWidget,QVBoxLayout,QWidget)

from dayline_research.research.alpha.runtime import TZ,registry
from .contracts import read
from .registry import Registry

STATES={'draft':'草案','frozen':'已冻结','running':'运行中','completed':'运行结束',
        'failed':'未通过','cancelled':'已取消','passed':'通过','insufficient':'证据不足'}


class Window(QMainWindow):
    def __init__(self,project,root,entry,*,embedded=False):
        super().__init__()
        if embedded:self.setWindowFlags(Qt.WindowType.Widget)
        self.project,self.reg,self.entry=project,Registry(root),entry
        self.proc=None; self.command=None; self.pending=[]; self.last_review=None
        self.last_task=''
        self.stopping=False
        self.setWindowTitle('Dayline 模型实验中心'); self.resize(1280,800); self.setMinimumSize(900,600)
        page=QWidget(); self.setCentralWidget(page); lay=QVBoxLayout(page)
        row=QHBoxLayout(); lay.addLayout(row)
        row.addWidget(QLabel('实验')); self.ids=QComboBox(); row.addWidget(self.ids,1)
        self.ids.currentIndexChanged.connect(self.show_status)
        self.buttons=[]
        self.button(row,'新建',self.create)
        self.button(row,'预检',lambda:self.start('preflight'))
        self.button(row,'刷新',self.refresh)
        self.button(row,'打开报告',self.open_report)
        self.tabs=QTabWidget(); lay.addWidget(self.tabs,1)
        self.views={}
        for title,actions in [
            ('实验概览',[]),('协议与数据',[('保存行情快照','snapshot'),('冻结协议','freeze')]),
            ('运行与预算',[('运行历史拟合','run'),('恢复运行','resume')]),
            ('历史比较',[('更新历史比较','evaluate'),('导出历史报告','report')]),
            ('前向观察',[('准备合格候选','prepare-candidate'),('记录当日预测','record-forward'),
                        ('登记账户批次','register-batch'),('更新到期评价','review-due')]),
            ('版本与回退',[('生成采用审阅','adoption-review')])]:
            panel=QWidget(); col=QVBoxLayout(panel); bar=QHBoxLayout(); col.addLayout(bar)
            for label,action in actions:
                self.button(bar,label,lambda a=action:self.experiment_command(a))
            if title=='版本与回退':
                self.button(bar,'明确采用',lambda:self.transition(False))
                self.button(bar,'回退上个版本',lambda:self.transition(True))
            bar.addStretch(1)
            view=QPlainTextEdit(); view.setReadOnly(True); col.addWidget(view,1)
            self.views[title]=view; self.tabs.addTab(panel,title)
        foot=QHBoxLayout(); lay.addLayout(foot)
        self.notice=QLabel(); self.notice.setWordWrap(True); foot.addWidget(self.notice,1)
        self.cancel=QPushButton('取消运行'); self.cancel.setEnabled(False); self.cancel.clicked.connect(self.stop)
        foot.addWidget(self.cancel)
        self.refresh()

    def button(self,layout,label,action):
        b=QPushButton(label); b.clicked.connect(action); layout.addWidget(b); self.buttons.append(b)

    def current(self): return self.ids.currentData()

    def refresh(self):
        exp=self.current(); self.ids.blockSignals(True)
        try:
            self.ids.clear()
            for r in self.reg.listing():
                self.ids.addItem(f"{r['id']} · {STATES.get(r['state'],r['state'])}",r['id'])
            if exp: self.ids.setCurrentIndex(max(0,self.ids.findData(exp)))
        finally:
            self.ids.blockSignals(False)
        self.show_status()

    @staticmethod
    def pretty(value): return json.dumps(value,ensure_ascii=False,indent=2)

    def show_status(self):
        exp=self.current()
        if not exp:
            for v in self.views.values(): v.setPlainText('暂无实验。可先预检，再新建 H20 固定配方实验，默认使用 768 股训练名册。')
            return
        p=self.reg.folder(exp)
        row=self.reg.experiment(exp); attempts=self.reg.attempts(exp)
        state=STATES.get(row['state'],row['state'])
        self.views['实验概览'].setPlainText(f'{exp}\n工程状态：{state}\n材料目录：{p}\n\n先保存行情快照并冻结协议，再运行历史拟合和比较。')
        self.views['运行与预算'].setPlainText(f"拟合次数：{len(attempts)} / 12；累计运行 {self.reg.elapsed(exp):.1f} 秒。\n\n"+
            '\n'.join(f"{a['slot']} · {a['status']} · {a['seconds']:.2f} 秒  {a['error'] or ''}" for a in attempts))
        proto=p/'protocol.json'
        if proto.is_file():
            s=read(proto)
            detail=[s['hypothesis'],f"冻结时间：{s['frozen_at']} · 行情截至：{s['final_cutoff']}",
                    f"对照版本：{s['reference']['version']} · 参与评分：{len(s['reference']['groups'])} 只",
                    f"冻结协议：{proto}",'']
            if 'training_pool' in s:
                pool = s['training_pool']
                detail += [f"训练名册：{pool['requested_issuers']} 只 · SHA-256 {pool['source_sha256']}", '']
                gaps = [row for row in s['market_bar_audit']['training'] if row['status'] == 'unresolved']
                if gaps:
                    detail += ['成批行情缺档待核实 · ' + '、'.join(f"{r['session']} {r['market']}" for r in gaps), '']
            for f in s['folds']:
                detail.append(f"{f['first']} 至 {f['last']}：旧截止 {f['anchor_cutoff']}，更新截止 {f['refresh_cutoff']}，计划评价 {len(f['eligible_sessions'])} 日")
                if 'training_pool' in s:
                    anchor = f['H_anchor']['training_pool_coverage']['effective_issuers']
                    refresh = f['H_refresh']['training_pool_coverage']['effective_issuers']
                    detail.append(f'  实际可拟合证券 · 旧截止 {anchor} 只 · 更新截止 {refresh} 只')
            self.views['协议与数据'].setPlainText('\n'.join(detail))
        else:
            audit = json.loads(row['snapshot']).get('market_bar_audit', {}) if row['snapshot'] else {}
            if audit.get('status') == 'incomplete':
                gaps = sorted({(r['session'], r['market']) for r in audit['training'] + audit['scoring']
                               if r['status'] == 'unresolved'})
                self.views['协议与数据'].setPlainText('成批行情缺档 · 补齐缓存后重新保存快照。\n' +
                                                  '\n'.join(f'{day} {market}' for day, market in gaps))
            else:
                self.views['协议与数据'].setPlainText('草案。请保存行情快照，再冻结数据、对照和评价规则。')
        report=p/'REPORT.md'; ep=p/'evaluation_pointer.json'
        if report.exists(): hist=report.read_text('utf8')
        elif ep.exists():
            e=read(p/'evaluations'/read(ep)['id']/'evaluation.json'); hist=self.pretty(e['gate'])
        else: hist='尚无历史评价。'
        self.views['历史比较'].setPlainText(hist)
        f=p/'FORWARD_READINESS.json'; rev=p/'forward/review_pointer.json'
        candidate=p/'candidate.json'
        if rev.exists():
            value=read(p/'forward/reviews'/read(rev)['id']/'review.json'); value.pop('accounts',None)
        elif f.exists(): value=read(f)
        elif candidate.exists(): value=read(candidate)
        else: value='尚无合格候选。历史门槛通过后可准备候选，前向记录需最新日线与有来源日历。'
        if f.exists() and not rev.exists() and not candidate.exists():
            value='历史筛选未产生合格候选，前向记录为 0。\n'+ '\n'.join(value.get('historical_gate',{}).get('reasons',[]))+ '\n\n本地行情：'+self.pretty(value['latest_sessions'])
        self.views['前向观察'].setPlainText(value if isinstance(value,str) else self.pretty(value))
        versions=registry(self.project)
        last=sorted((p/'adoption').glob('*.json'),key=lambda f:f.stat().st_mtime_ns)
        self.last_review=read(last[-1]) if last else None
        self.views['版本与回退'].setPlainText(self.pretty({'active':versions['active'],'history':versions['history'],
                                                          'review':self.last_review}))

    def create(self):
        suggested='h20_refit_'+datetime.now(TZ).strftime('%Y%m%d_%H%M%S')
        exp,ok=QInputDialog.getText(self,'新建 H20 实验（768 股训练名册）','实验编号',text=suggested)
        if ok: self.start('create','--id',exp.strip())

    def experiment_command(self,name):
        exp=self.current()
        if not exp:
            self.notice.setText('请先选择或新建实验。'); return
        args=['--experiment',exp]
        if name in ('record-forward','register-batch'):
            path,_=QFileDialog.getOpenFileName(self,'选择带来源的交易日历',filter='JSON (*.json)')
            if not path: return
            args+=['--calendar',path]
        self.start(name,*args)

    def transition(self,rollback):
        exp=self.current(); rev=self.last_review
        if not exp or not rev or rev['adoption_status']!='eligible_for_explicit_choice':
            self.notice.setText('没有通过的采用审阅。'); return
        current=registry(self.project)['active']; dest=rev['from_version'] if rollback else rev['to_version']
        if QMessageBox.question(self,'明确选择模型',f'将正式版本从 {current} 切换到 {dest}？')!=QMessageBox.StandardButton.Yes:
            return
        reason,ok=QInputDialog.getText(self,'记录切换原因','原因')
        if ok and reason.strip():
            self.start('rollback' if rollback else 'activate','--experiment',exp,'--review',rev['id'],
                       '--version',dest,'--reason',reason.strip(),'--confirm')

    def open_report(self):
        p=self.reg.folder(self.current())/'REPORT.md' if self.current() else None
        if p and p.is_file(): QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))
        else: self.notice.setText('请先导出历史报告。')

    def start(self,command,*args):
        if self.proc is not None: return
        self.command=command; self.stdout=bytearray(); self.stderr=bytearray()
        self.started=time.monotonic()
        self.stopping=False
        self.proc=QProcess(self)
        self.proc.setProgram(sys.executable)
        self.proc.setArguments(['-X','utf8','-B',str(self.entry),'--root',str(self.reg.root),command,*args])
        self.proc.readyReadStandardError.connect(self.progress)
        self.proc.readyReadStandardOutput.connect(self.output)
        self.proc.finished.connect(self.finished)
        self.proc.errorOccurred.connect(self.process_error)
        for b in self.buttons: b.setEnabled(False)
        self.ids.setEnabled(False)
        self.cancel.setEnabled(command in ('run','resume','prepare-candidate'))
        self.notice.setText('正在运行 '+command)
        self.proc.start()

    def output(self):
        if self.proc: self.stdout.extend(bytes(self.proc.readAllStandardOutput()))

    def progress(self):
        if self.proc:
            self.stderr.extend(bytes(self.proc.readAllStandardError()))
            lines=self.stderr.decode('utf8','replace').strip().splitlines()
            if lines: self.notice.setText(lines[-1])

    def process_error(self,error):
        if error==QProcess.ProcessError.FailedToStart: self.finished(5,None)

    def finished(self,code,status):
        self.output(); self.progress()
        proc,self.proc=self.proc,None
        if proc: proc.deleteLater()
        for b in self.buttons: b.setEnabled(True)
        self.ids.setEnabled(True); self.cancel.setEnabled(False)
        self.refresh()
        try: result=json.loads(self.stdout)
        except (ValueError,UnicodeError): result={}
        if code:
            self.notice.setText(result.get('error','后台命令失败，请查看实验状态。'))
        else:
            if self.command=='create':
                self.ids.setCurrentIndex(max(0,self.ids.findData(result['id'])))
            if self.command=='preflight': self.views['实验概览'].setPlainText(self.pretty(result))
            if result.get('market_bar_audit', {}).get('status') == 'incomplete':
                self.notice.setText('行情快照不完整。补齐缓存后重新保存快照。')
            else:
                self.notice.setText('操作完成。'+(' 历史门槛未通过。' if result.get('gate',{}).get('status')=='failed' else ''))
        self.last_task=f'模型实验 · {self.notice.text()}'

    def stop(self):
        if self.current() and self.proc:
            from .runner import cancel_run
            try:
                cancel_run(self.reg,self.current())
                self.stopping=True
                self.notice.setText('已请求取消，正在结束训练进程。')
            except (ValueError,OSError) as exc: self.notice.setText(str(exc))

    def background_tasks(self):
        if self.proc is None:
            return []
        name={'run':'历史拟合','resume':'恢复拟合','prepare-candidate':'准备候选'}.get(self.command,self.command)
        return [(name,self.notice.text(),self.started,self.cancel.isEnabled() and not self.stopping)]

    def cancel_background(self):
        if self.cancel.isEnabled() and not self.stopping:
            self.stop()

    def closeEvent(self,event):
        if self.proc is not None:
            self.notice.setText('后台操作尚未结束。可取消拟合，或等待操作完成后关闭。')
            event.ignore()
        else: super().closeEvent(event)


def launch(project,root,entry):
    app=QApplication.instance() or QApplication(sys.argv[:1])
    w=Window(project,root,entry); w.show()
    return app.exec()
