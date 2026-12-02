"""Import public research leads without opening the technical project's database."""
from __future__ import annotations

import json
import hashlib
import re
from pathlib import Path

from .core import MacroError, digest, encoded, text, timestamp, utcnow, web_url


KINDS = {
    'disclosure_link': ('公告索引，仅有标题和链接', ()),
    'disclosure_index': ('公告索引，仅有标题和链接', ()),
    'news_excerpt': ('媒体摘录', (('publisher', '媒体'), ('excerpt', '报道摘录'))),
    'industry_snapshot': ('指数成份快照', (('name', '证券名称'), ('inclusion_date', '接口计入日期'),
                                        ('index_code', '指数代码'), ('weight', '接口权重原值'))),
    'concept_snapshot': ('概念成员快照', (('name', '证券名称'), ('concept', '概念标签'))),
    'dividend_record': ('分红接口记录', (('record_date', '股权登记日'), ('ex_date', '除权除息日'),
                                          ('pay_date', '派息日'), ('report', '所属报告期'))),
}
MAX_BYTES = 5_000_000


def import_evidence(store, scope, path):
    """Validate the entire file before writing any of its leads as snippets."""
    try:
        with Path(path).open('rb') as handle:
            raw = handle.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise MacroError('AKShare 证据包超过 5 MB。')
        pack = json.loads(raw.decode('utf-8-sig'))
    except (OSError, ValueError, RecursionError):
        raise MacroError('无法读取 AKShare 证据包，请选择导出的 JSON 文件。') from None
    if not isinstance(pack, dict) or not isinstance(pack.get('security'), str):
        raise MacroError('AKShare 证据包缺少证券标识。')
    security = pack['security']
    if not re.fullmatch(r'(sh|sz|bj)\.\d{6}', security) or scope != 'security:' + security:
        raise MacroError('请先在宏观关注列表选择证据包对应的证券。')
    store.scopes(scope)
    items = pack.get('items')
    if not isinstance(items, list) or len(items) > 5000:
        raise MacroError('AKShare 证据包的条目格式或数量无效。')

    version = pack.get('schema_version', 1)
    issues, runs = pack.get('issues', []), pack.get('runs', [])
    if version not in (1, 2) or not isinstance(issues, list) or not isinstance(runs, list):
        raise MacroError('AKShare 证据包版本或运行信息无效。')
    documents = []
    checked_files = {}
    attachments = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('kind'), str) or item['kind'] not in KINDS:
            raise MacroError('AKShare 证据包含无法识别的资料类型。')
        label, fields = KINDS[item['kind']]
        title = text(item.get('title'), '线索标题', 480)
        url = web_url(item.get('url'))
        retrieved = timestamp(item.get('retrieved_at'))
        source_date = item.get('source_date')
        if source_date is not None:
            source_date = text(source_date, '来源日期原值', 100)
        sha = item.get('sha256')
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha):
            raise MacroError('AKShare 证据包缺少采集文件摘要。')
        file = item.get('file')
        if version == 2 and file is not None:
            root = Path(path).resolve().parent
            if not isinstance(file, str) or Path(file).is_absolute():
                raise MacroError('证据附件必须位于所选证据包内。')
            attachment = (root / file).resolve()
            if not attachment.is_relative_to(root):
                raise MacroError('证据附件路径越界。')
            if attachment not in checked_files:
                try:
                    with attachment.open('rb') as handle:
                        content = handle.read(MAX_BYTES + 1)
                except OSError:
                    raise MacroError('证据附件无法读取。') from None
                if len(content) > MAX_BYTES:
                    raise MacroError('证据附件超过 5 MB。')
                checked_files[attachment] = hashlib.sha256(content).hexdigest()
            if checked_files[attachment] != sha:
                raise MacroError('证据附件哈希不符。')
            attachments[sha] = attachment
        details = item.get('detail')
        if details is not None and not isinstance(details, dict):
            raise MacroError('AKShare 证据包的线索内容格式无效。')
        precision = ('unknown' if not source_date else 'date'
                     if re.fullmatch(r'\d{4}-\d{2}-\d{2}(T00:00:00(?:\.0+)?)?', source_date)
                     else 'unverified')
        lines = [f'AKShare 采集线索（{label}，待核验）', f'证券：{security}', f'标题或接口原值：{title}',
                 f'来源时间原值：{source_date or "未知"}']
        for field, description in fields:
            value = (details or {}).get(field)
            if value is not None:
                lines.append(f'{description}：{text(value, description, 20000, empty=True) or "未知"}')
        # The export's date fields vary in precision and often have no timezone.
        # Keep those values in the body instead of inventing a timestamp.
        body = '\n'.join(lines)
        identity = digest([security, item['kind'], url, title, source_date])
        ident = digest([identity, body])[:32]
        metadata = {'kind': item['kind'], 'source_time_raw': source_date, 'time_precision': precision,
                    'fields': {field: (details or {}).get(field) for field, _ in fields if field != 'excerpt'}}
        observation = {'retrieved_at': retrieved, 'sha256': sha, 'file': file, 'feed': item.get('feed')}
        if sha in attachments:
            observation['retained_file'] = 'source-raw/' + sha + '.json'
        documents.append((ident, identity, f'[AKShare] {title}', url, body, metadata, observation))

    package_id = hashlib.sha256(raw).hexdigest()
    manifest = {'schema_version': version, 'issues': issues, 'runs': runs, 'items': len(items)}
    ids = []
    observations = {}
    with store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        for sha, attachment in attachments.items():
            target = store.root / 'source-raw' / (sha + '.json')
            if not target.is_file():
                with attachment.open('rb') as handle:
                    content = handle.read(MAX_BYTES + 1)
                if hashlib.sha256(content).hexdigest() != sha:
                    raise MacroError('导入期间证据附件发生变化。')
                target.parent.mkdir(exist_ok=True)
                temporary = target.with_suffix('.tmp')
                temporary.write_bytes(content)
                temporary.replace(target)
        conn.execute('INSERT OR IGNORE INTO source_packages VALUES (?,?,?,?)',
                     (package_id, scope, utcnow(), encoded(manifest)))
        for ident, identity, title, url, body, metadata, observation in reversed(documents):
            store.insert_document(conn, scope, ident, title, url, body, digest(body), None, 'snippet')
            conn.execute('INSERT OR IGNORE INTO source_materials VALUES (?,?,?)',
                         (ident, identity, encoded(metadata)))
            observations.setdefault(ident, {})[digest(observation)] = observation
            ids.append(ident)
        conn.executemany('INSERT OR IGNORE INTO source_observations VALUES (?,?,?,?)',
                         ((package_id, scope, ident, encoded(list(items.values())))
                          for ident, items in observations.items()))
    return list(dict.fromkeys(ids))
