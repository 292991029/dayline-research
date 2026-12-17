"""Local orchestration: durable jobs, bounded collection, source-bound research."""
from __future__ import annotations

import json
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Event

from .core import (Cancelled, MacroError, digest, encoded, timestamp, utcnow,
                   validate_extraction, validate_report, web_url)
from .providers import Codex, DeepSeek, HTTP, html_body


def compact(packet):
    """Keep identity, hashes, citations and cutoffs without duplicating news bodies forever."""
    value = json.loads(encoded(packet))
    if 'documents' in value:
        for document in value['documents']:
            document.pop('body', None)
    for nested in value.get('packets', []):
        for document in nested.get('documents', []):
            document.pop('body', None)
    return value


class Service:
    def __init__(self, settings, store, *, http_factory=HTTP, ds_factory=DeepSeek, codex_factory=Codex):
        self.settings, self.store = settings, store
        self.http_factory, self.ds_factory, self.codex_factory = http_factory, ds_factory, codex_factory

    def add_instrument(self, item):
        ident = self.store.add_instrument(item)
        scope = 'security:' + ident
        name = item['name']
        if item['kind'] == 'etf':
            query = f'"{item["code"]}" "{name}" 跟踪指数 基金公告'
        else:
            query = f'"{item["code"]}" "{name}" 主营业务 最新公告'
        self.store.add_source(scope, 'search', query[:128], name + ' · 资料与公告')
        if item.get('industry'):
            industry_scope = 'industry:' + item['industry']
            industry_name = item.get('industry_name') or item['industry']
            self.store.add_source(industry_scope, 'search', (industry_name + ' 行业 政策 数据 原文')[:128], industry_name + ' · 共享行业资料')
        return ident

    def packet(self, scope, *, extraction=False):
        scopes = [scope] if extraction else self.store.scopes(scope)
        all_documents = self.store.documents(scopes, limit=1000)
        facts = self.store.facts(scopes)[:100]
        processed = {}
        if extraction:
            processed = {r['document_id']: r['processed_chars'] for r in self.store.rows('SELECT document_id,processed_chars FROM processed_documents WHERE scope=?', (scope,))}
            all_documents = [d for d in all_documents if not d['body'] or processed.get(d['id'], 0) < len(d['body'])]
            kinds = {r['document_id']: json.loads(r['payload']) for r in self.store.rows(
                '''SELECT m.document_id,m.payload FROM source_materials m JOIN document_links l
                   ON l.document_id=m.document_id WHERE l.scope=?''', (scope,))}
            priority = {'disclosure_pdf': 0, 'disclosure_link': 1, 'disclosure_index': 1, 'industry_snapshot': 2,
                        'news_excerpt': 3, 'dividend_record': 4}
            all_documents.sort(key=lambda doc: priority.get(kinds.get(doc['id'], {}).get('kind'), 2))
        if not extraction:
            # Verified facts remain usable after ordinary full-text caches are cleaned.
            excerpts = {}
            for fact in facts:
                if fact['status'] in {'confirmed', 'pending'}:
                    for citation in json.loads(fact['payload'])['citations']:
                        excerpts.setdefault(citation['source_id'], set()).add(citation['quote'])
            for doc in all_documents:
                if not doc['body'] and doc['id'] in excerpts:
                    doc['body'] = '\n'.join(sorted(excerpts[doc['id']]))
                    doc['coverage'] = 'evidence-excerpts'
        available = [d for d in all_documents if d['body']]
        limit = self.settings.budget['max_documents_per_packet']
        documents = available[:limit]
        if not documents:
            raise MacroError('没有可处理的新正文；请先更新或导入材料。')
        char_limit = self.settings.budget['max_chars_per_document']
        for document in documents:
            length = len(document['body'])
            offset = processed.get(document['id'], 0)
            end = min(length, offset + char_limit)
            document['truncated'] = end < length
            document['body_offset'] = max(0, offset - 200)
            document['next_offset'] = end
            document['original_length'] = length
            document['body'] = document['body'][document['body_offset']:end]
            if extraction and document['id'] in kinds:
                source = kinds[document['id']]
                document['source_context'] = {key: source[key] for key in (
                    'kind', 'source_time_raw', 'time_precision', 'index_document', 'pages', 'truncated') if key in source}
        sources = self.store.rows('SELECT id,scope,label,status,checked_at,success_at,detail FROM sources WHERE scope IN (' + ','.join('?' for _ in scopes) + ')', scopes)
        instruments = [i for i in self.store.instruments() if 'security:' + i['id'] in scopes]
        previous = self.store.rows('SELECT snapshot,created_at FROM reports WHERE scope=? ORDER BY created_at DESC LIMIT 1', (scope,))
        previous_cutoff = json.loads(previous[0]['snapshot'])['as_of'] if previous else None
        research_context = self.store.rows('SELECT task_id,scope,payload,created_at FROM analyses WHERE scope IN (' + ','.join('?' for _ in scopes) + ') ORDER BY created_at DESC LIMIT 8', scopes)
        packet = {'version': 1, 'scope': scope, 'scopes': scopes, 'instruments': instruments,
                  'documents': documents,
                  'facts': [dict(r, payload=json.loads(r['payload'])) for r in facts],
                  'prior_research_cutoff': previous_cutoff,
                  'changes_since_prior_research': {
                      'document_ids': [d['id'] for d in documents if not previous_cutoff or d['fetched_at'] > previous_cutoff],
                      'fact_ids': [f['id'] for f in facts if not previous_cutoff or (f['confirmed_at'] or f['created_at']) > previous_cutoff]},
                  'ds_context': [dict(r, payload=json.loads(r['payload'])) for r in research_context],
                  'source_status': sources,
                  'coverage': {'included_documents': len(documents),
                               'remaining_documents': len(available) - len(documents),
                               'cleaned_documents': len(all_documents) - len(available),
                               'note': '材料数量和正文长度有界，长文按段继续整理；未知发布时间不能视为今天新增。'}}
        # Stable across clicks; a newer document/fact/source state changes the version.
        packet['snapshot_id'] = digest({k: v for k, v in packet.items()
                                        if k not in {'prior_research_cutoff', 'changes_since_prior_research'}})
        packet['as_of'] = utcnow()
        return packet

    def queue(self, kind, scope, *, auto_extract=False):
        if kind == 'collect':
            payload = {'auto_extract': bool(auto_extract), 'scopes': self.store.scopes(scope)}
            return self.store.enqueue(kind, scope, payload, repeat=True)
        if kind == 'extract':
            packets = []
            for related in self.store.scopes(scope):
                try:
                    packets.append(self.packet(related, extraction=True))
                except MacroError as exc:
                    if str(exc) != '没有可处理的新正文；请先更新或导入材料。':
                        raise
            if not packets:
                raise MacroError('没有待整理的新材料。')
            payload = {'packets': packets}
        else:
            payload = self.packet(scope)
        return self.store.enqueue(kind, scope, payload)

    def run(self, task_id, cancel=None):
        cancel = cancel or Event()
        duration = self.settings.budget['run_timeout_seconds']
        self.store.recover()
        self.store.claim(task_id, duration + 15)
        deadline = time.monotonic() + duration

        def check():
            if cancel.is_set() or self.store.task(task_id)['state'] == 'cancel_requested':
                raise Cancelled('已取消；已取得的材料和请求记录保留。')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MacroError('任务达到运行时间上限，已有材料保留。')
            return remaining

        task = self.store.task(task_id)
        payload = json.loads(task['payload'])
        http = self.http_factory(self.store, self.settings, task_id, check)
        ds = self.ds_factory(self.settings, http)
        try:
            check()
            if task['kind'] == 'source-update':
                detail = self._update_sources(task, payload, ds, check)
            elif task['kind'] == 'collect':
                detail = self._collect(task, payload, http, ds, check)
                if payload['auto_extract']:
                    if not self.settings.deepseek['enabled']:
                        detail += '；DS未启用，未执行整理'
                    else:
                        packets = []
                        for scope in payload['scopes']:
                            try:
                                packets.append(self.packet(scope, extraction=True))
                            except MacroError as exc:
                                if str(exc) != '没有可处理的新正文；请先更新或导入材料。':
                                    raise
                        for packet in packets:
                            self._extract(task, packet, ds, check)
                        detail += f'；已整理{len(packets)}个范围'
            elif task['kind'] == 'extract':
                for packet in payload['packets']:
                    self._extract(task, packet, ds, check)
                detail = '整理完成；候选事实待核查，观点独立保存'
            else:
                self.store.progress(task_id, 'Codex 正在研究；网络重连可能需要较长时间')
                raw = self.codex_factory(self.settings, self.store, check).research(payload, task_id)
                result = validate_report(raw, payload)
                check()
                self.store.save_report(task_id, task['scope'], result, compact(payload))
                detail = '独立宏观报告已保存；请核对引用和不确定性'
            check()
            self.store.finish(task_id, 'completed', detail)
            with self.store.connect() as c:
                c.execute('UPDATE tasks SET payload=? WHERE id=?', (encoded(compact(payload)), task_id))
            return detail
        except Cancelled as exc:
            self.store.finish(task_id, 'cancelled', str(exc))
            return str(exc)
        except MacroError as exc:
            self.store.finish(task_id, 'failed', str(exc))
            raise
        except Exception as exc:
            # Do not serialize arbitrary exception messages that could contain headers or credentials.
            detail = f'任务发生本地错误（{type(exc).__name__}），材料与任务保留。'
            self.store.finish(task_id, 'failed', detail)
            raise MacroError(detail) from None

    def _extract(self, task, packet, ds, check):
        self.store.progress(task['id'], 'DS 正在整理：' + packet['scope'])
        raw = ds.extract(packet)
        try:
            result = validate_extraction(raw, packet)
            if task['kind'] == 'source-update':
                from .review import number_and_unit_in_quote
                for fact in result['facts']:
                    if fact['value'] or fact['unit']:
                        if not any(number_and_unit_in_quote(fact['value'], fact['unit'], citation['quote'])
                                   for citation in fact['citations']):
                            raise MacroError('结构化数值和单位缺少同段原文支持。')
        except MacroError as exc:
            # Preserve the final answer only, never private reasoning or authentication headers.
            quarantine = self.settings.data / 'quarantine' / task['id']
            quarantine.mkdir(parents=True, exist_ok=True)
            path = quarantine / (packet['snapshot_id'][:16] + '-' + utcnow().replace(':', '') + '.json')
            path.write_text(encoded({'scope': packet['scope'], 'snapshot_id': packet['snapshot_id'],
                                     'validation_error': str(exc), 'model_output': raw}), 'utf-8')
            raise
        check()
        self.store.save_extraction(task['id'], packet['scope'], result, packet=packet)
        # Queue only, never launch Codex automatically after a DS call.
        research = self.packet(packet['scope'])
        self.store.enqueue('research', packet['scope'], research)

    def _update_sources(self, task, payload, ds, check):
        from . import source_jobs
        from .disclosures import retrieve

        ident = task['id']
        findings = []
        for target in payload['targets']:
            check()
            scope = target['scope']
            self.store.progress(ident, f'{scope} · 采集与导入')
            spent = sum(json.loads(row['payload']).get('attempts', 0) for row in self.store.rows(
                "SELECT payload FROM source_updates WHERE task_id=? AND stage='collect'", (ident,)))
            try:
                result = source_jobs.collect(self, task, target, check, minutes=payload['minutes'],
                                             allowance=min(14, max(0, self.settings.budget['max_http_attempts_per_run'] - 9 - spent)))
                if not result['complete']:
                    findings.append(f'{scope} 有采集缺口')
            except MacroError as exc:
                findings.append(f'{scope} {exc}')
            self.store.progress(ident, f'{scope} · 公告正文')
            findings.extend(retrieve(self, task, scope, ds, check))

        if payload['auto_extract'] and not self.settings.deepseek['enabled']:
            findings.append('DS 未启用，材料待整理')
        elif payload['auto_extract']:
            blocked = set()
            targets = list(payload['targets'])
            for _batch in range(self.settings.budget['max_chat_calls_per_run']):
                count = self.store.rows("SELECT COUNT(*) AS n FROM requests WHERE task_id=? AND purpose='chat'",
                                        (ident,))[0]['n']
                if count >= self.settings.budget['max_chat_calls_per_run']:
                    break
                progressed = False
                for _ in range(len(targets)):
                    target = targets.pop(0)
                    targets.append(target)
                    scope = target['scope']
                    if scope in blocked:
                        continue
                    check()
                    try:
                        packet = self.packet(scope, extraction=True)
                    except MacroError as exc:
                        if str(exc) != '没有可处理的新正文；请先更新或导入材料。':
                            raise
                        continue
                    for attempt in range(2):
                        quarantined = self.settings.data / 'quarantine' / ident
                        prefix = packet['snapshot_id'][:16] + '-*.json'
                        before_quarantine = set(quarantined.glob(prefix)) if quarantined.is_dir() else set()
                        try:
                            self._extract(task, packet, ds, check)
                            break
                        except MacroError as exc:
                            after_quarantine = set(quarantined.glob(prefix)) if quarantined.is_dir() else set()
                            can_retry = (attempt == 0 and count + 1 < self.settings.budget['max_chat_calls_per_run']
                                         and bool(after_quarantine - before_quarantine))
                            if can_retry:
                                packet = {**packet, 'validation_feedback': str(exc)}
                                continue
                            blocked.add(scope)
                            findings.append(f'{scope} {exc}')
                            break
                    progressed = True
                    break
                if not progressed:
                    break
        for target in payload['targets']:
            scope = target['scope']
            remaining = self.store.rows('''SELECT COUNT(*) AS n FROM documents d
                JOIN document_links l ON l.document_id=d.id
                LEFT JOIN processed_documents p ON p.document_id=d.id AND p.scope=l.scope
                WHERE l.scope=? AND LENGTH(d.body)>COALESCE(p.processed_chars,0)''', (scope,))[0]['n']
            batches = self.store.rows('SELECT payload FROM extraction_batches WHERE task_id=? AND scope=?', (ident, scope))
            segments = [segment for batch in batches for segment in json.loads(batch['payload'])['segments']]
            unreferenced = [segment for segment in segments if segment.get('review_state') == '无引用，内容待核查']
            source_jobs.save_stage(self.store, ident, scope, 'coverage',
                                   {'remaining_documents': remaining, 'segments_examined': len(segments),
                                    'unreferenced_segments': unreferenced, 'review': '内容覆盖及事实待核查'})
            if remaining:
                findings.append(f'{scope} 剩余 {remaining} 份待整理')
            source_jobs.save_stage(self.store, ident, scope, 'run_summary',
                                   {'status': 'partial' if any(item.startswith(scope) for item in findings) else 'complete',
                                    'review_pending': True})
        return '资料更新结束' + (' · ' + '；'.join(findings) if findings else '，请查看候选及核查状态')

    def _collect(self, task, payload, http, ds, check):
        scopes = payload['scopes']
        sources = self.store.rows('SELECT * FROM sources WHERE enabled=1 AND scope IN (' + ','.join('?' for _ in scopes) + ') ORDER BY id', scopes)
        if not sources:
            raise MacroError('当前范围没有来源；请先添加网页地址或 DS 搜索词。')
        success, cached, failed = 0, 0, []
        for source in sources:
            check()
            self.store.progress(task['id'], '正在更新：' + source['label'])
            if source['success_at']:
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(source['success_at'])).total_seconds()
                if age < self.settings.budget['source_cache_hours'] * 3600:
                    cached += 1
                    continue
            try:
                if source['kind'] == 'search':
                    results = ds.search(source['target'], source['scope'])
                    count, incomplete = 0, 0
                    for item in results:
                        check()
                        url = web_url(item.get('url', ''))
                        title = item.get('title') or source['label']
                        body, coverage = item.get('content'), 'full'
                        if not body:
                            try:
                                page = ds.fetch(url, source['scope'])
                                body = page['content']
                                title = page.get('title') or title
                            except MacroError:
                                # Stop on budget exhaustion/auth failures instead of silently doing more work.
                                raise
                        raw_date = item.get('date')
                        published_at = None
                        if raw_date:
                            try:
                                published_at = timestamp(raw_date)
                            except MacroError:
                                published_at = None
                        self.store.add_document(source['scope'], title, url, body, published_at, coverage)
                        count += 1
                    detail = f'检索返回{len(results)}项，保存{count}份正文；不代表完整覆盖'
                else:
                    response = http.request(source['target'], scope=source['scope'], purpose='fetch')
                    count = self._save_public(source, response)
                    detail = f'保存{count}份材料；页面发布时间未知时留空'
                check()
                self.store.source_status(source['id'], '成功' if count else '无结果', detail, success=True)
                success += 1
            except Cancelled:
                self.store.source_status(source['id'], '取消', '更新未完成')
                raise
            except MacroError as exc:
                self.store.source_status(source['id'], '失败', str(exc))
                failed.append(source['label'])
        if failed:
            raise MacroError(f'部分更新未完成：{len(failed)}个来源失败；{success}个成功、{cached}个复用缓存。请查看来源状态后重试。')
        return f'更新完成：{success}个来源成功，{cached}个复用缓存（不是重新核查）'

    def _save_public(self, source, response):
        raw = response['body']
        content_type = response['content_type']
        if 'xml' in content_type or raw.lstrip().startswith('<?xml'):
            try:
                root = ET.fromstring(raw)
            except ET.ParseError:
                raise MacroError('RSS/Atom 无法解析。') from None
            items = root.findall('.//item') + root.findall('.//{http://www.w3.org/2005/Atom}entry')
            if not items:
                raise MacroError('XML 中没有可识别的 RSS/Atom 条目。')
            from urllib.parse import urljoin

            count = 0
            last_error = None
            for item in items[:8]:
                def field(name):
                    return item.findtext(name) or item.findtext('{http://www.w3.org/2005/Atom}' + name) or ''
                title = field('title') or source['label']
                link = field('link')
                if not link:
                    atom_link = item.find('{http://www.w3.org/2005/Atom}link')
                    link = atom_link.attrib.get('href', '') if atom_link is not None else ''
                body = field('description') or field('summary') or field('content')
                if not body or not link:
                    continue
                link = urljoin(source['target'], link.strip())
                published = field('pubDate') or field('published') or field('updated')
                parsed = None
                if published:
                    try:
                        parsed = timestamp(published)
                    except MacroError:
                        try:
                            date = parsedate_to_datetime(published)
                            parsed = timestamp(date.isoformat()) if date.tzinfo else None
                        except (ValueError, TypeError):
                            pass
                _, body = html_body(body)
                if not body.strip():
                    continue
                try:
                    self.store.add_document(source['scope'], title, link, body, parsed, 'snippet')
                    count += 1
                except MacroError as exc:
                    last_error = exc
            if not count and last_error is not None:
                raise last_error
            return count
        if content_type == 'text/html':
            title, body = html_body(raw)
        else:
            title, body = source['label'], raw
        self.store.add_document(source['scope'], title or source['label'], source['target'], body, coverage='full')
        return 1


def report_text(row):
    result, packet = json.loads(row['payload']), json.loads(row['snapshot'])
    from datetime import timedelta
    def local(value):
        if not value:
            return '未知'
        return datetime.fromisoformat(value).astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S +08:00')
    lines = [result['title'], '', '生成时间：' + local(row['created_at']),
             '材料截止：' + local(packet['as_of']), '资料版本：' + packet['snapshot_id'][:12], '', result['summary'], '']
    for item in result['findings']:
        lines += ['• ' + item['statement'], '  来源：' + ', '.join(item['source_ids']), '']
    lines += ['待核实与限制：'] + ['• ' + item for item in result['uncertainties']]
    lines += ['', '来源清单：']
    for doc in packet['documents']:
        lines += [doc['id'] + ' ' + doc['title'], doc['url'],
                  '发布时间：' + local(doc['published_at']) + '；获取时间：' + local(doc['fetched_at'])]
    return '\n'.join(lines)
