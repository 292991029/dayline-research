"""Local checks for the evidence used to confirm a candidate fact."""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from .core import MacroError, evidence


DISCLOSURE_DOMAINS = ('sse.com.cn', 'szse.cn', 'bse.cn', 'cninfo.com.cn')
PUBLIC_DOMAINS = ('gov.cn', 'federalreserve.gov', 'bls.gov', 'bea.gov', 'eia.gov', 'europa.eu')
DIGIT_FORMS = str.maketrans('０１２３４５６７８９．，％＋－−', '0123456789.,%+--')
NUMBER = re.compile(r'(?<![0-9A-Za-z.+\-])(?<![0-9],)[-+]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?![0-9.,])')


def source_hint(url):
    """Recognize channels by host. Authorship and relevance require review."""
    host = urlsplit(url).hostname or ''
    for domains, hint in ((DISCLOSURE_DOMAINS, '交易所或披露平台域名'),
                          (PUBLIC_DOMAINS, '政府或公共机构域名')):
        if any(host == domain or host.endswith('.' + domain) for domain in domains):
            return hint
    return '发布渠道需核实'


def number_and_unit_in_quote(value, unit, quote):
    """Compare complete number tokens in the original unit without conversion."""
    try:
        expected = Decimal(value)
    except (InvalidOperation, TypeError):
        return False
    unit = unit.translate(DIGIT_FORMS).strip().casefold()
    if not expected.is_finite() or not unit:
        return False
    quote = quote.translate(DIGIT_FORMS).casefold()
    for match in NUMBER.finditer(quote):
        if Decimal(match.group().replace(',', '')) != expected:
            continue
        suffix = quote[match.end():].lstrip()
        if not suffix.startswith(unit):
            continue
        tail = suffix[len(unit):]
        if unit[-1].isascii() and unit[-1].isalnum() and re.match(r'[a-z0-9]', tail):
            continue
        if unit in {'千', '万', '亿'} and re.match(r'\s*[元股吨人家台份套]', tail):
            continue
        return True
    return False


def load_fact_review(conn, row):
    fact = json.loads(row['payload'])
    documents, references = {}, []
    for citation in fact['citations']:
        ident, quote = citation['source_id'], citation['quote']
        document = conn.execute('SELECT * FROM documents WHERE id=?', (ident,)).fetchone()
        if not document:
            continue
        documents[ident] = document
        body = document['body'] or ''
        offset = body.find(quote)
        context = body[max(0, offset - 240):offset + len(quote) + 240] if offset >= 0 else ''
        references.append({key: document[key] for key in ('id', 'title', 'url', 'coverage', 'published_at', 'fetched_at')}
                          | {'quote': quote, 'context': context, 'hint': source_hint(document['url'])})

    blocker = ''
    if any(document['coverage'] == 'snippet' for document in documents.values()):
        blocker = '摘要或采集线索不能确认为事实。请打开发布方原文，获取或导入原始正文后再整理。'
    elif any(not document['body'] for document in documents.values()):
        blocker = '本地原文已缺失。请重新获取或导入原始正文后再核对。'
    else:
        try:
            evidence(fact['citations'], documents)
        except MacroError as exc:
            blocker = str(exc)
    structured = row['kind'] in {'state', 'series'} or bool(fact['value'] or fact['unit'])
    matched = structured and any(number_and_unit_in_quote(fact['value'], fact['unit'], item['quote']) for item in references)
    if structured and not matched and not blocker:
        blocker = '数值和单位没有在同一段原文摘录中对应上。请核对小数点、正负号及单位，必要时导入含单位的原文后再整理。'
    return {'fact': fact, 'references': references, 'blocker': blocker,
            'structured': structured, 'number_match': matched}
