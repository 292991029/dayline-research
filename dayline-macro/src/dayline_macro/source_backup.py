"""Copy an internally verified research workspace for isolated recovery."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3

from .core import MacroError, utcnow


FOLDERS = ('source-cache', 'source-raw', 'disclosures', 'worksheets', 'quarantine')


def sha(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def backup(store, destination):
    dest = Path(destination).resolve()
    if dest == store.root or dest.is_relative_to(store.root) or dest.exists():
        raise MacroError('备份目标需为数据目录外尚不存在的目录。')
    with store.connect() as lock:
        lock.execute('BEGIN IMMEDIATE')
        if lock.execute("SELECT 1 FROM tasks WHERE state IN ('running','cancel_requested')").fetchone():
            raise MacroError('资料任务正在运行，结束后再备份。')
        dest.mkdir(parents=True, exist_ok=False)
        with closing(sqlite3.connect(store.path.as_uri() + '?mode=ro', uri=True)) as source:
            with closing(sqlite3.connect(dest / 'macro.sqlite3')) as target:
                source.backup(target)
        files = {'macro.sqlite3': sha(dest / 'macro.sqlite3')}
        for folder in FOLDERS:
            for path in (store.root / folder).rglob('*'):
                if not path.is_file() or path.suffix == '.tmp':
                    continue
                if not path.resolve().is_relative_to(store.root):
                    raise MacroError('资料目录含越界链接。')
                name = path.relative_to(store.root)
                output = dest / name
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, output)
                if sha(path) != sha(output):
                    raise MacroError('备份期间资料发生变化，请重试。')
                files[name.as_posix()] = sha(output)
        manifest = {'schema_version': 1, 'created_at': utcnow(), 'source_root': str(store.root), 'files': files}
        (dest / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), 'utf-8')
    return manifest


def restore(source, destination):
    source, dest = Path(source).resolve(), Path(destination).resolve()
    if dest.exists() or dest.is_relative_to(source):
        raise MacroError('恢复目标需为备份目录外尚不存在的独立目录。')
    try:
        manifest = json.loads((source / 'manifest.json').read_text('utf-8'))
        files = manifest['files']
        if (manifest.get('schema_version') != 1 or not isinstance(files, dict)
                or 'macro.sqlite3' not in files or not isinstance(manifest['source_root'], str)):
            raise ValueError()
    except (OSError, ValueError, TypeError, KeyError):
        raise MacroError('备份清单无效。') from None
    for name, expected in files.items():
        rel = Path(name)
        file = source / rel
        if (not rel.parts or rel.is_absolute() or '..' in rel.parts or not file.resolve().is_relative_to(source)
                or any(':' in part for part in rel.parts)
                or (name != 'macro.sqlite3' and rel.parts[0] not in FOLDERS)
                or not file.is_file() or sha(file) != expected):
            raise MacroError('备份路径、内容或摘要不符。')
    dest.mkdir(parents=True, exist_ok=False)
    for name, expected in files.items():
        output = dest / name
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, output)
        if sha(output) != expected:
            raise MacroError('恢复期间文件发生变化。')
    with closing(sqlite3.connect(dest / 'macro.sqlite3')) as db, db:
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
            raise MacroError('恢复后的数据库未通过一致性校验。')
        original = manifest['source_root']

        def remap(value):
            if isinstance(value, dict):
                return {key: remap(item) for key, item in value.items()}
            if isinstance(value, list):
                return [remap(item) for item in value]
            if isinstance(value, str) and value.startswith(original + os.sep):
                return str(dest) + value[len(original):]
            return value

        # Only operational pointers are relocated. Evidence snapshots remain byte-identical.
        for rowid, payload in db.execute('SELECT rowid,payload FROM source_updates').fetchall():
            db.execute('UPDATE source_updates SET payload=? WHERE rowid=?',
                       (json.dumps(remap(json.loads(payload)), ensure_ascii=False), rowid))
    return len(files)
