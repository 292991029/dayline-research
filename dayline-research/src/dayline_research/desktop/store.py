"""SQLite is authoritative; reports/snapshots also have durable text exports."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
import zlib
import uuid
import shutil
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def atomic_text(path: Path, value: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf8') as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def report_predates_trade(report, trade_day):
    """With a day-only trade, only evidence available before local midnight is provable."""
    if report['replay'] or report['data_date']>=trade_day:
        return False
    try:
        created=datetime.fromisoformat(report['created_at'])
        cutoff=datetime.combine(date.fromisoformat(trade_day),time.min,tzinfo=timezone(timedelta(hours=8)))
        return created.tzinfo is not None and created<cutoff
    except (TypeError,ValueError):
        return False


class Store:
    def __init__(self, root: Path):
        self.root=Path(root)
        self.root.mkdir(parents=True,exist_ok=True)
        self.path=self.root/'research.sqlite3'
        with self.connect() as conn:
            conn.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS watch (
                id TEXT PRIMARY KEY, code TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1, added_at TEXT NOT NULL,
                checked_at TEXT, status TEXT NOT NULL DEFAULT '待分析', detail TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS snapshots (
                hash TEXT PRIMARY KEY, payload BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT, instrument TEXT NOT NULL REFERENCES watch(id),
                data_date TEXT NOT NULL, created_at TEXT NOT NULL, version TEXT NOT NULL,
                input_hash TEXT NOT NULL REFERENCES snapshots(hash), replay INTEGER NOT NULL,
                payload TEXT NOT NULL, markdown TEXT NOT NULL,
                UNIQUE(instrument,data_date,version,input_hash));
            CREATE INDEX IF NOT EXISTS report_lookup ON reports(instrument,data_date DESC,id DESC);
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,instrument TEXT NOT NULL REFERENCES watch(id),
                day TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('buy','sell')),
                quantity INTEGER NOT NULL CHECK(quantity>0), price TEXT NOT NULL, fees TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '', deleted INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trade_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,created_at TEXT NOT NULL,
                action TEXT NOT NULL, instrument TEXT NOT NULL, payload TEXT NOT NULL,
                undone INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL,
                instrument TEXT NOT NULL, report_id INTEGER NOT NULL REFERENCES reports(id),
                created_at TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outcomes (
                report_id INTEGER PRIMARY KEY REFERENCES reports(id), evaluated_at TEXT NOT NULL,
                input_hash TEXT NOT NULL REFERENCES snapshots(hash), payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS plan_events (
                plan_id INTEGER NOT NULL REFERENCES plans(id), event TEXT NOT NULL,
                data_date TEXT NOT NULL, PRIMARY KEY(plan_id,event));
            CREATE TABLE IF NOT EXISTS position_notes (
                hash TEXT PRIMARY KEY,instrument TEXT NOT NULL,data_date TEXT NOT NULL,
                created_at TEXT NOT NULL,payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY,value TEXT NOT NULL);
            ''')
            if 'undone' not in {r[1] for r in conn.execute('PRAGMA table_info(trade_audit)')}:
                conn.execute('ALTER TABLE trade_audit ADD COLUMN undone INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def connect(self, *, immediate=False):
        conn=sqlite3.connect(self.path,timeout=15,isolation_level=None if immediate else '')
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        try:
            if immediate:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    yield conn
                except BaseException:
                    conn.execute('ROLLBACK')
                    raise
                else:
                    conn.execute('COMMIT')
            else:
                with conn:
                    yield conn
        finally:
            conn.close()

    def setting(self,key,default=None):
        with self.connect() as c:
            row=c.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self,key,value):
        with self.connect(immediate=True) as c:
            c.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(key,json.dumps(value,ensure_ascii=False)))

    def watches(self,archived=False):
        with self.connect() as c:
            return [dict(x) for x in c.execute('SELECT * FROM watch WHERE active=? ORDER BY added_at,id',(0 if archived else 1,))]

    def add(self,ident,code,name,kind):
        with self.connect(immediate=True) as c:
            c.execute('INSERT INTO watch(id,code,name,kind,added_at) VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET active=1,name=excluded.name,kind=excluded.kind',
                      (ident,code,name,kind,now_iso()))

    def archive(self,ident):
        with self.connect(immediate=True) as c:
            c.execute('UPDATE watch SET active=0 WHERE id=?',(ident,))

    def status(self,ident,status,detail=''):
        with self.connect(immediate=True) as c:
            c.execute('UPDATE watch SET checked_at=?,status=?,detail=? WHERE id=?',(now_iso(),status,detail,ident))

    def add_research_note(self,ident,report_id,text):
        text=text.strip()
        if not text:raise ValueError('笔记不能为空')
        report=self.report(ident,report_id)
        if report is None:raise ValueError('请先选择一份有效报告')
        note={'id':uuid.uuid4().hex,'created_at':now_iso(),'report_id':report_id,
              'data_date':report['data_date'],'text':text}
        key='research_notes:'+ident
        with self.connect(immediate=True) as c:
            row=c.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
            notes=json.loads(row[0]) if row else []
            notes.append(note)
            c.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(key,json.dumps(notes,ensure_ascii=False)))
        return note

    def research_notes(self,ident):
        return list(reversed(self.setting('research_notes:'+ident,[])))

    def history(self,ident):
        with self.connect() as c:
            return [dict(x) for x in c.execute('SELECT id,data_date,created_at,version,replay FROM reports WHERE instrument=? ORDER BY data_date DESC,id DESC',(ident,))]

    def report(self,ident,report_id=None):
        with self.connect() as c:
            if report_id is None:
                row=c.execute('SELECT * FROM reports WHERE instrument=? ORDER BY data_date DESC,id DESC LIMIT 1',(ident,)).fetchone()
            else:
                row=c.execute('SELECT * FROM reports WHERE instrument=? AND id=?',(ident,report_id)).fetchone()
        if row is None: return None
        result=dict(row)
        result['payload']=json.loads(result['payload'])
        return result

    def snapshot(self,payload):
        raw=json.dumps(payload,sort_keys=True,ensure_ascii=False,allow_nan=False).encode('utf8')
        sha=hashlib.sha256(raw).hexdigest()
        with self.connect() as c:
            c.execute('INSERT OR IGNORE INTO snapshots VALUES (?,?)',(sha,zlib.compress(raw)))
        return sha

    def save_report(self,ident,data_date,version,input_hash,replay,payload,markdown):
        with self.connect(immediate=True) as c:
            old=c.execute('SELECT id FROM reports WHERE instrument=? AND data_date=? AND version=? AND input_hash=?',
                          (ident,data_date,version,input_hash)).fetchone()
            if old: return old[0]
            # Write files first; a failed export can never publish a new latest report.
            stem=f'{data_date}_{version}_{input_hash[:12]}'
            directory=self.root/'reports'/ident
            atomic_text(directory/f'{stem}.md',markdown)
            atomic_text(directory/f'{stem}.json',json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False))
            row=c.execute('INSERT INTO reports(instrument,data_date,created_at,version,input_hash,replay,payload,markdown) VALUES (?,?,?,?,?,?,?,?)',
                (ident,data_date,now_iso(),version,input_hash,int(replay),json.dumps(payload,ensure_ascii=False,allow_nan=False),markdown))
            return row.lastrowid

    def trades(self,ident,include_deleted=False):
        with self.connect() as c:
            return [dict(x) for x in c.execute('SELECT * FROM trades WHERE instrument=? '+('' if include_deleted else 'AND deleted=0 ')+'ORDER BY day,id',(ident,))]

    def plans(self,ident):
        with self.connect() as c:
            rows=c.execute("""SELECT p.*,r.created_at AS report_created_at,r.replay AS report_replay,
                r.data_date AS report_data_date,t.day AS trade_day FROM plans p
                JOIN trades t ON t.id=p.trade_id JOIN reports r ON r.id=p.report_id
                WHERE p.instrument=? AND t.deleted=0 ORDER BY p.id DESC""",(ident,)).fetchall()
        result=[]
        for row in rows:
            item=dict(row,payload=json.loads(row['payload']))
            item['basis_display']=item['payload']['basis']
            report={'created_at':row['report_created_at'],'replay':row['report_replay'],'data_date':row['report_data_date']}
            if item['basis_display']=='买入前已有报告' and not report_predates_trade(report,row['trade_day']):
                item['basis_display']='录入时参考（历史标签“买入前已有报告”缺少时间依据）'
            result.append(item)
        return result

    def plan_events(self,plan_id,through):
        with self.connect() as c:
            return [dict(r) for r in c.execute('SELECT * FROM plan_events WHERE plan_id=? AND data_date<=? ORDER BY data_date',(plan_id,through))]

    def track_plans(self,ident,payload):
        for plan in self.plans(ident):
            origin=plan['payload']
            day=payload['data_date']
            if day<=origin['data_date']:continue
            events=[]
            if any(origin['data_date']<d<=day for d in payload['action_dates']):
                events=['corporate']
            else:
                last=payload['chart'][-1]
                if last['low']<=origin['levels']['stop']:events.append('stop')
                if last['high']>=origin['levels']['target']:events.append('target')
                if len(events)==2:events.append('both')
            if not events:
                continue
            with self.connect(immediate=True) as c:
                for event in events:
                    c.execute('INSERT OR IGNORE INTO plan_events VALUES (?,?,?)',(plan['id'],event,day))

    def save_trades(self,ident,rows,action):
        # Caller validates the entire resulting ledger. All edits/deletes are atomic.
        with self.connect(immediate=True) as c:
            before=[dict(x) for x in c.execute('SELECT * FROM trades WHERE instrument=?',(ident,))]
            audit=c.execute('INSERT INTO trade_audit(created_at,action,instrument,payload) VALUES (?,?,?,?)',
                      (now_iso(),action,ident,json.dumps(before,ensure_ascii=False)))
            keep={r['id'] for r in rows if r.get('id')}
            for old in before:
                if old['id'] not in keep:
                    c.execute('UPDATE trades SET deleted=1,updated_at=? WHERE id=?',(now_iso(),old['id']))
            new_ids=[]
            for r in rows:
                values=(r['day'],r['side'],r['quantity'],str(r['price']),str(r['fees']),r.get('note',''),now_iso())
                if r.get('id'):
                    c.execute('UPDATE trades SET day=?,side=?,quantity=?,price=?,fees=?,note=?,updated_at=?,deleted=0 WHERE id=? AND instrument=?',values+(r['id'],ident))
                else:
                    cur=c.execute('INSERT INTO trades(day,side,quantity,price,fees,note,updated_at,instrument,created_at) VALUES (?,?,?,?,?,?,?,?,?)',values+(ident,now_iso()))
                    new_ids.append(cur.lastrowid)
            after=[dict(x) for x in c.execute('SELECT * FROM trades WHERE instrument=? AND deleted=0 ORDER BY day,id',(ident,))]
            audit_id=audit.lastrowid
            atomic_text(self.root/'trade_journal'/ident/f'{audit_id:08d}_{action}.json',json.dumps({'at':now_iso(),'action':action,'before':before,'after':after},ensure_ascii=False,indent=2))
            return new_ids

    def undo_trades(self,ident):
        with self.connect(immediate=True) as c:
            last=c.execute("SELECT * FROM trade_audit WHERE instrument=? AND action!='undo' AND undone=0 ORDER BY id DESC LIMIT 1",(ident,)).fetchone()
            if last is None:return False
            current=[dict(r) for r in c.execute('SELECT * FROM trades WHERE instrument=?',(ident,))]
            previous=json.loads(last['payload'])
            c.execute('UPDATE trades SET deleted=1 WHERE instrument=?',(ident,))
            for r in previous:
                c.execute('UPDATE trades SET day=?,side=?,quantity=?,price=?,fees=?,note=?,deleted=?,updated_at=? WHERE id=?',
                          (r['day'],r['side'],r['quantity'],r['price'],r['fees'],r['note'],r['deleted'],now_iso(),r['id']))
            c.execute('UPDATE trade_audit SET undone=1 WHERE id=?',(last['id'],))
            row=c.execute('INSERT INTO trade_audit(created_at,action,instrument,payload,undone) VALUES (?,?,?,?,1)',(now_iso(),'undo',ident,json.dumps(current,ensure_ascii=False)))
            atomic_text(self.root/'trade_journal'/ident/f'{row.lastrowid:08d}_undo.json',json.dumps({'at':now_iso(),'action':'undo','target_audit_id':last['id'],'before':current,'after':previous},ensure_ascii=False,indent=2))
            return True

    def attach_plan(self,trade_id,ident):
        with self.connect(immediate=True) as c:
            trade=c.execute("SELECT day FROM trades WHERE id=? AND instrument=? AND side='buy' AND deleted=0",(trade_id,ident)).fetchone()
            if trade is None:raise ValueError('不存在可附带方案的买入记录')
            candidates=c.execute('SELECT * FROM reports WHERE instrument=? AND data_date<? AND replay=0 ORDER BY data_date DESC,id DESC',(ident,trade['day'])).fetchall()
            row=next((r for r in candidates if report_predates_trade(r,trade['day'])),None)
            basis='买入前已有报告'
            if row is None:
                row=c.execute('SELECT * FROM reports WHERE instrument=? ORDER BY data_date DESC,id DESC LIMIT 1',(ident,)).fetchone()
                basis='录入时参考，不冒充买入时判断'
            if row:
                payload=json.loads(row['payload'])
                payload={'basis':basis,'data_date':row['data_date'],'levels':payload['levels'],'rating':payload['rating'],
                         'report_created_at':row['created_at'],'report_replay':bool(row['replay']),
                         'trade_day':trade['day'],'time_rule':'仅有买入日期；已有报告须早于北京时间买入日00:00，且非历史补算'}
                c.execute('INSERT INTO plans(trade_id,instrument,report_id,created_at,payload) VALUES (?,?,?,?,?)',
                          (trade_id,ident,row['id'],now_iso(),json.dumps(payload,ensure_ascii=False)))

    def record_quality_event(self,ident,event_date,source_hash,payload):
        """Append an immutable observation; identical event/input pairs are idempotent."""
        raw=json.dumps(payload,ensure_ascii=False,sort_keys=True,allow_nan=False)
        event_id=hashlib.sha256(json.dumps([ident,event_date,source_hash],ensure_ascii=False).encode()).hexdigest()
        with self.connect(immediate=True) as c:
            # Also supports a store restored from a pre-v3 backup, without rewriting history.
            c.execute("""CREATE TABLE IF NOT EXISTS quality_events (
                id TEXT PRIMARY KEY,instrument TEXT NOT NULL REFERENCES watch(id),event_date TEXT NOT NULL,
                source_hash TEXT NOT NULL REFERENCES snapshots(hash),observed_at TEXT NOT NULL,payload TEXT NOT NULL)""")
            old=c.execute('SELECT payload FROM quality_events WHERE id=?',(event_id,)).fetchone()
            if old and old['payload']!=raw:raise ValueError('不能改写既有异常观察')
            c.execute('INSERT OR IGNORE INTO quality_events VALUES (?,?,?,?,?,?)',(event_id,ident,event_date,source_hash,now_iso(),raw))
        return event_id

    def outcomes(self,ident):
        with self.connect() as c:
            rows=c.execute('SELECT o.*,r.data_date,r.replay FROM outcomes o JOIN reports r ON r.id=o.report_id WHERE r.instrument=? ORDER BY r.data_date DESC',(ident,)).fetchall()
        return [dict(x,payload=json.loads(x['payload'])) for x in rows]

    def rating_outcomes(self, ident):
        """Descriptive overlapping observations, grouped by original method and replay."""
        with self.connect() as c:
            rows=c.execute("""SELECT r.version,r.replay,r.payload AS report_payload,o.payload
                FROM outcomes o JOIN reports r ON r.id=o.report_id
                WHERE r.instrument=? AND r.id=(SELECT MAX(r2.id) FROM reports r2
                    WHERE r2.instrument=r.instrument AND r2.data_date=r.data_date AND r2.version=r.version)
                ORDER BY r.data_date""",(ident,)).fetchall()
        groups={}
        for row in rows:
            report=json.loads(row['report_payload']);outcome=json.loads(row['payload'])
            key=(row['version'],report['rating'],bool(row['replay']))
            groups.setdefault(key,[]).append(outcome)
        return [{'version':version,'rating':rating,'replay':replay,'n':len(items),
                 'positive_rate':sum(x['net_proxy']>0 for x in items)/len(items),
                 'mean_net_proxy':sum(x['net_proxy'] for x in items)/len(items),
                 'mean_max_adverse':sum(x['max_adverse'] for x in items)/len(items)}
                for (version,rating,replay),items in sorted(groups.items())]

    def save_outcome(self,report_id,snapshot_hash,payload):
        with self.connect() as c:
            c.execute('INSERT OR IGNORE INTO outcomes VALUES (?,?,?,?)',(report_id,now_iso(),snapshot_hash,json.dumps(payload,ensure_ascii=False)))

    def export_all(self):
        with self.connect() as c:
            rows=c.execute('SELECT * FROM reports').fetchall()
            notes=c.execute('SELECT * FROM position_notes').fetchall()
            journal=c.execute('SELECT * FROM trade_audit').fetchall()
        for r in rows:
            stem=f"{r['data_date']}_{r['version']}_{r['input_hash'][:12]}"
            atomic_text(self.root/'reports'/r['instrument']/f'{stem}.md',r['markdown'])
            atomic_text(self.root/'reports'/r['instrument']/f'{stem}.json',r['payload'])
        for r in notes:
            atomic_text(self.root/'position_notes'/r['instrument']/f"{r['data_date']}_{r['hash'][:12]}.json",r['payload'])
        for r in journal:
            atomic_text(self.root/'trade_journal'/r['instrument']/f"{r['id']:08d}_restored.json",json.dumps(dict(r),ensure_ascii=False,indent=2))

    def save_position_note(self,ident,data_date,payload):
        raw=json.dumps(payload,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)
        sha=hashlib.sha256((ident+data_date+raw).encode()).hexdigest()
        target=self.root/'position_notes'/ident/f'{data_date}_{sha[:12]}.json'
        with self.connect() as c:
            c.execute('INSERT OR IGNORE INTO position_notes VALUES (?,?,?,?,?)',(sha,ident,data_date,now_iso(),raw))
        if not target.exists():atomic_text(target,raw)

    def backup(self,destination: Path):
        destination=Path(destination)
        if destination.suffix.lower()!='.zip':destination=destination.with_suffix('.zip')
        destination.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            db=Path(temp)/'research.sqlite3'
            with self.connect() as src:
                target=sqlite3.connect(db)
                try: src.backup(target)
                finally: target.close()
            staged=destination.with_name(destination.name+'.'+uuid.uuid4().hex+'.tmp')
            with zipfile.ZipFile(staged,'w',zipfile.ZIP_DEFLATED) as archive:
                archive.write(db,'research.sqlite3')
                archive.writestr('manifest.json',json.dumps({'format':1,'created_at':now_iso(),'includes':'watch,reports,snapshots,trades,plans,outcomes,settings'}))
            os.replace(staged,destination)
        return destination

    def restore(self,archive_path: Path):
        # No extractall: reject unknown archives and never trust archive paths.
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            candidate=Path(temp)/'candidate.sqlite3'
            with zipfile.ZipFile(archive_path) as archive:
                if archive.getinfo('manifest.json').file_size>100000:raise ValueError('备份描述异常')
                manifest=json.loads(archive.read('manifest.json'))
                if manifest.get('format')!=1:raise ValueError('不支持的备份格式')
                if archive.getinfo('research.sqlite3').file_size>shutil.disk_usage(self.root).free:raise ValueError('磁盘空间不足以恢复备份')
                with archive.open('research.sqlite3') as src_file,candidate.open('wb') as target_file:
                    shutil.copyfileobj(src_file,target_file,1024*1024)
            src=sqlite3.connect(candidate)
            try:
                if src.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('备份数据库损坏')
                tables={x[0] for x in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'watch','reports','trades','snapshots','settings','plans','outcomes','plan_events','trade_audit','position_notes'}<=tables:raise ValueError('不是本版本的完整备份')
                if src.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('备份关联记录损坏')
                if 'undone' not in {r[1] for r in src.execute('PRAGMA table_info(trade_audit)')}:
                    src.execute('ALTER TABLE trade_audit ADD COLUMN undone INTEGER NOT NULL DEFAULT 0')
                    src.commit()
                self.backup(self.root/'backups'/f"before_restore_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.zip")
                with self.connect() as dest:src.backup(dest)
            finally:src.close()
        self.export_all()
