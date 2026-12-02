"""Expose source evidence and verified event histories without updating the facts."""
import json
import re
from datetime import date

from .core import MacroError, encoded, text, utcnow


STAGES = ('待核查', '拟议', '审议通过', '待条件满足', '实施', '完成', '终止', '更正')


def record_progress(store, scope, document_id, *, version, stage, occurred, effective, note, evidence_id,
                    related_document=''):
    store.scopes(scope)
    if stage not in STAGES:
        raise MacroError('事件阶段无效。')
    try:
        occurred = date.fromisoformat(occurred).isoformat() if occurred else None
        effective = date.fromisoformat(effective).isoformat() if effective else None
    except ValueError:
        raise MacroError('发生和生效日期请输入 YYYY-MM-DD。') from None
    note = text(note, '核查依据或备注')
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        material = conn.execute('''SELECT m.identity,m.payload FROM source_materials m
            JOIN document_links l ON m.document_id=l.document_id WHERE l.document_id=? AND l.scope=?''',
                                (document_id, scope)).fetchone()
        if not material or json.loads(material['payload'])['kind'] not in {
            'disclosure_index', 'disclosure_link', 'dividend_record'
        }:
            raise MacroError('请选择本范围的公告或分红线索。')
        if stage != '待核查':
            evidence = conn.execute('''SELECT d.id FROM documents d JOIN document_links l ON l.document_id=d.id
                WHERE d.id=? AND l.scope=? AND d.coverage!='snippet' AND d.body IS NOT NULL''',
                                    (evidence_id, scope)).fetchone()
            if not evidence:
                raise MacroError('请先录入并核对本范围的披露原文，再引用该材料编号。')
            conn.execute('UPDATE documents SET protected=1 WHERE id=?', (evidence_id,))
        identity = material['identity']
        if related_document and not conn.execute('''SELECT 1 FROM source_materials m
                 JOIN document_links l ON l.document_id=m.document_id WHERE l.scope=? AND m.document_id=?
                 AND m.identity<>? AND json_extract(m.payload,'$.kind') IN ('disclosure_index','disclosure_link','dividend_record')''',
                                                (scope, related_document, identity)).fetchone():
            raise MacroError('关联项须为本研究范围内的另一份公告或分红线索。')
        current = conn.execute('SELECT COALESCE(MAX(version),0) FROM disclosure_revisions WHERE scope=? AND identity=?',
                               (scope, identity)).fetchone()[0]
        if current != version:
            raise MacroError('事件进展已有新版本，请重新打开后编辑。')
        payload = {'stage': stage, 'occurred_date': occurred, 'effective_date': effective,
                   'note': note, 'evidence_id': evidence_id or None, 'index_document': document_id,
                   'related_document': related_document or None}
        conn.execute('INSERT INTO disclosure_revisions VALUES (?,?,?,?,?)',
                     (scope, identity, version + 1, utcnow(), encoded(payload)))


def event_category(title):
    if re.search('分红|分配|分派|派息', title):
        return '分红'
    if re.search('说明会|投资者关系|路演', title):
        return '业绩说明会'
    if re.search('季度|年报|半年报|定期报告|业绩预告|更正', title):
        return '定期报告与更正'
    return '其他'


def snapshot(conn, scope, facts):
    if not scope.startswith('security:'):
        return {}
    rows = conn.execute('''SELECT d.id,d.title,d.url,d.coverage,d.fetched_at,m.identity,m.payload
        FROM source_materials m JOIN documents d ON d.id=m.document_id
        JOIN document_links l ON d.id=l.document_id WHERE l.scope=? ORDER BY d.fetched_at,d.id''', (scope,))
    industry, disclosures = [], []
    pdfs = {}
    seen = {}
    for row in rows:
        metadata = json.loads(row['payload'])
        item = {key: row[key] for key in ('id', 'title', 'url', 'coverage', 'fetched_at')}
        item.update(metadata)
        item['identity'] = row['identity']
        item['previous_version'] = seen.get(row['identity'])
        seen[row['identity']] = row['id']
        if item['kind'] == 'disclosure_pdf':
            pdfs.setdefault(item['index_document'], []).append(item)
        elif item['kind'] in {'industry_snapshot', 'concept_snapshot'}:
            industry.append(item)
        elif item['kind'] in ('disclosure_link', 'disclosure_index', 'dividend_record'):
            item['category'] = event_category(item['title'])
            item['stage'] = '待核查'
            disclosures.append(item)
    for item in disclosures:
        item['originals'] = pdfs.get(item['id'], [])
        revisions = [
            json.loads(row['payload']) | {'version': row['version'], 'created_at': row['created_at']}
            for row in conn.execute('''SELECT version,created_at,payload FROM disclosure_revisions
                WHERE scope=? AND identity=? ORDER BY version''', (scope, item['identity']))
        ]
        item['revisions'] = revisions
        if revisions:
            item['stage'] = revisions[-1]['stage']
    events = {}
    for fact in facts:
        if fact['payload']['kind'] != 'event' or fact['scope'] != scope:
            continue
        events.setdefault(fact['payload']['key'], []).append(fact)
    run = conn.execute('''SELECT u.task_id FROM source_updates u JOIN tasks t ON t.id=u.task_id
                          WHERE u.scope=? AND t.finished_at IS NOT NULL ORDER BY t.finished_at DESC LIMIT 1''',
                       (scope,)).fetchone()
    coverage = []
    if run:
        for row in conn.execute('SELECT stage,payload FROM source_updates WHERE task_id=? AND scope=? ORDER BY stage',
                                (run[0], scope)):
            status = json.loads(row['payload'])
            if row['stage'] == 'collect':
                coverage.append({'stage': 'collect', 'complete': status['complete'],
                                 'feeds': {key: value.get('status') for key, value in status.get('feeds', {}).items()},
                                 'cached': bool(status.get('cache_origin'))})
            elif row['stage'] in {'daily', 'minutes', 'risk', 'coverage', 'run_summary'}:
                coverage.append({'stage': row['stage'], **{key: val for key, val in status.items() if key != 'file'}})
            elif row['stage'] == 'import' and status.get('issues'):
                coverage.append({'stage': 'issues', 'items': status['issues']})
    return {'version': 1, 'industry': industry, 'disclosures': disclosures,
            'events': events, 'coverage': coverage}


def markdown(value):
    lines = []
    if value.get('industry'):
        lines.append('### 行业分类快照')
        for item in value['industry'][-15:]:
            fields = item.get('fields', {})
            lines.append(f"- {item['title']} · 入库 {item['fetched_at']} · {item['url']}")
            if fields:
                if item['kind'] == 'concept_snapshot':
                    lines.append(f"  概念标签 {fields.get('concept') or '未知'}，业务相关性待核。")
                else:
                    lines.append(f"  计入日期原值 {fields.get('inclusion_date') or '未知'}，"
                                 f"权重原值 {fields.get('weight') or '未知'}，历史有效区间待核。")
    if value.get('disclosures'):
        lines.append('### 公告与分红线索')
        for item in reversed(value['disclosures'][-30:]):
            lines.append(f"- {item['title']} · {item['category']} · {item['stage']} · "
                         f"{item['source_time_raw'] or '日期未知'} · {item['url']} · 材料 {item['id']}")
            for doc in item['originals']:
                lines.append(f"  原文：{doc['url']} · {doc['pages']} 页 · SHA-256 {doc['sha256']}")
            if not item['originals'] and not any(rev['evidence_id'] for rev in item['revisions']):
                lines.append('  原文待取或待关联。')
            for revision in item['revisions']:
                lines.append(f"  v{revision['version']} {revision['created_at']} · {revision['stage']} · "
                             f"发生 {revision['occurred_date'] or '未知'} · 生效 {revision['effective_date'] or '未知'} · "
                             f"{revision['note']} · 材料 {revision['evidence_id'] or '待补'}")
                if revision.get('related_document'):
                    lines.append(f"  关联公告或分红材料 {revision['related_document']}")
    if value.get('events'):
        lines.append('### 已有事件核验历史')
        for facts in value['events'].values():
            lines.extend(f"- {f['payload']['title']} · {f['status']}" for f in facts)
    if value.get('coverage'):
        lines.append('### 最近一次采集覆盖')
        for stage in value['coverage']:
            name = stage['stage']
            if name == 'collect':
                feeds = '、'.join(f'{feed} {state}' for feed, state in stage['feeds'].items())
                lines.append(f"- 资料来源 · {'缓存复用' if stage['cached'] else '采集'} · {feeds or '待获取'}")
            elif name == 'daily':
                lines.append(f"- 日线核验 · {stage.get('counts', stage.get('detail', '待检查'))}")
            elif name == 'minutes':
                lines.append(f"- 分钟存档 · {stage.get('summary', stage.get('status', '待检查'))}")
            elif name == 'risk' and stage.get('stock'):
                lines.append(f"- 行情描述 · {stage['start']} 至 {stage['end']} · {stage['method']}")
                for key, label in [('stock', '证券'), ('market', '宽基'), ('industry', '行业')]:
                    part = stage[key]
                    if part['status'] == 'available':
                        lines.append(f"  {label}区间收益 {part['return']:.2%}，年化波动 "
                                     f"{part['annualized_volatility']:.2%}，最大回撤 {part['max_drawdown']:.2%}。")
                    else:
                        lines.append(f'  {label}行情覆盖不足。')
                state = stage['market_state']
                if state:
                    lines.append('  510300 收盘' + ('在' if state['above_ma60'] else '低于')
                                 + 'MA60' + ('或以上' if state['above_ma60'] else '')
                                 + '，MA60 近20日' + ('上升' if state['ma60_up_20_sessions'] else '未上升') + '。')
                concentration = stage.get('industry_concentration', {})
                if concentration.get('status') == 'available':
                    lines.append(f"  指数 {concentration['index']} 成份快照前五大权重 "
                                 f"{concentration['top_five']:.2%}，HHI {concentration['hhi']:.4f}。")
            elif name == 'coverage':
                unreferenced = len(stage.get('unreferenced_segments', []))
                lines.append(f"- DS 待整理 {stage['remaining_documents']} 份，本轮有 {unreferenced} 个片段未获引用。"
                             f"{stage['review']}。")
            elif name == 'issues':
                lines.append(f"- 本轮证据包附有 {len(stage['items'])} 条来源或解析缺口，详情见任务记录。")
    return lines
