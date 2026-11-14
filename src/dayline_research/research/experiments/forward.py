"""Forward records are admitted only at real wall-clock submission time."""
from datetime import date, datetime, time, timedelta
import pandas as pd

from dayline_research.research.alpha.runtime import TZ, predict
from . import evaluate, runner, snapshot
from .contracts import NotReady, checked, digest, inside, lock, now, read, sha, write

ROLES=('official','H_refresh','M_control')


def boundary(day, hour, minute):
    return datetime.combine(date.fromisoformat(day),time(hour,minute),TZ)


def calendar_file(path, observed=()):
    doc=read(path)
    days=doc['sessions']
    if not isinstance(doc['source'],str) or not doc['source'].strip() or not isinstance(days,list) or not days:
        raise ValueError('交易日历须含出处和非空 sessions')
    if any(not isinstance(x,str) or date.fromisoformat(x).isoformat()!=x for x in days) or days!=sorted(set(days)):
        raise ValueError('交易日历须为唯一升序 ISO 日期')
    if observed:
        known=set(observed)
        overlap={x for x in days if observed[0]<=x<=observed[-1]}
        if overlap != {x for x in known if days[0]<=x<=days[-1]} or observed[-1] not in days:
            raise NotReady('未来日历未覆盖最新行情或与本地重叠日历冲突')
    return dict(schema_version=1,source=doc['source'],sessions=days)


def timing(calendar, day, t0, submitted):
    days=calendar['sessions']
    if day not in days:
        raise NotReady('行情日期不在有来源的交易日历中')
    eligible_days=[d for d in days if boundary(d,15,45)>t0]
    if not eligible_days or day not in eligible_days:
        raise NotReady('本批行情日期不晚于候选冻结时点')
    i=days.index(day)
    if i+21>=len(days):
        raise NotReady('交易日历未覆盖预计 H20 成熟日')
    deadline=boundary(days[i+1],9,30)
    if submitted<boundary(day,15,45):
        raise NotReady('当日完整日线尚未到 15:45 可用时点')
    if submitted>=deadline:
        raise NotReady(f'行情 {day} 已越过次一交易日开盘，只能作历史补算')
    return dict(session=day,entry=days[i+1],exit=days[i+21],deadline=deadline.isoformat(),
                anchor=eligible_days[0],batch_session=(i-days.index(eligible_days[0]))%20==0)


def candidate(reg,exp):
    p=reg.folder(exp)
    target=p/'candidate.json'
    if not target.is_file(): raise NotReady('尚无通过历史筛选并冻结的候选模型')
    c=read(target)
    spec=reg.protocol(exp)
    if c.get('schema_version')!=1 or c['protocol_hash']!=reg.experiment(exp)['protocol_hash']:
        raise ValueError('候选与冻结协议不符')
    folder=inside(p,c['path'])
    checked(folder,{'manifest.json':c['manifest_hash']})
    manifest=read(folder/'manifest.json')
    checked(folder,manifest['files'])
    checked(p/'reference',spec['reference']['files'])
    if manifest['feature_code_sha256']!=spec['code_hashes']['feature'] or digest(read(folder/'groups.json'))!=spec['groups_hash']:
        raise ValueError('候选特征或分组契约不一致')
    model=read(folder/'model.json')
    if model['features']!=spec['feature_order'] or digest(model)!=c['model_hash']:
        raise ValueError('候选模型摘要不一致')
    return c,spec,model


def readiness(project,reg,exp):
    from dayline_research.desktop.paths import market_paths
    from dayline_research.research.data import read_day
    _,dirs=market_paths(project)
    latest={f'{m}.{c}':read_day(dirs[m]/f'{m}{c}.day',d).index[-1].date().isoformat()
            for m,c,d in [('sh','000001',100),('sz','399001',100),('sh','510300',1000)]}
    p=reg.folder(exp)
    result=dict(schema_version=1,checked_at=now(),latest_sessions=latest,
                candidate_ready=(p/'candidate.json').is_file(),forward_count=len(list((p/'forward/days').glob('*.json'))),
                requirements=['已通过历史筛选的候选','沪深与510300最新完成日线','带出处且覆盖入场与成熟日的交易日历'])
    if (p/'evaluation_pointer.json').is_file():
        result['historical_gate']=evaluate.load_evaluation(reg,exp)['gate']
    result['research_status']='ready_for_calendar_check' if result['candidate_ready'] else 'no_eligible_candidate'
    write(p/'FORWARD_READINESS.json',result)
    return result


def load_chain(p):
    target=p/'forward/calendar.json'
    return read(target) if target.exists() else None


def extend_calendar(p,calendar,t0):
    old=load_chain(p)
    if old:
        a,b=old['sessions'],calendar['sessions']
        if b[0]>a[0] or b[-1]<a[-1] or [x for x in b if a[0]<=x<=a[-1]]!=a:
            raise ValueError('日历只允许保留已冻结区间后续扩展')
        if [d for d in b if boundary(d,15,45)>t0][:1]!=[d for d in a if boundary(d,15,45)>t0][:1]:
            raise ValueError('日历更新不得改变前向批次锚点')
    elif boundary(calendar['sessions'][0],15,45)>t0:
        raise NotReady('交易日历需覆盖 T0 当日或之前，避免漏算首批和缺失日')
    h=digest(calendar)
    write(p/'forward/calendars'/f'{h}.json',calendar)
    write(p/'forward/calendar.json',calendar)
    return h


def record(project,reg,exp,calendar_path):
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        c,spec,model=candidate(reg,exp)
        runner.check_code(project,spec)
        t0=datetime.fromisoformat(c['frozen_at'])
        groups=spec['reference']['groups']
        market_manifest=snapshot.capture(project,reg.root,groups)
        market=snapshot.FrozenMarket(reg.root,market_manifest)
        calendar=calendar_file(calendar_path,market.calendar)
        day=market.calendar[-1]
        timing(calendar,day,t0,datetime.now(TZ))
        features=market.features(groups,last_only=True)
        if not {0,1,2}<=set(features.group) or market.benchmark.index[-1].date().isoformat()!=day:
            raise NotReady('三组有效证券或同日510300数据不足')
        models={'official':read(p/'reference/model.json'),'H_refresh':model}
        for role in ROLES[:2]:
            features[role]=predict(models[role],features)
        features['M_control']=features.M
        rows=features[['code','group','group_size',*ROLES]].to_dict('records')
        missing={g['id']:market.errors.get(g['id'],'未通过当日因果特征检查') for g in groups if g['id'] not in set(features.code)}
        market_manifest.update(calendar=market.calendar,calendar_hash=digest(market.calendar))
        data_hash=digest({k:r['sha256'] for k,r in market_manifest['files'].items()})
        folder=p/'forward/days'
        existing=folder/f'{day}.json'
        old=read(existing) if existing.is_file() else None
        if old and old['input_hash']==data_hash:
            if not valid_receipt(p,old):
                raise NotReady('已有无法证实按时提交的同日记录，仅供审计')
            return dict(session=day,duplicate=True,record=old['id'])
        generated=now()
        ch=extend_calendar(p,calendar,t0)
        write(p/'forward/inputs'/f'{data_hash}.json',market_manifest)
        tm=timing(calendar,day,t0,datetime.now(TZ))
        result=dict(schema_version=1,experiment_id=exp,generated_at=generated,protocol_hash=c['protocol_hash'],
                    models={role:digest(models[role]) for role in ROLES[:2]} | {'M_control':digest('M_control_v1')},
                    input_hash=data_hash,calendar_hash=ch,rows=rows,missing=missing,unit='h20_gross_excess',
                    kind='revision' if old else 'forward',revision_of=old['id'] if old else None,**tm)
        return commit_record(p,result)


def commit_record(p,result):
    result=result | {'committed_at':now()}
    if datetime.fromisoformat(result['committed_at'])>=datetime.fromisoformat(result['deadline']):
        raise NotReady('记录提交时已经越过开盘截止')
    result['id']=digest(result)
    dest=p/'forward/revisions'/f"{result['id']}.json" if result['revision_of'] else p/'forward/days'/f"{result['session']}.json"
    write(dest,result)
    # Check the actual atomic file submission. A delayed write is audit-only.
    if not receipt(p,result):
        raise NotReady('持久化完成时已开盘，记录仅供审计')
    return dict(session=result['session'],record=result['id'],kind=result['kind'],rows=len(result['rows']),
                batch_session=result['batch_session'])


def receipt(p, record):
    persisted=now()
    on_time=datetime.fromisoformat(persisted)<datetime.fromisoformat(record['deadline'])
    write(p/'forward/receipts'/f"{record['id']}.json",dict(persisted_at=persisted,on_time=on_time))
    return on_time


def valid_receipt(p, record):
    path=p/'forward/receipts'/f"{record['id']}.json"
    if not path.is_file(): return False
    r=read(path)
    return r['on_time'] and datetime.fromisoformat(record['committed_at'])<=datetime.fromisoformat(r['persisted_at'])<datetime.fromisoformat(record['deadline'])


def validate_record(p,r,c,spec):
    rid=r['id']; payload={k:v for k,v in r.items() if k!='id'}
    if digest(payload)!=rid or r['protocol_hash']!=c['protocol_hash'] or r['models']['H_refresh']!=c['model_hash']:
        raise ValueError('前向记录身份、模型或协议不一致')
    if r['models']['official']!=digest(read(p/'reference/model.json')):
        raise ValueError('冻结正式对照摘要不一致')
    if not valid_receipt(p,r) or r['kind']!='forward':
        return False
    if not datetime.fromisoformat(c['frozen_at']) < datetime.fromisoformat(r['generated_at']) <= datetime.fromisoformat(r['committed_at']):
        raise ValueError('前向生成时间不合法')
    cal=read(p/'forward/calendars'/f"{r['calendar_hash']}.json")
    if digest(cal)!=r['calendar_hash']:
        raise ValueError('前向日历摘要不一致')
    timings=timing(cal,r['session'],datetime.fromisoformat(c['frozen_at']),datetime.fromisoformat(r['committed_at']))
    if any(r[k]!=v for k,v in timings.items()):
        raise ValueError('前向端点不一致')
    m=read(p/'forward/inputs'/f"{r['input_hash']}.json")
    if digest({k:x['sha256'] for k,x in m['files'].items()})!=r['input_hash'] or m['groups_hash']!=spec['groups_hash']:
        raise ValueError('前向输入摘要不一致')
    groups={g['id']:g['group'] for g in spec['reference']['groups']}
    rows=r['rows']
    by={i:[row for row in rows if row['group']==i] for i in range(3)}
    if (len({row['code'] for row in rows})!=len(rows) or
        any(groups.get(row['code'])!=row['group'] or row['group'] not in by for row in rows) or
        any(len(group)<50 or any(row['group_size']!=len(group) for row in group) for group in by.values()) or
        set(r['missing'])!=set(groups)-{row['code'] for row in rows}):
        raise ValueError('前向记录未覆盖原组完整可计算对象')
    return True


def register(project,reg,exp,calendar_path):
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        c,spec,_=candidate(reg,exp)
        calendar=calendar_file(calendar_path)
        days=calendar['sessions']
        current=datetime.now(TZ)
        completed=[d for d in days if boundary(d,15,45)<=current]
        if not completed: raise NotReady('日历无已完成交易日')
        day=completed[-1]
        dest=p/'forward/batches'/f'{day}.json'
        if dest.is_file():
            b=read(dest)
            if not valid_receipt(p,b): raise NotReady('已有未能证实按时提交的账户记录，仅供审计')
            return {'duplicate':True,'batch':b['id']}
        tm=timing(calendar,day,datetime.fromisoformat(c['frozen_at']),current)
        if not tm['batch_session']: raise NotReady('今天不是冻结协议的账户计划批次日')
        src=p/'forward/days'/f'{day}.json'
        if not src.is_file(): raise NotReady('请先提交本日的前向预测')
        r=read(src)
        if not validate_record(p,r,c,spec) or r['entry']!=tm['entry'] or r['exit']!=tm['exit']:
            raise NotReady('本日预测不是合法事前记录，或日历端点有冲突')
        rows=pd.DataFrame(r['rows'])
        plans={str(g):evaluate.top_plans(rows[rows.group==g],ROLES) for g in range(3)}
        committed=now()
        if datetime.fromisoformat(committed)>=datetime.fromisoformat(tm['deadline']): raise NotReady('名单提交超时')
        ch=extend_calendar(p,calendar,datetime.fromisoformat(c['frozen_at']))
        value=dict(schema_version=1,experiment_id=exp,protocol_hash=c['protocol_hash'],prediction=r['id'],
                   plans=plans,excluded={str(g):{role:sorted(set(rows[rows.group==g].code)-set(plans[str(g)][role]))
                               for role in ROLES} for g in range(3)},missing=r['missing'],
                   committed_at=committed,calendar_hash=ch,**tm)
        value['id']=digest(value)
        write(dest,value)
        if not receipt(p,value):
            raise NotReady('名单持久化完成时已开盘')
        return dict(batch=value['id'],session=day,entry=tm['entry'],expected_exit=tm['exit'])


def latest_review(reg,exp):
    p=reg.folder(exp)
    pointer=p/'forward/review_pointer.json'
    if not pointer.is_file(): raise NotReady('尚无到期评价')
    ref=read(pointer); folder=inside(p,f"forward/reviews/{ref['id']}")
    checked(folder,{'manifest.json':ref['manifest_hash']})
    checked(folder,read(folder/'manifest.json')['files'])
    return read(folder/'review.json')


def review_due(project,reg,exp):
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        if not (p/'candidate.json').exists(): return readiness(project,reg,exp)
        c,spec,_=candidate(reg,exp)
        runner.check_code(project,spec)
        cal=load_chain(p)
        if not cal: raise NotReady('尚未保存有来源的前向交易日历')
        groups=spec['reference']['groups']
        m=snapshot.capture(project,reg.root,groups)
        market=snapshot.FrozenMarket(reg.root,m)
        days=cal['sessions']; end=market.calendar[-1]
        if end not in days or [d for d in days if market.calendar[0]<=d<=end] != [d for d in market.calendar if d>=days[0]]:
            raise NotReady('冻结日历与已完成行情不符；先核对并扩展交易日历')
        start=[d for d in days if boundary(d,15,45)>datetime.fromisoformat(c['frozen_at'])]
        observed=[d for d in start if d<=end]
        planned=[d for d in observed if days.index(d)+21<len(days) and days[days.index(d)+21]<=end]
        planned_batches=[d for d in start[::20] if d in planned]
        files=sorted((p/'forward/days').glob('*.json'))
        records={r['session']:r for f in files if validate_record(p,r:=read(f),c,spec)}
        raw_batches=[]
        for f in sorted((p/'forward/batches').glob('*.json')):
            b=read(f)
            if not valid_receipt(p,b): continue
            if digest({k:v for k,v in b.items() if k!='id'})!=b['id'] or b['protocol_hash']!=c['protocol_hash']:
                raise ValueError('冻结账户名单摘要不符')
            if b['session'] not in records or records[b['session']]['id']!=b['prediction'] or not b['batch_session'] or datetime.fromisoformat(b['committed_at'])>=datetime.fromisoformat(b['deadline']):
                raise ValueError('账户批次缺少合法事前名单或预测')
            pred=records[b['session']]
            if any(b[key]!=pred[key] for key in ('entry','exit','deadline','anchor','batch_session')):
                raise ValueError('账户批次与预测日期口径不一致')
            frame=pd.DataFrame(pred['rows'])
            if b['plans']!={str(i):evaluate.top_plans(frame[frame.group==i],ROLES) for i in range(3)}:
                raise ValueError('账户名单与事前预测不一致')
            raw_batches.append(b)
        source_hash=digest({k:v['sha256'] for k,v in m['files'].items()})
        signature=digest([c['protocol_hash'],c['manifest_hash'],source_hash,digest(cal),end,
                          [r['id'] for r in records.values()],[b['id'] for b in raw_batches],sha(__file__),sha(evaluate.__file__)])
        folder=p/'forward/reviews'/signature
        if (folder/'manifest.json').exists():
            checked(folder,read(folder/'manifest.json')['files'])
            write(p/'forward/review_pointer.json',{'id':signature,'manifest_hash':sha(folder/'manifest.json')})
            return read(folder/'review.json')
        prior=read(p/'forward/review_pointer.json')['id'] if (p/'forward/review_pointer.json').exists() else None
        m.update(calendar=market.calendar,calendar_hash=digest(market.calendar))
        targets={}; outcomes=[]; comparisons=[]
        for day in planned:
            r=records.get(day)
            if not r: continue
            for row in r['rows']:
                code=row['code']
                if code not in targets:
                    f=market.frame(code)
                    targets[code]=market.targets(code).set_index('date') if not f.empty else None
                f=targets[code]; item=f.loc[pd.Timestamp(day)] if f is not None else None
                y=float(item.excess_return) if item is not None and pd.notna(item.excess_return) else None
                outcomes.append(dict(prediction_id=r['id'],security=code,entry_session=r['entry'],expected_exit=r['exit'],
                    price_sources={k:m['files'].get(k,{}).get('sha256') for k in (code+'.day',snapshot.BENCH+'.day','gbbq')},
                    realized_excess=y,error={role:row[role]-y for role in ROLES[:2]} if y is not None else None,
                    evaluation_version=signature,supersedes=prior,status='mature' if y is not None else 'unavailable',
                    reason=None if y is not None else 'missing_source' if item is None else item.label_status))
                comparisons.append(dict(date=day,excess_return=y,**row))
        x=pd.DataFrame(comparisons,columns=['date','excess_return','code','group','group_size',*ROLES])
        daily,matched=evaluate.metrics(x,planned,ROLES)
        batches=[b for b in raw_batches if b['entry']<=end and b['entry'] in market.calendar]
        accounts=[]
        for g in range(3):
            selections=[dict(session=b['session'],entry=b['entry'],plans=b['plans'][str(g)]) for b in batches]
            accounts+=evaluate.account_group(project,market,spec,folder/'accounts',selections,end,g,ROLES)
        count=len({b['session'] for b in batches if b['session'] in planned_batches})
        g=spec['gates']; cov=len(matched)/len(planned) if planned else 0.; bc=count/len(planned_batches) if planned_batches else 0.
        means={r:evaluate.mean_ic(matched,r) for r in ROLES}
        delta=means['H_refresh']-means['official'] if matched else None
        groups_ic=evaluate.group_ics(matched)
        interval=evaluate.block_interval([evaluate.series_for(planned,matched,'official')],g)
        account=evaluate.account_gate(accounts,g,g['forward_batches'],'official')
        reasons=[]
        if len(observed)<g['forward_sessions'] or count<g['forward_batches']: reasons.append('观察日或成熟批次数未达要求')
        if min(cov,bc)<g['coverage']: reasons.append('预测或批次覆盖不足')
        if not interval or interval['lower']<=0: reasons.append('成对IC增量区间尚不能支持正增量')
        if not matched or delta<g['delta_ic'] or means['H_refresh']<=0 or means['H_refresh']<means['M_control'] or min(groups_ic)<g['min_group_ic']:
            reasons.append('排序条件未达到')
        if account['status']!='passed': reasons.append('账户条件未通过')
        output=dict(schema_version=1,id=signature,supersedes=prior,protocol_hash=c['protocol_hash'],candidate=c['version'],
                    source_hash=source_hash,evaluated_at=now(),latest_session=end,observed_sessions=len(observed),
                    eligible_days=len(planned),matched_days=len(matched),mature_batches=count,planned_batches=len(planned_batches),
                    prediction_coverage=cov,batch_coverage=bc,missing_days=[d for d in observed if d not in records],
                    missing_batches=[d for d in planned_batches if d not in {b['session'] for b in batches}],
                    milestones=[n for n in (3,6,12) if n<=count],ic=means,group_ic=groups_ic,delta_ic=delta,interval=interval,
                    account_gate=account,accounts=accounts,gate={'status':'passed' if not reasons else 'insufficient','reasons':reasons},
                    true_fills=None)
        write(folder/'source_manifest.json',m); write(folder/'outcomes.json',outcomes)
        write(folder/'daily_metrics.json',daily); write(folder/'review.json',output)
        write(folder/'manifest.json',dict(files={q.relative_to(folder).as_posix():sha(q) for q in folder.rglob('*') if q.is_file() and q.name!='manifest.json'}))
        write(p/'forward/review_pointer.json',{'id':signature,'manifest_hash':sha(folder/'manifest.json')})
        return output
