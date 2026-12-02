"""Pure data contracts and source-bound model validation."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit, urlunsplit


class MacroError(Exception):
    """A user-facing, credential-free diagnostic."""


class Cancelled(MacroError):
    pass


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


def timestamp(value, *, optional=False):
    if value is None or value == '':
        if optional:
            return None
        raise MacroError('缺少日期；请使用带时区的 ISO 时间。')
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat(timespec='seconds')
    except (ValueError, TypeError):
        raise MacroError('日期需包含时间和时区，例如 2026-11-03T16:00:00+08:00。') from None


def web_url(value):
    try:
        parts = urlsplit(value.strip())
        if (parts.scheme not in {'https', 'http'} or not parts.hostname
                or parts.username or parts.password or len(value) > 8192):
            raise ValueError()
        _ = parts.port
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or '/', parts.query, ''))
    except (ValueError, AttributeError):
        raise MacroError('请输入无账号密码的 HTTP/HTTPS 来源地址。') from None


def text(value, label, limit=4000, *, empty=False):
    if not isinstance(value, str) or (not value.strip() and not empty) or len(value) > limit:
        raise MacroError(f'{label}缺失或超过长度限制。')
    return value.strip()


def validate_scope(value):
    if value == 'global' or re.fullmatch(r'(security|industry):[A-Za-z0-9_.:-]{1,100}', value):
        return value
    raise MacroError('资料范围无效。')


def evidence(citations, documents):
    if not isinstance(citations, list) or not 1 <= len(citations) <= 12:
        raise MacroError('每项事实或观点必须有来源引用。')
    for item in citations:
        if not isinstance(item, dict) or set(item) != {'source_id', 'quote'}:
            raise MacroError('来源引用格式不正确。')
        ident = text(item.get('source_id'), '来源编号', 100)
        quote = text(item.get('quote'), '证据摘录', 1500)
        if ident not in documents:
            raise MacroError('模型引用了本次材料之外的来源。')
        body = documents[ident]['body'] or ''
        normalize = lambda s: re.sub(r'\s+', '', s)
        if len(normalize(quote)) < 6 or normalize(quote) not in normalize(body):
            raise MacroError('证据摘录不在本次来源正文中，不能入库。')


EXTRACTION_EXAMPLE = {
    'facts': [{'kind': 'event', 'key': 'policy-example', 'title': '政策进展',
               'statement': '材料明确表述的事实', 'value': '', 'unit': '',
               'effective_at': None,
               'citations': [{'source_id': '材料编号', 'quote': '必须逐字摘录材料'}]}],
    'analysis': [{'statement': '影响推断及条件，不作为已确认事实',
                  'citations': [{'source_id': '材料编号', 'quote': '必须逐字摘录材料'}]}],
    'questions': ['尚需核实的问题'],
}


def validate_extraction(value, packet):
    if not isinstance(value, dict) or set(value) != {'facts', 'analysis', 'questions'}:
        raise MacroError('DS 返回需含 facts、analysis、questions 三个字段。')
    docs = {d['id']: d for d in packet['documents']}
    for key, maximum in [('facts', 30), ('analysis', 15), ('questions', 20)]:
        if not isinstance(value[key], list) or len(value[key]) > maximum:
            raise MacroError(f'{key} 格式或数量无效。')
    for fact in value['facts']:
        required = {'kind', 'key', 'title', 'statement', 'value', 'unit', 'effective_at', 'citations'}
        if not isinstance(fact, dict) or set(fact) != required:
            raise MacroError('候选事实字段不完整。')
        if fact['kind'] not in {'event', 'state', 'series'}:
            raise MacroError('事实类型无效。')
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', str(fact['key'])):
            raise MacroError('指标或事件键无效。')
        text(fact['title'], '标题', 200)
        text(fact['statement'], '事实内容')
        text(fact['value'], '数值', 100, empty=True)
        text(fact['unit'], '单位', 100, empty=True)
        timestamp(fact['effective_at'], optional=True)
        if fact['kind'] != 'event':
            try:
                if not Decimal(fact['value']).is_finite() or not fact['unit'] or not fact['effective_at']:
                    raise InvalidOperation()
            except (InvalidOperation, ValueError):
                raise MacroError('数值指标必须有有限数值、单位和生效/报价时间。') from None
        evidence(fact['citations'], docs)
    for item in value['analysis']:
        if not isinstance(item, dict) or set(item) != {'statement', 'citations'}:
            raise MacroError('影响分析格式无效。')
        text(item['statement'], '影响分析')
        evidence(item['citations'], docs)
    for item in value['questions']:
        text(item, '待核实问题', 1000)
    return value


REPORT_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'title': {'type': 'string'}, 'summary': {'type': 'string'},
        'findings': {'type': 'array', 'items': {
            'type': 'object', 'additionalProperties': False,
            'properties': {'statement': {'type': 'string'},
                           'source_ids': {'type': 'array', 'items': {'type': 'string'}}},
            'required': ['statement', 'source_ids']}},
        'uncertainties': {'type': 'array', 'items': {'type': 'string'}},
    }, 'required': ['title', 'summary', 'findings', 'uncertainties'],
}


def validate_report(value, packet):
    if not isinstance(value, dict) or set(value) != set(REPORT_SCHEMA['required']):
        raise MacroError('Codex 报告格式不完整。')
    text(value['title'], '报告标题', 200)
    text(value['summary'], '报告摘要', 12000)
    docs = {d['id'] for d in packet['documents']}
    if not isinstance(value['findings'], list) or len(value['findings']) > 40:
        raise MacroError('报告结论数量无效。')
    for item in value['findings']:
        if not isinstance(item, dict) or set(item) != {'statement', 'source_ids'}:
            raise MacroError('报告结论格式无效。')
        text(item['statement'], '研究结论', 8000)
        ids = item['source_ids']
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in docs for i in ids):
            raise MacroError('研究结论缺少有效的材料来源编号。')
    if not isinstance(value['uncertainties'], list) or len(value['uncertainties']) > 40:
        raise MacroError('报告待核实项格式无效。')
    for item in value['uncertainties']:
        text(item, '研究不确定性', 4000)
    return value
