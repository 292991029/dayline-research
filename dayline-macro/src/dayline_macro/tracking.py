"""Local research storage and checks. No providers, credentials or Qt dependencies."""
import json
from datetime import datetime
from uuid import uuid4

from . import rules
from .core import Cancelled, MacroError, digest, encoded, text, utcnow, validate_scope


LIFECYCLE = {'draft': '草稿', 'tracking': '跟踪中', 'paused': '暂停', 'closed': '结束'}
JUDGMENTS = {'pending': '待验证', 'supported': '部分支持', 'counter': '出现反证', 'unknown': '无法判断'}
ACTIONS = {'keep': '保留判断', 'revise': '修订判断', 'adjust': '调整条件', 'defer': '延后检查', 'close': '结束跟踪'}
ACTIONABLE = {'due', 'not_satisfied', 'not_comparable', 'conflict', 'insufficient_data', 'manual_required'}
PROFILE_FIELDS = {
    'stock': {'business': '主营与盈利来源', 'chain': '产业链与业务结构', 'exposure': '风险暴露'},
    'etf': {'index': '管理人、跟踪指数与费率', 'allocation': '成分、集中度与披露日期',
            'exposure': '调整安排、跟踪表现和风险暴露'},
}


def unpack(row):
    return dict(row) | {'payload': json.loads(row['payload'])} if row else None


def scoped(conn, scope):
    validate_scope(scope)
    if scope == 'global':
        return [scope]
    if scope.startswith('industry:'):
        if conn.execute('SELECT 1 FROM instruments WHERE industry=?', (scope[9:],)).fetchone():
            return [scope, 'global']
    else:
        instrument = conn.execute('SELECT industry FROM instruments WHERE id=?', (scope[9:],)).fetchone()
        if instrument:
            return [scope, 'global'] + (['industry:' + instrument['industry']] if instrument['industry'] else [])
    raise MacroError('该证券或行业不在宏观关注范围中。')


def marks(values):
    return ','.join('?' for _ in values)


def latest_hypotheses(conn, scope):
    return [unpack(row) for row in conn.execute('''
        SELECT h.id,h.scope,v.version,v.payload,v.created_at
        FROM hypotheses h JOIN hypothesis_versions v ON v.hypothesis_id=h.id
        WHERE h.scope=? AND v.version=(SELECT MAX(version) FROM hypothesis_versions WHERE hypothesis_id=h.id)
        ORDER BY h.created_at,h.id''', (scope,))]


def evidence_fact(conn, ident):
    row = conn.execute('SELECT * FROM facts WHERE id=?', (ident,)).fetchone()
    if not row:
        raise MacroError('引用的事实不存在。')
    item = unpack(row)
    item['sources'] = []
    for citation in item['payload']['citations']:
        source = conn.execute('''SELECT id,title,url,content_hash,published_at,fetched_at,coverage
                                  FROM documents WHERE id=?''', (citation['source_id'],)).fetchone()
        if source:
            item['sources'].append(dict(source) | {'quote': citation['quote']})
    return item


def _evidence(conn, refs, related):
    if not isinstance(refs, list) or len(refs) > 24 or len(set(refs)) != len(refs):
        raise MacroError('每组请选择至多 24 条不同的事实。')
    for ident in refs:
        fact = evidence_fact(conn, ident)
        if fact['scope'] not in related or fact['status'] not in {'confirmed', 'superseded', 'archived'}:
            raise MacroError('只能引用关联范围内有核验记录的事实。')
        _protect(conn, fact)
    return refs


def _protect(conn, fact):
    conn.executemany('INSERT OR IGNORE INTO tracking_evidence VALUES (?)',
                     [(source['id'],) for source in fact['sources']])


def _observations(conn, related, active=True):
    filter_sql = ('AND NOT EXISTS (SELECT 1 FROM observation_replacements r WHERE r.old_id=o.id)' if active else '')
    observations = []
    for row in conn.execute(f'''SELECT o.* FROM metric_observations o
        WHERE o.scope IN ({marks(related)}) {filter_sql} ORDER BY o.created_at,o.id''', related):
        item = dict(row)
        payload = json.loads(item.pop('payload'))
        observations.append(item | payload)
    return observations


def _decode_run(row):
    return dict(row) | {'snapshot': json.loads(row['snapshot'])} if row else None


class Tracking:
    def __init__(self, store):
        self.store = store

    def profiles(self, scope):
        return [unpack(row) for row in self.store.rows(
            'SELECT * FROM profile_versions WHERE scope=? ORDER BY version DESC', (scope,))]

    def save_profile(self, scope, fields, expected):
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            related = scoped(conn, scope)
            instrument = conn.execute('SELECT kind FROM instruments WHERE id=?',
                                      (scope.removeprefix('security:'),)).fetchone()
            if not scope.startswith('security:') or not instrument:
                raise MacroError('请选择一只证券。')
            kind = instrument['kind']
            if kind not in PROFILE_FIELDS:
                raise MacroError('请先确认证券类型。')
            current = conn.execute('SELECT MAX(version) FROM profile_versions WHERE scope=?', (scope,)).fetchone()[0] or 0
            if current != expected:
                raise MacroError('档案已有新版本，请重新打开编辑。')
            fields_valid = PROFILE_FIELDS[kind] | {'watch_reason': '关注理由', 'questions': '固定跟踪问题'}
            payload = {key: text(fields.get(key, ''), label, empty=(key != 'watch_reason'))
                       for key, label in fields_valid.items()}
            payload |= {'kind': kind, 'reason': text(fields.get('reason'), '保存理由'),
                        'evidence': _evidence(conn, fields.get('evidence', []), related),
                        'parent_version': current or None, 'author': 'user', 'schema_version': 1}
            conn.execute('INSERT INTO profile_versions VALUES (?,?,?,?)',
                         (scope, current + 1, encoded(payload), utcnow()))
        return current + 1

    def observations(self, scope, *, active=True):
        with self.store.connect() as conn:
            return _observations(conn, scoped(conn, scope), active)

    def record_observation(self, fact_id, fields, *, reviewed, replaces=(), reason=''):
        if not reviewed:
            raise MacroError('请先核对报告期、统计口径、主体、币种和原单位。')
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            fact = evidence_fact(conn, fact_id)
            if (fact['status'] not in {'confirmed', 'superseded'} or not fact['confirmed_at']
                    or not fact['payload']['value'] or not fact['payload']['unit']):
                raise MacroError('请选择已确认的数值事实。')
            related = scoped(conn, fact['scope'])
            if not fact['sources'] or any(source['coverage'] == 'snippet' for source in fact['sources']):
                raise MacroError('数值口径需要可追溯的原文。')
            slot = rules.slot(dict(fields, scope=fact['scope'], unit=fact['payload']['unit']))
            now = utcnow()
            if slot['end'] > datetime.fromisoformat(now).astimezone(rules.CHINA).date().isoformat():
                raise MacroError('观测报告期尚未结束，不能作为实际值。')
            value = rules.decimal_string(fact['payload']['value'])
            slot_key = digest(slot)
            active = {row['id']: row for row in _observations(conn, related) if row['scope'] == fact['scope']}
            replacement_ids = list(dict.fromkeys(replaces))
            if replacement_ids:
                reason = text(reason, '修订依据')
                for previous_id in replacement_ids:
                    previous = active.get(previous_id)
                    if not previous or previous['slot_key'] != slot_key:
                        raise MacroError('要更正的记录已变化，或属于不同指标、期间或口径。请重新选择。')
            else:
                reason = text(reason, '备注', empty=True)
                existing = next((r['id'] for r in active.values() if r['slot_key'] == slot_key and r['fact_id'] == fact_id), None)
                if existing:
                    return existing
                if any(r['fact_id'] == fact_id for r in active.values()):
                    raise MacroError('该事实已登记其他口径。请核对原文并录入明确的新事实。')
            ident = uuid4().hex
            payload = {'slot': slot, 'value': value, 'reason': reason, 'replaces': replacement_ids,
                       'author': 'user', 'schema_version': 1}
            conn.execute('INSERT INTO metric_observations VALUES (?,?,?,?,?,?)',
                         (ident, fact['scope'], fact_id, slot_key, encoded(payload), now))
            conn.executemany('INSERT INTO observation_replacements VALUES (?,?)',
                             [(previous, ident) for previous in replacement_ids])
            _protect(conn, fact)
        return ident

    def hypotheses(self, scope):
        with self.store.connect() as conn:
            return latest_hypotheses(conn, scope)

    def versions(self, ident):
        return [unpack(row) for row in self.store.rows(
            'SELECT * FROM hypothesis_versions WHERE hypothesis_id=? ORDER BY version DESC', (ident,))]

    def _save_hypothesis(self, conn, scope, fields, ident, expected):
        related = scoped(conn, scope)
        previous = None
        if ident:
            previous = next((row for row in latest_hypotheses(conn, scope) if row['id'] == ident), None)
            if not previous or previous['version'] != expected:
                raise MacroError('研究假设已有变动，请重新打开编辑。')
        elif expected:
            raise MacroError('研究假设版本无效。')

        lifecycle, judgment = fields.get('lifecycle'), fields.get('judgment')
        if lifecycle not in LIFECYCLE or judgment not in JUDGMENTS:
            raise MacroError('请选择跟踪状态和人工判断。')
        definitions = fields.get('conditions', [])
        if not isinstance(definitions, list) or len(definitions) > 20:
            raise MacroError('一条假设最多保存 20 项检查条件。')
        if lifecycle == 'tracking' and not definitions:
            raise MacroError('开始跟踪前至少添加一项检查条件。')
        old_ids = {r['id'] for r in previous['payload']['conditions']} if previous else set()
        conditions = []
        for definition in definitions:
            rule = rules.condition(definition)
            for selector in ('left', 'right'):
                if selector in rule and rule[selector]['scope'] not in related:
                    raise MacroError('条件的观测必须属于当前证券、关联行业或全局。')
            rule_id = definition.get('id')
            if rule_id not in old_ids:
                rule_id = uuid4().hex
            if any(r['id'] == rule_id for r in conditions):
                raise MacroError('条件编号重复。')
            conditions.append(rule | {'id': rule_id})
        payload = {'title': text(fields.get('title'), '假设标题', 120),
                   'thesis': text(fields.get('thesis'), '关注理由与假设'),
                   'opinion': text(fields.get('opinion', ''), '人工研究意见', empty=True),
                   'reason': text(fields.get('reason'), '保存理由'),
                   'lifecycle': lifecycle, 'judgment': judgment,
                   'support': _evidence(conn, fields.get('support', []), related),
                   'counter': _evidence(conn, fields.get('counter', []), related),
                   'conditions': conditions, 'parent_version': expected or None,
                   'author': 'user', 'schema_version': 1}
        now = utcnow()
        if not ident:
            ident = uuid4().hex
            conn.execute('INSERT INTO hypotheses VALUES (?,?,?)', (ident, scope, now))
        conn.execute('INSERT INTO hypothesis_versions VALUES (?,?,?,?)',
                     (ident, expected + 1, encoded(payload), now))
        return ident

    def save_hypothesis(self, scope, fields, ident=None, expected=0):
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            return self._save_hypothesis(conn, scope, fields, ident, expected)

    def reviews(self, scope):
        return [unpack(row) for row in self.store.rows('''
            WITH latest AS (
                SELECT snapshot FROM tracking_runs WHERE scope=? ORDER BY rowid DESC LIMIT 1
            )
            SELECT i.*,a.action,a.note,a.version,a.created_at AS reviewed_at
                   ,EXISTS (SELECT 1 FROM latest,json_each(latest.snapshot,'$.review_queue') q
                            WHERE json_extract(q.value,'$.trigger')=i.trigger_key) AS active
            FROM review_items i LEFT JOIN review_actions a ON a.item_id=i.id
            WHERE i.scope=? ORDER BY active DESC,a.item_id IS NOT NULL,i.created_at DESC,i.id''', (scope, scope))]

    def resolve(self, scope, item_id, action, note, *, expected, fields=None):
        note = text(note, '处理理由')
        if action not in ACTIONS:
            raise MacroError('请选择处理方式。')
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            item = conn.execute('SELECT * FROM review_items WHERE id=? AND scope=?', (item_id, scope)).fetchone()
            if not item or conn.execute('SELECT 1 FROM review_actions WHERE item_id=?', (item_id,)).fetchone():
                raise MacroError('该事项不存在或已处理。')
            ident = item['hypothesis_id']
            row = next(r for r in latest_hypotheses(conn, scope) if r['id'] == ident)
            if row['version'] != expected:
                raise MacroError('假设已修订，请重新打开事项。')
            version = expected
            current = row['payload']
            if action == 'close':
                fields = current | {'lifecycle': 'closed'}
            if action == 'revise' and (not fields or all(fields.get(k) == current[k] for k in ('opinion', 'judgment'))):
                raise MacroError('请填写变更后的研究意见或判断状态。')
            if action == 'adjust' and (not fields or fields.get('conditions') == current['conditions']):
                raise MacroError('请调整至少一项检查条件。')
            if action == 'defer':
                due = next((r for r in current['conditions'] if r['id'] == item['condition_id']), None)
                if not due or due['kind'] != 'date_due' or not fields:
                    raise MacroError('只有当前仍有效的日期条件可以延后。')
                new_date = rules.iso_date(fields.get('date'), '新的检查日期')
                today = datetime.fromisoformat(utcnow()).astimezone(rules.CHINA).date().isoformat()
                if new_date <= max(today, due['date']):
                    raise MacroError('新日期须晚于今天和原检查日期。')
                fields = current | {'conditions': [r | {'date': new_date} if r['id'] == due['id'] else r
                                                  for r in current['conditions']]}
            if action != 'keep':
                self._save_hypothesis(conn, scope, fields | {'reason': note}, ident, expected)
                version += 1
            conn.execute('INSERT INTO review_actions VALUES (?,?,?,?,?)',
                         (item_id, action, note, version, utcnow()))

    def runs(self, scope):
        return self.store.rows('SELECT id,as_of,fingerprint,previous_id FROM tracking_runs WHERE scope=? ORDER BY rowid DESC',
                               (scope,))

    def run_detail(self, scope, ident):
        rows = self.store.rows('SELECT * FROM tracking_runs WHERE scope=? AND id=?', (scope, ident))
        return _decode_run(rows[0]) if rows else None

    def overview(self, scope):
        with self.store.connect() as conn:
            related = scoped(conn, scope)
            latest = conn.execute('SELECT * FROM tracking_runs WHERE scope=? ORDER BY rowid DESC LIMIT 1', (scope,)).fetchone()
            if not latest:
                return '尚未本地检查。', 0
            snap = json.loads(latest['snapshot'])
            outstanding = conn.execute('''
                SELECT COUNT(*) FROM json_each(?,'$.review_queue') q
                JOIN review_items i ON i.trigger_key=json_extract(q.value,'$.trigger')
                LEFT JOIN review_actions a ON a.item_id=i.id WHERE a.item_id IS NULL
            ''', (latest['snapshot'],)).fetchone()[0]
            counts = {key: sum(r['status'] == key for r in snap['results'])
                      for key in ('due', 'insufficient_data', 'conflict')}
            now = datetime.fromisoformat(utcnow()).astimezone(rules.CHINA)
            checked = conn.execute('SELECT checked_at FROM tracking_checks WHERE scope=?', (scope,)).fetchone()[0]
            at = datetime.fromisoformat(checked).astimezone(rules.CHINA)
            source_marks = marks(related)
            changes = conn.execute(f'''
                SELECT 1 FROM facts WHERE scope IN ({source_marks}) AND (created_at>? OR confirmed_at>?)
                UNION ALL SELECT 1 FROM metric_observations WHERE scope IN ({source_marks}) AND created_at>?
                UNION ALL SELECT 1 FROM documents d JOIN document_links l ON d.id=l.document_id
                          WHERE l.scope IN ({source_marks}) AND d.fetched_at>?
                UNION ALL SELECT 1 FROM hypothesis_versions v JOIN hypotheses h ON h.id=v.hypothesis_id
                          WHERE h.scope=? AND v.created_at>?
                UNION ALL SELECT 1 FROM profile_versions WHERE scope=? AND created_at>?
                UNION ALL SELECT 1 FROM sources WHERE scope IN ({source_marks}) AND checked_at>?
                UNION ALL SELECT 1 FROM review_actions a JOIN review_items i ON i.id=a.item_id
                          WHERE i.scope=? AND a.created_at>? LIMIT 1
            ''', (*related, checked, checked, *related, checked, *related, checked,
                  scope, checked, scope, checked, *related, checked, scope, checked)).fetchone()
            crossed_due = any(r['rule']['kind'] == 'date_due' and at.date().isoformat() < r['rule']['date'] <= now.date().isoformat()
                              for r in snap['results'])
            stale = ' · 有变动待检查' if changes or crossed_due else ''
            return (f"上次本地检查 {at:%Y-%m-%d %H:%M} · 到期 {counts['due']} · 数据不足 {counts['insufficient_data']}"
                    f" · 冲突 {counts['conflict']}{stale}", outstanding)

    def check(self, scope, cancel=None):
        def guard():
            if cancel is not None and cancel.is_set():
                raise Cancelled('本地检查已取消。')

        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            guard()
            as_of = utcnow()
            now = datetime.fromisoformat(as_of)
            related = scoped(conn, scope)
            _check_clock(conn, scope, related, now)
            hypotheses = latest_hypotheses(conn, scope)
            profile = unpack(conn.execute('SELECT * FROM profile_versions WHERE scope=? ORDER BY version DESC LIMIT 1',
                                          (scope,)).fetchone())
            obs = _observations(conn, related)
            results = []
            for hypothesis in hypotheses:
                guard()
                p = hypothesis['payload']
                if p['lifecycle'] != 'tracking':
                    continue
                for rule in p['conditions']:
                    result = rules.evaluate(rule, obs, now)
                    results.append(result | {'hypothesis_id': hypothesis['id'], 'hypothesis_version': hypothesis['version'],
                                             'title': p['title'], 'condition_id': rule['id'], 'rule': rule})
            sources = [dict(row) for row in conn.execute(f'''
                SELECT id,scope,label,kind,enabled,status,success_at FROM sources
                WHERE scope IN ({marks(related)}) ORDER BY id''', related)]
            # Archive/supersede transitions are captured as statuses in the immutable snapshot.
            confirmed = [evidence_fact(conn, r['id']) for r in conn.execute(f'''
                SELECT id FROM facts WHERE scope IN ({marks(related)}) AND status IN ('confirmed','superseded','archived')
                ORDER BY id''', related)]
            confirmed_by_id = {r['id']: r for r in confirmed}
            materials = dict(conn.execute(f'''
                SELECT COUNT(DISTINCT d.id) AS count,MAX(d.fetched_at) AS last_fetched
                FROM documents d JOIN document_links l ON d.id=l.document_id
                WHERE l.scope IN ({marks(related)})''', related).fetchone())
            materials['pending_facts'] = conn.execute(f'''
                SELECT COUNT(*) FROM facts WHERE status='pending' AND scope IN ({marks(related)})
            ''', related).fetchone()[0]
            used_ids = {o['fact_id'] for r in results for o in r['inputs']}
            used_ids.update(fid for h in hypotheses for key in ('support', 'counter') for fid in h['payload'][key])
            if profile:
                used_ids.update(profile['payload']['evidence'])
            for fid in sorted(used_ids):
                fact = confirmed_by_id.get(fid)
                if not fact:
                    fact = evidence_fact(conn, fid)
                    if fact:
                        confirmed_by_id[fid] = fact
                        confirmed.append(fact)
                _protect(conn, fact)
            review_queue = []
            for result in results:
                if result['status'] not in ACTIONABLE:
                    continue
                trigger = digest({'scope': scope, 'hypothesis': result['hypothesis_id'], 'rule': result['rule'],
                                  'rule_version': rules.VERSION, 'status': result['status'],
                                  'inputs': [row['id'] for row in result['inputs']]})
                action = conn.execute('''
                    SELECT a.action,a.note,a.version,a.created_at FROM review_items i
                    JOIN review_actions a ON a.item_id=i.id WHERE i.trigger_key=?''', (trigger,)).fetchone()
                review_queue.append({'trigger': trigger, 'condition_id': result['condition_id'],
                                     'action': dict(action) if action else None})
            snapshot = {'schema_version': 1, 'rule_version': rules.VERSION, 'profile': profile,
                        'hypotheses': hypotheses, 'results': results, 'facts': confirmed, 'sources': sources,
                        'observations': _observations(conn, [scope], active=False)
                        if scope.startswith('security:') else [],
                        'materials': materials, 'review_queue': review_queue}
            if scope.startswith('security:'):
                from .source_cards import snapshot as source_snapshot
                snapshot['source_research'] = source_snapshot(conn, scope, confirmed)
            fingerprint = digest(snapshot)
            previous = _decode_run(conn.execute('SELECT * FROM tracking_runs WHERE scope=? ORDER BY rowid DESC LIMIT 1',
                                                (scope,)).fetchone())
            guard()
            conn.execute('''INSERT INTO tracking_checks VALUES (?,?) ON CONFLICT(scope)
                            DO UPDATE SET checked_at=excluded.checked_at''', (scope, as_of))
            if previous and previous['fingerprint'] == fingerprint:
                return previous['id'], False
            ident = uuid4().hex
            conn.execute('INSERT INTO tracking_runs VALUES (?,?,?,?,?,?)',
                         (ident, scope, as_of, fingerprint, previous['id'] if previous else None, encoded(snapshot)))
            by_condition = {result['condition_id']: result for result in results}
            for item in review_queue:
                guard()
                result = by_condition[item['condition_id']]
                conn.execute('''INSERT INTO review_items VALUES (?,?,?,?,?,?,?,?)
                                ON CONFLICT(trigger_key) DO NOTHING''',
                             (uuid4().hex, scope, result['hypothesis_id'], result['condition_id'],
                              ident, item['trigger'], encoded(result), as_of))
            guard()
        return ident, True


def _check_clock(conn, scope, related, now):
    # Current-only checks cannot safely reconstruct mutable source and fact states
    # when the machine clock has moved behind already committed inputs.
    timestamps = conn.execute(f'''
        SELECT MAX(created_at) FROM facts WHERE scope IN ({marks(related)})
        UNION ALL SELECT MAX(confirmed_at) FROM facts WHERE scope IN ({marks(related)})
        UNION ALL SELECT MAX(d.fetched_at) FROM documents d JOIN document_links l ON l.document_id=d.id
                  WHERE l.scope IN ({marks(related)})
        UNION ALL SELECT MAX(created_at) FROM metric_observations WHERE scope IN ({marks(related)})
        UNION ALL SELECT MAX(v.created_at) FROM hypothesis_versions v JOIN hypotheses h ON h.id=v.hypothesis_id WHERE h.scope=?
        UNION ALL SELECT MAX(created_at) FROM profile_versions WHERE scope=?
        UNION ALL SELECT MAX(checked_at) FROM sources WHERE scope IN ({marks(related)})
        UNION ALL SELECT checked_at FROM tracking_checks WHERE scope=?
    ''', (*related, *related, *related, *related, scope, scope, *related, scope))
    if any(row[0] and datetime.fromisoformat(row[0]) > now for row in timestamps):
        raise MacroError('当前时间早于已有资料、核验或检查记录。请核对本机时间后再检查。')
