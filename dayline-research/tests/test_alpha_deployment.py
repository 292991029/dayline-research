"""Formal model boundaries: activation, causal pool, typed UI and preserved backups."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import json,tempfile,unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import numpy as np
import pandas as pd
from dayline_research.research.alpha import runtime as r
from dayline_research.research.alpha.features import FEATURES

class ReleaseFixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.project=Path(self.tmp.name)
        self.version='alpha_h20_test';self.folder=r.release_path(self.project,self.version)
        self.folder.mkdir(parents=True)
        self.groups=[dict(id=f'sh.{600000+i:06d}',group=i//128) for i in range(384)]
        self.model=dict(kind='L100',features=FEATURES,mean=[0]*6,std=[1]*6,ym=0,ys=1,coef=[0,1,0,0,0,0,0])
        r.write(self.folder/'groups.json',self.groups);r.write(self.folder/'model.json',self.model)
        r.write(self.folder/'release.json',dict(chosen='L100',final_label_end='2026-10-29',trials=[dict(kind='L100',ic=.01)]))
        (self.folder/'research_report.md').write_text('# historical result',encoding='utf8')
        self.freeze()
        self.legacy=self.project/'var/research/longonly_v1/final_models.json';r.write(self.legacy,{'stock':'unchanged','etf':'unchanged'})
    def freeze(self):
        r.write(self.folder/'manifest.json',dict(feature_code_sha256=r.sha(Path(r.__file__).with_name('features.py')),
           files={p.name:r.sha(p) for p in self.folder.iterdir() if p.name!='manifest.json'}))
    def tearDown(self):self.tmp.cleanup()
    def bars(self):
        days=pd.bdate_range('2026-01-01',periods=100)
        f=pd.DataFrame(index=days)
        for col in ['open','close','high','low','adj_open','adj_close']:f[col]=10+np.arange(100)*.01
        f['volume']=1e6;f['amount']=f.close*1e6;f['unsupported']=False
        return f

class DeploymentTests(ReleaseFixture):
    def test_legacy_only_watchlist_does_not_require_h20_pool_data(self):
        r.activate(self.project,self.version,'test')
        old=dict(model_version=r.LEGACY,model_sha256='old',as_of='2026-11-04',is_probability=True,
          rows=[dict(code='sh.510300',score=.4)],source_digest='old-input')
        with patch.object(r,'infer_legacy',return_value=old):
            result=r.infer(self.project,['sh.510300'],record=False)
        self.assertEqual(result['rows'][0]['model_version'],r.LEGACY)
        self.assertTrue(result['is_probability'])
    def test_source_update_includes_fixed_pool_without_expanding_watches(self):
        from dayline_research.desktop.source_update import update_targets
        watches=[dict(id='sh.600519',kind='stock')];original=deepcopy(watches)
        before,_=update_targets(self.project,watches);self.assertEqual(len(before),3)
        r.activate(self.project,self.version,'test')
        targets,optional=update_targets(self.project,watches)
        self.assertEqual(targets['sh.510300'],(1000,False));self.assertEqual(len(optional),385)
        self.assertEqual(watches,original)
        r.activate(self.project,r.LEGACY,'rollback')
        after,_=update_targets(self.project,watches);self.assertEqual(after,before)
    def test_explicit_adoption_and_rollback_preserve_legacy_and_history(self):
        original=self.legacy.read_bytes();r.activate(self.project,self.version,'test explicit adoption')
        reg=r.registry(self.project);self.assertEqual(reg['active'],self.version)
        self.assertFalse(reg['history'][-1]['research_qualified'])
        self.assertEqual(r.activate(self.project,self.version,'duplicate'),reg)
        r.activate(self.project,r.LEGACY,'rollback');self.assertEqual(self.legacy.read_bytes(),original)
        self.assertEqual(len(r.registry(self.project)['history']),2)
    def test_hash_mismatch_and_feature_mismatch_fail_closed(self):
        r.activate(self.project,self.version,'test')
        (self.folder/'model.json').write_text('{}')
        with self.assertRaises(ValueError):r.load_release(self.project)
        r.write(self.folder/'model.json',self.model);self.freeze()
        m=r.read(self.folder/'manifest.json');m['feature_code_sha256']='0'*64;r.write(self.folder/'manifest.json',m)
        with self.assertRaises(ValueError):r.load_release(self.project,self.version)
    def test_prediction_column_order_and_nonfinite(self):
        f=pd.DataFrame([[.5,0,0,0,0,0]],columns=FEATURES)
        self.assertAlmostEqual(r.predict(self.model,f)[0],.5)
        np.testing.assert_array_equal(r.predict(self.model,f),r.predict(self.model,f[f.columns[::-1]]))
        f.loc[0,'M']=np.nan
        with self.assertRaises(ValueError):r.predict(self.model,f)
    def test_tree_float32_boundary_preserved(self):
        m=deepcopy(self.model);m['kind']='T';m['tree']=dict(left=[1,-1,-1],right=[2,-1,-1],feature=[0,-2,-2],threshold=[.5,-2,-2],value=[0,1,2])
        f=pd.DataFrame([[.50000000001,0,0,0,0,0],[.6,0,0,0,0,0]],columns=FEATURES)
        np.testing.assert_array_equal(r.predict(m,f),[1,2])
    def test_causal_full_group_not_watchlist_and_future_invariance(self):
        b=self.bars();frames={}
        for i,g in enumerate(self.groups[:4]):
            f=b.copy();f.adj_close=f.adj_close*(1+np.arange(100)*i*.0001);frames[g['id']]=f
        bundle=dict(groups=self.groups[:4],model=self.model)
        a,_=r.score_frames(bundle,frames,b,b.index,b.index[89],min_group=1)
        self.assertTrue(a.group_size.eq(4).all())
        for f in frames.values():f.loc[f.index[90]:,'adj_close']=1e7
        other,_=r.score_frames(bundle,frames,b,b.index,b.index[89],min_group=1)
        pd.testing.assert_frame_equal(a,other)
        # A group below the frozen deployment threshold is unavailable, not silently scored.
        empty,excluded=r.score_frames(bundle,frames,b,b.index,b.index[89])
        self.assertEqual(len(empty),0);self.assertEqual(len(excluded),4)
    def test_duplicate_record_keeps_first_timestamp_revisions_append(self):
        v=dict(model_version=self.version,model_sha256='sha',as_of='2026-10-29',source_digest='input1',
               rows=[dict(code='sh.600000',score=.01)],generated_at='2026-11-10T12:00:00+00:00')
        a=r.save_reference(self.project,v);later=dict(v,generated_at='2026-11-10T13:00:00+00:00')
        self.assertEqual(r.save_reference(self.project,later)['generated_at'],v['generated_at'])
        changed=dict(later,source_digest='input2');b=r.save_reference(self.project,changed)
        self.assertNotEqual(a['record_path'],b['record_path']);self.assertEqual(len(list((r.home(self.project)/'observations').glob('*.json'))),2)

class UIAndEngineTests(ReleaseFixture):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])
    def test_console_displays_mixed_units_and_clears_after_rollback(self):
        from dayline_research.desktop.model_console import ModelConsole
        from dayline_research.desktop.store import Store
        from PySide6.QtWidgets import QPushButton,QLabel
        store=Store(self.project/'var/desktop');host=SimpleNamespace(project=self.project,store=store,busy=False,jobs=set(),
           update_button=QPushButton(),status_label=QLabel())
        r.activate(self.project,self.version,'test')
        console=ModelConsole(host)
        result=dict(model_version=self.version,as_of='2026-10-29',is_probability=False,record_kind='historical_replay',
          rows=[dict(code='sh.600000',score=-.03,rank=5,group_size=128),
                dict(code='sh.510300',score=.49,is_probability=True,rank=None,group_size=None)])
        console.show_result(result)
        self.assertIn('H20',console.predictions.item(0,2).text());self.assertIn('-3.00%',console.predictions.item(0,3).text())
        self.assertIn('H30',console.predictions.item(1,2).text());self.assertIn('历史补算',console.predictions.item(0,6).text())
        r.activate(self.project,r.LEGACY,'test rollback');console.refresh_status()
        self.assertEqual(console.predictions.rowCount(),0);console.close()
    def test_engine_infers_without_training_and_isolates_model_failure(self):
        from dayline_research.desktop.service import Engine
        from dayline_research.desktop.store import Store
        store=Store(self.project/'var/desktop');store.add('sh.600000','600000','test','stock')
        engine=Engine(self.project,store);r.activate(self.project,self.version,'test')
        with patch.object(engine,'_run',return_value={'updated':1}),patch.object(r,'infer',side_effect=ValueError('missing benchmark')):
            result=engine.run()
        self.assertEqual(result['updated'],1);self.assertEqual(result['model_reference_error'],'missing benchmark')
    def test_model_backup_roundtrip_isolated_never_changes_active(self):
        from dayline_research.desktop.store import Store
        from dayline_research.desktop.research_backup import create_bundle,restore_isolated,allowed
        store=Store(self.project/'var/desktop');r.activate(self.project,self.version,'test')
        original=(r.home(self.project)/'registry.json').read_bytes()
        observation=r.save_reference(self.project,dict(model_version=self.version,model_sha256='sha',
            as_of='2026-10-29',source_digest='input',rows=[],generated_at='2026-11-10T00:00:00+00:00'),store.root)
        market=self.project/'market';market.mkdir()
        dest=self.project/'backup.zip'
        create_bundle(self.project,store,dest,experiment=None,source_root=market)
        restored=self.project/'isolated';restore_isolated(dest,restored)
        self.assertEqual((restored/'alpha/registry.json').read_bytes(),original)
        self.assertEqual((restored/'alpha/observations'/Path(observation['record_path']).name).read_bytes(),Path(observation['record_path']).read_bytes())
        self.assertEqual((restored/f'alpha/releases/{self.version}/model.json').read_bytes(),(self.folder/'model.json').read_bytes())
        self.assertEqual((r.home(self.project)/'registry.json').read_bytes(),original)
        self.assertFalse(allowed(f'alpha/releases/{self.version}/credentials.local.toml'))

if __name__=='__main__':unittest.main()
