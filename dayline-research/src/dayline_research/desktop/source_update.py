"""Startup-only incremental updates for benchmarks and confirmed watch securities."""
from __future__ import annotations

import json
import os
import struct
from datetime import date, datetime, timedelta
from pathlib import Path

from dayline_research.adapters.tdx_daily import PackageNotPublished, fetch_package
from dayline_research.desktop.freshness import TZ, inspect_project, is_session
from dayline_research.desktop.paths import market_paths
from dayline_research.desktop.store import atomic_text
from dayline_research.desktop.task_control import TaskCancelled


def update_targets(project,watches):
    """Keep the active model's fixed reference pool current, without adding watches."""
    targets={'sh.000001':(100,True),'sz.399001':(100,True)}
    for watch in watches:
        if watch['kind'] not in ('stock','etf'):raise ValueError('关注证券品种未确认')
        targets[watch['id']]=(100 if watch['kind']=='stock' else 1000,False)
    required=set(targets)
    from dayline_research.research.alpha.runtime import registry,load_release,LEGACY
    if registry(project)['active']!=LEGACY:
        bundle=load_release(project)
        for member in bundle['groups']:targets.setdefault(member['id'],(100,False))
        targets.setdefault('sh.510300',(1000,False))
    return targets,set(targets)-required


def append_record(path: Path, record: bytes, backup: Path) -> bool:
    """Append under a mandatory Windows byte lock; never replace existing bars.

    Back up the complete original file before first mutation in this run. A
    failed write is truncated to the original length under the same lock.
    No file is created from a single day pretending to have complete history.
    """
    if len(record) != 32:
        raise ValueError('待追加日线不是32字节')
    with Path(path).open('r+b') as stream:
        size = os.fstat(stream.fileno()).st_size
        if not size or size % 32:
            raise ValueError(f'现有日线长度无效：{path.name}')
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, size+32)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            if os.fstat(stream.fileno()).st_size != size:
                raise ValueError('锁定前日线发生变化，请下次启动重试')
            stream.seek(size-32)
            last = stream.read(32)
            if struct.unpack_from('<I', last)[0] >= struct.unpack_from('<I', record)[0]:
                return False
            backup = Path(backup)
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                stream.seek(0)
                with backup.open('xb') as saved:
                    saved.write(stream.read())
                    saved.flush()
                    os.fsync(saved.fileno())
            stream.seek(size)
            try:
                stream.write(record)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.truncate(size)
                stream.flush()
                raise
            return True
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, size+32)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def update_source(project: Path, watches, state_root: Path, progress=lambda _: None,
                  now: datetime | None = None, fetcher=None) -> dict:
    """No network when already current/before 15:45. At most ten missing days.

    Individual stale watches alone do not cause repeated bulk downloads: they
    may be suspended. Only the benchmark calendar drives daily package fetches.
    Existing gaps before the benchmark date are reported, not silently filled.
    """
    now = now if now is not None else datetime.now(TZ)
    watches = tuple(watches)
    initial = inspect_project(project, watches, now)
    result = {'status': 'skipped', 'message': initial['message'], 'appended': 0,
              'packages': [], 'issues': [], 'source_before': initial}
    if not initial['download_due']:
        return result
    from PySide6.QtCore import QLockFile
    state_root = Path(state_root)
    state_root.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(state_root/'source-download.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        result.update(status='busy', message='已有日线下载任务，保留当前报告')
        return result
    try:
        _, directories = market_paths(project)
        start = min(date.fromisoformat(item['available']) for item in initial['indices'].values()
                    if item['available'])
        end = date.fromisoformat(initial['expected_session'])
        sessions = []
        cursor = start+timedelta(days=1)
        while cursor <= end:
            if is_session(cursor):sessions.append(cursor)
            cursor += timedelta(days=1)
        if len(sessions) > 10:
            raise ValueError('缺失超过10个交易日；本次不自动长批补数据，也不改下载完整历史包')
        targets,model_only = update_targets(project,watches)
        result['model_input_targets']=len(model_only)
        run = now.astimezone(TZ).strftime('%Y%m%dT%H%M%S%f')
        backup = state_root/'source-downloads/backups'/run
        for i, session in enumerate(sessions, 1):
            step = f'{i}/{len(sessions)} 日 · {session}'
            message = f'{step} · 读取缓存或下载（网络空闲超时 25 秒）'
            progress(message)
            try:
                cache = state_root/'source-downloads/packages'
                if fetcher is None:
                    quotes, evidence = fetch_package(session, cache, checkpoint=lambda: progress(message))
                else:
                    quotes, evidence = fetcher(session, cache)
            except PackageNotPublished as exc:
                result.update(status='pending', message=str(exc))
                break
            result['packages'].append(evidence)
            # Validate all required records for this day before mutating files.
            prepared = []
            for ident, (divisor, index) in targets.items():
                quote = quotes.get(ident)
                if quote is None:
                    if ident in model_only:
                        result['issues'].append(f'{ident} 模型池证券缺单日行情，保持缺失并由推断明确排除')
                        continue
                    raise ValueError(f'单日包缺少研究台使用的证券：{ident}')
                if quote.session != session:
                    raise ValueError('单日包日期与请求不一致')
                record = quote.day_record(divisor, index)
                if record is None:
                    if index:raise ValueError('基准指数无有效完整日线，保留现有文件')
                    result['issues'].append(f'{ident} {session} 无成交日线（可能停牌）')
                    continue
                market, code = ident.split('.')
                path = directories[market]/f'{market}{code}.day'
                if not path.is_file():
                    result['issues'].append(f'{ident} 缺少历史文件，未创建只有单日的伪完整历史')
                    continue
                prepared.append((index, path, record, backup/market/path.name))
            prepared.sort(key=lambda entry: entry[0])
            for number, (_, path, record, saved) in enumerate(prepared, 1):
                progress(f'{step} · 写入行情 {number}/{len(prepared)}')
                if append_record(path, record, saved):result['appended'] += 1
        else:
            result.update(status='updated', message=f"盘后增量处理完成，追加 {result['appended']} 条日线")
        result['backup_directory'] = str(backup)
    except TaskCancelled:
        result.update(status='cancelled', message=f"已停止日线补录，保留已追加的 {result['appended']} 条日线")
    except (ValueError, OSError, OverflowError, struct.error) as exc:
        result.update(status='failed', message=f'增量更新未完成：{exc}')
    finally:
        lock.unlock()
    result['source_after'] = inspect_project(project, watches, now)
    atomic_text(state_root/'source_download.json', json.dumps(result, ensure_ascii=False, indent=2))
    return result
