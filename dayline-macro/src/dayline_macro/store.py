"""Independent SQLite store; transactional provenance, jobs and budgets."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .core import MacroError, digest, encoded, evidence, timestamp, utcnow, validate_scope, web_url, text
from .migrations import migrate
from .review import load_fact_review
from .rules import decimal_string


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'macro.sqlite3'
        existing = self.path.is_file() and self.path.stat().st_size > 0
        with self.connect() as c:
            c.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS instruments (
                  id TEXT PRIMARY KEY, code TEXT NOT NULL, market TEXT NOT NULL,
                  name TEXT NOT NULL, kind TEXT NOT NULL, industry TEXT NOT NULL,
                  industry_name TEXT NOT NULL, identity_source TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sources (
                  id INTEGER PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
                  target TEXT NOT NULL, label TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                  checked_at TEXT, success_at TEXT, status TEXT NOT NULL DEFAULT '未更新', detail TEXT NOT NULL DEFAULT '',
                  UNIQUE(scope,kind,target));
                CREATE TABLE IF NOT EXISTS documents (
                  id TEXT PRIMARY KEY, title TEXT NOT NULL, url TEXT NOT NULL,
                  body TEXT, content_hash TEXT NOT NULL, published_at TEXT, fetched_at TEXT NOT NULL,
                  coverage TEXT NOT NULL, verified_at TEXT, protected INTEGER NOT NULL DEFAULT 0,
                  cleaned_at TEXT);
                CREATE TABLE IF NOT EXISTS document_links (
                  document_id TEXT NOT NULL REFERENCES documents(id), scope TEXT NOT NULL,
                  PRIMARY KEY(document_id,scope));
                CREATE TABLE IF NOT EXISTS tasks (
                  id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL, fingerprint TEXT NOT NULL,
                  payload TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL,
                  started_at TEXT, finished_at TEXT, lease_until TEXT, detail TEXT NOT NULL DEFAULT '等待执行');
                CREATE INDEX IF NOT EXISTS task_lookup ON tasks(kind,scope,fingerprint,state);
                CREATE TABLE IF NOT EXISTS facts (
                  id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL, fact_key TEXT NOT NULL,
                  payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', task_id TEXT NOT NULL REFERENCES tasks(id),
                  created_at TEXT NOT NULL, confirmed_at TEXT);
                CREATE TABLE IF NOT EXISTS analyses (
                  task_id TEXT NOT NULL REFERENCES tasks(id), scope TEXT NOT NULL,
                  payload TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(task_id,scope));
                CREATE TABLE IF NOT EXISTS processed_documents (
                  document_id TEXT NOT NULL REFERENCES documents(id),scope TEXT NOT NULL,
                  task_id TEXT NOT NULL REFERENCES tasks(id),processed_chars INTEGER NOT NULL,
                  PRIMARY KEY(document_id,scope));
                CREATE TABLE IF NOT EXISTS reports (
                  task_id TEXT PRIMARY KEY REFERENCES tasks(id), scope TEXT NOT NULL,
                  payload TEXT NOT NULL, snapshot TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS audits (
                  id INTEGER PRIMARY KEY, action TEXT NOT NULL, target TEXT NOT NULL,
                  detail TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS runs (
                  task_id TEXT PRIMARY KEY REFERENCES tasks(id), deadline TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (
                  id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES runs(task_id),
                  provider TEXT NOT NULL, purpose TEXT NOT NULL, scope TEXT NOT NULL,
                  created_at TEXT NOT NULL, status TEXT NOT NULL, elapsed REAL NOT NULL DEFAULT 0,
                  input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS codex_runs (
                  id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), created_at TEXT NOT NULL,
                  status TEXT NOT NULL, elapsed REAL NOT NULL DEFAULT 0,
                  input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS source_materials (
                  document_id TEXT PRIMARY KEY REFERENCES documents(id),
                  identity TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS source_material_identity ON source_materials(identity);
                CREATE TABLE IF NOT EXISTS source_packages (
                  id TEXT NOT NULL, scope TEXT NOT NULL, imported_at TEXT NOT NULL,
                  payload TEXT NOT NULL, PRIMARY KEY(id,scope));
                CREATE TABLE IF NOT EXISTS source_observations (
                  package_id TEXT NOT NULL, scope TEXT NOT NULL, document_id TEXT NOT NULL REFERENCES documents(id),
                  payload TEXT NOT NULL, PRIMARY KEY(package_id,scope,document_id),
                  FOREIGN KEY(package_id,scope) REFERENCES source_packages(id,scope));
                CREATE TABLE IF NOT EXISTS source_updates (
                  task_id TEXT NOT NULL REFERENCES tasks(id), scope TEXT NOT NULL,
                  stage TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(task_id,scope,stage));
                CREATE TABLE IF NOT EXISTS extraction_batches (
                  task_id TEXT NOT NULL REFERENCES tasks(id), scope TEXT NOT NULL,
                  snapshot_id TEXT NOT NULL, payload TEXT NOT NULL,
                  PRIMARY KEY(task_id,scope,snapshot_id));
                CREATE TABLE IF NOT EXISTS disclosure_revisions (
                  scope TEXT NOT NULL, identity TEXT NOT NULL, version INTEGER NOT NULL,
                  created_at TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(scope,identity,version));
            ''')
            migrate(c, self.path, existing=existing)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.path, timeout=15)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        try:
            with c:
                yield c
        finally:
            c.close()

    def rows(self, sql, args=()):
        with self.connect() as c:
            return [dict(row) for row in c.execute(sql, args)]

    def instruments(self):
        return self.rows('SELECT * FROM instruments ORDER BY code,market')

    def add_instrument(self, item):
        ident = item['id']
        if ident != f"{item['market']}.{item['code']}" or not item['code'].isdigit() or len(item['code']) != 6:
            raise MacroError('证券身份无效。')
        if item['market'] not in {'sh', 'sz', 'bj'} or item['kind'] not in {'stock', 'etf', 'unverified'}:
            raise MacroError('市场或品种无效。')
        with self.connect() as c:
            c.execute('''INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(id) DO UPDATE SET name=excluded.name,kind=excluded.kind,
                         industry=excluded.industry,industry_name=excluded.industry_name,
                         identity_source=excluded.identity_source''',
                      (ident, item['code'], item['market'], item['name'], item['kind'],
                       item.get('industry', ''), item.get('industry_name', ''), item['identity_source'], utcnow()))
        return ident

    def scopes(self, selected='global'):
        validate_scope(selected)
        scopes = {selected, 'global'}
        if selected.startswith('security:'):
            ident = selected.split(':', 1)[1]
            row = self.rows('SELECT industry FROM instruments WHERE id=?', (ident,))
            if not row:
                raise MacroError('证券不在宏观关注列表中。')
            if row[0]['industry']:
                scopes.add('industry:' + row[0]['industry'])
        return sorted(scopes)

    def add_source(self, scope, kind, target, label):
        validate_scope(scope)
        if kind not in {'direct', 'search'}:
            raise MacroError('来源类型无效。')
        target = web_url(target) if kind == 'direct' else text(target, '搜索词', 128)
        with self.connect() as c:
            c.execute('INSERT OR IGNORE INTO sources(scope,kind,target,label) VALUES (?,?,?,?)',
                      (scope, kind, target, text(label, '来源名称', 200)))

    def source_status(self, ident, status, detail, success=False):
        with self.connect() as c:
            c.execute('''UPDATE sources SET checked_at=?,status=?,detail=?,
                         success_at=CASE WHEN ? THEN ? ELSE success_at END WHERE id=?''',
                      (utcnow(), status, detail, success, utcnow(), ident))

    def documents(self, scopes, limit=100):
        placeholders = ','.join('?' for _ in scopes)
        return self.rows(f'''SELECT DISTINCT d.* FROM documents d JOIN document_links l ON l.document_id=d.id
                          WHERE l.scope IN ({placeholders}) ORDER BY d.fetched_at DESC,d.id LIMIT ?''',
                         (*scopes, limit))

    def add_document(self, scope, title, url, body, published_at=None, coverage='full'):
        validate_scope(scope)
        url = web_url(url)
        body = text(body, '正文', 300000)
        title = text(title, '材料标题', 500)
        published_at = timestamp(published_at, optional=True)
        if published_at and published_at > utcnow():
            raise MacroError('来源发布时间在未来；请核查时间。')
        if coverage not in {'full', 'snippet', 'manual'}:
            raise MacroError('正文覆盖状态无效。')
        body_hash = digest(body)
        ident = digest({'url': url, 'body': body_hash, 'published_at': published_at})[:32]
        with self.connect() as c:
            self.insert_document(c, scope, ident, title, url, body, body_hash, published_at, coverage)
        return ident

    @staticmethod
    def insert_document(c, scope, ident, title, url, body, body_hash, published_at, coverage):
        c.execute('''INSERT INTO documents(id,title,url,body,content_hash,published_at,fetched_at,coverage)
                         VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                         body=excluded.body,cleaned_at=NULL''',
                      (ident, title, url, body, body_hash, published_at, utcnow(), coverage))
        c.execute('INSERT OR IGNORE INTO document_links VALUES (?,?)', (ident, scope))

    def facts(self, scopes=None, status=None):
        sql, args = 'SELECT * FROM facts WHERE 1=1', []
        if scopes:
            sql += ' AND scope IN (' + ','.join('?' for _ in scopes) + ')'
            args.extend(scopes)
        if status:
            sql += ' AND status=?'
            args.append(status)
        return self.rows(sql + ' ORDER BY created_at DESC,rowid DESC', args)

    def fact_review(self, ident):
        with self.connect() as c:
            row = c.execute('SELECT * FROM facts WHERE id=?', (ident,)).fetchone()
            if not row or row['status'] != 'pending':
                raise MacroError('该候选已处理或不存在。')
            return load_fact_review(c, row)

    def add_manual_fact(self, scope, document_id, *, title, statement, quote,
                        value='', unit='', effective_at=None):
        related = self.scopes(scope)
        if scope.startswith('industry:') and not self.rows(
            'SELECT 1 FROM instruments WHERE industry=?', (scope.split(':', 1)[1],)
        ):
            raise MacroError('该行业不在宏观关注范围中。')
        if bool(value.strip()) != bool(unit.strip()):
            raise MacroError('数值和原单位应一起填写。文字事实可同时留空。')
        value = decimal_string(value) if value.strip() else ''
        unit = text(unit, '原单位', 100, empty=True)
        effective_at = timestamp(effective_at, optional=True)
        ident, task_id, now = uuid.uuid4().hex, uuid.uuid4().hex, utcnow()
        # Manual numerical candidates are independent disclosures. The local metric
        # registry resolves conflicts by verified period and definition.
        kind, key = ('series' if value else 'event'), 'manual:' + ident
        payload = {'kind': kind, 'key': key, 'title': text(title, '标题', 200),
                   'statement': text(statement, '事实陈述'), 'value': value, 'unit': unit,
                   'effective_at': effective_at, 'citations': [
                       {'source_id': document_id, 'quote': text(quote, '原文摘录', 1500)}]}
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            marks = ','.join('?' for _ in related)
            document = c.execute(f'''SELECT d.* FROM documents d JOIN document_links l ON d.id=l.document_id
                                     WHERE d.id=? AND l.scope IN ({marks}) LIMIT 1''',
                                 (document_id, *related)).fetchone()
            if not document or not document['body'] or document['coverage'] == 'snippet':
                raise MacroError('请选用本研究范围内可查看的发布原文。')
            evidence(payload['citations'], {document_id: document})
            task = {'origin': 'manual_entry', 'document_id': document_id}
            c.execute('''INSERT INTO tasks(id,kind,scope,fingerprint,payload,state,created_at,finished_at,detail)
                         VALUES (?,?,?,?,?,'completed',?,?,?)''',
                      (task_id, 'manual_entry', scope, digest(task), encoded(task), now, now, '本地录入候选事实'))
            c.execute('''INSERT INTO facts(id,scope,kind,fact_key,payload,task_id,created_at)
                         VALUES (?,?,?,?,?,?,?)''', (ident, scope, kind, key, encoded(payload), task_id, now))
        return ident

    def confirm_fact(self, ident, approve, *, reviewed=False):
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM facts WHERE id=?', (ident,)).fetchone()
            if not row or row['status'] != 'pending':
                raise MacroError('该候选已处理或不存在。')
            if approve:
                review = load_fact_review(c, row)
                if review['blocker']:
                    raise MacroError(review['blocker'])
                if not reviewed:
                    raise MacroError('请先核对发布主体、原文和事实口径。')
                payload = review['fact']
                effective = timestamp(payload['effective_at'], optional=True)
                if effective and effective > utcnow():
                    raise MacroError('未来生效的内容不能更新当前状态；暂时保留候选。')
                if row['kind'] in {'state', 'series'}:
                    # A metric key may never silently mix definitions/units or go backwards.
                    old = c.execute('''SELECT payload FROM facts WHERE scope=? AND kind=? AND fact_key=?
                                      AND status='confirmed' ORDER BY confirmed_at DESC''',
                                    (row['scope'], row['kind'], row['fact_key'])).fetchall()
                    for previous in old:
                        previous = json.loads(previous['payload'])
                        if previous['unit'] != payload['unit']:
                            raise MacroError('同一指标单位冲突；请使用不同指标键，不覆盖当前值。')
                        prev_date = timestamp(previous['effective_at'])
                        if row['kind'] == 'state' and prev_date > effective:
                            raise MacroError('该候选早于当前状态，不能覆盖；保留待核查。')
                        from decimal import Decimal
                        if prev_date == effective and Decimal(previous['value']) != Decimal(payload['value']):
                            raise MacroError('同一时点存在冲突数值，请先核实并保留冲突记录。')
                    if row['kind'] == 'state':
                        c.execute("UPDATE facts SET status='superseded' WHERE scope=? AND kind='state' AND fact_key=? AND status='confirmed'",
                                  (row['scope'], row['fact_key']))
            c.execute('UPDATE facts SET status=?,confirmed_at=? WHERE id=?',
                      ('confirmed' if approve else 'rejected', utcnow(), ident))
            c.execute('INSERT INTO audits(action,target,detail,created_at) VALUES (?,?,?,?)',
                      ('confirm' if approve else 'reject', ident,
                       '用户已核对发布主体、原文和事实口径' if approve else '用户否决候选',
                       utcnow()))

    def verify_document(self, ident, protected=False):
        with self.connect() as c:
            if not c.execute('SELECT id FROM documents WHERE id=?', (ident,)).fetchone():
                raise MacroError('材料不存在。')
            c.execute('UPDATE documents SET verified_at=?,protected=? WHERE id=?', (utcnow(), bool(protected), ident))
            c.execute('INSERT INTO audits(action,target,detail,created_at) VALUES (?,?,?,?)',
                      ('verify-document', ident, '用户确认提取核验完成；关键证据保护=' + str(bool(protected)), utcnow()))

    def archive_event(self, ident):
        with self.connect() as c:
            row = c.execute("SELECT scope,fact_key FROM facts WHERE id=? AND kind='event' AND status='confirmed'", (ident,)).fetchone()
            if not row:
                raise MacroError('只能归档已确认的事件；指标和价格历史不能在这里删除。')
            c.execute("UPDATE facts SET status='archived' WHERE scope=? AND fact_key=? AND kind='event' AND status='confirmed'",
                      (row['scope'], row['fact_key']))
            c.execute('INSERT INTO audits(action,target,detail,created_at) VALUES (?,?,?,?)',
                      ('archive-event', ident, '事件退出活跃上下文；保留全部进展和来源', utcnow()))

    def enqueue(self, kind, scope, payload, *, repeat=False):
        validate_scope(scope)
        if kind not in {'collect', 'extract', 'research', 'source-update'}:
            raise MacroError('任务类型无效。')
        def stable(value):
            if isinstance(value, dict):
                return {k: stable(v) for k, v in value.items() if k != 'as_of'}
            if isinstance(value, list):
                return [stable(v) for v in value]
            return value
        fingerprint = digest(payload['snapshot_id']) if kind == 'research' and 'snapshot_id' in payload else digest(stable(payload))
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute("SELECT id,state FROM tasks WHERE kind=? AND scope=? AND state IN ('pending','running','cancel_requested')",
                            (kind, scope)).fetchone()
            if row:
                if row['state'] == 'pending' and kind == 'research':
                    c.execute('UPDATE tasks SET payload=?,fingerprint=?,detail=? WHERE id=?',
                              (encoded(payload), fingerprint, '已合并待研究资料，等待执行', row['id']))
                return row['id']
            if not repeat:
                row = c.execute("SELECT id FROM tasks WHERE kind=? AND scope=? AND fingerprint=? AND state='completed'",
                                (kind, scope, fingerprint)).fetchone()
                if row:
                    return row['id']
            ident = uuid.uuid4().hex
            c.execute('INSERT INTO tasks(id,kind,scope,fingerprint,payload,created_at) VALUES (?,?,?,?,?,?)',
                      (ident, kind, scope, fingerprint, encoded(payload), utcnow()))
        return ident

    def task(self, ident):
        rows = self.rows('SELECT * FROM tasks WHERE id=?', (ident,))
        if not rows:
            raise MacroError('任务不存在。')
        return rows[0]

    def claim(self, ident, seconds):
        deadline = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec='seconds')
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            active = c.execute("SELECT id FROM tasks WHERE state IN ('running','cancel_requested') AND lease_until>?", (utcnow(),)).fetchone()
            if active:
                raise MacroError('已有宏观任务正在执行；请等待或取消。')
            changed = c.execute("""UPDATE tasks SET state='running',started_at=?,lease_until=?,detail='执行中'
                                WHERE id=? AND state='pending' AND kind IN ('collect','extract','research','source-update')""",
                                (utcnow(), deadline, ident)).rowcount
            if not changed:
                raise MacroError('任务已经执行或已被领取。')
            c.execute('INSERT INTO runs(task_id,deadline) VALUES (?,?) ON CONFLICT(task_id) DO UPDATE SET deadline=excluded.deadline', (ident, deadline))

    def recover(self):
        with self.connect() as c:
            c.execute("UPDATE tasks SET state='failed',finished_at=?,detail='上次执行中断或超时，可重试' WHERE state IN ('running','cancel_requested') AND lease_until<?",
                      (utcnow(), utcnow()))

    def retry(self, ident):
        with self.connect() as c:
            changed = c.execute("UPDATE tasks SET state='pending',detail='等待重试',started_at=NULL,finished_at=NULL,lease_until=NULL WHERE id=? AND state IN ('failed','cancelled')", (ident,)).rowcount
            if not changed:
                raise MacroError('只能重试失败或已取消的任务。')
            # Request and Codex ledgers survive retries; claim updates the run deadline.

    def cancel(self, ident):
        with self.connect() as c:
            c.execute("UPDATE tasks SET state=CASE state WHEN 'pending' THEN 'cancelled' ELSE 'cancel_requested' END,detail='已请求取消' WHERE id=? AND state IN ('pending','running')", (ident,))

    def finish(self, ident, state, detail):
        with self.connect() as c:
            c.execute('UPDATE tasks SET state=?,detail=?,finished_at=? WHERE id=?', (state, detail, utcnow(), ident))

    def progress(self, ident, detail):
        with self.connect() as c:
            c.execute('UPDATE tasks SET detail=? WHERE id=?', (detail, ident))

    def reserve_request(self, task_id, provider, purpose, scope, limits):
        month = utcnow()[:7]
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            collected = c.execute("""SELECT COALESCE(SUM(json_extract(payload,'$.attempts')),0)
                                    FROM source_updates WHERE task_id=? AND stage='collect'""",
                                  (task_id,)).fetchone()[0]
            if collected + c.execute('SELECT COUNT(*) FROM requests WHERE task_id=?', (task_id,)).fetchone()[0] >= limits['max_http_attempts_per_run']:
                raise MacroError('本任务 HTTP 尝试预算已用尽，材料仍待继续核查。')
            scope_attempts = c.execute("""SELECT COALESCE(SUM(json_extract(payload,'$.attempts')),0)
                                         FROM source_updates WHERE task_id=? AND scope=? AND stage='collect'""",
                                       (task_id, scope)).fetchone()[0]
            if scope_attempts + c.execute('SELECT COUNT(*) FROM requests WHERE task_id=? AND scope=?', (task_id, scope)).fetchone()[0] >= limits['max_http_attempts_per_scope']:
                raise MacroError('本范围请求预算已用尽，材料仍待继续核查。')
            if provider == 'deepseek':
                count = c.execute("SELECT COUNT(*) FROM requests WHERE provider='deepseek' AND created_at LIKE ?", (month + '%',)).fetchone()[0]
                if count >= limits['max_paid_attempts_per_month']:
                    raise MacroError('本月 DS 请求次数预算已用尽；这不是金额计费上限。')
            if purpose == 'chat':
                count = c.execute("SELECT COUNT(*) FROM requests WHERE task_id=? AND purpose='chat'", (task_id,)).fetchone()[0]
                if count >= limits['max_chat_calls_per_run']:
                    raise MacroError('本任务模型整理次数预算已用尽。')
            return c.execute('INSERT INTO requests(task_id,provider,purpose,scope,created_at,status) VALUES (?,?,?,?,?,?)',
                             (task_id, provider, purpose, scope, utcnow(), 'attempted')).lastrowid

    def end_request(self, ident, status, elapsed, usage=None):
        usage = usage or {}
        input_tokens = max(0, int(usage.get('prompt_tokens') or 0))
        output_tokens = max(0, int(usage.get('completion_tokens') or 0))
        with self.connect() as c:
            c.execute('UPDATE requests SET status=?,elapsed=?,input_tokens=?,output_tokens=? WHERE id=?',
                      (status, elapsed, input_tokens, output_tokens, ident))

    def reserve_codex(self, task_id, max_runs):
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT COUNT(*) FROM codex_runs WHERE created_at LIKE ?', (utcnow()[:7] + '%',)).fetchone()[0] >= max_runs:
                raise MacroError('本月 Codex 任务预算已用尽。')
            ident = uuid.uuid4().hex
            # Each launch, including retries, is recorded independently.
            c.execute('INSERT INTO codex_runs(id,task_id,created_at,status) VALUES (?,?,?,?)', (ident, task_id, utcnow(), 'started'))
        return ident

    def save_extraction(self, task_id, scope, result, *, packet=None):
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            if packet and c.execute('SELECT 1 FROM extraction_batches WHERE task_id=? AND scope=? AND snapshot_id=?',
                                    (task_id, scope, packet['snapshot_id'])).fetchone():
                return
            for fact in result['facts']:
                ident = digest({'scope': scope, 'fact': fact})[:32]
                c.execute('INSERT OR IGNORE INTO facts(id,scope,kind,fact_key,payload,task_id,created_at) VALUES (?,?,?,?,?,?,?)',
                          (ident, scope, fact['kind'], fact['key'], encoded(fact), task_id, utcnow()))
            aggregate = result
            if packet:
                cited = {citation['source_id'] for group in ('facts', 'analysis') for entry in result[group]
                         for citation in entry['citations']}
                batch = {'result': result, 'segments': [
                    {**{key: doc[key] for key in ('id', 'content_hash', 'body_offset', 'next_offset', 'original_length')},
                     'review_state': '有引用，待核查覆盖' if doc['id'] in cited else '无引用，内容待核查'}
                    for doc in packet['documents']], 'status': '引用通过，内容待核查'}
                c.execute('INSERT INTO extraction_batches VALUES (?,?,?,?)',
                          (task_id, scope, packet['snapshot_id'], encoded(batch)))
                old = c.execute('SELECT payload FROM analyses WHERE task_id=? AND scope=?', (task_id, scope)).fetchone()
                if old:
                    value = json.loads(old['payload'])
                    aggregate = {key: value[key] + result[key] for key in result}
                for doc in packet['documents']:
                    c.execute('''INSERT INTO processed_documents(document_id,scope,processed_chars,task_id) VALUES (?,?,?,?)
                                 ON CONFLICT(document_id,scope) DO UPDATE SET
                                 processed_chars=MAX(processed_chars,excluded.processed_chars),task_id=excluded.task_id''',
                              (doc['id'], scope, doc['next_offset'], task_id))
            c.execute('INSERT OR REPLACE INTO analyses VALUES (?,?,?,?)', (task_id, scope, encoded(aggregate), utcnow()))

    def save_report(self, task_id, scope, result, packet):
        with self.connect() as c:
            c.execute('INSERT OR IGNORE INTO reports VALUES (?,?,?,?,?)',
                      (task_id, scope, encoded(result), encoded(packet), utcnow()))

    def cleanup_preview(self, days, _conn=None):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec='seconds')
        query = (lambda sql, params=(): [dict(r) for r in _conn.execute(sql, params).fetchall()]) if _conn else self.rows
        candidates = query('''SELECT * FROM documents WHERE body IS NOT NULL AND verified_at IS NOT NULL
                              AND protected=0 AND fetched_at<?
                              AND NOT EXISTS (SELECT 1 FROM tracking_evidence e WHERE e.document_id=documents.id)''', (cutoff,))
        protected = set()
        # Pending facts, active events, and pending/running tasks retain original evidence.
        for row in query('SELECT kind,status,payload FROM facts'):
            if row['status'] == 'pending' or (row['kind'] == 'event' and row['status'] == 'confirmed'):
                protected.update(x['source_id'] for x in json.loads(row['payload'])['citations'])
        for row in query("SELECT payload FROM tasks WHERE state IN ('pending','running','cancel_requested','failed')"):
            payload = json.loads(row['payload'])
            protected.update(d['id'] for d in payload.get('documents', []))
            for packet in payload.get('packets', []):
                if isinstance(packet, dict):
                    protected.update(d['id'] for d in packet.get('documents', []))
        return [r for r in candidates if r['id'] not in protected]

    def cleanup(self, days):
        with self.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            # Re-evaluate under the write lock, rather than trusting a stale preview.
            rows = self.cleanup_preview(days, _conn=c)
            for row in rows:
                c.execute('UPDATE documents SET body=NULL,cleaned_at=? WHERE id=? AND protected=0', (utcnow(), row['id']))
                c.execute('INSERT INTO audits(action,target,detail,created_at) VALUES (?,?,?,?)',
                          ('cleanup-body', row['id'], '保留内容哈希、来源、摘录、事实和报告', utcnow()))
        return len(rows)
