"""Offline operator commands for Dayline's H20 experiment center."""
import argparse
import os
from pathlib import Path
import sqlite3
import sys

PROJECT=Path(__file__).resolve().parents[1]


def parser():
    from dayline_research.research.experiments.registry import TRAINING_TEMPLATE

    p=argparse.ArgumentParser(description='Dayline H20 模型实验中心')
    p.add_argument('--root', type=Path, default=PROJECT/'var/research/model_experiments')
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('preflight')
    sub.add_parser('list')
    sub.add_parser('register-data-research', help='Register separate Phase 4 research drafts')
    sub.add_parser('gui')
    create=sub.add_parser('create')
    create.add_argument('--template',choices=[TRAINING_TEMPLATE],default=TRAINING_TEMPLATE)
    create.add_argument('--id',required=True)
    create.add_argument('--parent')
    for name in ('snapshot','freeze','run','resume','cancel','status','evaluate','report','prepare-candidate',
                 'record-forward','register-batch','review-due','adoption-review','activate','rollback','_worker'):
        s=sub.add_parser(name)
        s.add_argument('--experiment',required=True)
        if name in ('record-forward','register-batch'):
            s.add_argument('--calendar',type=Path,required=True)
        if name in ('activate','rollback'):
            s.add_argument('--review',required=True)
            s.add_argument('--version',required=True)
            s.add_argument('--reason',required=True)
            s.add_argument('--confirm',action='store_true',required=True)
        if name=='_worker':
            s.add_argument('--attempt',required=True)
    sub.add_parser('backup').add_argument('--target',type=Path,required=True)
    sub.add_parser('restore').add_argument('--source',type=Path,required=True)
    return p


def dispatch(a, reg):
    from dayline_research.research.experiments import runner, training_pool
    from dayline_research.research.experiments.contracts import NotReady, sha_bytes
    from dayline_research.research.experiments.registry import TRAINING_TEMPLATE
    cmd=a.command
    if cmd=='preflight':
        from dayline_research.desktop.paths import diagnostics
        from dayline_research.research.alpha.runtime import load_release
        from dayline_research.research.experiments.train import environment
        from dayline_research.research.experiments.registry import BUDGET
        from dayline_research.desktop.paths import market_paths
        from dayline_research.research.data import read_day
        report=diagnostics(PROJECT)
        b=load_release(PROJECT)
        _,dirs=market_paths(PROJECT)
        indices=[read_day(dirs[m]/f'{m}{c}.day',d) for m,c,d in [('sh','000001',100),('sz','399001',100),('sh','510300',1000)]]
        pool = dict(template=TRAINING_TEMPLATE, configured_path=training_pool.CONFIG, requested_issuers=training_pool.SIZE)
        market_codes = {g['id'] for g in b['groups']}
        try:
            raw = training_pool.read_config(PROJECT)
            training_codes = {g['id'] for g in training_pool.parse_roster(raw)}
            market_codes.update(training_codes)
            pool.update(source_sha256=sha_bytes(raw), input_files_present=sum(
                (dirs[m]/f'{m}{c}.day').is_file() for m,c in (code.split('.') for code in training_codes)))
        except (NotReady, ValueError) as exc:
            pool['error'] = str(exc)
        return report | dict(model=b['version'],groups=len(b['groups']),scoring_issuers=len(b['groups']),
               training_pool=pool,environment=environment(),budget=BUDGET,
               latest_sessions=[f.index[-1].date().isoformat() for f in indices],
               same_market_calendar=indices[0].index.equals(indices[1].index),
               approximate_input_bytes=sum((dirs[m]/f'{m}{c}.day').stat().st_size for m,c in
                   (code.split('.') for code in market_codes) if (dirs[m]/f'{m}{c}.day').is_file()),
               approximate_panel_rows=len(indices[0])*len(b['groups']),
               approximate_training_panel_rows=len(indices[0])*training_pool.SIZE if 'error' not in pool else None)
    if cmd=='list': return reg.listing()
    if cmd=='register-data-research':
        from dayline_research.research.phase4_protocols import register
        return register(reg.root)
    if cmd=='gui':
        from dayline_research.research.experiments.ui import launch
        return launch(PROJECT,reg.root,Path(__file__))
    if cmd=='create':
        pool = training_pool.read_config(PROJECT)
        return reg.create(a.id,a.parent,pool_source=pool) | dict(
            template=TRAINING_TEMPLATE, training_pool_sha256=sha_bytes(pool), training_pool_issuers=training_pool.SIZE)
    if cmd in ('backup','restore'):
        from dayline_research.research.experiments.backup import backup, restore
        return backup(reg,a.target) if cmd=='backup' else restore(a.source,reg.root)
    exp=a.experiment
    if cmd=='snapshot': return runner.snapshot_experiment(PROJECT,reg,exp)
    if cmd=='freeze':
        spec=runner.freeze_experiment(PROJECT,reg,exp)
        result = {'experiment':exp,'protocol_hash':reg.experiment(exp)['protocol_hash'],
                  'template':spec['template'],'final_cutoff':spec['final_cutoff'],'folds':spec['folds'],'budget':spec['budget']}
        if 'training_pool' in spec:
            result.update(training_pool=spec['training_pool'], scoring_issuers=spec['scoring_issuers'],
                          market_bar_audit=spec['market_bar_audit'])
        return result
    if cmd in ('run','resume'): return runner.run(PROJECT,reg,exp,Path(__file__),cmd)
    if cmd=='cancel': return runner.cancel_run(reg,exp)
    if cmd=='_worker':
        runner.worker(PROJECT,reg,exp,a.attempt)
        return {'committed':True}
    if cmd=='status':
        row=reg.experiment(exp)
        folder=reg.folder(exp)
        from dayline_research.research.experiments.registry import BUDGET
        row.update(attempts=reg.attempts(exp),events=reg.history(exp),active_seconds=reg.elapsed(exp),budget=BUDGET)
        if (folder/'evaluation_pointer.json').is_file():
            from dayline_research.research.experiments.evaluate import load_evaluation
            row['gate']=load_evaluation(reg,exp)['gate']
        row['candidate_frozen']=(folder/'candidate.json').is_file()
        return row
    if cmd in ('evaluate','report'):
        from dayline_research.research.experiments.evaluate import evaluate, report
        return evaluate(PROJECT,reg,exp) if cmd=='evaluate' else report(reg,exp)
    if cmd in ('prepare-candidate','activate','rollback','adoption-review'):
        from dayline_research.research.experiments import release
        if cmd=='prepare-candidate': return release.prepare(PROJECT,reg,exp,Path(__file__))
        if cmd=='adoption-review': return release.review(PROJECT,reg,exp)
        if reg.root!=(PROJECT/'var/research/model_experiments').resolve():
            raise ValueError('隔离实验目录不能改动本工程的正式注册表')
        return release.change_version(PROJECT,reg,exp,a.review,a.version,a.reason,rollback=cmd=='rollback')
    from dayline_research.research.experiments import forward
    if cmd=='record-forward': return forward.record(PROJECT,reg,exp,a.calendar)
    if cmd=='register-batch': return forward.register(PROJECT,reg,exp,a.calendar)
    if cmd=='review-due': return forward.review_due(PROJECT,reg,exp)
    raise ValueError('未知命令')


def main():
    sys.path.insert(0,str(PROJECT/'src'))
    args=parser().parse_args()
    # Set before importing NumPy or the training worker.
    for k in ('OPENBLAS','OMP','MKL','NUMEXPR','VECLIB_MAXIMUM','BLIS'):
        os.environ[k+'_NUM_THREADS']='2'
    from dayline_research.research.experiments.registry import Registry
    from dayline_research.research.experiments.contracts import Busy, NotReady, encode
    try:
        out=dispatch(args,Registry(args.root))
        if isinstance(out,int): return out
        print(encode(out).decode('utf8'))
        return 0
    except (NotReady,Busy,ValueError,KeyError,OSError,ImportError,RuntimeError,AssertionError,sqlite3.Error) as exc:
        code=3 if isinstance(exc,(NotReady,ImportError)) else 4 if isinstance(exc,Busy) else 2 if isinstance(exc,(ValueError,KeyError)) else 5
        print(str(exc),file=sys.stderr)
        print(encode(dict(engine_status='error',error_type=type(exc).__name__,error=str(exc))).decode('utf8'))
        return code


if __name__=='__main__':
    raise SystemExit(main())
