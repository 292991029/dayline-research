"""Synthetic fixtures only: temporal boundaries, ledger guards and recovery."""
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

from dayline_research.research.alpha import features, runtime
from dayline_research.research.experiments import backup, evaluate, forward, release, runner, snapshot, train
from dayline_research.research.experiments.contracts import Busy, NotReady, digest, lock, read, sha, write
from dayline_research.research.experiments.registry import BUDGET, GATES, Registry, TEMPLATE


def groups():
    return [dict(id=f'sh.{600000+i:06d}',group=i//128) for i in range(384)]


def model():
    return dict(kind='H',features=features.FEATURES,mean=[0]*6,std=[1]*6,ym=0,ys=1,coef=[0,1,0,0,0,0,0])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name); self.reg=Registry(self.path/'state'); self.reg.create('demo',template=TEMPLATE)
        self.p=self.reg.folder('demo')

    def test_protocol_mutation_and_new_version(self):
        self.reg.freeze('demo',dict(schema_version=1,template=TEMPLATE,experiment_id='demo',frozen_at='fixture'))
        write(self.p/'protocol.json',{'changed':True})
        with self.assertRaisesRegex(ValueError,'摘要'): self.reg.protocol('demo')
        self.reg.create('new',parent='demo',template=TEMPLATE)
        self.assertEqual(self.reg.experiment('new')['parent_id'],'demo')
        with self.assertRaises(ValueError): self.reg.create('../escaped',template=TEMPLATE)

    def test_cross_process_lock_and_reserved_budget(self):
        script=('import sys;from pathlib import Path;'
                'from dayline_research.research.experiments.contracts import lock;'
                'with lock(Path(sys.argv[1])): pass')
        script=script.replace(';with','\nwith')
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]/'src'))
        f=self.p/'operation.lock'
        with lock(f):
            proc=subprocess.run([sys.executable,'-B','-c',script,str(f)],capture_output=True,env=env,timeout=10)
            self.assertIn(b'Busy',proc.stderr)
        self.assertEqual(subprocess.run([sys.executable,'-B','-c',script,str(f)],env=env,timeout=10).returncode,0)
        aid=self.reg.reserve('demo','a',{},BUDGET)
        with self.assertRaises(Busy): self.reg.reserve('demo','b',{},BUDGET)
        self.reg.update_attempt(aid,'abandoned')
        for n in range(11):
            aid=self.reg.reserve('demo',f'slot-{n}',{},BUDGET); self.reg.update_attempt(aid,'completed')
        with self.assertRaisesRegex(Busy,'预算'): self.reg.reserve('demo','another',{},BUDGET)

    def test_retries_and_completed_result_guard(self):
        for _ in range(4):
            aid=self.reg.reserve('demo','one',{},BUDGET); self.reg.update_attempt(aid,'cancelled')
        with self.assertRaises(Busy): self.reg.reserve('demo','one',{},BUDGET)
        aid=self.reg.reserve('demo','two',{},BUDGET); self.reg.update_attempt(aid,'completed')
        with self.assertRaises(Busy): self.reg.reserve('demo','two',{},BUDGET)
        self.assertEqual(len(self.reg.attempts('demo')),5)

    def test_recovery_result_identity_and_partial(self):
        aid=self.reg.reserve('demo','slot',{},BUDGET)
        a=self.reg.attempts('demo')[0]
        path=runner.result_file(self.p,a)
        with self.assertRaises(FileNotFoundError): runner.check_result(self.p,a,'protocol')
        write(path,dict(attempt_id=aid,slot='slot',protocol_hash='protocol',model=model(),model_hash=digest(model())))
        value=runner.check_result(self.p,a,'protocol')
        self.assertEqual(value['model_hash'],digest(model()))
        self.reg.update_attempt(aid,'completed',result_hash=sha(path))
        write(path,value | {'model_hash':'bad'})
        with self.assertRaisesRegex(ValueError,'摘要'): runner.check_result(self.p,self.reg.attempts('demo')[0],'protocol')

    def test_backup_captures_committed_wal_and_detects_changed_object(self):
        c=sqlite3.connect(self.reg.path)
        try:
            c.execute('PRAGMA wal_autocheckpoint=0')
            c.execute("UPDATE experiments SET state='frozen' WHERE id='demo'"); c.commit()
            self.assertGreater(self.reg.path.with_name(self.reg.path.name+'-wal').stat().st_size,0)
            artifact=self.p/'source.json'; write(artifact,{'example':1})
            target=self.path/'backup'
            backup.backup(self.reg,target)
            restored=Registry(self.path/'restored'); backup.restore(target,restored.root)
            self.assertEqual(restored.experiment('demo')['state'],'frozen')
            self.assertEqual(sha(artifact),sha(restored.folder('demo')/'source.json'))
            write(target/'experiments/demo/source.json',{'tampered':True})
            with self.assertRaisesRegex(ValueError,'摘要'): backup.restore(target,self.path/'invalid')
        finally: c.close()

    def test_runner_cancels_and_times_out_real_child_without_fitting(self):
        entry=self.path/'fixture_child.py'; entry.write_text('import time\ntime.sleep(60)\n',encoding='utf8')
        f=dict(id='fold',anchor_cutoff='2022-01-01',refresh_cutoff='2022-06-01',
               H_anchor={'rows':252,'days':252},H_refresh={'rows':0,'days':0})
        spec=dict(schema_version=1,template=TEMPLATE,experiment_id='demo',frozen_at='fixture',
                  reference={'files':{}},environment=train.environment(),budget=BUDGET | {'single_seconds':.8},folds=[f])
        self.reg.freeze('demo',spec)
        with patch.object(runner,'check_code'),patch.object(snapshot,'load_snapshot',return_value=(None,{'panel_hash':'fixture'},None)):
            runner.run(self.path,self.reg,'demo',entry)
            self.assertEqual(self.reg.attempts('demo')[0]['status'],'timed_out')
            done=threading.Event()
            def cancel():
                try:
                    while not done.is_set():
                        if len(self.reg.attempts('demo'))==2:
                            runner.cancel_run(self.reg,'demo'); return
                        time.sleep(.02)
                finally: done.set()
            t=threading.Thread(target=cancel,daemon=True); t.start()
            try: out=runner.run(self.path,self.reg,'demo',entry,'resume')
            finally: done.set(); t.join(2)
        self.assertEqual(out['engine_status'],'cancelled')
        self.assertEqual([a['status'] for a in self.reg.attempts('demo')],['timed_out','cancelled'])

    def test_resume_reconciles_committed_and_abandoned_attempts(self):
        entry=self.path/'unused.py'
        f=dict(id='fold',anchor_cutoff='2022-01-01',refresh_cutoff='2022-06-01',
               H_anchor={'rows':252,'days':252},H_refresh={'rows':0,'days':0})
        spec=dict(schema_version=1,template=TEMPLATE,experiment_id='demo',frozen_at='fixture',
                  reference={'files':{}},environment=train.environment(),budget=BUDGET,folds=[f])
        self.reg.freeze('demo',spec)
        a=self.reg.reserve('demo','fold:H_anchor',{},BUDGET)
        self.reg.update_attempt(a,'running')
        write(runner.result_file(self.p,self.reg.attempts('demo')[0]),dict(attempt_id=a,slot='fold:H_anchor',
            protocol_hash=self.reg.experiment('demo')['protocol_hash'],model=model(),model_hash=digest(model())))
        with patch.object(runner,'check_code'),patch.object(snapshot,'load_snapshot',return_value=(None,{'panel_hash':'fixture'},None)):
            runner.run(self.path,self.reg,'demo',entry,'resume')
            self.assertEqual(len(self.reg.attempts('demo')),1)
            self.assertEqual(self.reg.attempts('demo')[0]['status'],'completed')
            a=self.reg.reserve('demo','fold:H_refresh',{},BUDGET)
            self.reg.update_attempt(a,'running')
            runner.run(self.path,self.reg,'demo',entry,'resume')
        self.assertEqual([a['status'] for a in self.reg.attempts('demo')],['completed','abandoned'])


class ResearchTests(unittest.TestCase):
    def test_label_market_endpoints_and_unsupported_action(self):
        m=snapshot.FrozenMarket.__new__(snapshot.FrozenMarket); m.index=pd.bdate_range('2024-01-01',periods=26)
        m.benchmark=pd.DataFrame({'adj_open':100.,'unsupported':False},index=m.index)
        stock=pd.DataFrame({'adj_open':np.arange(100.,126.),'unsupported':False},index=m.index)
        stock.loc[m.index[1],'adj_open']=np.nan
        stock.loc[m.index[24],'unsupported']=True
        m.frame=lambda _:stock.dropna(subset=['adj_open'])
        y=m.targets('sh.600000')
        self.assertTrue(pd.isna(y.iloc[0].excess_return))
        self.assertEqual(y.iloc[1].label_end,m.index[22])
        self.assertAlmostEqual(y.iloc[1].excess_return,122/102-1)
        self.assertEqual(y.iloc[3].label_status,'unsupported_action_window')

    def test_causal_future_bars_and_fit_preprocessing(self):
        dates=pd.bdate_range('2024-01-01',periods=90)
        close=100+np.arange(len(dates))*.05
        stock=pd.DataFrame(dict(close=close,adj_close=close,volume=1000,amount=1000*close,
                                high=close+.2,low=close-.2,unsupported=False),index=dates)
        bench=stock.copy(); future=stock.copy()
        future.loc[dates[-8]:,'adj_close']*=2
        future.loc[dates[-8]:,'unsupported']=True
        _,a=features.prepare_frame(stock,bench,dates); _,b=features.prepare_frame(future,bench,dates)
        pd.testing.assert_frame_equal(a.iloc[:-8],b.iloc[:-8])
        rng=np.random.default_rng(231); x=pd.DataFrame(rng.normal(size=(360,6)),columns=features.FEATURES)
        x['date']=np.repeat(dates,4); x['entry_date']=x.date+pd.Timedelta(days=1)
        x['label_end']=x.date+pd.Timedelta(days=21); x['excess_return']=.02*x.M+rng.normal(0,.01,len(x))
        cutoff=dates[65]; used=train.training_rows(x,cutoff)
        self.assertTrue(used.label_end.le(cutoff).all())
        future=x.copy(); future.loc[future.label_end.gt(cutoff),'excess_return']+=50
        self.assertEqual(train.fit(used),train.fit(train.training_rows(future,cutoff)))

    def test_paired_metric_group_and_null_coverage(self):
        a=[]
        for day in ('2025-01-02','2025-01-03'):
            for group in range(3):
                for n in range(50):
                    a.append(dict(date=day,group=group,excess_return=n,H_anchor=-n,
                                  H_refresh=n,M_control=n if day=='2025-01-02' or group!=2 else 1))
        rows,common=evaluate.metrics(pd.DataFrame(a),['2025-01-02','2025-01-03','2025-01-06'])
        self.assertEqual(len(common),1)
        self.assertAlmostEqual(common[0]['ic']['H_anchor'],-1)
        self.assertAlmostEqual(common[0]['ic']['H_refresh'],1)
        self.assertIsNone(rows[-1]['ic']['M_control'])
        interval=evaluate.block_interval([np.r_[np.full(30,.02),np.full(20,np.nan)]],GATES)
        self.assertAlmostEqual(interval['lower'],.02); self.assertAlmostEqual(interval['upper'],.02)

    def test_zero_trade_or_risk_cannot_pass_gate(self):
        for status in ('insufficient','data_limited','risk_constraint_breached'):
            self.assertEqual(evaluate.account_gate([{'status':status}],GATES,3)['status'],'insufficient')


class ForwardTests(unittest.TestCase):
    def test_late_pre_freeze_night_and_calendar_end(self):
        days=pd.bdate_range('2026-11-09',periods=35).strftime('%Y-%m-%d').tolist(); cal={'sessions':days}
        t0=forward.boundary(days[0],18,0); day=days[1]
        with self.assertRaises(NotReady): forward.timing(cal,days[0],t0,forward.boundary(day,7,0))
        tm=forward.timing(cal,day,t0,forward.boundary(days[2],1,0))
        self.assertEqual(tm['entry'],days[2]); self.assertEqual(tm['exit'],days[22]); self.assertTrue(tm['batch_session'])
        with self.assertRaises(NotReady): forward.timing(cal,day,t0,forward.boundary(days[2],9,30))
        with self.assertRaises(NotReady): forward.timing({'sessions':days[:12]},day,t0,forward.boundary(day,20,0))

    def test_commit_requires_receipt_and_preserves_revision(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t); value=dict(session='2026-11-13',deadline='2090-01-01T09:30:00+08:00',revision_of=None,
                                  kind='forward',rows=[],batch_session=True)
            out=forward.commit_record(p,value); primary=p/'forward/days/2026-11-13.json'
            original=read(primary); self.assertTrue(forward.valid_receipt(p,original))
            r=forward.commit_record(p,value | {'revision_of':out['record'],'kind':'revision'})
            self.assertEqual(read(primary),original)
            self.assertTrue((p/'forward/revisions'/f"{r['record']}.json").is_file())
            self.assertFalse(forward.valid_receipt(p,original | {'id':'unconfirmed'}))

    def test_forward_capture_batch_maturity_and_frozen_comparator(self):
        project=Path(__file__).resolve().parents[1]
        dates=pd.bdate_range('2026-10-01',periods=55).strftime('%Y-%m-%d').tolist()
        decision=dates[2]; t0=forward.boundary(dates[1],18,0)
        frozen_clock=forward.boundary(decision,19,0)
        pool=groups(); active=[g for g in pool if int(g['id'][-6:])%128<55]
        official=model(); contender=model() | {'coef':[.01,1,0,0,0,0,0]}
        manifest=dict(schema_version=1,files={},groups_hash=digest(pool))
        decision_i=dates.index(decision)

        class Clock(datetime):
            @classmethod
            def now(cls,tz=None): return frozen_clock.astimezone(tz)

        class Market:
            fee=staticmethod(snapshot.execution.fee)
            can_fill=staticmethod(snapshot.execution.can_fill)
            calendar=dates[:decision_i+1]
            benchmark=pd.DataFrame({'close':100.},index=pd.to_datetime(calendar))
            errors={}
            def features(self,group,last_only=False):
                self.calls=getattr(self,'calls',0)+1
                return pd.DataFrame([{**{n:(i%55)/100 for n in features.FEATURES},
                                      'code':g['id'],'group':g['group'],'group_size':55} for i,g in enumerate(active)])
            def frame(self,code): return self.benchmark
            def targets(self,code):
                return pd.DataFrame(dict(date=[pd.Timestamp(decision)],excess_return=[float(int(code[-6:])%55)/1000],label_status=['']))
            def bars(self,code):
                return {d:dict(open=100.,close=100.,reference=100.,volume=1e6,capacity=100000.,
                               unsupported=False,adj_open=100.,adj_close=100.,cash_div=0.,bonus_ratio=0.) for d in self.calendar}

        with tempfile.TemporaryDirectory(prefix='dayline-phase3-test-') as t:
            reg=Registry(Path(t)); reg.create('fixture',template=TEMPLATE); p=reg.folder('fixture')
            write(p/'reference/model.json',official)
            c=dict(protocol_hash='fixture',model_hash=digest(contender),frozen_at=t0.isoformat(),
                   manifest_hash='fixture',version='phase3_fixture')
            write(p/'candidate.json',c)
            # Exercise forward review through the simulator interface using a
            # synthetic no-trade account. The joint simulator has its own tests.
            policy = dict(initial_cash=100_000, opening_slippage_stress=3, fees={})
            simulator = Mock()
            simulator.simulate.return_value = dict(journal=[], equity=[], closed=[], metrics={})
            spec=dict(reference={'groups':pool},groups_hash=digest(pool),execution=policy,gates=GATES)
            cal=Path(t)/'calendar.json'; write(cal,dict(source='fixture',sessions=dates))
            market=Market()
            with patch.object(forward,'candidate',return_value=(c,spec,contender)),patch.object(runner,'check_code'), \
                 patch.object(snapshot,'capture',side_effect=lambda *a:manifest.copy()),patch.object(snapshot,'FrozenMarket',return_value=market), \
                 patch.object(forward,'datetime',Clock),patch.object(forward,'now',side_effect=lambda:frozen_clock.isoformat()), \
                 patch.object(evaluate, 'engine', return_value=simulator):
                out=forward.record(project,reg,'fixture',cal)
                self.assertTrue(out['batch_session']); self.assertEqual(market.calls,1)
                self.assertTrue(forward.record(project,reg,'fixture',cal)['duplicate'])
                b=forward.register(project,reg,'fixture',cal)
                self.assertEqual(b['entry'],dates[3]); self.assertEqual(b['expected_exit'],dates[23])
                self.assertTrue(forward.register(project,reg,'fixture',cal)['duplicate'])
                old=read(p/'forward/days'/f'{decision}.json')
                self.assertEqual(old['models']['official'],digest(official))
                frozen_clock=forward.boundary(dates[24],19,0)
                market.calendar=dates[:25]
                evaluated=forward.review_due(project,reg,'fixture')
                self.assertEqual(evaluated['mature_batches'],1)
                self.assertEqual(evaluated['matched_days'],1)
                self.assertEqual(evaluated['gate']['status'],'insufficient')
                self.assertEqual(len(evaluated['accounts']),18)
                self.assertEqual(forward.review_due(project,reg,'fixture')['id'],evaluated['id'])
                self.assertEqual(simulator.simulate.call_count, 18)
                self.assertEqual(simulator.verify.call_count, 18)
                self.assertEqual(read(p/'forward/days'/f'{decision}.json'),old)


class VersionTests(unittest.TestCase):
    def test_isolated_activation_gate_and_roundtrip(self):
        # A short workspace path also works on Windows hosts without long paths enabled.
        with tempfile.TemporaryDirectory(prefix='dayline-phase3-test-') as t:
            project=Path(t); reg=Registry(project/'var/research/model_experiments'); reg.create('fixture',template=TEMPLATE)
            p=reg.folder('fixture'); baseline='alpha_h20_fixture_base'; version='alpha_h20_phase3_fixture'
            feat=sha(Path(features.__file__))
            for v,folder in [(baseline,runtime.release_path(project,baseline)),(version,p/'models'/version)]:
                for name,body in [('model.json',model()),('groups.json',groups()),('release.json',{'version':v})]: write(folder/name,body)
                write(folder/'manifest.json',dict(feature_code_sha256=feat,files={x.name:sha(x) for x in folder.iterdir()}))
            basehash=sha(runtime.release_path(project,baseline)/'manifest.json')
            reg_path=runtime.home(project)/'registry.json'
            write(reg_path,dict(schema_version=1,active=baseline,history=[],manifest_sha256=basehash))
            write(p/'reference/model.json',model())
            reg.freeze('fixture',dict(schema_version=1,template=TEMPLATE,experiment_id='fixture',frozen_at='fixture',
                      code_hashes={'feature':feat},feature_order=features.FEATURES,groups_hash=digest(groups()),
                      reference={'version':baseline,'manifest_hash':basehash,'files':{'model.json':sha(p/'reference/model.json')}}))
            ph=reg.experiment('fixture')['protocol_hash']
            candidate_dir=p/'models'/version
            write(p/'candidate.json',dict(schema_version=1,version=version,protocol_hash=ph,model_hash=digest(model()),
                  manifest_hash=sha(candidate_dir/'manifest.json'),path='models/'+version,historical_evaluation='hist'))
            forward_data=dict(id='fwd',gate={'status':'insufficient'},candidate=version,protocol_hash=ph)
            historical=dict(evaluation_id='hist',gate={'status':'passed'})
            with patch.object(forward,'latest_review',return_value=forward_data),patch.object(evaluate,'load_evaluation',return_value=historical):
                r=release.review(project,reg,'fixture'); self.assertEqual(r['adoption_status'],'not_eligible')
                with self.assertRaises(NotReady): release.change_version(project,reg,'fixture',r['id'],version,'fixture')
                self.assertEqual(runtime.registry(project)['active'],baseline)
                forward_data['gate']={'status':'passed'}
                r=release.review(project,reg,'fixture')
                adopted=release.change_version(project,reg,'fixture',r['id'],version,'fixture')
                self.assertEqual(adopted['active'],version); self.assertTrue(adopted['history'][-1]['research_qualified'])
                back=release.change_version(project,reg,'fixture',r['id'],baseline,'fixture',rollback=True)
                self.assertEqual(back['active'],baseline); self.assertEqual(back['history'][-1]['operation'],'rollback')
                with self.assertRaisesRegex(ValueError,'审阅'): runtime.activate(project,version,'direct bypass')


if __name__=='__main__': unittest.main()
