"""Freeze the first protocol and run isolated, accounted optimizer attempts."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from dayline_research.adapters import tdx_daily
from dayline_research.desktop import freshness
from dayline_research.research import data, execution
from dayline_research.research.alpha import features, runtime
from . import market_calendar, market_inputs, market_repair, snapshot, train, training_pool
from .contracts import Busy, NotReady, checked, digest, inside, lock, now, read, sha, write
from .registry import BUDGET, GATES, TEMPLATE, TRAINING_TEMPLATE


def engine(project, template=TEMPLATE):
    folder = project.parent/'dayline-joint'
    files = {'portfolio': folder/'dayline_joint/portfolio.py',
             'execution': Path(execution.__file__), 'data': Path(data.__file__),
             'feature': Path(features.__file__), 'trainer': Path(train.__file__),
             'snapshot': Path(snapshot.__file__)}
    if template == TRAINING_TEMPLATE:
        files['training_pool'] = Path(training_pool.__file__)
        files['market_repair'] = Path(market_repair.__file__)
        files['market_calendar'] = Path(market_calendar.__file__)
        files['market_inputs'] = Path(market_inputs.__file__)
        files['freshness'] = Path(freshness.__file__)
        files['tdx_daily'] = Path(tdx_daily.__file__)
        files['runner'] = Path(__file__)
    return files


def check_code(project, spec):
    if {k:sha(p) for k,p in engine(project, spec['template']).items()} != spec['code_hashes']:
        raise ValueError('代码与冻结协议摘要不同；请恢复归档代码或新建实验')


def draft_training_pool(reg, exp):
    creation = reg.creation(exp)
    if creation['template'] == TEMPLATE:
        return None, None
    if creation['template'] != TRAINING_TEMPLATE:
        raise ValueError('未知实验训练协议')
    source_hash = creation['training_pool_sha256']
    groups = training_pool.load_roster(reg.folder(exp), source_hash)
    return groups, training_pool.roster_spec(groups, source_hash)


def training_panel(reg, experiment, spec, *, with_market=False):
    if spec['template'] == TRAINING_TEMPLATE:
        return training_pool.load_panel(experiment, spec)
    panel, manifest, _ = snapshot.load_snapshot(reg.root, experiment, spec, with_market=with_market)
    return panel, manifest, None


def unresolved_market_gaps(manifest, cutoff):
    return [row for row in manifest['market_bar_audit']['training']
            if row['status'] == 'unresolved' and row['session'] <= cutoff]


def snapshot_experiment(project, reg, exp):
    p = reg.folder(exp)
    with lock(p/'operation.lock'):
        if reg.experiment(exp)['state']!='draft':
            raise ValueError('仅草案可以生成快照')
        training_groups, pool = draft_training_pool(reg, exp)
        ref = p/'reference.json'
        if ref.exists():
            b = read(ref)
            checked(p/'reference', b['files'])
        else:
            b = snapshot.archive_reference(project,p)
            write(ref,b)
        if pool:
            snap = training_pool.build_snapshot(project, reg.root, p, b, training_groups, pool)
        else:
            snap = snapshot.build_snapshot(project,reg.root,p,b)
        reg.set_snapshot(exp,snap)
        return snap | {'manifest':str(inside(p,snap['folder'])/'manifest.json')}


def freeze_experiment(project,reg,exp):
    p = reg.folder(exp)
    with lock(p/'operation.lock'):
        row = reg.experiment(exp)
        if row['state']!='draft':
            return reg.protocol(exp)
        if not row['snapshot']:
            raise NotReady('请先保存行情快照')
        b = read(p/'reference.json')
        checked(p/'reference', b['files'])
        groups = read(p/'reference/groups.json')
        if groups != b['groups']:
            raise ValueError('正式模型归档分组不一致')
        _, pool = draft_training_pool(reg, exp)
        template = TRAINING_TEMPLATE if pool else TEMPLATE
        sources = engine(project, template)
        spec = dict(schema_version=1, experiment_id=exp, parent_experiment_id=row['parent_id'],
                    template=template, frozen_at=now(), snapshot=json.loads(row['snapshot']),
                    groups_hash=digest(groups), reference=b, feature_order=features.FEATURES,
                    label_version=snapshot.LABEL, trainer_recipe=train.RECIPE,
                    hypothesis='同一 H20 Huber 配方更新成熟训练数据是否改善后续排序及模拟账户',
                    primary_change='training_label_cutoff', anchor_lag=126,
                    controls=['H_anchor','H_refresh','M_control'],
                    metrics={'primary':'daily_three_group_equal_spearman',
                             'secondary':['quintiles','mae','rmse','account_net_return','drawdown']},
                    environment=train.environment(), budget=BUDGET, gates=GATES,
                    code_hashes={k:sha(path) for k,path in sources.items()},
                    stop_rules=['budget_exhausted','cancelled','not_converged_no_retry','source_mismatch'])
        if pool:
            spec['training_pool'] = pool
            spec['scoring_issuers'] = len(groups)
        panel, m, training_groups = training_panel(reg, p, spec)
        if pool:
            market_repair.require_current(m, datetime.fromisoformat(spec['frozen_at']))
        spec['folds'] = train.folds(m['calendar'],panel)
        if pool:
            spec['market_bar_audit'] = m['market_bar_audit']
            for fold in spec['folds']:
                for role, key in [('H_anchor', 'anchor_cutoff'), ('H_refresh', 'refresh_cutoff')]:
                    frame = train.training_rows(panel, fold[key])
                    fold[role]['training_pool_coverage'] = training_pool.coverage(frame, panel, m, training_groups)
        spec['final_cutoff'] = m['calendar'][-1]
        spec['forward_policy'] = dict(anchor='first_session_closed_after_T0', batch_sessions=20,
                                      revision='first_valid_submission_only', open='09:30', closed='15:45')
        joint = project.parent/'dayline-joint/protocol.json'
        pol = read(joint)
        spec['execution'] = {k:pol[k] for k in ('initial_cash','slots','fees','horizon','batch_sessions',
                                              'capacity_fraction','maximum_holding_sessions','opening_slippage_stress')}
        if spec['execution']['horizon']!=20 or spec['execution']['batch_sessions']!=20:
            raise ValueError('共同账户协议不是固定 H20/20日批次')
        spec['execution_source_hash']=sha(joint)
        spec['execution_code_assumptions']=dict(sell_stamp_tax_before_20230828=.001,
            sell_stamp_tax_since_20230828=.0005, stock_open_proxy=.045, share_lot=100, t_plus=1,
            dividend_net_fraction=.8, bonus_release_sessions=10, dividend_receivable_not_spendable=True)
        spec['execution_policy_hash']=digest([spec['execution'],spec['execution_code_assumptions'],
                                               spec['code_hashes']['portfolio'],spec['code_hashes']['execution']])
        for fold in spec['folds']:
            for role,key in [('H_anchor','anchor_cutoff'),('H_refresh','refresh_cutoff')]:
                if fold[key] and fold['account_start'] and fold[key]>=fold['account_start']:
                    raise ValueError('训练截止越过评价起点')
        frozen = reg.freeze(exp,spec)
        write(p/'splits.json',frozen['folds'])
        write(p/'environment.json',frozen['environment'])
        for k,path in sources.items():
            from .contracts import atomic
            atomic(p/'recipe_source'/f'{k}.py',path.read_bytes())
        return frozen


def result_file(p, attempt):
    return inside(p,f"attempts/{attempt['id']}/result.json")


def check_result(p, attempt, protocol_hash):
    target = result_file(p,attempt)
    if attempt['result_hash'] and sha(target)!=attempt['result_hash']:
        raise ValueError('训练产物摘要不一致')
    value = read(target)
    if value['attempt_id']!=attempt['id'] or value['slot']!=attempt['slot'] or value['protocol_hash']!=protocol_hash:
        raise ValueError('训练产物身份不一致')
    if value['model_hash']!=digest(value['model']) or value['model']['features']!=features.FEATURES:
        raise ValueError('训练模型或特征契约不一致')
    payload = json.loads(attempt['payload'])
    if 'training_pool_coverage' in payload and (value.get('training_pool_coverage') != payload['training_pool_coverage']
            or value.get('training_panel_hash') != payload['data_hash']
            or value.get('unresolved_market_gaps') != payload.get('unresolved_market_gaps')):
        raise ValueError('训练产物证券覆盖或训练面板摘要不一致')
    return value


def worker(project,reg,exp,aid):
    """Private CLI. Claim a reserved attempt once before importing the optimizer."""
    p = reg.folder(exp)
    spec = reg.protocol(exp)
    check_code(project,spec)
    try:
        with lock(p/'operation.lock'):
            pass
    except Busy:
        pass
    else:
        raise Busy('拟合子进程必须由持锁的运行器启动')
    with lock(p/'worker.lock'):
        with reg.db() as c:
            c.execute('BEGIN IMMEDIATE')
            a=c.execute("SELECT * FROM attempts WHERE id=? AND experiment=? AND status='reserved'",(aid,exp)).fetchone()
            if not a:
                raise Busy('没有有效拟合预留')
            a=dict(a)
            c.execute("UPDATE attempts SET status='running',started=? WHERE id=?",(now(),aid))
        import threading

        def watchdog():
            # Stop orphaned optimizer processes, including after a controller crash.
            while True:
                time.sleep(.5)
                try:
                    with lock(p/'operation.lock'):
                        os._exit(125)
                except Busy:
                    pass

        threading.Thread(target=watchdog,daemon=True).start()
        payload=json.loads(a['payload'])
        panel, manifest, groups = training_panel(reg, p, spec)
        frame=train.training_rows(panel,payload['cutoff'])
        if len(frame)!=payload['rows'] or frame.date.nunique()!=payload['days'] or payload['days']<GATES['train_days']:
            raise ValueError('训练切分与冻结计划不一致')
        extra = {}
        if groups is not None:
            coverage = training_pool.coverage(frame, panel, manifest, groups)
            gaps = unresolved_market_gaps(manifest, payload['cutoff'])
            if coverage != payload['training_pool_coverage'] or gaps != payload['unresolved_market_gaps']:
                raise ValueError('参与拟合的证券与预留切分不一致')
            extra.update(training_pool_coverage=coverage, training_pool=spec['training_pool'],
                         scoring_issuers=spec['scoring_issuers'], training_panel_hash=manifest['training_panel_hash'],
                         unresolved_market_gaps=gaps)
        model=train.fit(frame)
        write(result_file(p,a),dict(schema_version=1,attempt_id=aid,slot=a['slot'],
            protocol_hash=reg.experiment(exp)['protocol_hash'],model_hash=digest(model),model=model,
            trained_at=now(),training_cutoff=payload['cutoff'],last_label=frame.label_end.max().date().isoformat(),
            training_rows=len(frame),training_days=int(frame.date.nunique()),environment=train.environment(),
            trainer_hash=spec['code_hashes']['trainer'],training_data_hash=spec['snapshot']['sha256'],seed=None, **extra))


def run(project,reg,exp,entry,mode='run'):
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        spec=reg.protocol(exp)
        check_code(project,spec)
        checked(p/'reference',spec['reference']['files'])
        panel,m,training_groups=training_panel(reg,p,spec,with_market=True)
        if train.environment()!=spec['environment']:
            raise ValueError('训练环境与冻结版本不一致')
        protocol_hash=reg.experiment(exp)['protocol_hash']
        cancel=p/'cancel.json'
        token=now()
        with lock(p/'worker.lock'):
            for a in reg.attempts(exp):
                if a['status'] in ('running','reserved'):
                    if result_file(p,a).is_file():
                        check_result(p,a,protocol_hash)
                        reg.update_attempt(a['id'],'completed',result_hash=sha(result_file(p,a)))
                    else:
                        reg.update_attempt(a['id'],'abandoned',error='运行中断，预留计入预算')
        if mode=='candidate':
            from .evaluate import load_evaluation
            gate=load_evaluation(reg,exp)
            if gate['gate']['status']!='passed':
                raise NotReady('历史条件未通过，不能构建最终候选')
            f=train.training_rows(panel,spec['final_cutoff'])
            if not f.label_end.gt(spec['reference']['final_label_end']).any():
                return {'research_status':'no_new_training_data'}
            slots=[('final:H_refresh',spec['final_cutoff'],len(f),int(f.date.nunique()))]
        else:
            slots=[(fold['id']+':'+role,fold[key],fold[role]['rows'],fold[role]['days'])
                   for fold in spec['folds'] for role,key in [('H_anchor','anchor_cutoff'),('H_refresh','refresh_cutoff')]]
        write(p/'active_run.json',dict(token=token,mode=mode))
        used=reg.elapsed(exp)
        usage=reg.begin_usage(exp)
        started=time.monotonic()
        reg.state(exp,'running')
        final='failed'
        skipped=[]
        try:
            for slot,cutoff,rows,days in slots:
                if cancel.exists() and read(cancel).get('token')==token:
                    final='cancelled'; break
                history=[a for a in reg.attempts(exp) if a['slot']==slot]
                successful=[a for a in history if a['status']=='completed']
                if successful:
                    check_result(p,successful[0],protocol_hash)
                    continue
                if days<GATES['train_days'] or (history and mode=='run') or any(a['status']=='model_error' for a in history):
                    skipped.append(dict(slot=slot, reason='insufficient_training_days' if days<GATES['train_days'] else 'attempt_already_recorded'))
                    continue
                elapsed=time.monotonic()-started
                remaining=spec['budget']['total_seconds']-used-elapsed
                if remaining<=0:
                    raise Busy('累计运行预算已耗尽')
                payload=dict(cutoff=cutoff,rows=rows,days=days,
                             data_hash=m['panel_hash'],recipe_hash=digest(train.RECIPE),
                             split_hash=digest([slot,cutoff,rows,days,protocol_hash]))
                coverage_note = ''
                if training_groups is not None:
                    frame = train.training_rows(panel, cutoff)
                    coverage = training_pool.coverage(frame, panel, m, training_groups)
                    gaps = unresolved_market_gaps(m, cutoff)
                    payload.update(data_hash=m['training_panel_hash'], training_pool_coverage=coverage,
                                   unresolved_market_gaps=gaps)
                    coverage_note = f"，{coverage['effective_issuers']}/{coverage['requested_issuers']} 只股票"
                    if gaps:
                        coverage_note += f'，{len(gaps)} 个市场日仍有成批缺档疑点'
                aid=reg.reserve(exp,slot,payload,spec['budget'])
                folder=p/'attempts'/aid
                folder.mkdir(parents=True,exist_ok=False)
                reservation = payload if training_groups is not None else dict(cutoff=cutoff,rows=rows,days=days)
                write(folder/'reservation.json',dict(id=aid,slot=slot,**reservation))
                env=dict(os.environ,OPENBLAS_NUM_THREADS='2',OMP_NUM_THREADS='2',MKL_NUM_THREADS='2',
                         NUMEXPR_NUM_THREADS='2',VECLIB_MAXIMUM_THREADS='2',BLIS_NUM_THREADS='2')
                tick=time.monotonic(); why=None
                print(f'拟合 {slot}：{rows} 行，{days} 个交易日{coverage_note}',file=sys.stderr,flush=True)
                with (folder/'worker.log').open('wb') as log:
                    proc=subprocess.Popen([sys.executable,'-X','utf8','-B',str(entry),'--root',str(reg.root),
                        '_worker','--experiment',exp,'--attempt',aid],stdout=log,stderr=log,env=env)
                    try:
                        while proc.poll() is None:
                            elapsed=time.monotonic()-started
                            reg.usage(usage,elapsed)
                            if cancel.exists() and read(cancel).get('token')==token:
                                why='cancelled'; break
                            if time.monotonic()-tick>=min(spec['budget']['single_seconds'],remaining):
                                why='timed_out'; break
                            time.sleep(.2)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait(timeout=10)
                a=next(a for a in reg.attempts(exp) if a['id']==aid)
                seconds=time.monotonic()-tick
                if proc.returncode==0 and result_file(p,a).is_file():
                    check_result(p,a,protocol_hash)
                    reg.update_attempt(aid,'completed',seconds,sha(result_file(p,a)))
                else:
                    status=why or ('model_error' if proc.returncode==2 else 'failed')
                    reg.update_attempt(aid,status,seconds,error=f'worker exit={proc.returncode}; {status}; 见 worker.log')
                    if why=='cancelled':
                        final='cancelled'; break
            else:
                final='completed'
        except (KeyboardInterrupt,OSError,ValueError):
            # Reconcile a reserved/running attempt immediately where possible.
            for a in reg.attempts(exp):
                if a['status'] in ('reserved','running') and not result_file(p,a).exists():
                    reg.update_attempt(a['id'],'abandoned',error='运行器中断，预留计入预算')
            raise
        finally:
            reg.usage(usage,time.monotonic()-started,True)
            reg.state(exp,final)
        return dict(engine_status=final,attempts=len(reg.attempts(exp)),skipped=skipped)


def cancel_run(reg,exp):
    p=reg.folder(exp)
    if reg.experiment(exp)['state']!='running':
        raise NotReady('没有正在运行的实验')
    active=read(p/'active_run.json')
    write(p/'cancel.json',active | {'requested_at':now()})
    return {'cancel_requested':True}
