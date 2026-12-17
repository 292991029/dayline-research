"""Paired ranking statistics and the common Dayline account engine."""
import importlib.util
import json
import math
from pathlib import Path
import time

import numpy as np
import pandas as pd

from dayline_research.research.alpha.runtime import predict
from . import snapshot, runner
from .contracts import Busy, NotReady, atomic, checked, digest, inside, lock, now, read, sha, write

ROLES=('H_anchor','H_refresh','M_control')


def metrics(frame, planned, roles=ROLES):
    days=[]
    for (date,group), rows in frame.groupby(['date','group'],sort=True):
        common=rows.dropna(subset=['excess_return',*roles])
        day=date.date().isoformat() if not isinstance(date,str) else date
        individual={role:int(rows[['excess_return',role]].dropna().shape[0]) for role in roles}
        out=dict(date=day,group=int(group),causal_rows=len(rows),common_rows=len(common),individual=individual,ic={})
        for role in roles:
            v=common[role]
            y=common.excess_return
            good=len(common)>=50 and v.nunique()>1 and y.nunique()>1
            r=v.rank(method='average')
            out['ic'][role]=float(r.corr(y.rank(method='average'))) if good else None
            if good:
                bins=np.minimum(4,((r-.5)/len(r)*5).astype(int))
                means=[float(y[bins==i].mean()) if (bins==i).any() else None for i in range(5)]
            else:
                means=[None]*5
            out[role]={'quintiles':means,'spread':means[-1]-means[0] if None not in (means[-1],means[0]) else None}
            if role!='M_control' and len(common):
                out[role].update(mae=float((v-y).abs().mean()),rmse=float(np.sqrt(((v-y)**2).mean())))
        days.append(out)
    matched=[]
    by={}
    for r in days:
        by.setdefault(r['date'],[]).append(r)
    for day in planned:
        rs=by.get(day,[])
        if {r['group'] for r in rs}=={0,1,2} and all(all(v is not None for v in r['ic'].values()) for r in rs):
            matched.append(dict(date=day,ic={k:sum(r['ic'][k] for r in rs)/3 for k in roles},
                                group_ic=[r['ic'] for r in rs]))
    return days,matched


def mean_ic(rows,role):
    return sum(r['ic'][role] for r in rows)/len(rows) if rows else None


def block_interval(series,gates):
    """Sample contiguous calendar blocks per fold, preserving missing dates."""
    series=[np.array(s,dtype=float) for s in series if np.isfinite(s).any()]
    if not series: return None
    rng=np.random.default_rng(gates['seed']); results=[]
    for _ in range(gates['resamples']):
        sampled=[]
        for a in series:
            n=len(a); b=min(gates['block'],n)
            starts=rng.integers(0,n-b+1,size=math.ceil(n/b))
            sampled.extend(np.concatenate([a[i:i+b] for i in starts])[:n])
        a=np.array(sampled); a=a[np.isfinite(a)]
        if len(a): results.append(float(a.mean()))
    return dict(lower=float(np.quantile(results,.025)),upper=float(np.quantile(results,.975)),
                block=gates['block'],repetitions=len(results),seed=gates['seed']) if results else None


def series_for(planned, matched, base='H_anchor'):
    mapping={r['date']:r['ic']['H_refresh']-r['ic'][base] for r in matched}
    return [mapping.get(day,np.nan) for day in planned]


def engine(project):
    p=runner.engine(project)['portfolio']
    spec=importlib.util.spec_from_file_location('_dayline_phase2_account',p)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def top_plans(rows, roles=ROLES):
    return {role:rows.dropna(subset=[role]).sort_values([role,'code'],ascending=[False,True]).code.head(10).tolist()
            if rows[role].count()>=50 else [] for role in roles}


def account_batch(market,day,rows,roles=ROLES):
    i=market.calendar.index(day)
    return dict(session=day,entry=market.calendar[i+1],plans=top_plans(rows,roles))


def account_group(project, market, spec, folder, batches, end, group, roles=ROLES):
    simulator=engine(project)
    rows=[]
    for role in roles:
        for stress in (1,spec['execution']['opening_slippage_stress']):
            account=simulator.simulate(market,batches,role,spec['execution'],end,stress)
            simulator.verify(account,spec['execution']['initial_cash'])
            opened_at={}
            fees=spec['execution']['fees']
            rules=spec.get('execution_code_assumptions',{})
            for txn in account['journal']:
                if txn['type'] in ('buy','sell'):
                    sell=txn['type']=='sell'; gross=txn['gross']; day=txn['day']; code=txn['security']
                    stamp=rules.get('sell_stamp_tax_before_20230828',.001) if day<'2023-08-28' else rules.get('sell_stamp_tax_since_20230828',.0005)
                    fee=max(fees['minimum_commission'],gross*fees['commission'])+gross*(fees['stock_transfer_fee']+(stamp if sell else 0))
                    price=market.bars(code)[day]['open']*(1+(-1 if sell else 1)*fees['slippage']*stress)
                    if (abs(fee-txn['fee'])>.01 or abs(price-txn['price'])>1e-8 or
                        not sell and txn['quantity']%100 or sell and (code not in opened_at or opened_at[code]>=day)):
                        raise ValueError('成交费用、滑点、整手或T+1独立核验失败')
                    if not sell: opened_at[code]=day
            trades=sum(x['type'] in ('buy','sell') for x in account['journal'])
            opened=account['equity'][0]['day'] if account['equity'] else None
            benchmark=market.bars(snapshot.BENCH)
            b1,b2=benchmark.get(opened),benchmark.get(end)
            benchmark_return=b2['adj_close']/b1['adj_open']-1 if b1 and b2 else None
            mature=sum(market.calendar.index(end)-market.calendar.index(b['entry'])>=20
                       for b in batches if b['entry']<=end)
            over30=sum(t['holding_sessions']>30 for t in account['closed'])
            if account['equity']:
                last=account['equity'][-1]['day']
                positions={x['security']:x for x in account['marks'] if x['day']==last}
                pending=[x for x in account['orders'] if x['day']==last and x['side']=='sell' and x['requested']>x['filled']]
                over30+=sum(market.calendar.index(last)-market.calendar.index(max(x['day'] for x in account['journal']
                              if x['security']==c and x['type']=='buy'))>30 for c in positions)
            else:
                positions,pending={},[]
            status=account['status'] if trades and benchmark_return is not None else 'insufficient'
            name=f'g{group}-{role}-slippage{stress}.json'
            path=folder/name
            write(path,account | dict(open_positions=positions,pending_exits=pending,planned_batches=batches,
                                     benchmark_return=benchmark_return,verified=True,group=group,role=role,stress=stress))
            rows.append(dict(group=group,role=role,stress=stress,status=status,flags=account.get('flags',[]),
                             trades=trades,mature_batches=mature,over30=over30,benchmark_return=benchmark_return,
                             metrics=account['metrics'],path=name))
    return rows


def account_gate(rows,g,min_batches,base='H_anchor'):
    if not rows or any(r['status']!='proxy_limited' or r['over30'] or r['mature_batches']<min_batches for r in rows):
        return dict(status='insufficient',reason='存在数据受限、无成交、未达到成熟批次数或账户风险违规')
    lookup={(r.get('fold'),r['group'],r['role'],r['stress']):r['metrics'] for r in rows}
    ds=[]; dd=[]; stress=[]
    for (fold,group,role,s),a in lookup.items():
        if role!=base: continue
        b=lookup[(fold,group,'H_refresh',s)]
        if s==1:
            ds.append(b['net_return']-a['net_return']); dd.append(b['max_drawdown']-a['max_drawdown'])
        else:
            stress.append(b['net_return']-a['net_return'])
    if not ds or not stress:
        return dict(status='insufficient',reason='缺成对轨迹')
    delta,ddelta,sdelta=map(lambda v:sum(v)/len(v),(ds,dd,stress))
    passed=delta>=0 and ddelta>=-g['drawdown_loss'] and sdelta>=-g['stress_loss']
    return dict(status='passed' if passed else 'failed',net_delta=delta,drawdown_delta=ddelta,
                stress_delta=sdelta,thresholds={'net':0,'drawdown':-g['drawdown_loss'],'stress':-g['stress_loss']})


def group_ics(rows,role='H_refresh'):
    return [sum(r['group_ic'][i][role] for r in rows)/len(rows) for i in range(3)] if rows else []


def evaluate(project,reg,exp):
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        spec=reg.protocol(exp)
        runner.check_code(project,spec)
        attempts=reg.attempts(exp)
        ph=reg.experiment(exp)['protocol_hash']
        valid={a['slot']:runner.check_result(p,a,ph) for a in attempts if a['status']=='completed' and not a['slot'].startswith('final:')}
        signature=digest([ph,{k:v['model_hash'] for k,v in valid.items()},sha(__file__)])
        dest=p/'evaluations'/signature
        if (dest/'manifest.json').exists():
            manifest=read(dest/'manifest.json'); checked(dest,manifest['files'])
            write(p/'evaluation_pointer.json',dict(id=signature,manifest_hash=sha(dest/'manifest.json')))
            return read(dest/'evaluation.json')
        used=reg.elapsed(exp)
        if used>=spec['budget']['total_seconds']:
            raise Busy('累计运行预算已耗尽')
        usage=reg.begin_usage(exp); started=time.monotonic()
        def checkpoint():
            elapsed=time.monotonic()-started
            reg.usage(usage,elapsed)
            if used+elapsed>=spec['budget']['total_seconds']:
                reg.usage(usage,elapsed,True)
                raise Busy('累计运行预算已耗尽')
        panel,m,market=snapshot.load_snapshot(reg.root,p,spec,with_market=True)
        g=spec['gates']; fold_rows=[]; all_matched=[]; all_accounts=[]; all_days=[]; blocks=[]
        for f in spec['folds']:
            checkpoint()
            fid=f['id']; planned=f['eligible_sessions']; sub=dest/fid
            models={role:valid.get(fid+':'+role) for role in ROLES[:2]}
            if not all(models.values()) or not planned:
                fold_rows.append(dict(id=fid,status='insufficient',reason='缺完成拟合或成熟计划日',planned=len(planned)))
                continue
            x=panel.loc[panel.date.isin(pd.to_datetime(planned))].copy()
            for role,model in models.items(): x[role]=predict(model['model'],x)
            x['M_control']=x.M
            x['record_kind']='historical_exploration'
            sub.mkdir(parents=True,exist_ok=True)
            x.to_csv(sub/'predictions.csv.gz',index=False,compression={'method':'gzip','mtime':0})
            rows,matched=metrics(x,planned)
            all_days.extend(dict(fold=fid,**r) for r in rows)
            coverage=len(matched)/len(planned)
            ok=len(matched)>=g['days'] and coverage>=g['coverage']
            means={r:mean_ic(matched,r) for r in ROLES}
            fold_rows.append(dict(id=fid,status='valid' if ok else 'insufficient',planned=len(planned),
                                  matched=len(matched),coverage=coverage,ic=means,group_ic=group_ics(matched),
                                  delta=means['H_refresh']-means['H_anchor'] if matched else None,
                                  boundary_sessions=f['boundary_sessions']))
            for group in range(3):
                checkpoint()
                batches=[account_batch(market,day,x[(x.date==day)&(x.group==group)]) for day in planned[::20]]
                account_rows=account_group(project,market,spec,sub/'accounts',batches,f['account_end'],group)
                all_accounts.extend(dict(fold=fid,**r) for r in account_rows)
            if ok:
                all_matched.extend(matched); blocks.append(series_for(planned,matched))
        selected=[f for f in fold_rows if f['status']=='valid']
        means={r:mean_ic(all_matched,r) for r in ROLES}
        delta=means['H_refresh']-means['H_anchor'] if all_matched else None
        ac=account_gate([a for a in all_accounts if a['fold'] in {f['id'] for f in selected}],g,g['historical_batches'])
        reasons=[]
        if len(selected)<g['folds']: reasons.append('有效历史折不足3')
        if delta is not None:
            if means['H_refresh']<=0: reasons.append('更新模型主IC不为正')
            if delta<g['delta_ic']: reasons.append('相对旧截止模型的IC增量不足0.002')
            if sum(f['delta']>0 for f in selected)*3<len(selected)*2: reasons.append('正增量折不足三分之二')
            if means['H_refresh']<means['M_control']: reasons.append('主IC低于动量对照')
            if min(group_ics(all_matched))<g['min_group_ic']: reasons.append('单组IC低于下限')
        if ac['status']!='passed': reasons.append('共同账户条件未通过：'+ac.get('reason',ac['status']))
        failed_score=delta is not None and any('账户' not in r and '有效历史折' not in r for r in reasons)
        status='passed' if not reasons else 'failed' if len(selected)>=g['folds'] and (failed_score or ac['status']=='failed') else 'insufficient'
        ref=panel.loc[panel.date.gt(spec['reference']['final_label_end']) & panel.excess_return.notna()].copy()
        if len(ref):
            checked(p/'reference',spec['reference']['files'])
            ref['official']=predict(read(p/'reference/model.json'),ref)
            ref.to_csv(dest/'official_after_cutoff.csv.gz',index=False,compression={'method':'gzip','mtime':0})
        ref_info=dict(status='descriptive_only' if len(ref) else 'insufficient',rows=len(ref),days=int(ref.date.nunique()),
                      final_label_end=spec['reference']['final_label_end'])
        result=dict(schema_version=1,experiment=exp,evaluation_id=signature,protocol_hash=ph,kind='historical_exploration',
                    evaluated_at=now(),folds=fold_rows,ic=means,delta_ic=delta,group_ic=group_ics(all_matched),
                    interval=block_interval(blocks,g),accounts=all_accounts,account_gate=ac,
                    gate=dict(status=status,reasons=reasons,rules=g),official_reference=ref_info,
                    attempt_count=len(attempts),limits=['已使用的历史区间','证券池有存续偏差','公司行为无历史公告可知时间','账户为开盘成交代理'])
        write(dest/'daily_metrics.json',all_days)
        dest.mkdir(parents=True,exist_ok=True)
        pd.json_normalize(all_days).to_csv(dest/'daily_metrics.csv',index=False)
        write(dest/'evaluation.json',result)
        atomic(dest/'evaluation_source.py',Path(__file__).read_bytes())
        write(dest/'manifest.json',dict(files={q.relative_to(dest).as_posix():sha(q) for q in dest.rglob('*')
                                              if q.is_file() and q.name!='manifest.json'}))
        write(p/'evaluation_pointer.json',dict(id=signature,manifest_hash=sha(dest/'manifest.json')))
        reg.usage(usage,time.monotonic()-started,True)
        return result


def load_evaluation(reg,exp):
    p=reg.folder(exp)
    if not (p/'evaluation_pointer.json').is_file(): raise NotReady('尚未完成历史评价')
    ref=read(p/'evaluation_pointer.json'); folder=inside(p,'evaluations/'+ref['id'])
    checked(folder,{'manifest.json':ref['manifest_hash']})
    checked(folder,read(folder/'manifest.json')['files'])
    result=read(folder/'evaluation.json')
    reg.protocol(exp)
    if result['protocol_hash']!=reg.experiment(exp)['protocol_hash']: raise ValueError('评价协议摘要不一致')
    return result


def report(reg,exp):
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        r=load_evaluation(reg,exp); spec=reg.protocol(exp)
        attempts=reg.attempts(exp)
        write(p/'attempt_ledger.json',attempts)
        def fmt(x): return '—' if x is None else f'{x:+.6f}'
        lines=['# H20 固定配方重训历史报告','',f'实验：`{exp}`。冻结协议 `{r["protocol_hash"]}`。',
               f'评价状态：**{r["gate"]["status"]}**。'+ '；'.join(r['gate']['reasons']), '',
               f'研究问题：{spec["hypothesis"]}。使用既定四折，数据截至 {spec["final_cutoff"]}。',
               '本报告使用已用于研究的历史。正式模型仅在其训练信息截止之后单列，不能将 H_anchor 当成曾部署的模型。','',
               '| 折 | 可用状态 | 计划日 | 共同有效日 | 旧截止 IC | 更新 IC | 动量 IC |','|---|---|---:|---:|---:|---:|---:|']
        for f in r['folds']:
            ic=f.get('ic',{}); lines.append(f"| {f['id']} | {f['status']} | {f['planned']} | {f.get('matched',0)} | "+' | '.join(fmt(ic.get(k)) for k in ROLES)+' |')
        lines += ['',f'主 IC 增量：{fmt(r["delta_ic"])}；20交易日块区间：`{r["interval"]}`。',
                  f'正式权重截止后的可评价日期：{r["official_reference"]["days"]}。', '',
                  '## 共同账户','',f'{len(r["accounts"])} 条轨迹；独立现金、股数、费用、净值核对见各账本。',
                  f'账户条件：`{r["account_gate"]}`。','',
                  '| 折 | 组 | 策略 | 滑点倍率 | 状态 | 净收益 | 最大回撤 | 成交 | 延期 |','|---|---:|---|---:|---|---:|---:|---:|---:|']
        for a in r['accounts']:
            v=a['metrics']; lines.append(f"| {a['fold']} | {a['group']} | {a['role']} | {a['stress']} | {a['status']} | {fmt(v.get('net_return'))} | {fmt(v.get('max_drawdown'))} | {a['trades']} | {v.get('delayed_exit_attempts','—')} |")
        lines+=['','## 拟合账本','',f'已登记 {len(attempts)} 次，预算 {spec["budget"]["attempts"]} 次。','']
        if 'training_pool' in spec:
            pool = spec['training_pool']
            lines += [f"训练名册共 {pool['requested_issuers']} 只股票，评分范围为 {spec['scoring_issuers']} 只股票。训练名册 SHA-256 为 `{pool['source_sha256']}`。", '']
            gaps = [row for row in spec['market_bar_audit']['training'] if row['status'] == 'unresolved']
            if gaps:
                lines += ['训练行情仍有成批缺档疑点。资料见冻结协议的 `market_bar_audit`。', '']
        for attempt in attempts:
            coverage = json.loads(attempt['payload']).get('training_pool_coverage')
            note = f" 输入 {coverage['requested_issuers']} 只，实际参与 {coverage['effective_issuers']} 只。" if coverage else ''
            lines.append(f"- {attempt['slot']} `{attempt['id']}`：{attempt['status']}，{attempt['seconds']:.2f} 秒。{note}{attempt['error'] or ''}")
        lines += ['', '## 证据边界','']+[f'- {x}。' for x in r['limits']]
        lines += ['', '收益标签、模拟账户与真实成交分别记录。前向观察由真实提交和成熟日期积累。',
                  '若历史条件未通过，保留当前正式模型，不构建最终候选。','']
        atomic(p/'REPORT.md','\n'.join(lines).encode('utf8'))
        return dict(report=str(p/'REPORT.md'),evaluation=r['evaluation_id'],gate=r['gate'])
