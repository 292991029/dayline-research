"""On-disk experiment index and transactionally reserved fit attempts."""
from contextlib import contextmanager
from pathlib import Path
import json
import sqlite3
from uuid import uuid4

from .contracts import Busy, NotReady, atomic, checked, digest, identifier, inside, lock, now, read, sha, sha_bytes, write

TEMPLATE = 'h20_fixed_refit_v1'
TRAINING_TEMPLATE = 'h20_fixed_refit_768_v2'
BUDGET = dict(attempts=12, retries=3, single_seconds=1200, total_seconds=14400, threads=2,
              paid_calls=0, scheduled_tasks=0, historical_accounts=72, forward_accounts=18)
GATES = dict(folds=3, train_days=252, days=80, coverage=.8, min_group=50, delta_ic=.002,
             min_group_ic=-.01, drawdown_loss=.02, stress_loss=.01, historical_batches=3,
             forward_sessions=252, forward_batches=12, block=20, resamples=1000, seed=20261113)


class Registry:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root/'experiments.sqlite3'
        self._initialized = False

    def _init_schema(self, c):
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
            CREATE TABLE IF NOT EXISTS experiments (
                id TEXT PRIMARY KEY, state TEXT NOT NULL, created TEXT NOT NULL,
                protocol_hash TEXT, snapshot TEXT, parent_id TEXT);
            CREATE TABLE IF NOT EXISTS attempts (
                id TEXT PRIMARY KEY, experiment TEXT NOT NULL, slot TEXT NOT NULL,
                reserved TEXT NOT NULL, started TEXT, finished TEXT, status TEXT NOT NULL,
                seconds REAL NOT NULL DEFAULT 0, payload TEXT NOT NULL, result_hash TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, experiment TEXT, kind TEXT, at TEXT, payload TEXT);
            CREATE TABLE IF NOT EXISTS usage (
                id TEXT PRIMARY KEY, experiment TEXT, started TEXT, finished TEXT, seconds REAL NOT NULL);
            ''')
        self._initialized = True

    @contextmanager
    def db(self):
        self.root.mkdir(parents=True, exist_ok=True)
        need_init = not self._initialized or not self.path.exists()
        c = sqlite3.connect(self.path, timeout=15)
        c.row_factory = sqlite3.Row
        try:
            c.execute('PRAGMA foreign_keys=ON')
            if need_init:
                self._init_schema(c)
            with c:
                yield c
        finally:
            c.close()

    def folder(self, exp):
        return inside(self.root, f'experiments/{identifier(exp)}')

    def experiment(self, exp):
        identifier(exp)
        with self.db() as c:
            row = c.execute('SELECT * FROM experiments WHERE id=?',(exp,)).fetchone()
        if row is None:
            raise ValueError('找不到该实验')
        return dict(row)

    def create(self, exp, parent=None, *, pool_source=None, template=TRAINING_TEMPLATE):
        p = self.folder(exp)
        created = dict(template=template, parent=parent)
        if template == TRAINING_TEMPLATE:
            if pool_source is None:
                raise NotReady('新建训练实验需要已核验的 768 股名册')
            from .training_pool import ARCHIVE, parse_roster
            parse_roster(pool_source)
            created['training_pool_sha256'] = sha_bytes(pool_source)
        elif template != TEMPLATE or pool_source is not None:
            raise ValueError('实验模板与训练名册不一致')
        if parent:
            self.experiment(parent)
        with lock(self.root/'catalog.lock'), self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM experiments WHERE id=?',(exp,)).fetchone() or p.exists():
                raise ValueError('实验编号已使用')
            p.mkdir(parents=True)
            if pool_source is not None:
                atomic(p/ARCHIVE, pool_source)
            c.execute('INSERT INTO experiments(id,state,created,parent_id) VALUES(?,?,?,?)',(exp,'draft',now(),parent))
            self.event(c,exp,'created',created)
        return self.experiment(exp)

    def creation(self, exp):
        with self.db() as c:
            row = c.execute("SELECT payload FROM events WHERE experiment=? AND kind='created' ORDER BY seq LIMIT 1", (exp,)).fetchone()
        if row is None:
            raise ValueError('缺少实验创建记录')
        return json.loads(row['payload'])

    @staticmethod
    def event(c, exp, kind, payload):
        c.execute('INSERT INTO events(experiment,kind,at,payload) VALUES(?,?,?,?)',
                  (exp,kind,now(),json.dumps(payload,ensure_ascii=False,allow_nan=False)))

    def state(self, exp, state):
        with self.db() as c:
            c.execute('UPDATE experiments SET state=? WHERE id=?',(state,exp))
            self.event(c,exp,state,{})

    def set_snapshot(self, exp, ref):
        with self.db() as c:
            cur = c.execute("UPDATE experiments SET snapshot=? WHERE id=? AND state='draft'",
                            (json.dumps(ref),exp))
            if cur.rowcount != 1:
                raise ValueError('冻结后不能替换快照')
            self.event(c,exp,'snapshot',ref)

    def freeze(self, exp, spec):
        row = self.experiment(exp)
        if row['state'] != 'draft':
            return self.protocol(exp)
        path = self.folder(exp)/'protocol.json'
        if path.exists():
            stored = read(path)
            if {k:v for k,v in stored.items() if k!='frozen_at'} != {k:v for k,v in spec.items() if k!='frozen_at'}:
                raise ValueError('待提交协议已变化，请使用新实验编号')
            spec = stored
        else:
            write(path,spec)
        with self.db() as c:
            cur = c.execute("UPDATE experiments SET state='frozen',protocol_hash=? WHERE id=? AND state='draft'",
                            (sha(path),exp))
            if cur.rowcount != 1:
                raise Busy('协议已被另一个进程冻结')
            self.event(c,exp,'frozen',{'sha256':sha(path)})
        return self.protocol(exp)

    def protocol(self, exp):
        row = self.experiment(exp)
        if not row['protocol_hash']:
            raise NotReady('请先冻结协议')
        p = self.folder(exp)
        checked(p, {'protocol.json':row['protocol_hash']})
        spec = read(p/'protocol.json')
        if spec.get('schema_version')!=1 or spec['experiment_id']!=exp or spec['template'] not in (TEMPLATE, TRAINING_TEMPLATE):
            raise ValueError('实验协议契约无效')
        return spec

    def attempts(self, exp):
        with self.db() as c:
            return [dict(r) for r in c.execute('SELECT * FROM attempts WHERE experiment=? ORDER BY rowid',(exp,))]

    def elapsed(self, exp):
        with self.db() as c:
            return float(c.execute('SELECT coalesce(sum(seconds),0) FROM usage WHERE experiment=?',(exp,)).fetchone()[0])

    def reserve(self, exp, slot, payload, budget):
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            attempts = c.execute('SELECT slot,status FROM attempts WHERE experiment=?',(exp,)).fetchall()
            same = [r['status'] for r in attempts if r['slot']==slot]
            if 'completed' in same or any(r['status'] in ('reserved','running') for r in attempts):
                raise Busy('已有成功结果或训练占用')
            if len(attempts)>=budget['attempts'] or (same and len(attempts)-len({r['slot'] for r in attempts})>=budget['retries']):
                raise Busy('拟合预算已耗尽')
            aid = uuid4().hex
            c.execute('INSERT INTO attempts(id,experiment,slot,reserved,status,payload) VALUES(?,?,?,?,?,?)',
                      (aid,exp,slot,now(),'reserved',json.dumps(payload,ensure_ascii=False,allow_nan=False)))
            self.event(c,exp,'fit_reserved',{'attempt':aid,'slot':slot})
        return aid

    def update_attempt(self, aid, status, seconds=0., result_hash=None, error=None):
        with self.db() as c:
            if status=='running':
                c.execute('UPDATE attempts SET status=?,started=? WHERE id=?',(status,now(),aid))
            else:
                c.execute('UPDATE attempts SET status=?,finished=?,seconds=?,result_hash=?,error=? WHERE id=?',
                          (status,now(),seconds,result_hash,error,aid))

    def begin_usage(self, exp):
        with self.db() as c:
            c.execute('UPDATE usage SET finished=? WHERE experiment=? AND finished IS NULL',(now(),exp))
            key=uuid4().hex
            c.execute('INSERT INTO usage VALUES(?,?,?,NULL,0)',(key,exp,now()))
            return key

    def usage(self, key, seconds, finished=False):
        with self.db() as c:
            c.execute('UPDATE usage SET seconds=?,finished=? WHERE id=?',(seconds,now() if finished else None,key))

    def history(self, exp):
        with self.db() as c:
            return [dict(r) for r in c.execute('SELECT * FROM events WHERE experiment=? ORDER BY seq',(exp,))]

    def listing(self):
        with self.db() as c:
            return [dict(r) for r in c.execute('SELECT * FROM experiments ORDER BY created DESC')]
