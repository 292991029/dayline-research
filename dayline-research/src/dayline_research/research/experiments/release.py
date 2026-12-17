"""Immutable candidate bundles and checked, explicit registry transitions."""
import shutil
from uuid import uuid4

from dayline_research.research.alpha import runtime
from . import evaluate, forward, runner, training_pool
from .contracts import NotReady, atomic, checked, digest, inside, lock, now, read, sha, sha_bytes, write
from .registry import Registry


def prepare(project,reg,exp,entry):
    p=reg.folder(exp)
    with lock(p/'candidate_build.lock'):
        if (p/'candidate.json').is_file():
            c,_,_=forward.candidate(reg,exp)
            return c
        result=runner.run(project,reg,exp,entry,'candidate')
        if result.get('research_status')=='no_new_training_data': return result
        with lock(p/'operation.lock'):
            spec=reg.protocol(exp); ph=reg.experiment(exp)['protocol_hash']
            successes=[r for r in reg.attempts(exp) if r['slot']=='final:H_refresh' and r['status']=='completed']
            if not successes: raise NotReady('最终拟合没有成功提交')
            r=runner.check_result(p,successes[0],ph)
            v='alpha_h20_phase3_'+digest([exp,r['model_hash']])[:20]
            f=p/'models'/v
            if not (f/'manifest.json').is_file():
                write(f/'model.json',r['model']); write(f/'groups.json',spec['reference']['groups'])
                pool_meta = {}
                if 'training_pool' in spec:
                    raw = inside(p, training_pool.ARCHIVE).read_bytes()
                    if sha_bytes(raw) != spec['training_pool']['source_sha256']:
                        raise ValueError('候选训练名册与冻结协议不一致')
                    atomic(f/training_pool.ARCHIVE, raw)
                    pool_meta = dict(training_pool=r['training_pool'], training_pool_coverage=r['training_pool_coverage'],
                                     training_panel_hash=r['training_panel_hash'], scoring_issuers=spec['scoring_issuers'],
                                     unresolved_market_gaps=r['unresolved_market_gaps'])
                write(f/'release.json',dict(schema_version=1,version=v,phase3_experiment=exp,chosen='H',
                     final_label_end=r['last_label'],horizon=20,benchmark='sh.510300',universe_size=len(spec['reference']['groups']),
                     feature_columns=spec['feature_order'],research_qualified=False,status='forward_observation',
                     protocol_hash=ph,training_cutoff=r['training_cutoff'],training_data_hash=r['training_data_hash'],
                     trainer_hash=r['trainer_hash'],fit_count=1,environment=r['environment'], **pool_meta))
                report=p/'REPORT.md'
                if report.exists(): atomic(f/'research_report.md',report.read_bytes())
                else: atomic(f/'research_report.md',f'# H20 前向候选\n\n实验 {exp}，协议 `{ph}`。\n'.encode('utf8'))
                write(f/'manifest.json',dict(schema_version=1,version=v,feature_code_sha256=spec['code_hashes']['feature'],
                                             files={q.name:sha(q) for q in f.iterdir() if q.is_file()}))
            checked(f,read(f/'manifest.json')['files'])
            value=dict(schema_version=1,version=v,protocol_hash=ph,model_hash=r['model_hash'],
                       manifest_hash=sha(f/'manifest.json'),frozen_at=now(),path=f.relative_to(p).as_posix(),
                       historical_evaluation=evaluate.load_evaluation(reg,exp)['evaluation_id'])
            write(p/'candidate.json',value)
            return value


def review(project,reg,exp):
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        if not (p/'candidate.json').is_file():
            return forward.readiness(project,reg,exp) | {'adoption_status':'not_eligible'}
        c,spec,_=forward.candidate(reg,exp)
        try:
            f=forward.latest_review(reg,exp)
        except NotReady:
            return {'adoption_status':'awaiting_forward_review','candidate':c['version']}
        active=runtime.registry(project)
        ok=f['gate']['status']=='passed' and active['active']==spec['reference']['version'] and active.get('manifest_sha256')==spec['reference']['manifest_hash']
        payload=dict(schema_version=1,experiment=exp,from_version=active['active'],to_version=c['version'],
                     from_hash=active.get('manifest_sha256'),to_hash=c['manifest_hash'],protocol_hash=c['protocol_hash'],
                     historical=c['historical_evaluation'],forward=f['id'],forward_gate=f['gate'],
                     adoption_status='eligible_for_explicit_choice' if ok else 'not_eligible',
                     limits=['历史仅回溯','开盘成交代理','无实际成交凭证'])
        ident=digest(payload)
        write(p/'adoption'/f'{ident}.json',payload | {'id':ident})
        return payload | {'id':ident}


def verify_transition(project,current,target,adopt,rollback):
    reg=Registry((adopt or rollback)['root'])
    if reg.root!=(project/'var/research/model_experiments').resolve():
        raise ValueError('实验审阅不属于该工程的正式实验目录')
    intent=adopt or rollback
    exp=intent['experiment']; rid=intent['review']
    p=reg.folder(exp)
    record=read(inside(p,f'adoption/{rid}.json'))
    if digest({k:v for k,v in record.items() if k!='id'})!=rid or record['id']!=rid:
        raise ValueError('采用审阅编号不一致')
    if rollback:
        events=[e for e in current['history'] if e.get('review_id')==rid and e.get('operation')=='adoption']
        if not events or current['active']!=events[-1]['to_version'] or target!=events[-1]['from_version']:
            raise ValueError('回退目标不是此次采用前的正式版本')
        if target!=runtime.LEGACY and sha(runtime.release_path(project,target)/'manifest.json')!=record['from_hash']:
            raise ValueError('回退材料与采用前摘要不同')
        return rid,any(e.get('to_version')==target and e.get('research_qualified') for e in current['history'])
    c,spec,_=forward.candidate(reg,exp)
    f=forward.latest_review(reg,exp)
    historical=evaluate.load_evaluation(reg,exp)
    if (record['adoption_status']!='eligible_for_explicit_choice' or record['from_version']!=current['active'] or
        record['from_hash']!=current.get('manifest_sha256') or record['from_hash']!=spec['reference']['manifest_hash'] or
        record['to_version']!=target or target!=c['version'] or record['to_hash']!=c['manifest_hash'] or
        sha(runtime.release_path(project,target)/'manifest.json')!=c['manifest_hash'] or
        f['gate']['status']!='passed' or f['id']!=record['forward'] or f['protocol_hash']!=c['protocol_hash'] or
        historical['gate']['status']!='passed' or historical['evaluation_id']!=c['historical_evaluation'] or
        f['candidate']!=target or record['experiment']!=exp):
        raise ValueError('候选未通过同一协议的采用审阅，或正式版本已变化')
    return rid,True


def change_version(project,reg,exp,review_id,version,reason,rollback=False):
    if reg.root!=(project/'var/research/model_experiments').resolve():
        raise ValueError('切换模型须使用该工程的正式实验目录')
    p=reg.folder(exp)
    with lock(p/'operation.lock'):
        intent=dict(root=str(reg.root),experiment=exp,review=review_id)
        if rollback:
            return runtime.activate(project,version,reason,rollback_review=intent)
        c,_,_=forward.candidate(reg,exp)
        current=runtime.registry(project)
        record=read(inside(p,f'adoption/{review_id}.json'))
        if (record.get('id')!=review_id or digest({k:v for k,v in record.items() if k!='id'})!=review_id or
            record['adoption_status']!='eligible_for_explicit_choice' or version!=c['version'] or
            record['from_version']!=current['active'] or record['forward']!=forward.latest_review(reg,exp)['id'] or not reason.strip()):
            raise NotReady('采用请求缺有效审阅、候选、明确原因，或基线已变化')
        target=runtime.release_path(project,version)
        if not target.exists():
            temp=target.with_name('.candidate-'+uuid4().hex)
            shutil.copytree(inside(p,c['path']),temp)
            checked(temp,{'manifest.json':c['manifest_hash']})
            temp.rename(target)
        return runtime.activate(project,version,reason,experiment_review=intent)
