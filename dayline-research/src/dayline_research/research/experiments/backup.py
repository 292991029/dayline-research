"""Consistent offline bundle with SQLite backup and content verification."""
from contextlib import ExitStack, closing
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4

from .contracts import checked, inside, lock, now, read, sha, write


def eligible(path):
    return path.is_file() and not path.name.endswith('.lock') and path.name not in (
        'experiments.sqlite3','experiments.sqlite3-wal','experiments.sqlite3-shm') and not path.name.startswith('.phase3-')


def backup(reg,target):
    target=Path(target).resolve()
    if target.exists() or target.is_relative_to(reg.root) or reg.root.is_relative_to(target):
        raise ValueError('备份须为实验目录之外的全新目录')
    with ExitStack() as stack:
        stack.enter_context(lock(reg.root/'catalog.lock'))
        for r in reg.listing():
            folder=reg.folder(r['id'])
            stack.enter_context(lock(folder/'operation.lock'))
            stack.enter_context(lock(folder/'worker.lock'))
        stage=target.with_name('.phase3-backup-'+uuid4().hex)
        stage.mkdir(parents=True)
        for src in reg.root.rglob('*'):
            if eligible(src):
                if not src.resolve().is_relative_to(reg.root): raise ValueError('备份文件越界')
                dst=stage/src.relative_to(reg.root); dst.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(src,dst)
        with closing(sqlite3.connect(reg.path)) as src, closing(sqlite3.connect(stage/reg.path.name)) as dest:
            src.backup(dest)
            if dest.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('备份数据库校验失败')
        files={p.relative_to(stage).as_posix():sha(p) for p in stage.rglob('*') if p.is_file()}
        write(stage/'backup_manifest.json',dict(schema_version=1,created_at=now(),files=files))
        stage.rename(target)
        return {'backup':str(target),'files':len(files)}


def restore(source,target):
    source,target=Path(source).resolve(),Path(target).resolve()
    if target.exists() or target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError('恢复只允许写入独立的全新实验根目录')
    manifest=read(source/'backup_manifest.json')
    if manifest.get('schema_version')!=1 or 'experiments.sqlite3' not in manifest['files']:
        raise ValueError('备份格式不受支持')
    checked(source,manifest['files'])
    stage=target.with_name('.phase3-restore-'+uuid4().hex); stage.mkdir(parents=True)
    for name in manifest['files']:
        dst=inside(stage,name); dst.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(inside(source,name),dst)
    checked(stage,manifest['files'])
    with closing(sqlite3.connect(stage/'experiments.sqlite3')) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('恢复数据库校验失败')
    stage.rename(target)
    return {'restored':str(target),'files':len(manifest['files'])}
