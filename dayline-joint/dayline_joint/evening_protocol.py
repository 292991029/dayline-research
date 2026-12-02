
"""Frozen H20 evening research protocol and sourced session dates."""
from collections import Counter
from datetime import date, datetime, time
import hashlib
import json

from .store import CHINA, SECURITY, clock, digest

ID = 'joint_event_v2_evening'
MODEL = 'alpha_h20_v1_20261110'
VERSION = 'evening-1'
NUMERIC_START = time(15, 45)
EVIDENCE_END = time(22)
SAVE_END = time(22, 15)

FIXED = dict(model=MODEL, benchmark='sh.510300', horizon=20, batch_sessions=20,
             event_sessions=20, event_threshold='-0.20', top_n=10, min_group=50,
             capacity_window=20, capacity_fraction=.01, initial_cash=1000000,
             slots=10, maximum_holding_sessions=30, opening_slippage_stress=3,
             control_salt='20261113',
             fees=dict(commission=.0003, minimum_commission=5,
                       stock_transfer_fee=.00001, slippage=.0005))


def boundary(session, at):
    return datetime.combine(date.fromisoformat(session), at, CHINA)


def calendar_contract(body):
    sessions = body['sessions']
    source = body['source']
    if not isinstance(source, str) or not source.strip() or not isinstance(sessions, list):
        raise ValueError('交易日历需要可核查来源及日期列表')
    if not sessions or sessions != sorted(set(sessions)) or any(
            date.fromisoformat(day).isoformat() != day for day in sessions):
        raise ValueError('交易日历须为不重复、升序的ISO日期')
    return {'source': source, 'sessions': sessions}


def model_contract(tech):
    root = tech / 'var/research/alpha_formal'
    registry = json.loads((root / 'registry.json').read_bytes())
    if registry['active'] != MODEL:
        raise ValueError('夜间协议要求已采用的指定H20版本')
    release = root / 'releases' / MODEL

    def sha(name):
        return hashlib.sha256((release / name).read_bytes()).hexdigest()

    manifest = json.loads((release / 'manifest.json').read_bytes())
    manifest_sha = sha('manifest.json')
    if manifest['version'] != MODEL or manifest_sha != registry['manifest_sha256']:
        raise ValueError('H20版本清单与注册表不一致')
    for name in ('groups.json', 'model.json'):
        if sha(name) != manifest['files'][name]:
            raise ValueError(f'H20文件摘要不同: {name}')
    rows = json.loads((release / 'groups.json').read_bytes())
    groups = {row['id']: row['group'] for row in rows}
    if len(rows) != 384 or len(groups) != 384 or Counter(groups.values()) != {0:128, 1:128, 2:128}:
        raise ValueError('需要原384只、三个原分组')
    if not all(SECURITY.fullmatch(code) for code in groups):
        raise ValueError('原分组包含无效证券标识')
    return dict(manifest_sha256=manifest_sha, weights_sha256=manifest['files']['model.json'],
                groups_sha256=manifest['files']['groups.json'], members=groups)


def prepare(tech, calendar):
    return dict(id=ID, implementation=VERSION, parameters=FIXED,
                model_ref=model_contract(tech), calendar=calendar_contract(calendar))


def freeze(store, tech, prepared, now=None):
    now = now or clock()
    expected = prepare(tech, prepared['calendar'])
    if prepared != expected:
        raise ValueError('准备文件与当前已验证的模型、协议或日历不同')
    prior = list(store.records('evening_protocol'))
    if prior:
        if prior[0][1]['prepared'] != expected:
            raise ValueError('夜间协议已冻结，不能覆盖')
        return prior[0][1]
    today = now.astimezone(CHINA).date().isoformat()
    sessions = prepared['calendar']['sessions']
    if not sessions[0] <= today <= sessions[-1]:
        raise ValueError('日历须覆盖冻结日所在范围')
    future = [day for day in sessions if day > today]
    if len(future) < 2:
        raise ValueError('需要覆盖冻结后首个交易日及其进入日')
    spec = dict(prepared=prepared, anchor=future[0], frozen_at=now.isoformat(),
                calendar_sha256=digest(prepared['calendar']))
    spec['sha256'] = digest(spec)
    try:
        store.put('evening_protocol', ID, spec)
    except ValueError:
        existing, _ = store.get('evening_protocol', ID)
        if existing['prepared'] != expected:
            raise
        return existing
    return spec


def latest_calendar(store, protocol):
    calendar = protocol['prepared']['calendar']
    for _, item, _ in store.records('evening_calendar'):
        if item['protocol_sha256'] == protocol['sha256'] and item['previous'] == digest(calendar):
            calendar = item['calendar']
    return calendar


def extend_calendar(store, protocol, body):
    calendar = calendar_contract(body)
    old = latest_calendar(store, protocol)
    if calendar == old:
        return old
    n = len(old['sessions'])
    if calendar['sessions'][:n] != old['sessions'] or len(calendar['sessions']) <= n:
        raise ValueError('日历扩展只能在完整旧序列末尾追加；交集改变须另行审查')
    item = dict(protocol_sha256=protocol['sha256'], previous=digest(old), calendar=calendar)
    store.put('evening_calendar', digest(item), item)
    return calendar


def schedule(protocol, calendar, session):
    days = calendar['sessions']
    if session not in days:
        return dict(is_session=False, is_batch=False, entry=None, maturity=None)
    index = days.index(session)
    difference = index - days.index(protocol['anchor'])
    entry = days[index + 1] if index + 1 < len(days) else None
    maturity = days[index + 21] if index + 21 < len(days) else None
    return dict(is_session=True, is_batch=difference >= 0 and difference % FIXED['batch_sessions'] == 0,
                entry=entry, maturity=maturity)
