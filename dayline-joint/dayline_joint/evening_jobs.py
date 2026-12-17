
"""Single-machine runner. The OS releases the lock when the process exits."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import uuid4

from .adapters import export_macro, macro_path
from .evening import coverage_for, freeze_session, ingest
from .evening_protocol import ID, EVIDENCE_END, NUMERIC_START, SAVE_END, boundary, latest_calendar, schedule
from .store import CHINA, clock


class Busy(ValueError):
    pass


@contextmanager
def exclusive(root):
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'evening.run.lock').open('a+b') as stream:
        stream.seek(0, 2)
        if not stream.tell():
            stream.write(b'\0')
            stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise Busy('已有连续研究任务运行') from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise Busy('已有连续研究任务运行') from exc
        yield


def call_child(project, store, *args):
    script = Path(__file__).resolve().parents[1] / 'joint_research.py'
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(script),
                             '--project', str(project), '--data', str(store.root), *args],
                            capture_output=True, encoding='utf-8', timeout=180, check=False,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError(result.stderr.strip() or f'子任务退出 {result.returncode}')
    return json.loads(result.stdout)


def run_daily(store, project, session=None, *, force_refresh=False):
    with exclusive(store.root):
        protocol, _ = store.get('evening_protocol', ID)
        now = clock()
        session = session or now.astimezone(CHINA).date().isoformat()
        dates = schedule(protocol, latest_calendar(store, protocol), session)
        run = uuid4().hex
        store.put('evening_run', run, dict(session=session, started_at=now.isoformat(),
                                         protocol_sha256=protocol['sha256']))
        def finish(status, **result):
            body = dict(session=session, run_id=run, status=status, **result)
            store.put('evening_run_result', run, body)
            return body

        if not dates['is_session']:
            return finish('calendar_unavailable' if session > latest_calendar(store, protocol)['sessions'][-1]
                          else 'not_a_session')
        if now >= boundary(session, EVIDENCE_END):
            result = freeze_session(store, protocol, session)
            return finish(**result)
        if now < boundary(session, NUMERIC_START):
            return finish('waiting_data', reason='日盘数据可用起点为15:45')
        try:
            ready = call_child(project, store, 'readiness', '--session', session, '--protocol', ID)
            if not ready['ready']:
                return finish('waiting_data', readiness=ready)
            previous = [body for _, body, _ in store.records('evening_coverage')
                        if body['session'] == session and body['protocol_sha256'] == protocol['sha256']]
            identity = f"{session}:{protocol['sha256']}:{ready['readiness_fingerprint']}"
            cached = [body for key, body, _ in store.records('evening_technical_stage')
                      if (key == identity or key.startswith(identity + ':'))
                      and previous and body['coverage'] == previous[-1]]
            if cached and not force_refresh:
                coverage = cached[0]['coverage']
            else:
                if clock() >= boundary(session, EVIDENCE_END):
                    return finish('missed_deadline', readiness=ready)
                result = call_child(project, store, 'export-technical', '--evening')
                after = call_child(project, store, 'readiness', '--session', session, '--protocol', ID)
                if not after['ready'] or after['readiness_fingerprint'] != ready['readiness_fingerprint']:
                    return finish('waiting_data', reason='推断期间行情有变动，等待重试')
                if clock() >= boundary(session, EVIDENCE_END):
                    return finish('missed_deadline', readiness=after)
                imported = ingest(store, result['bundle'])
                coverage = coverage_for(store, protocol, session, imported['snapshot'])
                # Forced refreshes preserve a separate stage version.
                cache_key = identity if not any(key == identity for key, _, _
                                               in store.records('evening_technical_stage')) else f'{identity}:{run}'
                store.put('evening_technical_stage', cache_key, dict(coverage=coverage))

            macro_db = macro_path(project / 'dayline-macro')
            if not macro_db.is_file():
                return finish('partial', coverage=coverage, reason='尚无宏观数据库')
            try:
                bundles = export_macro(macro_db, store.root / 'exports')
            except (ValueError, sqlite3.Error) as exc:
                return finish('partial', coverage=coverage, reason=str(exc))
            macro_count = 0
            for bundle in bundles:
                if clock() >= boundary(session, EVIDENCE_END):
                    break
                ingest(store, bundle)
                macro_count += 1
            return finish('prepared' if macro_count else 'partial', coverage=coverage,
                          macro_snapshots_processed=macro_count,
                          reason=None if macro_count else '尚无宏观端已保存的可用跟踪快照')
        except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error) as exc:
            return finish('failed', reason=str(exc))


def missed_batches(store, through):
    protocol, _ = store.get('evening_protocol', ID)
    calendar = latest_calendar(store, protocol)
    observed = {item['session'] for _, item, _ in store.records('evening_decision')}
    now = clock()
    missing = [day for day in calendar['sessions']
               if protocol['anchor'] <= day <= through and boundary(day, SAVE_END) <= now
               and day not in observed and schedule(protocol, calendar, day)['is_batch']]
    return dict(status='checked', missing_batches=missing,
                calendar_through=calendar['sessions'][-1])
