"""User-authorized production-reference refit; not another historical blind test."""
from __future__ import annotations
import os
os.environ['OPENBLAS_NUM_THREADS']='1'
os.environ['OMP_NUM_THREADS']='1'
import sys,importlib.util,shutil
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
LAB=ROOT.parent/'实验副本/dayline-lab-20261110'
STUDY=LAB/'var/research/alpha_experiments/alpha_h20_v1_fix1_20261110'
sys.path[:0]=[str(ROOT/'src'),str(LAB/'var/research/alpha_dependencies')]
import numpy as np
import pandas as pd
from dayline_research.research.alpha.runtime import release_path,write,sha,predict
VERSION='alpha_h20_v1_20261110'

def main():
    from datetime import datetime,timezone
    # Do not modify the historical package or interpret user adoption as review passage.
    import json
    manifest=json.loads((STUDY/'materials_manifest.json').read_text('utf8'))
    for name,h in manifest['files'].items():assert sha(STUDY/name)==h,name
    out=release_path(ROOT,VERSION);out.mkdir(parents=True,exist_ok=False)
    spec=importlib.util.spec_from_file_location('frozen_alpha_core',LAB/'src/dayline_research/research/alpha/core.py')
    core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)
    try:
        f=pd.read_csv(STUDY/'panel_h20.csv.gz',parse_dates=['date','entry_date','label_end'],float_precision='round_trip')
        train=f[f.label_end.le('2025-12-31')].copy()
        val=f[f.date.ge('2026-01-01')&f.label_end.le('2026-06-30')].copy()
        trials=[]
        for kind in core.CONFIGS:
            m=core.fit(train,kind);d=core.diagnostic(val.assign(score=core.predict(m,val)),'score')
            row=dict(kind=kind,ic=float(d.ic.mean()),days=int(d.ic.notna().sum()/3),coverage=float(d.ic.notna().mean()))
            trials.append(row);print(row,flush=True)
        chosen=core.choose(trials)
        final=f[f.label_end.le('2026-10-29')].copy();model=core.fit(final,chosen)
        portable={k:v for k,v in model.items() if k!='tree'}
        if chosen=='T':
            t=model['tree'].tree_
            portable['tree']=dict(left=t.children_left.tolist(),right=t.children_right.tolist(),
              feature=t.feature.tolist(),threshold=t.threshold.tolist(),value=t.value.reshape(-1).tolist())
        np.testing.assert_allclose(predict(portable,final),core.predict(model,final),rtol=0,atol=1e-12)
        write(out/'model.json',portable)
        shutil.copyfile(STUDY/'groups.json',out/'groups.json')
        for name in ['ic_metrics.csv','portfolio_metrics.csv','historical_gates.json']:
            shutil.copyfile(STUDY/name,out/name)
        shutil.copyfile(STUDY/'REPORT.md',out/'research_report.md')
        shutil.copytree(STUDY/'charts',out/'charts')
        write(out/'release.json',dict(version=VERSION,status='ready_for_explicit_activation',
          created_at=datetime.now(timezone.utc).isoformat(),authorization='User explicitly requested formal model iteration and console adaptation',
          purpose='default stock reference; no order execution; user adoption does not change research qualification',
          research_evidence='promising_ranking_only',research_qualified=False,historical_review='defer_historical_candidate',
          horizon=20,benchmark='sh.510300',universe_size=384,groups=[128,128,128],
          feature_columns=core.FEATURES,chosen=chosen,trials=trials,
          selection_train_label_end='2025-12-31',validation_start='2026-01-01',validation_label_end='2026-06-30',
          final_label_end=str(final.label_end.max().date()),final_feature_end=str(final.date.max().date()),
          final_rows=len(final),date_equal_weights=True,fit_count=6,
          historical_fit_count=42,total_fits_including_release=48,
          selection_rule='same five candidates and fixed .002 priority; validation history already seen',
          final_fit_is_out_of_sample=False,portable_prediction_max_tolerance=1e-12,
          source_study=str(STUDY),source_materials_manifest_sha256=sha(STUDY/'materials_manifest.json'),
          source_panel_sha256=sha(STUDY/'panel_h20.csv.gz'),frozen_core_sha256=sha(LAB/'src/dayline_research/research/alpha/core.py'),
          legacy_stock_etf_model_sha256=sha(ROOT/'var/research/longonly_v1/final_models.json'),
          limitations=['only frozen main-board pool','no industry/size neutralization','price-model gross score is not a probability or cost-net forecast',
             '2 historical primary risk failures','insufficient valid economic controls','no true future evidence yet']))
        write(out/'manifest.json',dict(schema_version=1,version=VERSION,
           feature_code_sha256=sha(ROOT/'src/dayline_research/research/alpha/features.py'),
           files={str(p.relative_to(out)).replace('\\','/'):sha(p) for p in sorted(out.rglob('*')) if p.is_file()}))
        print('RELEASE_READY',VERSION,chosen,len(final),flush=True)
    except BaseException as exc:
        write(out/'BUILD_FAILED.json',dict(error=repr(exc)));raise

if __name__=='__main__':main()
