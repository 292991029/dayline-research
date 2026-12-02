"""Run the independent public-data collector and import completed stage outputs."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tomllib

from .akshare_import import import_evidence
from .core import MacroError, digest, encoded, utcnow
from .providers import stop_process


def process(command, check, *, timeout=0.25):
    with subprocess.Popen([str(arg) for arg in command], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding='utf-8') as child:
        try:
            while True:
                check()
                try:
                    stdout, stderr = child.communicate(timeout=timeout)
                    return child.returncode, stdout, stderr
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            stop_process(child)
            raise


def configuration(settings):
    path = settings.project / 'config/source-update.toml'
    try:
        cfg = tomllib.loads(path.read_text('utf-8'))
        executable = (settings.project / cfg.get('akshare_python', sys.executable)).resolve()
        collector = (settings.project / cfg['collector']).resolve()
    except (OSError, ValueError, KeyError, TypeError):
        raise MacroError('无法读取资料更新配置。') from None
    if not executable.is_file() or not collector.is_file():
        raise MacroError('采集解释器或工具不可用，请检查 config/source-update.toml。')
    return executable, collector, cfg


def get_stage(store, task, scope, stage):
    rows = store.rows('SELECT payload FROM source_updates WHERE task_id=? AND scope=? AND stage=?',
                      (task, scope, stage))
    return json.loads(rows[0]['payload']) if rows else None


def save_stage(store, task, scope, stage, result):
    with store.connect() as conn:
        conn.execute('INSERT INTO source_updates VALUES (?,?,?,?) ON CONFLICT DO UPDATE SET payload=excluded.payload',
                     (task, scope, stage, encoded(result)))


def queue(service, scopes, *, auto_extract, minutes=False):
    scopes = list(dict.fromkeys(scopes))
    if not 1 <= len(scopes) <= 10:
        raise MacroError('请选择 1 至 10 只证券。')
    _, _, cfg = configuration(service.settings)
    date = datetime.now(timezone(timedelta(hours=8))).date()
    instruments = {item['id']: item for item in service.store.instruments()}
    targets = []
    for scope in scopes:
        security = scope.removeprefix('security:')
        item = instruments.get(security)
        if not item or item['kind'] != 'stock' or item['market'] not in {'sh', 'sz'}:
            raise MacroError('资料更新适用于已加入关注列表的沪深股票。')
        prior = service.store.rows(
            "SELECT 1 FROM source_updates WHERE scope=? AND stage='collect' AND json_extract(payload,'$.complete')=1",
            (scope,))
        targets.append({'scope': scope, 'security': security,
                        'industry_code': cfg.get('sw_index', {}).get(security),
                        'industry_benchmark': cfg.get('industry_benchmark', {}).get(security),
                        'concept_name': cfg.get('concept', {}).get(security),
                        'start': (date - timedelta(days=6 if prior else 29)).strftime('%Y%m%d'),
                        'end': date.strftime('%Y%m%d')})
    return service.store.enqueue('source-update', scopes[0],
                                 {'targets': targets, 'minutes': bool(minutes),
                                  'auto_extract': bool(auto_extract)}, repeat=True)


def collect(service, task, target, check, *, minutes, allowance):
    scope, security = target['scope'], target['security']
    task_id = task['id']
    root = service.store.root / 'source-cache' / security
    root.mkdir(parents=True, exist_ok=True)
    prior = get_stage(service.store, task_id, scope, 'collect')
    if prior and prior.get('in_progress'):
        prior = dict(prior, in_progress=False, complete=False,
                     detail='上次采集中断；保留已完成文件和预留额度。')
        save_stage(service.store, task_id, scope, 'collect', prior)
    executable, collector, _ = configuration(service.settings)
    feeds = ['notice-cninfo', 'news-em', 'dividend-cninfo', 'daily-sina']
    if target['industry_code']:
        feeds.append('industry-sw')
    if target.get('concept_name'):
        feeds.append('concept-members-em')
    if minutes:
        feeds.extend(('minute1-sina', 'minute5-sina'))
    # Cache compatibility includes the requested date interval and configured feeds.
    requested = [target['start'], target['end']]
    if not prior:
        for row in service.store.rows("""SELECT su.payload,t.finished_at FROM source_updates su
                JOIN tasks t ON t.id=su.task_id WHERE su.scope=? AND su.stage='collect'
                AND json_extract(su.payload,'$.complete')=1 AND t.finished_at IS NOT NULL
                ORDER BY t.finished_at DESC LIMIT 1""", (scope,)):
            earlier = json.loads(row['payload'])
            fetched = [value['retrieved_at'] for value in earlier.get('feeds', {}).values()
                       if value.get('retrieved_at')]
            age = datetime.now(timezone.utc) - datetime.fromisoformat(min(fetched) if fetched else row['finished_at'])
            if (timedelta(0) <= age < timedelta(hours=service.settings.budget['source_cache_hours'])
                    and set(feeds) <= set(earlier['feeds'])
                    and all((Path(earlier['snapshot']) / (feed + '.json')).is_file() for feed in feeds)
                    and earlier.get('industry_code') == target['industry_code']
                    and earlier.get('concept_name') == target.get('concept_name')
                    and earlier.get('interval')
                    and earlier['interval'][0] <= requested[0] <= requested[1] <= earlier['interval'][1]):
                prior = dict(earlier, attempts=0, cache_origin=earlier['snapshot'])
                save_stage(service.store, task_id, scope, 'collect', prior)
    if not prior:
        if allowance <= 0:
            raise MacroError('本任务采集请求预算已用尽。')
        # Reserve before launching. A crash with no finished ledger keeps the allowance charged.
        run_id = task_id
        candidate = root / task_id
        if candidate.exists():
            run_id += '-' + digest(utcnow())[:8]
        snapshot = root / run_id
        save_stage(service.store, task_id, scope, 'collect', {
            'complete': False, 'in_progress': True, 'attempts': allowance, 'snapshot': str(snapshot)})
        command = [executable, '-B', '-X', 'utf8', collector, 'collect', security,
                   '--start', target['start'], '--end', target['end'], '--output', root,
                   '--run-id', run_id, '--max-requests', allowance]
        group_budgets = {}
        blocked_groups = set()
        for row in service.store.rows("""SELECT payload FROM source_updates
                WHERE task_id=? AND scope<>? AND stage='collect'""", (task_id, scope)):
            previous = json.loads(row['payload'])
            if previous.get('cache_origin'):
                continue
            for feed in previous.get('feeds', {}).values():
                group = feed.get('source_group')
                if group:
                    group_budgets[group] = max(0, group_budgets.get(group, 20) - (feed.get('attempt_charge') or 0))
                    if feed.get('stop_source'):
                        blocked_groups.add(group)
        command.extend(('--group-budgets', json.dumps(group_budgets)))
        for group in sorted(blocked_groups):
            command.extend(('--blocked-group', group))
        if target['industry_code']:
            command.extend(('--industry-code', target['industry_code']))
        if target.get('concept_name'):
            command.extend(('--concept-name', target['concept_name']))
        for feed in feeds:
            command.extend(('--feed', feed))
        code, _, _ = process(command, check)
        statuses = {}
        for feed in feeds:
            file = snapshot / (feed + '.json')
            if file.is_file():
                data = json.loads(file.read_text('utf-8'))
                statuses[feed] = {k: data.get(k) for k in (
                    'status', 'retrieved_at', 'rows', 'error_type', 'requests', 'source_group', 'attempt_charge', 'stop_source')}
        attempts = sum(item['attempt_charge'] or 0 for item in statuses.values())
        # A missing request ledger may indicate a killed worker. Charge conservatively.
        if len(statuses) < len(feeds) or any(item['error_type'] in {
            'Timeout', 'CalledProcessError', 'JSONDecodeError'} for item in statuses.values()):
            attempts = allowance
        prior = {'complete': code == 0 and len(statuses) == len(feeds), 'snapshot': str(snapshot), 'industry_code': target['industry_code'],
                 'concept_name': target.get('concept_name'), 'interval': requested, 'attempts': attempts, 'feeds': statuses}
        save_stage(service.store, task_id, scope, 'collect', prior)
    result = dict(prior)
    latest = get_stage(service.store, task_id, scope, 'import')
    package = root / (task_id + '-evidence.json')
    if latest is None:
        if not any(Path(prior['snapshot']).glob('*.json')):
            raise MacroError('本轮没有完成的采集文件。')
        code, _, _ = process([executable, '-B', '-X', 'utf8', collector, 'evidence', security,
                              '--cache', root, '--snapshot', Path(prior['snapshot']).name, '--package', package], check)
        if code:
            raise MacroError('证据包生成失败，已保存采集状态。')
        ids = import_evidence(service.store, scope, package)
        manifest = json.loads(package.read_text('utf-8'))
        latest = {'package': str(package), 'documents': ids, 'issues': manifest.get('issues', [])}
        save_stage(service.store, task_id, scope, 'import', latest)
    result.update(latest)
    if get_stage(service.store, task_id, scope, 'daily') is None:
        code, stdout, _ = process([executable, '-B', '-X', 'utf8', collector, 'daily', security,
                                   '--cache', root, '--start', target['start'], '--end', target['end']], check)
        daily_file = root / (task_id + '-daily.json')
        if code == 0:
            daily = json.loads(stdout)
            temporary = daily_file.with_suffix('.tmp')
            temporary.write_text(stdout, 'utf-8')
            temporary.replace(daily_file)
            summary = {}
            for row in daily['rows']:
                status = row['status']
                summary[status] = summary.get(status, 0) + 1
            save_stage(service.store, task_id, scope, 'daily',
                       {'status': 'available', 'file': str(daily_file), 'counts': summary,
                        'completed_through': daily['completed_through']})
        else:
            save_stage(service.store, task_id, scope, 'daily', {'status': 'failed', 'detail': '日历、证券或行情无法校验'})
    if minutes and get_stage(service.store, task_id, scope, 'minutes') is None:
        daily_file = root / (task_id + '-daily.json')
        archive = root / (task_id + '-minutes.json')
        command = [executable, '-B', '-X', 'utf8', collector, 'minutes', security,
                   '--cache', root, '--output', archive]
        if daily_file.is_file():
            command.extend(('--daily-json', daily_file))
        code, output, _ = process(command, check)
        save_stage(service.store, task_id, scope, 'minutes',
                   {'status': 'available', 'file': str(archive), 'summary': json.loads(output)}
                   if code == 0 else {'status': 'failed'})
    if get_stage(service.store, task_id, scope, 'risk') is None:
        command = [executable, '-B', '-X', 'utf8', collector, 'risk', security, '--as-of', utcnow()]
        industry = target.get('industry_benchmark')
        if industry:
            command.extend(('--industry', industry))
        industry_snapshot = Path(prior['snapshot']) / 'industry-sw.json'
        if industry_snapshot.is_file():
            command.extend(('--industry-snapshot', industry_snapshot))
        code, output, _ = process(command, check)
        save_stage(service.store, task_id, scope, 'risk', json.loads(output) if code == 0
                   else {'status': 'insufficient_data'})
    return result
