"""Explicit version activation and offline H20 inference, without fitting or orders."""
from __future__ import annotations
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from .features import FEATURES, prepare_frame, rank_features

TZ = timezone(timedelta(hours=8))
LEGACY = 'legacy_h30'

def read(path):
    return json.loads(Path(path).read_text('utf8'))

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()

def write(path,value):
    from dayline_research.desktop.store import atomic_text
    atomic_text(Path(path),json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False))

def home(project):
    return Path(project)/'var/research/alpha_formal'

def registry(project):
    p=home(project)/'registry.json'
    return read(p) if p.exists() else dict(schema_version=1,active=LEGACY,history=[])

def release_path(project,version):
    if not re.fullmatch(r'alpha_h20_[a-z0-9_]+',version):raise ValueError('模型版本无效')
    return home(project)/'releases'/version

def load_release(project,version=None):
    reg=registry(project);version=version or reg['active']
    if version==LEGACY:raise ValueError('当前为原H30模型，请使用原概率入口')
    folder=release_path(project,version);manifest=read(folder/'manifest.json')
    if version==reg['active'] and reg.get('manifest_sha256')!=sha(folder/'manifest.json'):
        raise ValueError('当前模型清单已变化，需重新采用')
    for name,h in manifest['files'].items():
        p=(folder/name).resolve()
        if not p.is_relative_to(folder.resolve()) or not p.is_file() or sha(p)!=h:
            raise ValueError('模型材料已变化：'+name)
    if manifest['feature_code_sha256']!=sha(Path(__file__).with_name('features.py')):
        raise ValueError('特征契约与模型版本不匹配')
    model=read(folder/'model.json');groups=read(folder/'groups.json');meta=read(folder/'release.json')
    if model['features']!=FEATURES:raise ValueError('特征顺序不匹配')
    if len(groups)!=384 or len({r['id'] for r in groups})!=384 or any(sum(r['group']==g for r in groups)!=128 for g in range(3)):
        raise ValueError('冻结证券池或分组不完整')
    return dict(version=version,folder=folder,manifest=manifest,model=model,groups=groups,metadata=meta)

def activate(project,version,reason,*,experiment_review=None,rollback_review=None):
    from dayline_research.research.task_lock import research_lock
    if not reason.strip():raise ValueError('请填写版本变更原因')
    with research_lock(Path(project),'activate_alpha_model'):
        old=registry(project)
        if version==LEGACY:
            legacy=Path(project)/'var/research/longonly_v1/final_models.json'
            if not legacy.is_file():raise ValueError('原模型不存在，不能回退')
            manifest_sha=None
        else:
            bundle=load_release(project,version)
            if version.startswith('alpha_h20_phase3_') or bundle['metadata'].get('phase3_experiment'):
                if experiment_review is None and rollback_review is None:
                    raise ValueError('实验模型须在模型实验中心通过采用审阅后明确选择')
            manifest_sha=sha(release_path(project,version)/'manifest.json')
        qualified=False
        review_id=None
        if experiment_review is not None or rollback_review is not None:
            from dayline_research.research.experiments.release import verify_transition
            review_id,qualified=verify_transition(Path(project),old,version,experiment_review,rollback_review)
        if old['active']==version:return old
        event=dict(from_version=old['active'],to_version=version,reason=reason.strip(),
                   at=datetime.now(timezone.utc).isoformat(),manifest_sha256=manifest_sha,
                   research_qualified=qualified,authorization='explicit_user_selection')
        if review_id:
            event.update(review_id=review_id,rollback_target=old['active'],operation='rollback' if rollback_review else 'adoption')
        result=dict(schema_version=1,active=version,manifest_sha256=manifest_sha,
                    history=old['history']+[event])
        write(home(project)/'registry.json',result)
        return result

def predict(model,features):
    x=(features[FEATURES].to_numpy(float)-model['mean'])/model['std']
    if not np.isfinite(x).all():raise ValueError('预测输入存在未知数值')
    if model['kind']=='T':
        # sklearn trees consume float32 input. Preserve this exact boundary convention.
        x=x.astype(np.float32);t=model['tree'];values=[]
        for row in x:
            i=0
            while t['left'][i]!=-1:
                i=t['left'][i] if row[t['feature'][i]]<=t['threshold'][i] else t['right'][i]
            values.append(t['value'][i])
        y=np.array(values)
    else:y=model['coef'][0]+x @ np.array(model['coef'][1:])
    return model['ym']+model['ys']*y

def score_frames(bundle,frames,benchmark,calendar,asof,min_group=50):
    """Rank within the original causal group; never rank only the user's watches."""
    asof=pd.Timestamp(asof);calendar=calendar[calendar<=asof]
    b,bf=prepare_frame(benchmark.loc[:asof],benchmark.loc[:asof],calendar)
    if asof not in bf.index or bf.loc[asof].isna().any():
        raise ValueError('510300基准数据、量价单位或连续有效历史不足')
    facts=[];excluded={}
    for member in bundle['groups']:
        code=member['id'];frame=frames.get(code)
        if frame is None or frame.empty:
            excluded[code]='行情缺失';continue
        _,f=prepare_frame(frame.loc[:asof],benchmark.loc[:asof],calendar)
        if asof not in f.index or f.loc[asof].isna().any():
            excluded[code]='历史不足、缺日线、未知企业行为或量价单位异常';continue
        row=f.loc[[asof]].copy();row['date']=asof;row['code']=code;row['group']=member['group'];facts.append(row)
    if not facts:raise ValueError('固定证券池没有可评价证券')
    ranked=rank_features(pd.concat(facts,ignore_index=True));ranked['score']=predict(bundle['model'],ranked)
    ranked['rank']=ranked.groupby('group').score.rank(method='min',ascending=False).astype(int)
    ranked['group_size']=ranked.groupby('group').code.transform('size')
    for group,g in ranked.groupby('group'):
        if len(g)<min_group:
            for code in g.code:excluded[code]='本组因果有效证券不足50只，不能沿用原排名契约'
    ranked=ranked[ranked.group_size>=min_group]
    return ranked,excluded

def infer(project,instruments=None,progress=lambda text:None,record=True,data_root=None,now=None,
          *,include_momentum=False):
    """Read current local data. Stale/history results never count as forward evidence."""
    from dayline_research.desktop.paths import market_paths
    from dayline_research.research.data import read_day,apply_actions,decrypt_gbbq
    if registry(project)['active']==LEGACY:
        return infer_legacy(project,instruments,progress,record,data_root,now)
    bundle=load_release(project);project=Path(project);now=now or datetime.now(TZ)
    if now.tzinfo is None:raise ValueError('必须使用带时区的时间')
    requested=list(instruments) if instruments is not None else [r['id'] for r in bundle['groups']]
    pool={r['id'] for r in bundle['groups']}
    if requested and not any(code in pool for code in requested):
        # An ETF/legacy-only watchlist must not depend on the H20 reference pool.
        old=infer_legacy(project,requested,progress,False,None,now)
        for row in old['rows']:row.update(is_probability=True,horizon=30,model_version=LEGACY)
        old.update(model_version=bundle['version'],active_stock_model=bundle['version'])
        return save_reference(project,old,data_root) if record else old
    local=now.astimezone(TZ);cutoff=pd.Timestamp(local.date())
    if (local.hour,local.minute)<(15,45):cutoff-=pd.Timedelta(days=1)
    source,dirs=market_paths(project)
    sh=read_day(dirs['sh']/'sh000001.day',100).loc[:cutoff]
    sz=read_day(dirs['sz']/'sz399001.day',100).loc[:cutoff]
    if sh.empty or not sh.index.equals(sz.index):raise ValueError('沪深日历缺失或不同步')
    calendar=sh.index;asof=calendar[-1]
    actions=decrypt_gbbq(source/'T0002/hq_cache/gbbq',project/'var/research/references/gbbq_reader.py.reference')
    fingerprints={};frames={};errors={}
    members=[dict(id='sh.510300',kind='etf')]+[dict(r,kind='stock') for r in bundle['groups']]
    for i,member in enumerate(members):
        c=member['id'];market,code=c.split('.')
        try:
            raw=read_day(dirs[market]/f'{market}{code}.day',1000 if member['kind']=='etf' else 100).loc[:asof]
            a=actions[(actions.market==(1 if market=='sh' else 0))&(actions.code==code)&(actions.date<=int(asof.strftime('%Y%m%d')))]
            frames[c]=apply_actions(raw,a,member['kind'])
            fingerprints[c]=hashlib.sha256(pd.util.hash_pandas_object(raw,index=True).values.tobytes()+a.to_csv(index=False).encode()).hexdigest()
        except (OSError,ValueError,IndexError) as exc:errors[c]=str(exc)
        if i%64==0:progress(f'新模型：检查固定证券池 {i}/{len(members)}')
    if 'sh.510300' not in frames:raise ValueError('510300行情不可用：'+errors.get('sh.510300','未知'))
    ranked,excluded=score_frames(bundle,frames,frames['sh.510300'],calendar,asof)
    columns = ['code', 'group', 'score', 'rank', 'group_size']
    if include_momentum:
        ranked = ranked.assign(joint_momentum=ranked['M'])
        columns.append('joint_momentum')
    results={r['code']:r for r in ranked[columns].to_dict('records')}
    rows=[]
    legacy_requests=[c for c in requested if c not in pool]
    legacy_rows={};legacy_digest=None
    if legacy_requests:
        old=infer_legacy(project,legacy_requests,progress,False,None,now)
        legacy_digest=digest(dict(inputs=old['source_digest'],model=old['model_sha256']))
        legacy_rows={r['code']:dict(r,is_probability=True,horizon=30,model_version=LEGACY,
            reason=r.get('reason','不在新H20固定池内，沿用原H30概率参考；'+r.get('validation',''))) for r in old['rows']}
    for code in requested:
        if code in legacy_rows:rows.append(legacy_rows[code])
        elif code in results:rows.append(dict(results[code],status='available',is_probability=False,horizon=20))
        else:rows.append(dict(code=code,score=None,rank=None,group_size=None,status='unavailable',
           reason='新H20模型仅覆盖冻结384只主板股票；ETF沿用原H30入口' if code not in pool else errors.get(code,excluded.get(code,'输入不足'))))
    current=(asof.date()==local.date() and (local.hour,local.minute)>=(15,45))
    evidence='promising_ranking_only'
    if bundle['metadata'].get('phase3_experiment'):
        transitions=registry(project)['history']
        last=next((event for event in reversed(transitions) if event['to_version']==bundle['version']),{})
        evidence='forward_review_passed_proxy_limited' if last.get('research_qualified') else 'experimental_reference'
    result=dict(schema_version=1,model_version=bundle['version'],model_sha256=sha(bundle['folder']/'model.json'),
        as_of=str(asof.date()),generated_at=now.astimezone(timezone.utc).isoformat(),horizon=20,
        metric='estimated_20_session_gross_excess_return_vs_sh.510300',is_probability=False,
        record_kind='same_session_reference' if current else 'historical_replay',forward_eligible=False,
        research_evidence=evidence,adoption='user_selected_default',
        execution_policy='reference_only_no_orders',rows=rows,excluded=excluded,source_errors=errors,
        source_digest=digest(dict(alpha=fingerprints,etf=legacy_digest)),group_sizes={str(g):int(len(x)) for g,x in ranked.groupby('group')})
    return save_reference(project,result,data_root) if record else result

def save_reference(project,result,data_root=None):
    # First observation is immutable; duplicate inputs reuse the original generated timestamp.
    key=digest({k:result[k] for k in ['model_version','model_sha256','as_of','source_digest','rows']})
    root=Path(data_root)/'alpha_observations' if data_root else home(project)/'observations'
    target=root/f'{key}.json'
    from dayline_research.research.task_lock import research_lock
    with research_lock(Path(project),'record_model_reference'):
        if target.exists():result=read(target)
        else:write(target,result)
    return dict(result,record_path=str(target))

def infer_legacy(project,instruments=None,progress=lambda text:None,record=True,data_root=None,now=None):
    from dayline_research.desktop.paths import market_paths
    from dayline_research.research.data import read_day,apply_actions,decrypt_gbbq
    from dayline_research.research.model import FEATURES as OLD_FEATURES,features,predict as old_predict
    from dayline_research.research.learning import model_validation
    project=Path(project);exp=project/'var/research/longonly_v1';models=read(exp/'final_models.json')
    choices=read(exp/'selection.json')['choices'];source,dirs=market_paths(project)
    now=now or datetime.now(TZ)
    if now.tzinfo is None:raise ValueError('必须使用带时区的时间')
    local=now.astimezone(TZ);cutoff=pd.Timestamp(local.date())
    if (local.hour,local.minute)<(15,45):cutoff-=pd.Timedelta(days=1)
    benchmark=read_day(dirs['sh']/'sh000001.day',100).loc[:cutoff];asof=benchmark.index[-1]
    actions=decrypt_gbbq(source/'T0002/hq_cache/gbbq',project/'var/research/references/gbbq_reader.py.reference')
    etfs=set(read(exp/'manifest.json')['config']['etf_codes'])
    instruments=list(instruments) if instruments is not None else [r['id'] for r in read(exp/'universe.json')]
    rows=[];inputs={}
    for code in instruments:
        market,symbol=code.split('.');kind='etf' if symbol in etfs else 'stock'
        try:
            main=(market=='sh' and symbol.startswith(('600','601','603','605'))) or (market=='sz' and symbol.startswith(('000','001','002','003')))
            if kind=='stock' and not main:raise ValueError('原模型未覆盖该板块')
            raw=read_day(dirs[market]/f'{market}{symbol}.day',1000 if kind=='etf' else 100).loc[:asof]
            a=actions[(actions.market==(1 if market=='sh' else 0))&(actions.code==symbol)]
            frame=apply_actions(raw,a,kind);f=features(frame,benchmark.close)
            if raw.index[-1]!=asof or bool(frame.unsupported.iloc[-61:].any()) or f.loc[asof,OLD_FEATURES].isna().any():
                raise ValueError('当前行情或有效历史不满足原模型条件')
            score=float(old_predict(models[kind],f.loc[[asof],OLD_FEATURES].to_numpy())[0])
            status=model_validation(exp,exp/'final_models.json',kind,choices[kind]['horizon'])
            rows.append(dict(code=code,score=score,rank=None,group_size=None,status='available',
                validation=status['status'],horizon=choices[kind]['horizon']))
            inputs[code]=hashlib.sha256(raw.to_csv().encode()).hexdigest()
        except (OSError,ValueError,KeyError) as exc:
            rows.append(dict(code=code,score=None,rank=None,group_size=None,status='unavailable',reason=str(exc)))
    result=dict(schema_version=1,model_version=LEGACY,model_sha256=sha(exp/'final_models.json'),as_of=str(asof.date()),
       generated_at=now.astimezone(timezone.utc).isoformat(),horizon=30,is_probability=True,metric='legacy_H30_positive_return_probability',
       record_kind='same_session_reference' if asof.date()==local.date() else 'historical_replay',
       forward_eligible=False,rows=rows,source_digest=digest(inputs))
    return save_reference(project,result,data_root) if record else result
