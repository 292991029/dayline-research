"""Explicit offline commands for operators and the joint desktop."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from .adapters import export_macro, export_technical, macro_path
from .market import Market
from .research import build_cards
from .store import CHINA, Store, atomic, clock, encode, read_bundle
from .study import freeze, freeze_decision, report_summary, review_due, run_study
from .portfolio import verify
from . import evening, evening_inputs, evening_protocol, evening_jobs

ROOT = Path(__file__).parents[1]


def parser():
    p = argparse.ArgumentParser(description='Dayline 联合研究')
    p.add_argument('--project', type=Path, default=ROOT.parent)
    p.add_argument('--data', type=Path, default=ROOT / 'var' / 'joint')
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('check')
    t = sub.add_parser('export-technical')
    t.add_argument('--record', type=Path)
    t.add_argument('--security', action='append')
    t.add_argument('--output', type=Path)
    t.add_argument('--evening', action='store_true')
    m = sub.add_parser('export-macro')
    m.add_argument('--db', type=Path)
    m.add_argument('--run')
    m.add_argument('--immutable', action='store_true')
    m.add_argument('--output', type=Path)
    i = sub.add_parser('import')
    i.add_argument('bundles', nargs='+', type=Path)
    c = sub.add_parser('build-cards')
    c.add_argument('--as-of')
    c.add_argument('--security', action='append')
    n = sub.add_parser('add-note')
    n.add_argument('card')
    n.add_argument('text')
    f = sub.add_parser('freeze-protocol')
    f.add_argument('--spec', type=Path, default=ROOT / 'protocol.json')
    p2 = sub.add_parser('protocol-prepare')
    p2.add_argument('--calendar', type=Path, required=True)
    p2.add_argument('--output', type=Path, required=True)
    ext = sub.add_parser('calendar-extend')
    ext.add_argument('--calendar', type=Path, required=True)
    d = sub.add_parser('freeze-decision')
    d.add_argument('session')
    d.add_argument('--calendar', type=Path, help='带来源和交易日列表的本地 JSON')
    d.add_argument('--protocol', choices=('joint_event_v1', evening_protocol.ID), default='joint_event_v1')
    for name in ('review-due', 'run-study'):
        r = sub.add_parser(name)
        r.add_argument('--end')
        r.add_argument('--protocol', choices=('joint_event_v1', evening_protocol.ID), default='joint_event_v1')
        if name == 'run-study':
            r.add_argument('--retrospective-start', help='以指定交易日为锚点，运行历史探索')
    rep = sub.add_parser('export-report')
    rep.add_argument('study')
    rep.add_argument('output', type=Path)
    v = sub.add_parser('verify')
    v.add_argument('--bundle', type=Path)
    v.add_argument('--study')
    b = sub.add_parser('backup')
    b.add_argument('output', type=Path)
    for name in ('readiness', 'run-daily', 'seal-evidence', 'export-daily'):
        command = sub.add_parser(name)
        command.add_argument('--session', required=name != 'run-daily')
        command.add_argument('--protocol', choices=(evening_protocol.ID,), default=evening_protocol.ID)
        if name == 'run-daily':
            command.add_argument('--force-refresh', action='store_true')
        if name == 'export-daily':
            command.add_argument('--output', type=Path)
    for name in ('import-holdings', 'import-executions'):
        command = sub.add_parser(name)
        command.add_argument('--file', type=Path, required=True)
        command.add_argument('--account', required=True)
        mode = command.add_mutually_exclusive_group(required=True)
        mode.add_argument('--preview', action='store_true')
        mode.add_argument('--commit', action='store_true')
        command.add_argument('--expected-id')
        if name == 'import-holdings':
            command.add_argument('--as-of', required=True)
            command.add_argument('--complete', action='store_true')
    ingest = sub.add_parser('ingest-evening')
    ingest.add_argument('bundles', nargs='+', type=Path)
    action = sub.add_parser('record-action')
    action.add_argument('session')
    action.add_argument('security')
    action.add_argument('choice', choices=('accept', 'partial', 'modify', 'ignore', 'defer'))
    action.add_argument('--note', default='')
    tick = sub.add_parser('tick')
    tick.add_argument('--config', type=Path)
    resume = sub.add_parser('resume-run')
    resume.add_argument('run_id')
    catchup = sub.add_parser('catch-up')
    catchup.add_argument('--through', required=True)
    gui = sub.add_parser('gui')
    gui.add_argument('--home', action='store_true', help='在 Dayline 统一工作台打开训练')
    rev = sub.add_parser('review-week', help='只读核对本地研究周报和来源')
    rev.add_argument('--week')
    reg = sub.add_parser('register-week', help='追加本地研究周报，不生成或发送策略单')
    reg.add_argument('input', type=Path)
    return p


def dispatch(a):
    if a.command in ('review-week', 'register-week'):
        from . import research_week
        if a.command == 'register-week':
            return research_week.register(a.project, json.loads(a.input.read_bytes()))
        result = research_week.verify(a.project, a.week)
        if result is None:
            raise ValueError('指定周没有已登记的本地研究周报')
        return result
    tech = a.project / 'dayline-research'
    macro = macro_path(a.project / 'dayline-macro')
    if a.command == 'check':
        return {'project': str(a.project.resolve()), 'data': str(a.data.resolve()),
                'technical': tech.is_dir(), 'macro_db': str(macro.resolve()),
                'macro_db_exists': macro.is_file(), 'python': sys.version.split()[0]}
    if a.command == 'export-technical':
        if a.evening:
            if a.record or a.security:
                raise ValueError('夜间技术导出要求当前完整固定池')
            path = evening_inputs.technical_export(tech, a.output or a.data / 'exports')
            return {'bundle': str(path), 'count': len(read_bundle(path)['records'])}
        bundle = export_technical(tech, a.output or a.data / 'exports',
                                  record=a.record, securities=a.security)
        return {'bundle': str(bundle), 'count': len(read_bundle(bundle)['records'])}
    if a.command == 'export-macro':
        bundles = export_macro(a.db or macro, a.output or a.data / 'exports',
                               run=a.run, immutable=a.immutable)
        return {'bundles': list(map(str, bundles)),
                'status': 'available' if bundles else 'no_tracking_snapshots'}
    if a.command == 'gui':
        from .ui import run
        return run(a.project, a.data, home=a.home)
    if a.command == 'verify' and a.bundle:
        b = read_bundle(a.bundle)
        return {'verified': True, 'count': len(b['records'])}
    if a.command == 'readiness':
        return evening_inputs.market_readiness(tech, a.session)
    if a.command == 'protocol-prepare':
        body = evening_protocol.prepare(tech, json.loads(a.calendar.read_bytes()))
        atomic(a.output, encode(body))
        return {'status': 'prepared', 'output': str(a.output), 'protocol': body['id']}
    store = Store(a.data)
    if a.command == 'ingest-evening':
        return {'imports': [evening.ingest(store, bundle) for bundle in a.bundles]}
    if a.command == 'run-daily':
        return evening_jobs.run_daily(store, a.project, a.session, force_refresh=a.force_refresh)
    if a.command == 'tick':
        config = json.loads(a.config.read_bytes()) if a.config else {}
        if not isinstance(config, dict) or set(config) - {'force_refresh'} or (
                'force_refresh' in config and type(config['force_refresh']) is not bool):
            raise ValueError('运行配置仅支持布尔字段 force_refresh')
        return evening_jobs.run_daily(store, a.project, force_refresh=config.get('force_refresh', False))
    if a.command == 'resume-run':
        prior, _ = store.get('evening_run', a.run_id)
        return evening_jobs.run_daily(store, a.project, prior['session'])
    if a.command == 'catch-up':
        return evening_jobs.missed_batches(store, a.through)
    if a.command == 'calendar-extend':
        protocol, _ = store.get('evening_protocol', evening_protocol.ID)
        return evening_protocol.extend_calendar(store, protocol, json.loads(a.calendar.read_bytes()))
    if a.command in ('seal-evidence', 'export-daily'):
        key = f'{evening_protocol.ID}:{a.session}'
        if a.command == 'seal-evidence':
            protocol, _ = store.get('evening_protocol', evening_protocol.ID)
            return evening.seal(store, protocol, a.session)
        body, _ = store.get('evening_seal', key)
        if a.output:
            atomic(a.output, encode(body))
            return {'output': str(a.output)}
        return body
    if a.command in ('import-holdings', 'import-executions'):
        return evening_inputs.import_records(
            store, a.file, a.account, getattr(a, 'as_of', None), commit=a.commit,
            executions=a.command == 'import-executions', complete=getattr(a, 'complete', False),
            expected_id=a.expected_id)
    if a.command == 'record-action':
        return {'id': evening_inputs.record_action(store, a.session, a.security, a.choice, a.note)}
    if a.command == 'import':
        return [{'snapshot': key, 'added': added} for key, added in map(store.import_bundle, a.bundles)]
    if a.command == 'build-cards':
        try:
            calendar = Market(tech).calendar
        except (OSError, ValueError):
            calendar = []
        cards = build_cards(store, a.as_of or clock().isoformat(), calendar, a.security)
        return {'count': len(cards), 'calendar_available': bool(calendar),
                'statuses': {s: sum(c['status'] == s for c in cards)
                             for s in sorted({c['status'] for c in cards})}}
    if a.command == 'freeze-protocol':
        if json.loads(a.spec.read_bytes()).get('id') == evening_protocol.ID:
            return evening_protocol.freeze(store, tech, json.loads(a.spec.read_bytes()))
        return freeze(store, a.spec)
    if a.command == 'add-note':
        store.note(a.card, a.text)
        return {'card': a.card, 'added': True}
    if a.command in ('freeze-decision', 'review-due', 'run-study'):
        if a.protocol == evening_protocol.ID:
            protocol, _ = store.get('evening_protocol', evening_protocol.ID)
            if a.command == 'freeze-decision':
                return evening.freeze_session(store, protocol, a.session)
            from .evening_evaluation import evaluate
            if getattr(a, 'retrospective_start', None):
                raise ValueError('本入口只评价已保存并通过资格检查的夜间批次')
            return evaluate(store, protocol, Market(tech), a.end)
        market = Market(tech)
        if a.command == 'freeze-decision':
            rows = freeze_decision(store, market, 'joint_event_v1', a.session, a.calendar)
            return {'session': a.session, 'groups': [dict(group=r['group'], status=r['status']) for r in rows]}
        from datetime import time
        now = clock().astimezone(CHINA)
        sessions = [day for day in market.calendar if day < now.date().isoformat() or
                    (day == now.date().isoformat() and now.time() >= time(15,45))]
        if not sessions or (a.end and a.end not in sessions):
            raise ValueError('结束日期没有已完成的本地日线')
        end = a.end or sessions[-1]
        if a.command == 'review-due':
            rows = review_due(store, market, end)
            return {'count': len(rows), 'matured': sum(r['status'] == 'matured' for r in rows)}
        key, result = run_study(store, market, 'joint_event_v1', end, a.retrospective_start)
        return {'study': key} | report_summary(result)
    if a.command == 'export-report':
        result, _ = store.get('study', a.study)
        atomic(a.output, encode(report_summary(result)))
        return {'report': str(a.output)}
    if a.command == 'backup':
        return {'backup': str(store.backup(a.output))}
    if a.command == 'verify' and a.study:
        result, _ = store.get('study', a.study)
        accounts = [x for g in result['groups'] for x in g.get('accounts', {}).values()]
        for account in accounts:
            verify(account, result['protocol']['spec']['initial_cash'])
        return {'verified': True, 'accounts': len(accounts)}
    raise ValueError('请选择可核对的快照或实验')


def main():
    a = parser().parse_args()
    log = None
    record = None
    if a.command not in {'check', 'verify', 'gui', 'review-week', 'register-week'}:
        run_id = uuid4().hex
        log = a.data / 'runs' / (run_id + '.json')
        record = {'run_id': run_id, 'command': a.command,
                  'started_at': clock().isoformat(), 'status': 'started'}
    try:
        if log:
            atomic(log, encode(record))
        result = dispatch(a)
        if log:
            atomic(log, encode(record | {'status': 'completed', 'finished_at': clock().isoformat(),
                                         'result': result}))
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        if log:
            try:
                atomic(log, encode(record | {'status': 'failed', 'finished_at': clock().isoformat(),
                                             'error_type': type(exc).__name__, 'reason': str(exc)}))
            except OSError:
                pass
        print(f'错误: {exc}', file=sys.stderr)
        return 2
    if isinstance(result, int):
        return result
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, dict) and result.get('status') in {'failed', 'waiting_data'}:
        return 2 if result['status'] == 'failed' else 3
    return 0
