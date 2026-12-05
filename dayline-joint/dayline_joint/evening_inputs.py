
"""Isolated adapter for reading the existing H20 runtime and local holdings."""
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
import sys

from .adapters import technical_rows
from .evening_protocol import FIXED, model_contract
from .store import CHINA, SECURITY, clock, digest, envelope, moment, write_bundle


def technical_source():
    return Path(__file__).resolve().parents[2] / 'dayline-research' / 'src'


def market_readiness(tech, session):
    sys.path.insert(0, str(technical_source()))
    try:
        from dayline_research.desktop.paths import market_paths
        from dayline_research.desktop.freshness import read_version
        source_root, folders = market_paths(tech)
        target = date.fromisoformat(session)
        today = clock().astimezone(CHINA).date()
        members = model_contract(tech)['members']
        fingerprints = {}
        def latest(code):
            market, symbol = code.split('.')
            path = folders[market] / f'{market}{symbol}.day'
            before = file_version(path)
            item = read_version(path, target, today)
            after = file_version(path)
            if before != after:
                item.update(available=None, error='行情在就绪检查时发生变化')
            fingerprints[code] = after
            return {name: item[name] for name in ('available', 'latest', 'error')}
        indices = {code: latest(code) for code in ('sh.000001', 'sz.399001', FIXED['benchmark'])}
        issues = {}
        market_counts = {str(group): 0 for group in range(3)}
        for code, group in members.items():
            item = latest(code)
            if item['available'] == session and item['error'] is None:
                market_counts[str(group)] += 1
            else:
                issues[code] = item
        ready = all(row['available'] == session and row['error'] is None for row in indices.values())
        fingerprints['corporate_actions'] = file_version(source_root / 'T0002/hq_cache/gbbq')
        return dict(session=session, benchmark_session=indices[FIXED['benchmark']]['available'],
                    indices=indices, market_counts=market_counts, source_gaps=issues,
                    ready=ready and fingerprints['corporate_actions'] is not None,
                    readiness_fingerprint=digest(fingerprints),
                    corporate_action_file_present=fingerprints['corporate_actions'] is not None,
                    historical_candidate_gaps_checked_by='H20_full_inference')
    finally:
        sys.path.pop(0)


def file_version(path):
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def technical_export(tech, output):
    sys.path.insert(0, str(technical_source()))
    try:
        from dayline_research.research.alpha.runtime import infer
        result = infer(tech, record=False, include_momentum=True)
    finally:
        sys.path.pop(0)
    rows = technical_rows(result)
    ident = digest(dict(model=result['model_sha256'], inputs=result['source_digest'],
                        generated_at=result['generated_at'], rows=rows))
    return write_bundle(output, envelope('technical', ident, result['generated_at'], rows))


def number(value, label, *, optional=False, integer=False):
    value = (value or '').strip()
    if optional and not value:
        return None
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f'{label}不是有效数值') from exc
    if not parsed.is_finite() or parsed < 0:
        raise ValueError(f'{label}须为有限非负数')
    if len(value) > 60 or abs(parsed.adjusted()) > 18:
        raise ValueError(f'{label}超出支持精度')
    if integer:
        if parsed != parsed.to_integral_value() or parsed > 10**12:
            raise ValueError(f'{label}超出整数范围')
        return int(parsed)
    return format(parsed, 'f')


def holding_amounts(row):
    quantity = number(row['quantity'], '持仓数量', integer=True)
    sellable = number(row.get('sellable_quantity'), '可卖数量', optional=True, integer=True)
    if sellable is not None and sellable > quantity:
        raise ValueError('可卖数量超过持仓')
    return dict(quantity=quantity, sellable_quantity=sellable,
                average_cost=number(row.get('average_cost'), '平均成本', optional=True))


def holdings_at(store, as_of=None, *, cutoff=None):
    selected = {}
    for key, body, created in store.records('evening_holdings'):
        day = body['position_as_of']
        if (as_of and day > as_of) or (cutoff and moment(created) >= cutoff):
            continue
        account = body['account_alias']
        previous = selected.get(account)
        if not previous or day >= previous[1]['position_as_of']:
            selected[account] = key, body
    return selected


def save_manual_holding(store, account, as_of, code, *, quantity, sellable_quantity='', average_cost=''):
    account = account.strip()
    if not account or len(account) > 80:
        raise ValueError('请输入 1 至 80 字的账户名称')
    if date.fromisoformat(as_of) > clock().astimezone(CHINA).date():
        raise ValueError('持仓日期不能晚于今天')
    if not SECURITY.fullmatch(code):
        raise ValueError('请选择沪市或深市，并输入六位数字代码')
    holding = {'security': code, **holding_amounts(dict(
        quantity=quantity, sellable_quantity=sellable_quantity, average_cost=average_cost))}
    previous_id, previous = holdings_at(store, as_of).get(account, (None, {}))
    positions = {row['security']: row for row in previous.get('positions', [])}
    if holding['quantity']:
        positions[code] = holding
    else:
        positions.pop(code, None)
    rows = sorted(positions.values(), key=lambda row: row['security'])
    if previous.get('position_as_of') == as_of and rows == previous['positions']:
        return previous_id
    body = dict(account_alias=account, position_as_of=as_of, positions=rows,
                scope_complete=False, currency='CNY', source='user_manual', previous_snapshot=previous_id)
    key = digest(body)
    store.put('evening_holdings', key, body)
    return key


def read_positions(path, *, executions=False):
    with Path(path).open(encoding='utf-8-sig', newline='') as source:
        reader = csv.DictReader(source)
        needed = {'security', 'quantity'}
        if executions:
            needed |= {'execution_date', 'side', 'price', 'row_id'}
        if not reader.fieldnames or not needed <= set(reader.fieldnames):
            raise ValueError('CSV缺少字段: ' + ', '.join(sorted(needed - set(reader.fieldnames or []))))
        rows = []
        keys = set()
        for line, row in enumerate(reader, 2):
            if len(rows) >= 50000:
                raise ValueError('每个导入文件最多50000行')
            if None in row:
                raise ValueError(f'第{line}行列数超过表头')
            code = (row['security'] or '').strip()
            if not SECURITY.fullmatch(code):
                raise ValueError(f'第{line}行证券标识错误')
            if executions:
                quantity = number(row['quantity'], f'第{line}行数量', integer=True)
                day = date.fromisoformat(row['execution_date']).isoformat()
                row_id = (row['row_id'] or '').strip()
                if not row_id or row_id in keys or row['side'] not in ('buy', 'sell') or not quantity:
                    raise ValueError(f'第{line}行成交标识、方向或数量错误')
                item = dict(security=code, quantity=quantity, execution_date=day, row_id=row_id,
                            side=row['side'], price=number(row['price'], f'第{line}行价格'),
                            fees=number(row.get('fees'), '费用', optional=True))
                if Decimal(item['price']) <= 0:
                    raise ValueError(f'第{line}行成交价格须为正')
                keys.add(row_id)
            else:
                if code in keys:
                    raise ValueError(f'第{line}行持仓重复')
                keys.add(code)
                try:
                    item = dict(security=code, **holding_amounts(row))
                except ValueError as exc:
                    raise ValueError(f'第{line}行：{exc}') from exc
            rows.append(item)
    if not rows and executions:
        raise ValueError('没有成交记录')
    return sorted(rows, key=lambda r: r['row_id'] if executions else r['security'])


def import_records(store, path, account, as_of, *, commit, executions=False, complete=False,
                   expected_id=None):
    today = clock().astimezone(CHINA).date()
    account = account.strip()
    if not account or len(account) > 80:
        raise ValueError('账户别名须为1至80字')
    rows = read_positions(path, executions=executions)
    if executions:
        if any(date.fromisoformat(row['execution_date']) > today for row in rows):
            raise ValueError('成交日期不能晚于今天')
        kind = 'evening_executions'
        body = dict(account_alias=account, executions=rows, source='user_csv', date_precision='day')
    else:
        if not as_of or date.fromisoformat(as_of) > today:
            raise ValueError('持仓日期不能晚于今天')
        kind = 'evening_holdings'
        body = dict(account_alias=account, position_as_of=as_of, positions=rows,
                    scope_complete=complete, currency='CNY', source='user_csv')
    key = digest(body)
    if expected_id and expected_id != key:
        raise ValueError('导入内容已变化，请重新预览')
    added = store.put(kind, key, body) if commit else False
    return dict(id=key, count=len(rows), status='committed' if commit else 'preview', added=added,
                rows=rows[:5])


def record_action(store, session, security, choice, text):
    seal, _ = store.get('evening_seal', f'joint_event_v2_evening:{session}')
    if security not in {row['security'] for row in seal['references']}:
        raise ValueError('参考中没有指定证券')
    body = dict(reference_sha256=digest(seal), security=security, choice=choice,
                note=text, recorded_at=clock().isoformat())
    ident = digest(body)
    store.put('evening_user_action', ident, body)
    return ident
