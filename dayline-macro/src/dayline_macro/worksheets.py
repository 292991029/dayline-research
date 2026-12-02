"""Editable local research worksheets with a dated index of existing evidence."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .core import MacroError, digest, validate_scope
from .source_cards import markdown as source_markdown, snapshot as source_snapshot


CHINA_TIME = timezone(timedelta(hours=8))
MATERIAL_LIMIT = 25  # Per scope; keep the company visible even with a large global library.
FACT_LIMIT = 8

SECTIONS = (
    ('证券身份与业务', '核对定期报告或基金披露。检查主营产品、收入与毛利来源、地区和客户暴露。'),
    ('国内宏观与政策', '查统计局、人行、财政部、外汇局、海关及有关监管部门。记录实际值、前值和政策生效条件。'),
    ('海外与跨市场', '按业务暴露查海外需求、利率、汇率、贸易政策和商品价格。写明与本证券相关的传导。'),
    ('行业与产业链', '查行业主管部门、协会、同业及上下游公告。检查需求、供给、库存、价差和竞争变化。'),
    ('公司或基金自身', '查交易所、巨潮资讯及发行主体披露。检查财报、经营数据、订单、资本开支和重大事项。'),
    ('市场预期与定价', '找事件发生前公开的指引或预期，并记录行情日期、基准和事件前后价格反应。'),
)

INDUSTRY_FIELDS = (
    '分类机构、体系、层级、名称与代码；指数成份或概念标签的具体含义',
    '快照采集时间、原文标注的计入日或生效日、日期精度；历史有效区间未知则注明',
    '本证券匹配依据；本次新增、移除或修订及所比较的两份快照',
    '真实业务暴露；主营收入、毛利占比、报告期及披露依据',
    '行业变化及传导；需求、供给、库存、价格或政策如何影响本公司',
    '材料编号、发布主体、原始网址、接口与参数、采集状态及缺口',
    '下一项原文核查、反证、负责人及复查日期',
)

EVENT_FIELDS = (
    '事件编号、关联旧事件、主体、标题、类型；本次为新披露、重述、进展还是更正',
    '原文发布日期及精度、系统首次获取、事件发生、生效或实施、下一关键日期',
    '当前阶段；拟议、审议通过、待条件满足、实施、完成、终止或未知',
    '关键事实与逐字摘录；材料编号、原始发布者、载体网址、正文获取及复核状态',
    '金额、比例及口径；单位、每股或每10股、税前税后、报告期、合并或单体',
    '关联媒体和公告；同一事件的转述合并计数，分歧逐项保留',
    '事前预期及其日期、业务传导、影响条件、反方解释与待查事项',
    '下次验证指标、原始披露入口、到期日及跟踪状态',
)


def worksheet_dir(store, scope):
    validate_scope(scope)
    name = scope.replace(':', '-').rstrip('.')
    if scope.startswith('industry:'):
        name += '-' + digest(scope)[:10]
    return store.root / 'worksheets' / name


def worksheet_files(store, scope):
    folder = worksheet_dir(store, scope)
    return sorted((path for path in folder.glob('底稿-*.md') if path.is_file()), reverse=True)


def save_markdown(path, content):
    """Use a same-directory replace so an interrupted save keeps the prior version."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                dir=path.parent, suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _line(value):
    return re.sub(r'([\\`*\[\]_|])', r'\\\1', escape(' '.join(str(value or '').split()), quote=False))


def _time(value):
    return datetime.fromisoformat(value).astimezone(CHINA_TIME).isoformat(timespec='seconds') if value else '未知'


def _url(value):
    return '<' + value.replace(' ', '%20').replace('<', '%3C').replace('>', '%3E') + '>'


def _instrument(conn, scope):
    if scope.startswith('security:'):
        return conn.execute('SELECT * FROM instruments WHERE id=?', (scope.split(':', 1)[1],)).fetchone()
    return None


def _identity(instrument):
    return [f'- 证券：{_line(instrument["name"])}（{instrument["id"]}）',
            '- 类型：' + {'stock': '股票', 'etf': 'ETF'}.get(instrument['kind'], '待确认'),
            f'- 本地行业线索：{_line(instrument["industry_name"] or instrument["industry"] or "未知")}，待披露资料核对。',
            f'- 身份来源：{_line(instrument["identity_source"])}']


def ensure_profile(store, scope):
    if not scope.startswith('security:'):
        raise MacroError('请先在左侧选择一只证券。')
    store.scopes(scope)
    path = worksheet_dir(store, scope) / '证券档案.md'
    if path.exists():
        return path
    with store.connect() as conn:
        instrument = _instrument(conn, scope)
    if instrument is None:
        raise MacroError('证券不在宏观关注列表中。')
    if instrument['kind'] == 'etf':
        business = ['- 基金管理人、跟踪指数和披露口径：', '- 成分及行业权重、数据日期：',
                    '- 再平衡安排、跟踪偏离、折溢价和流动性：']
    else:
        business = ['- 合并口径主营、产品和地区：', '- 分业务收入、毛利及报告期：',
                    '- 上游成本、下游需求和竞争位置：']
    lines = ['# 证券研究档案', '', *_identity(instrument), '',
             '## 身份与行业复核', '', '- 分类体系、版本、日期和原文：',
             '- 分类机构、层级、代码、快照时间；指数成份与概念标签分别记录：',
             '- 生效区间及历史修订（未知保留未知）：', '- 业务披露的支持证据及分歧：', '',
             '## 业务与风险暴露', '', *business, '- 主要风险暴露：', '',
             '## 固定跟踪项', '', '- 关键问题及验证指标：', '- 必查原文、替代来源及披露周期：',
             '- 宽基与行业基准：', '- 需要修订本档案的条件：', '',
             '## 版本记录', '', '- 版本、日期与修改理由：', '']
    # Exclusive create preserves a profile concurrently created from another entry point.
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open('x', encoding='utf-8', newline='\n') as handle:
            handle.write('\n'.join(lines))
    except FileExistsError:
        pass
    return path


def create_worksheet(store, scope):
    """Read committed research data and create a new worksheet without model calls."""
    related = store.scopes(scope)
    related.sort(key=lambda key: (key != scope, key == 'global', key))
    placeholders = ','.join('?' for _ in related)
    folder = worksheet_dir(store, scope)
    previous = next(iter(worksheet_files(store, scope)), None)

    with store.connect() as conn:
        conn.execute('BEGIN')
        created = datetime.now(CHINA_TIME)
        instrument = _instrument(conn, scope)
        task = conn.execute('''SELECT id,state,started_at,finished_at,detail FROM tasks
                               WHERE kind='collect' AND scope=? ORDER BY created_at DESC,id DESC LIMIT 1''',
                            (scope,)).fetchone()
        sources = conn.execute(f'''SELECT * FROM sources WHERE scope IN ({placeholders}) ORDER BY scope,id''', related).fetchall()
        counts = conn.execute(f'''SELECT scope,COUNT(*) AS total,SUM(d.body IS NOT NULL) AS available
                                  FROM document_links l JOIN documents d ON d.id=l.document_id
                                  WHERE scope IN ({placeholders}) GROUP BY scope''', related).fetchall()
        materials = {}
        for key in related:
            rows = conn.execute('''SELECT d.id,d.title,d.url,d.coverage,d.published_at,d.fetched_at,
                                          d.content_hash,d.verified_at,d.body IS NOT NULL AS available
                                   FROM document_links l JOIN documents d ON d.id=l.document_id
                                   WHERE l.scope=? ORDER BY d.fetched_at DESC,d.id LIMIT ?''',
                                (key, MATERIAL_LIMIT))
            for row in rows:
                materials.setdefault(row['id'], (row, []))[1].append(key)
        fact_rows = conn.execute(f'''SELECT scope,status,payload FROM facts WHERE scope IN ({placeholders})
                                      AND status IN ('confirmed','pending') ORDER BY created_at DESC,id DESC LIMIT ?''',
                                 (*related, FACT_LIMIT)).fetchall()
        facts = [(row, json.loads(row['payload'])) for row in fact_rows]
        source_cards = source_snapshot(conn, scope, [
            {**dict(row), 'payload': fact} for row, fact in facts if row['status'] == 'confirmed'])
        citation_ids = sorted({c['source_id'] for _, fact in facts for c in fact['citations']})
        citation_urls = {}
        if citation_ids:
            marks = ','.join('?' for _ in citation_ids)
            citation_urls = {row['id']: row['url'] for row in conn.execute(
                f'SELECT id,url FROM documents WHERE id IN ({marks})', citation_ids)}
        questions = conn.execute(f'''SELECT scope,payload FROM analyses WHERE scope IN ({placeholders})
                                      ORDER BY created_at DESC,task_id DESC LIMIT ?''', (*related, FACT_LIMIT)).fetchall()

    lines = ['# 宏观研究底稿', '', '- 信息模板版本：2.0（2026-11-14）',
             f'- 生成时间：{created.isoformat(timespec="seconds")}', f'- 研究范围：{scope}',
             '- 行情截止及来源：（待填）', '- 当前意见及相对上次的变化：（待填）']
    if instrument:
        profile = ensure_profile(store, scope)
        lines += _identity(instrument) + [f'- 长期档案：[证券档案]({profile.name})']
    if previous:
        lines.append(f'- 上一份底稿：[打开]({previous.name})')
    if task:
        status = {'pending': '待执行', 'running': '执行中', 'cancel_requested': '正在取消',
                  'completed': '已完成', 'failed': '失败', 'cancelled': '已取消'}.get(task['state'], task['state'])
        lines += [f'- 最近一次本范围采集：{status}，{task["id"]}。{_line(task["detail"])}',
                  f'- 开始：{_time(task["started_at"])}。结束：{_time(task["finished_at"])}。']
    else:
        lines.append('- 当前范围无采集任务记录。下方仍列出已保存的相关资料。')
    lines += ['', '自动填入的是建稿时已有的本地记录。六项核查状态由研究者填写。', '']
    for number, (title, prompt) in enumerate(SECTIONS, start=1):
        lines += [f'## {number}. {title}', '', prompt, '',
                  '- 核查状态（待查 / 已查 / 暂无新披露 / 无法访问 / 不适用）：待查',
                  '- 新变化及其数据口径：', '- 材料编号与原文摘录：', '- 对本证券的含义或仍需查证的问题：', '']
        if title == '行业与产业链':
            lines += ['### 行业与概念记录', '',
                      '按分类体系各记一条。当前成份只支持当前快照；业务暴露以公司披露核对。', '']
            lines += [f'- {field}：' for field in INDUSTRY_FIELDS] + ['']
        elif title == '公司或基金自身':
            lines += ['### 公告与事件记录', '',
                      '按事件填写，可复制此块。将预约公告、会议发生和会后陈述记为关联的不同进展。', '']
            lines += [f'- {field}：' for field in EVENT_FIELDS] + ['']
    lines += ['### 行情背景与双来源核验', '',
              '- 证券、交易日、频率、复权与量额单位：',
              '- vipdoc 主值、AKShare 核验值、差异与最终采用来源：',
              '- 本地缺行时的补充依据、采集时间、资料编号和可比性：',
              '- 盘后披露对应的下一可交易时点；市场及行业对照窗口：', '',
              '同口径行情冲突优先采用有效 vipdoc，并保留差异；行业分类按各自体系记录，'
              '公告按发布主体、原文及更正链核查。', '']
    cards = source_markdown(source_cards)
    if cards:
        lines += ['## 已取得的行业、事件与行情资料', '', *cards, '']
    lines += ['## 研究判断与自主补充', '',
              '- 事前预期、来源及日期（资料不足可填未知）：', '- 预期差及对业务、利润或估值的传导：',
              '- 价格是否反映了变化，依据与不确定性：', '- 催化因素和可能的兑现时间：',
              '- 最强反方解释与判断失效条件：', '- 自主扩展检索的问题、新证据和观点修正：',
              '- 下次验证的指标、基准、窗口与到期事件：', '', '## 采集状态与覆盖缺口', '']
    coverage = {row['scope']: row for row in counts}
    for key in related:
        active = sum(1 for row in sources if row['scope'] == key and row['enabled'])
        count = coverage.get(key)
        total, available = (count['total'], count['available']) if count else (0, 0)
        lines.append(f'- `{key}`：启用来源 {active} 个，已存材料 {total} 份，仍有正文 {available} 份。')
        if total > MATERIAL_LIMIT:
            lines.append(f'  本底稿仅索引该范围最近 {MATERIAL_LIMIT} 份，其余可在材料库查看。')
    lines += ['', '来源状态是最近一次已知记录。请结合时间检查是否沿用了旧结果。', '']
    for row in sources:
        status = row['status'] if row['enabled'] else '已停用'
        target = _url(row['target']) if row['kind'] == 'direct' else '搜索词 ' + _line(row['target'])
        lines += [f'- `{row["scope"]}` · **{_line(row["label"])}** · {_line(status)} · {target}',
                  f'  最近检查 {_time(row["checked_at"])}，最近成功 {_time(row["success_at"])}。{_line(row["detail"])}']

    lines += ['', '## 本地事实与待核查问题', '',
              '下列条目保留已有核查状态。候选事实和 DS 问题供核查使用。', '']
    for row, fact in facts:
        status = '已确认' if row['status'] == 'confirmed' else '候选，待核查'
        lines.append(f'- `{row["scope"]}` · {status} · {_line(fact["title"])}：{_line(fact["statement"])}')
        if fact['value']:
            lines.append(f'  数值 {_line(fact["value"])} {_line(fact["unit"])}，生效或报价时间 {_time(fact["effective_at"])}。')
        for citation in fact['citations']:
            url = citation_urls.get(citation['source_id'])
            reference = ' ' + _url(url) if url else ''
            lines.append(f'  材料 `{citation["source_id"]}`：{_line(citation["quote"])}{reference}')
    seen_questions = set()
    for row in questions:
        for question in json.loads(row['payload'])['questions']:
            key = (row['scope'], question)
            if key not in seen_questions and len(seen_questions) < FACT_LIMIT:
                lines.append(f'- `{row["scope"]}` · DS 待查：{_line(question)}')
                seen_questions.add(key)
    if not facts and not seen_questions:
        lines.append('- 当前范围没有已保存的事实或 DS 待查问题。')

    lines += ['', '## 材料索引', '', '同一材料只列一次。将材料编号填到对应研究条目即可。', '']
    for row, scopes in materials.values():
        coverage_label = {'full': '采集网页文本', 'snippet': '摘要线索', 'manual': '导入文本'}[row['coverage']]
        body_status = '正文已清理' if not row['available'] else coverage_label
        checked = '已核验' if row['verified_at'] else '待核验'
        lines += [f'- `{row["id"]}` · **{_line(row["title"])}** · {body_status} · {checked}',
                  f'  原文 {_url(row["url"])}。发布时间 {_time(row["published_at"])}，获取时间 {_time(row["fetched_at"])}。',
                  f'  索引范围 `{", ".join(scopes)}`。内容哈希 `{row["content_hash"]}`。']
    if not materials:
        lines.append('- 暂无材料。可先更新来源或导入原文。')
    path = folder / f'底稿-{created:%Y%m%d-%H%M%S-%f}-{uuid4().hex[:8]}.md'
    save_markdown(path, '\n'.join(lines) + '\n')
    return path
