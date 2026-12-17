"""Retrieve company disclosures from bounded public HTTPS requests."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

from .core import Cancelled, MacroError, digest, encoded, web_url
from .source_jobs import get_stage, process, save_stage


HOSTS = {'www.cninfo.com.cn', 'static.cninfo.com.cn', 'www.sse.com.cn',
         'static.sse.com.cn', 'www.szse.cn', 'disc.static.szse.cn',
         'www.moutaichina.com'}
PDF_LIMIT = 20 * 1024 * 1024
CHINESE_DIGITS = str.maketrans('〇○零一二三四五六七八九', '000123456789')


def request(service, task, scope, url, check):
    limits = service.settings.budget
    for _ in range(3):
        check()
        parts = urlsplit(web_url(url))
        if parts.scheme != 'https' or parts.hostname not in HOSTS or parts.port not in (443, None):
            raise MacroError('附件地址不在已支持的公开披露来源。')
        used = service.store.rows("""SELECT COUNT(*) n FROM requests WHERE task_id=?
            AND purpose IN ('disclosure','search','fetch')""", (task,))[0]['n']
        if used >= 6:
            raise MacroError('本轮公告正文回查额度已用尽。')
        request_id = service.store.reserve_request(task, 'public', 'disclosure', scope, limits)
        started = time.monotonic()
        state = 'network-error'
        conn = None
        try:
            # Pin the checked address for this request and still verify TLS for the hostname.
            addresses = socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)
            ips = [addr[4][0] for addr in addresses if ipaddress.ip_address(addr[4][0]).is_global]
            if not ips:
                raise MacroError('披露来源未解析到公开地址。')
            timeout = min(10, check())
            conn = http.client.HTTPSConnection(parts.hostname, timeout=timeout,
                                                context=ssl.create_default_context())

            def connect_pinned(address, t, origin):
                last_error = None
                for ip in dict.fromkeys(ips):
                    try:
                        return socket.create_connection((ip, 443), t, origin)
                    except OSError as exc:
                        last_error = exc
                raise last_error or OSError('无法连接到已核验地址')

            conn._create_connection = connect_pinned
            target = parts.path + ('?' + parts.query if parts.query else '')
            conn.request('GET', target, headers={'User-Agent': 'DaylineResearch/1.0', 'Accept-Encoding': 'identity'})
            response = conn.getresponse()
            state = f'http-{response.status}'
            if response.status in {301, 302, 303, 307, 308} and response.getheader('Location'):
                url = urljoin(url, response.getheader('Location'))
                continue
            if response.status != 200:
                raise MacroError(f'披露来源返回 HTTP {response.status}。')
            length = response.getheader('Content-Length')
            if length and int(length) > PDF_LIMIT:
                raise MacroError('披露文件超过20 MB。')
            chunks, size = [], 0
            while True:
                check()
                chunk = response.read1(64 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > PDF_LIMIT:
                    raise MacroError('披露文件超过20 MB。')
                chunks.append(chunk)
            state = 'success'
            return url, b''.join(chunks)
        except (OSError, http.client.HTTPException, ValueError):
            raise MacroError('披露来源连接失败、超时或响应异常。') from None
        finally:
            if conn is not None:
                conn.close()
            service.store.end_request(request_id, state, time.monotonic() - started)
    raise MacroError('披露链接跳转次数超过上限。')


def original_attachment(url):
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    ident = query.get('announcementId', [''])[0]
    day = query.get('announcementTime', [''])[0][:10]
    if parts.hostname == 'www.cninfo.com.cn' and re.fullmatch(r'\d+', ident) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
        return f'https://static.cninfo.com.cn/finalpage/{day}/{ident}.PDF'
    return url.replace('http://', 'https://', 1)


def save_pdf(service, scope, notice, url, raw, check):
    if not raw.startswith(b'%PDF-'):
        raise MacroError('响应未包含PDF正文，可能为预览、目录或访问提示。')
    file_hash = hashlib.sha256(raw).hexdigest()
    folder = service.store.root / 'disclosures'
    folder.mkdir(exist_ok=True)
    file = folder / (file_hash + '.pdf')
    if not file.exists():
        tmp = file.with_suffix('.tmp')
        tmp.write_bytes(raw)
        tmp.replace(file)
    started = time.monotonic()

    def pdf_check():
        check()
        if time.monotonic() - started >= 30:
            raise MacroError('PDF 提取超时，原件已保存。')

    worker = service.settings.project / 'tools/pdf_text.py'
    code, stdout, _ = process([sys.executable, '-B', '-X', 'utf8', worker, file], pdf_check)
    if code:
        raise MacroError(f'PDF 提取未完成（状态 {code}），原件已保存。')
    try:
        parsed = json.loads(stdout)
        body = parsed['body']
    except (ValueError, KeyError, TypeError):
        raise MacroError('PDF 提取输出格式异常，原件已保存。') from None
    sec_id = scope.removeprefix('security:')
    instrument = next((item for item in service.store.instruments() if item['id'] == sec_id), None)
    if instrument is None:
        raise MacroError('未找到对应证券记录，原件已保存。')
    issuer = {'贵州茅台': '贵州茅台酒股份有限公司', '宁德时代': '宁德时代新能源科技股份有限公司',
              '招商银行': '招商银行股份有限公司'}.get(instrument['name'])

    def normalized(value):
        value = re.sub(r'([〇○零一二三四五六七八九]{4})年',
                       lambda match: match[1].translate(CHINESE_DIGITS) + '年', value)
        value = re.sub(r'[\W_]+', '', value)
        value = re.sub(r'(\d{4}年)([一二三四])季度', r'\1第\2季度', value)
        return value.replace(issuer, instrument['name']) if issuer else value
    title = notice['title'].removeprefix('[AKShare] ')
    front = normalized(body[:3500])
    short_name = normalized(instrument['name'])
    issuer_matched = (
        sec_id[-6:] in front
        or (bool(short_name) and short_name in front)
        or bool(issuer and normalized(issuer) in front)
    )
    if not issuer_matched or normalized(title) not in front:
        raise MacroError('PDF 的证券代码或公告标题未匹配，原件已保存待核查。')
    ident = digest({'url': web_url(url), 'body': digest(body), 'published_at': None})[:32]
    metadata = {'kind': 'disclosure_pdf', 'index_document': notice['id'], 'file': file.name,
                'sha256': file_hash, 'pages': parsed['pages'], 'extractor': parsed['extractor'],
                'truncated': parsed['truncated'], 'source_time_raw': parse_qs(urlsplit(notice['url']).query)
                .get('announcementTime', [None])[0], 'time_precision': 'unverified'}
    with service.store.connect() as conn:
        service.store.insert_document(conn, scope, ident, title, web_url(url), body, digest(body),
                                      None, 'snippet' if parsed['truncated'] else 'manual')
        conn.execute('INSERT OR IGNORE INTO source_materials VALUES (?,?,?)',
                     (ident, digest([scope, notice['url']]), encoded(metadata)))
        conn.execute('UPDATE documents SET protected=1 WHERE id=?', (ident,))
    return ident


def retrieve(service, task, scope, ds, check):
    ident = task['id']
    rows = service.store.rows("""SELECT d.* FROM documents d JOIN document_links l ON d.id=l.document_id
        JOIN source_materials m ON d.id=m.document_id WHERE l.scope=?
        AND json_extract(m.payload,'$.kind') IN ('disclosure_link','disclosure_index')
        ORDER BY d.fetched_at DESC LIMIT 200""", (scope,))
    failures = []
    pending = []
    for notice in rows:
        if not service.store.rows("SELECT 1 FROM source_materials WHERE json_extract(payload,'$.index_document')=?",
                                  (notice['id'],)):
            pending.append(notice)
    def priority(item):
        title = item['title']
        previous = service.store.rows('SELECT COUNT(*) n FROM source_updates WHERE scope=? AND stage=?',
                                      (scope, 'pdf:' + item['id']))[0]['n']
        category = (0 if re.search(r'业绩说明会|第?[一二三四]季度报告|半年报|年报|权益分派实施|业绩预告|更正', title)
                    else 2 if re.search(r'H股公告|翌日披露报表', title) else 1)
        return previous * 3 + category

    pending.sort(key=priority)
    for notice in pending[:2]:
        stage = 'pdf:' + notice['id']
        prior = get_stage(service.store, ident, scope, stage)
        if prior:
            if prior.get('status') == 'pending':
                failures.append(f"{scope} 公告待补原文（{prior.get('detail', '请核对原始材料')}）")
            continue
        try:
            doc = retrieve_notice(service, ident, scope, notice, ds, check,
                                  allow_search=json.loads(task['payload']).get('auto_extract', False))
            save_stage(service.store, ident, scope, stage, {'status': 'received', 'document_id': doc})
        except Cancelled:
            raise
        except MacroError as exc:
            detail = str(exc)
            save_stage(service.store, ident, scope, stage, {'status': 'pending', 'detail': detail})
            failures.append(f'{scope} 公告待补原文（{detail}）')
    if len(pending) > 2:
        failures.append(f'{scope} 本轮尚有 {len(pending)-2} 份公告待取正文')
    return failures


def retrieve_notice(service, task, scope, notice, ds, check, *, allow_search):
    original = original_attachment(notice['url'])
    try:
        url, raw = request(service, task, scope, original, check)
        return save_pdf(service, scope, notice, url, raw, check)
    except MacroError as first:
        if not allow_search or not service.settings.deepseek['enabled']:
            raise
        count = service.store.rows("""SELECT COUNT(*) n FROM requests WHERE task_id=?
            AND purpose IN ('disclosure','search','fetch')""", (task,))[0]['n']
        if count >= 5:
            raise
        title = notice['title'].removeprefix('[AKShare] ')[:70]
        try:
            hits = ds.search(f'"{title}" "{scope[-6:]}" filetype:pdf', scope)
        except MacroError:
            raise first from None
        for hit in hits:
            candidate = hit.get('url') or ''
            parts = urlsplit(candidate)
            if parts.hostname in HOSTS and parts.path.lower().endswith('.pdf') and candidate != original:
                url, raw = request(service, task, scope, candidate, check)
                return save_pdf(service, scope, notice, url, raw, check)
        raise first from None
