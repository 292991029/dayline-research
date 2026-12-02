"""Content-addressed snapshots and append-only research records."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import tempfile

CHINA = timezone(timedelta(hours=8))
SECURITY = re.compile(r'(sh|sz)\.[0-9]{6}\Z')
DIGEST = re.compile(r'[0-9a-f]{64}\Z')


def clock():
    return datetime.now(timezone.utc)


def moment(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError('时间必须带时区')
    return parsed.astimezone(timezone.utc)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def envelope(producer, source_id, as_of, records):
    return dict(schema_version=1, producer=producer, producer_version='1.0.0',
                source_snapshot_id=source_id, as_of=as_of, records=records)


def write_bundle(root, body):
    validate(body)
    key = digest(body)
    root = Path(root) / key
    lines = b''.join(encode(row) + b'\n' for row in body['records'])
    atomic(root / 'records.jsonl', lines)
    manifest = {k: v for k, v in body.items() if k != 'records'}
    manifest.update(id=key, count=len(body['records']), exported_at=clock().isoformat(),
                    files={'records.jsonl': hashlib.sha256(lines).hexdigest()})
    atomic(root / 'manifest.json', encode(manifest))
    return root


def validate(body):
    if body['schema_version'] != 1 or body['producer'] not in {'technical', 'macro'}:
        raise ValueError('不支持的快照格式或来源')
    as_of = moment(body['as_of'])
    if not body['source_snapshot_id'] or not isinstance(body['records'], list):
        raise ValueError('缺少快照身份或记录列表')
    seen = set()
    for row in body['records']:
        code = row['security']
        if not SECURITY.fullmatch(code) or code in seen:
            raise ValueError('证券标识无效或重复')
        seen.add(code)
        if body['producer'] == 'macro':
            for name in ('facts', 'hypotheses', 'observations', 'conditions'):
                if not isinstance(row[name], list):
                    raise ValueError(f'宏观快照字段无效: {name}')
            continue
        if date.fromisoformat(row['session']) > as_of.astimezone(CHINA).date():
            raise ValueError('行情日期晚于快照时间')
        if row['horizon'] not in (20, 30) or row['unit'] != (
                'probability' if row['horizon'] == 30 else 'return_fraction'):
            raise ValueError('数值口径无效')
        value = row['value']
        if row['status'] == 'available':
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError('可用数值缺失')
            if row['horizon'] == 30 and not 0 <= value <= 1:
                raise ValueError('概率越界')
            if row['horizon'] == 20 and not (
                    row['group'] in (0, 1, 2) and 1 <= row['rank'] <= row['group_size'] <= 128
                    and row['group_size'] >= 50):
                raise ValueError('H20 分组排名无效')
        elif row['status'] != 'unavailable' or value is not None:
            raise ValueError('不可用数值必须为 null')


def read_bundle(root):
    root = Path(root)
    manifest = json.loads((root / 'manifest.json').read_bytes())
    content = (root / 'records.jsonl').read_bytes()
    if manifest['files'] != {'records.jsonl': hashlib.sha256(content).hexdigest()}:
        raise ValueError('快照文件摘要不符')
    rows = [json.loads(line) for line in content.splitlines()]
    body = {k: manifest[k] for k in ('schema_version', 'producer', 'producer_version',
                                     'source_snapshot_id', 'as_of')}
    body['records'] = rows
    validate(body)
    if len(rows) != manifest['count'] or digest(body) != manifest['id']:
        raise ValueError('快照清单与内容不符')
    return body


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'joint.sqlite3'
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS records(
                    seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, id TEXT NOT NULL,
                    payload BLOB NOT NULL, created TEXT NOT NULL, UNIQUE(kind,id));
                CREATE INDEX IF NOT EXISTS records_kind ON records(kind,seq);
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as conn, conn:
            yield conn

    def put(self, kind, key, value):
        added, _ = self.put_observed(kind, key, value)
        return added

    def put_observed(self, kind, key, value, *, after=clock):
        """Return an observation taken after the transaction committed."""
        payload = encode(value)
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            added = conn.execute(
                'INSERT OR IGNORE INTO records(kind,id,payload,created) VALUES(?,?,?,?)',
                (kind, key, payload, clock().isoformat())).rowcount
            if not added and conn.execute(
                    'SELECT payload FROM records WHERE kind=? AND id=?',
                    (kind, key)).fetchone()[0] != payload:
                raise ValueError(f'{kind} 已存在且内容不同')
        return bool(added), after()

    def records(self, kind):
        with self.connect() as conn:
            return [(key, json.loads(value), created) for key, value, created in conn.execute(
                'SELECT id,payload,created FROM records WHERE kind=? ORDER BY seq', (kind,))]

    def get(self, kind, key):
        with self.connect() as conn:
            row = conn.execute('SELECT payload,created FROM records WHERE kind=? AND id=?',
                               (kind, key)).fetchone()
        if row is None:
            raise ValueError(f'找不到 {kind} {key}')
        return json.loads(row[0]), row[1]

    def import_bundle(self, root):
        body = read_bundle(root)
        key = digest(body)
        identity = body['producer'] + ':' + body['source_snapshot_id']
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            previous = conn.execute('SELECT payload FROM records WHERE kind=? AND id=?',
                                    ('source', identity)).fetchone()
            if previous:
                old_key = json.loads(previous[0])
                if old_key != key:
                    old = json.loads(conn.execute(
                        'SELECT payload FROM records WHERE kind=? AND id=?',
                        ('snapshot', old_key)).fetchone()[0])
                    if old['records'] != body['records'] or body['producer'] != 'technical':
                        raise ValueError('来源身份重复但记录内容不同')
                return old_key, False
            stamp = clock().isoformat()
            conn.executemany('INSERT INTO records(kind,id,payload,created) VALUES(?,?,?,?)',
                             [('source', identity, encode(key), stamp),
                              ('snapshot', key, encode(body), stamp)])
        return key, True

    def backup(self, target):
        target = Path(target).resolve()
        if target == self.path.resolve():
            raise ValueError('请选择不同的备份文件')
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=target.parent)
        os.close(fd)
        try:
            with self.connect() as source, closing(sqlite3.connect(temp)) as dest:
                source.backup(dest)
            os.replace(temp, target)
        finally:
            Path(temp).unlink(missing_ok=True)
        return target

    def note(self, card, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError('补充意见须包含 1 至 4000 字')
        value, _ = self.get('card', card)
        note = dict(card=card, security=value['security'], text=text.strip(),
                    created_at=clock().isoformat())
        self.put('note', digest(note), note)
