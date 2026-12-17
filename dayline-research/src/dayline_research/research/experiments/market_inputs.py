"""Read verified research inputs from disk without updating any data source."""
from dataclasses import dataclass
from datetime import date, datetime
import csv
import io
import json
import os
from pathlib import Path
import re

from dayline_research.adapters.tdx_daily import URL_TEMPLATE
from dayline_research.desktop import freshness
from dayline_research.research import data

from . import market_calendar
from .contracts import inside, sha_bytes

CACHE = 'var/desktop/source-downloads/packages'
MANUAL_RECEIPT = 'var/desktop/source-downloads/manual-backfill-20261130.json'
INPUT_ENV = 'DAYLINE_RESEARCH_MARKET_INPUTS'
PROJECT_INPUTS = 'var/research/market-inputs.json'
REVIEWED_BOOTSTRAP = '文档/20261212训练与对照/行情/补包输入.json'
IDENTIFIER = re.compile(r'(?:sh|sz)\.[0-9]{6}', flags=re.ASCII)

# Exact, independently reviewed records from the previous final report. Its
# prose columns are not a generic event feed and must never authorize new dates.
REVIEWED_REPORT = '2930e0caf525fd53ade1d4d7b862e2f9df31f9ce5647ac2cae37bb6d4f034460'
REVIEWED_EVENTS = {
    ('sz.002717', 'suspended', '2026-10-13', '2026-12-11'),
    ('sz.002731', 'delisted', '2026-11-13', ''),
}


@dataclass(frozen=True)
class Package:
    session: date
    path: Path
    raw: bytes
    sha256: str
    receipt: Path
    receipt_raw: bytes

    @property
    def url(self):
        return URL_TEMPLATE.format(day=f'{self.session:%Y%m%d}')


def known_time(value):
    if not isinstance(value, str):
        raise ValueError('取收时间必须是带时区的时间')
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError('补充证据取收时间缺少时区')
    return instant


def verified_file(path, hexdigest, size=None):
    raw = data.read_stable(path)
    if sha_bytes(raw) != hexdigest or (size is not None and len(raw) != size):
        raise ValueError(f'补充证据文件摘要或字节数不符：{path}')
    return raw


def cache_inputs(project, captured, completed):
    """Require a per-package receipt or the existing dated manual batch receipt."""
    manual_path = project / MANUAL_RECEIPT
    manual_raw = data.read_stable(manual_path) if manual_path.is_file() else None
    manual = json.loads(manual_raw) if manual_raw else {}
    verified_batch = {}
    if manual and known_time(manual['checked_at']) <= captured:
        verified_batch = {row['session']: row for row in manual['sessions']}
    unverified = []
    packages = {}
    for path in sorted((project / CACHE).glob('????????.zip')):
        if not path.stem.isascii() or not path.stem.isdigit():
            continue
        session = date.fromisoformat(path.stem)
        if session > completed:
            continue
        if not market_calendar.is_session(session):
            raise ValueError(f'{session} 缓存单日包不在交易日历内')
        receipt = path.with_suffix('.json')
        if receipt.is_file():
            receipt_raw = data.read_stable(receipt)
            meta = json.loads(receipt_raw)
            url = URL_TEMPLATE.format(day=path.stem)
            if meta['session'] != session.isoformat() or meta['url'] != url:
                raise ValueError(f'{session} 盘后包与现有缓存凭证不符')
            clocks = [known_time(meta[field]) for field in
                      ('received', 'received_at', 'available_at', 'checked_at') if field in meta]
            if clocks and min(clocks) < datetime.combine(session, freshness.READY_AT, freshness.TZ):
                raise ValueError(f'{session} 盘后包取收早于收盘就绪时间')
            if clocks and max(clocks) > captured:
                unverified.append(session.isoformat())
                continue
        else:
            meta = verified_batch.get(session.isoformat())
            if meta is None:
                unverified.append(session.isoformat())
                continue
            receipt, receipt_raw = manual_path, manual_raw
        raw = verified_file(path, meta['sha256'], meta['bytes'])
        packages[session] = Package(session, path, raw, meta['sha256'], receipt, receipt_raw)
    return packages, unverified


def verify_security_event(raw, row):
    """Bind the claimed symbol, effective dates, state and receipt clock to one source record."""
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    fields = reader.fieldnames or []
    if not fields or len(set(fields)) != len(fields):
        raise ValueError('证券证据缺少唯一字段名')
    code = row['code']
    target = (code, row['state'], row['effective_from'], row['effective_through'] or '')
    if sha_bytes(raw) == REVIEWED_REPORT:
        matched = [r for r in reader if r['code'] == code]
        if (target not in REVIEWED_EVENTS or len(matched) != 1 or matched[0]['可独立核实'] != '是'
                or known_time(matched[0]['最后保留的来源取收时间']) != known_time(row['known_at'])):
            raise ValueError(f'{code} 与已核验报告的日期、状态或取收记录不符')
        return
    keys = ('code', 'state', 'effective_from', 'effective_through')
    if not set((*keys, 'known_at')).issubset(fields):
        raise ValueError(f'{code} 缺少逐股状态和取收证据字段')
    matched = [r for r in reader if tuple(r[k] for k in keys) == target]
    if (len(matched) != 1 or None in matched[0]
            or known_time(matched[0]['known_at']) != known_time(row['known_at'])):
        raise ValueError(f'{code} 未找到唯一匹配的证券状态、日期和取收记录')


def local_inputs(project, captured, completed):
    """Use a local override or the reviewed workspace receipt when available."""
    configured = os.environ.get(INPUT_ENV)
    workspace = project.parent
    if configured is not None:
        descriptor = inside(workspace, configured)
    else:
        descriptor = project / PROJECT_INPUTS
        if not descriptor.is_file():
            descriptor = workspace / REVIEWED_BOOTSTRAP
        if not descriptor.is_file():
            return {}, [], []
        descriptor = inside(workspace, descriptor)
    descriptor_raw = data.read_stable(descriptor)
    value = json.loads(descriptor_raw)
    if (value.get('schema_version') != 1 or not isinstance(value.get('packages'), list)
            or not isinstance(value.get('security_events'), list)):
        raise ValueError('本地补包输入清单格式无效')
    packages, seen = {}, set()
    for row in value['packages']:
        session = date.fromisoformat(row['session'])
        if session in seen:
            raise ValueError(f'{session} 本地补包清单重复')
        seen.add(session)
        known = known_time(row['available_at'])
        if known < datetime.combine(session, freshness.READY_AT, freshness.TZ):
            raise ValueError(f'{session} 本地补包首次取收早于收盘就绪时间')
        if session > completed or known > captured:
            continue
        if not market_calendar.is_session(session):
            raise ValueError(f'{session} 本地补包不在交易日历内')
        path = inside(workspace, row['path'])
        receipt = inside(workspace, row['receipt'])
        receipt_raw = verified_file(receipt, row['receipt_sha256'])
        meta = json.loads(receipt_raw)
        if (meta['hash'].lower() != row['sha256'] or meta['bytes'] != row['bytes']
                or meta['url'] != URL_TEMPLATE.format(day=f'{session:%Y%m%d}')
                or meta['http_status'] != 200 or known_time(meta['received']) != known):
            raise ValueError(f'{session} 本地补包的声明与原始下载凭据不符')
        raw = verified_file(path, row['sha256'], row['bytes'])
        packages[session] = Package(session, path, raw, row['sha256'], receipt, receipt_raw)
    events, receipts = [], {descriptor: descriptor_raw}
    for row in value['security_events']:
        code, state = row['code'], row['state']
        first = date.fromisoformat(row['effective_from'])
        through = date.fromisoformat(row['effective_through']) if row['effective_through'] else None
        known = known_time(row['known_at'])
        if (not IDENTIFIER.fullmatch(code) or state not in ('suspended', 'delisted')
                or (state == 'suspended' and through is None) or (through and first > through)):
            raise ValueError('证券停牌或退市证据定义无效')
        if first > completed or known > captured:
            continue
        if state == 'suspended' and through > known.astimezone(freshness.TZ).date():
            raise ValueError(f'{code} 的停牌证据包含取收后尚未核实的日期')
        path = inside(workspace, row['path'])
        if path not in receipts:
            receipts[path] = verified_file(path, row['sha256'])
        elif sha_bytes(receipts[path]) != row['sha256']:
            raise ValueError(f'{code} 的停牌或退市证据摘要冲突')
        verify_security_event(receipts[path], row)
        events.append(dict(code=code, state=state, first=first, through=through,
                           known_at=row['known_at'], evidence_sha256=row['sha256']))
    return packages, events, list(receipts.items())
