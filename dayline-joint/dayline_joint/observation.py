"""Read-only closing observations. No orders, settlement, weight activation or backfill."""
from collections import Counter, defaultdict
import csv
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import io
import math
from pathlib import Path
import re
import unicodedata

from .evening_protocol import FIXED, NUMERIC_START
from .store import CHINA, clock, digest

BENCH = 'sh.512890'
BROAD = 'sh.510300'
ROSTER = '文档/20261216第五轮3000股以上全量扩池与深度训练/roster_frozen_3000.csv'
ROSTER_SHA = '15f7314e326826d47b51663c4ae1ae05ea6a3c1f9bc7fa19bfd88e7dcba79f38'
VERSION = 'r9-observe-3000-v1'
STOCK = re.compile(r'(?:sh\.(?:60\d|688)\d{3}|sz\.(?:00\d|30[01])\d{3})')


def risk_name(name):
    text = ''.join(unicodedata.normalize('NFKC', name or '').upper().split())
    return not text or 'ST' in text or '退' in text or '风险警示' in text


def roster(project):
    raw = (project / ROSTER).read_bytes()
    if sha256(raw).hexdigest() != ROSTER_SHA:
        raise ValueError('3000 股观察名册已变化，请核对第五轮原始文件')
    codes = {r['code'] for r in csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))}
    if len(codes) != 3000 or not all(STOCK.fullmatch(c) for c in codes):
        raise ValueError('观察名册格式错误')
    return codes


def sectors(root):
    folder = root / 'T0002/hq_cache'
    try:
        titles = {}
        for line in (folder / 'tdxzs.cfg').read_text('gb18030').splitlines():
            fields = line.split('|')
            if re.fullmatch(r'T\d{2}', fields[-1]):
                titles[fields[-1]] = fields[0].removeprefix('TDX ').strip()
        out = {}
        for line in (folder / 'tdxhy.cfg').read_text('gb18030').splitlines():
            parts = line.split('|')
            if len(parts) >= 3 and parts[0] in ('0', '1'):
                code = ('sh.' if parts[0] == '1' else 'sz.') + parts[1]
                out[code] = titles.get(parts[2][:3], '未知')
        return out
    except (OSError, UnicodeError):
        return {}


def names_at_source(data, root):
    names = {}
    for market in ('sh', 'sz'):
        names.update({market + '.' + k: v for k, v in data.read_names(root, market).items()})
    # A 16-byte TNF field can end halfway through a GBK character for long fund names.
    # Recover only the verified ETF prefix and a single truncated final character.
    if not names.get(BENCH):
        raw = data.read_stable(root / 'T0002/hq_cache/shs.tnf')
        for pos in range(50, len(raw), 360):
            if raw[pos:pos+6] == b'512890':
                field = raw[pos+31:pos+47]
                if field.startswith('红利低波ETF'.encode('gbk')) and field[-1:] >= b'\x81':
                    names[BENCH] = field[:-1].decode('gbk').strip()
                break
    return names


def changes(rows, last_year):
    floats, actions = [], []
    for r in rows:
        if r.category in (2, 3, 5, 7, 8, 9, 10):
            floats.append((r.date, r.bonus * 10000))
        elif r.date > last_year and r.category in (1, 11, 12):
            actions.append(r)
    return floats, actions


def quote(data, path, calendar, rows, last_year, fund=False, patch=None):
    """Return a 60-session total-return series and a closing snapshot, never a fill."""
    import numpy as np
    from dayline_research.research.experiments.market_repair import added_rows, overlapping_quotes
    raw = data.read_stable(path)
    if not raw or len(raw) % 32:
        raise ValueError('日线损坏')
    if patch:
        if overlapping_quotes(path.stem, raw, patch)[1]:
            raise ValueError('日线与补包冲突')
        raw, _ = added_rows(raw, patch)
    bars = np.frombuffer(raw, dtype=data.DAY_DTYPE)
    if np.any(bars['date'][1:] <= bars['date'][:-1]):
        raise ValueError('日线日期无序')
    days = bars['date']
    if days[-1] != calendar[-1]:
        raise ValueError('停牌或行情不同步')
    if len(days) < 61 or not np.array_equal(days[-61:], calendar[-61:]):
        raise ValueError('近 61 日不连续')
    b = bars[-61:]
    unit = 1000 if fund else 100
    price = b['close'].astype(float) / unit
    if (np.any(b['low'] == 0) or np.any(b['low'] > np.minimum(b['open'], b['close']))
            or np.any(b['high'] < np.maximum(b['open'], b['close']))
            or not np.isfinite(b['amount']).all() or np.any(b['amount'] <= 0)
            or np.any(b['volume'] == 0)):
        raise ValueError('价格或成交异常')
    volume = b['volume'].astype(float)
    compressed = (b['reserved'] >> 16) == 0xc364
    volume[compressed] = volume[compressed]*100 + (b['reserved'][compressed] & 0xffff)
    avg = b['amount'].astype(float) / volume
    lots = (avg > 98*b['low']/unit) & (avg < 102*b['high']/unit)
    volume[lots] *= 100
    avg[lots] /= 100
    if np.any(avg < b['low']/unit * .98) or np.any(avg > b['high']/unit * 1.02):
        raise ValueError('量价单位异常')
    ref = price[:-1].copy()
    floats, actions = changes(rows, last_year)
    div, shares = 0., 1.
    for r in reversed(actions):
        if r.date > days[-1]:
            continue
        if r.category != 1 or r.rights or r.cash < 0 or r.bonus < 0:
            raise ValueError('权息需复核')
        shares *= 1 + r.bonus / 10
        div += r.cash / 10 / shares
        if r.date > b['date'][0]:
            i = int(np.searchsorted(b['date'], r.date))
            if b['date'][i] != r.date:
                raise ValueError('权息日期错位')
            ref[i-1] = (ref[i-1] - r.cash / 10) / (1 + r.bonus / 10)
    if np.any(ref <= 0):
        raise ValueError('权息参考价异常')
    returns = price[1:] / ref - 1
    if np.max(np.abs(returns)) > .25:
        raise ValueError('复权跳变')
    out = dict(close=float(price[-1]), opens=(b['open'].astype(float)/unit).tolist(),
               adv=float(b['amount'][-20:].mean(dtype=float)),
               ret=returns.tolist(), down=float(np.sqrt(np.mean(np.minimum(returns, 0)**2))),
               dy=float(div / price[-1]), turn=None, turn20=None, blocked='')
    if not fund:
        pct = 20 if path.stem.startswith(('sh688', 'sz30')) else 10
        for direction, reason in ((1, '收盘涨停'), (-1, '收盘跌停')):
            limit = (Decimal(str(ref[-1])) * (100+direction*pct)).quantize(Decimal('1'), ROUND_HALF_UP)
            if int(limit) == int(b['close'][-1]):
                out['blocked'] = reason
        if floats and int(days[0]) <= last_year:
            dates, values = zip(*floats)
            idx = np.searchsorted(dates, b['date'][1:], side='right')-1
            capital = np.asarray(values)[idx]
            if idx[0] >= 0 and np.all(capital > 0):
                turn = volume[1:] / capital
                out.update(turn=float(turn.mean()), turn20=float(turn[-20:].mean()))
    return out


def rank(quotes, universe):
    import pandas as pd
    frame = pd.DataFrame.from_dict({
        k: {x: q[x] for x in ('dy', 'down', 'turn', 'turn20')}
        for k, q in quotes.items() if k in universe and not risk_name(q['name'])
        and q['turn'] and q['turn20'] and q['down'] > 0 and not q['blocked']
    }, orient='index')
    if frame.empty:
        return []
    score = (.35 * frame.dy.rank(pct=True) + .35 * (-frame.down).rank(pct=True)
             + .30 * (-frame.turn).rank(pct=True))
    eligible = frame[(frame.dy > 0) & (frame.dy.rank(pct=True) >= .7)]
    ordered = sorted(eligible.index, key=lambda k: (-score[k], k))
    for i, code in enumerate(ordered, 1):
        quotes[code].update(rank=i, score=float(score[code]))
    return ordered


def scan(project, extras, progress):
    import numpy as np
    from dayline_research.desktop import freshness
    from dayline_research.desktop.paths import market_paths
    from dayline_research.research import data
    from dayline_research.research.experiments import market_inputs, market_calendar
    from dayline_research.adapters.tdx_daily import parse_package
    project = Path(project)
    tech = project / 'dayline-research'
    root, dirs = market_paths(tech)
    universe = roster(project)
    progress('核对沪深日历、简称和权息')
    indices = [dirs[m] / f'{m}{s}.day' for m, s in [('sh','000001'), ('sz','399001')]]
    source_files = indices + [root / 'T0002/hq_cache' / s for s in ('gbbq', 'shs.tnf', 'szs.tnf')]
    before = [p.stat().st_mtime_ns for p in source_files]
    sh, sz = [data.read_day(p, 100).index for p in indices]
    if len(sh) < 61 or not sh[-61:].equals(sz[-61:]):
        raise ValueError('沪深最近 61 个交易日不同步')
    now = clock()
    through = market_calendar.completed_through(now)
    if sh[-1].date() > through:
        raise ValueError('指数含未完成日线，请在收盘数据就绪后刷新')
    packages, skipped = market_inputs.cache_inputs(tech, now, through)
    codes = sorted(universe | set(extras) | {BENCH, BROAD})
    patches = defaultdict(dict)
    sessions = set(sh[-61:].date)
    for stamp, item in packages.items():
        if stamp < sh[-61].date():
            continue
        progress(f'核对本地盘后包 · {stamp}')
        pack = parse_package(item.raw, stamp)
        if not all(k in pack and pack[k].day_record(100, True) for k in ('sh.000001','sz.399001')):
            raise ValueError(f'{stamp} 补包缺沪深指数')
        sessions.add(stamp)
        for k in codes:
            if k in pack:
                record = pack[k].day_record(1000 if k in (BENCH, BROAD) else 100)
                if record:
                    patches[k][int(stamp.strftime('%Y%m%d'))] = record
    dates = sorted(sessions)[-61:]
    day = dates[-1]
    expected = market_calendar.completed_sessions(now, dates[0])
    if dates != [d for d in expected if d <= day]:
        raise ValueError('交易日历与沪深数据存在缺口，请更新行情')
    calendar = np.array([int(d.strftime('%Y%m%d')) for d in dates])
    year = int((day - timedelta(days=365)).strftime('%Y%m%d'))
    names = names_at_source(data, root)
    industries = sectors(root)
    actions = data.decrypt_gbbq(source_files[2], tech/'var/research/references/gbbq_reader.py.reference')
    events = defaultdict(list)
    for row in actions.sort_values('date', kind='stable').itertuples(index=False):
        if row.market in (0, 1) and row.date <= calendar[-1]:
            events[('sh.' if row.market else 'sz.') + row.code].append(row)
    quotes, issues, counts = {}, {}, Counter()
    for i, code in enumerate(codes):
        if i % 50 == 0:
            progress(f'盘后观察 · {i:,} / {len(codes):,}')
        fund = code in (BENCH, BROAD)
        if not STOCK.fullmatch(code) and not fund:
            issues[code] = '品种待核'
            continue
        name = names.get(code, '')
        reason = ('简称缺失' if not name.strip() else '风险警示') if risk_name(name) else ''
        market, number = code.split('.')
        try:
            q = quote(data, dirs[market] / (market+number+'.day'), calendar, events[code], year, fund, patches[code])
        except (OSError, ValueError) as exc:
            issues[code] = reason or ('日线缺失' if isinstance(exc, OSError) else str(exc))
            counts[issues[code]] += int(code in universe)
            continue
        reason = reason or q['blocked'] or ('' if fund or q['turn'] else '股本或年限不足')
        if reason:
            issues[code] = reason
            counts[reason] += int(code in universe)
        quotes[code] = dict(q, name=name, in_pool=code in universe,
                            sector='股票 ETF' if fund else industries.get(code,'未知'))
    if before != [p.stat().st_mtime_ns for p in source_files]:
        raise ValueError('扫描期间行情源已更新，请重新读取')
    eligible = len(universe.intersection(quotes).difference(issues))
    ordered = rank(quotes, universe) if eligible >= 2400 else []
    calendar_end = f'{max(freshness.HOLIDAY_RANGES)}-12-31' if freshness.HOLIDAY_RANGES else ''
    return dict(day=day.isoformat(), dates=[d.isoformat() for d in dates], eligible=eligible,
                packages=len(packages), skipped=len(skipped), expected=expected[-1].isoformat(),
                calendar_end=calendar_end,
                quotes=quotes, ordered=ordered, issues=issues, counts=dict(counts),
                covered=len(universe.intersection(quotes)), version=VERSION)


def weights(book, batches):
    if batches == 1:
        return {BENCH: 1.} if BENCH not in book['issues'] and BENCH in book['quotes'] else {}
    codes = book['ordered'][:20]
    if len(codes) < 20:
        return {}
    raw = {k: 1/(book['quotes'][k]['down'] * math.sqrt(book['quotes'][k]['turn20'])) for k in codes}
    total = sum(raw.values())
    return {k: value/total for k, value in raw.items()}


def cost(code, qty, price, day, sell, bp):
    from pandas import Timestamp
    from dayline_research.research.execution import fee
    gross = price * qty
    slip = gross * bp / 10000
    fees = fee(gross-slip if sell else gross+slip, 'etf' if code in (BENCH, BROAD) else 'stock',
               Timestamp(day), sell, FIXED['fees'])
    return gross, fees, slip


def plan(book, positions, capital, batches, bp, cash=None, as_of=''):
    """A constrained first slice of a target gap, never a simulated execution."""
    if capital <= 0 or batches not in (1, 2, 4) or bp not in (10, 30, 50):
        raise ValueError('预算或情景无效')
    targets = weights(book, batches)
    if not targets:
        return [], None
    cash = capital if not positions else cash
    if cash is not None and (not math.isfinite(cash) or cash < 0):
        raise ValueError('可用现金无效')
    # Limit gross turnover for existing direct equity portfolios. Allocate the
    # budget across all legs before rounding, independent of table ordering.
    gross_gap = 0.
    held_value = 0.
    for code in positions.keys() | targets.keys():
        q = book['quotes'].get(code)
        if q:
            value = positions.get(code,{}).get('quantity',0) * q['close']
            held_value += value
            gross_gap += abs(targets.get(code,0)*capital - value)
    limit = capital*.20 if positions and batches > 1 else math.inf
    share = min(1/batches, limit/gross_gap) if gross_gap else 1/batches
    missing = not positions.keys() <= book['quotes'].keys()
    buy_budget = 0. if missing else max(0., capital-held_value)
    rows = []
    for code in dict.fromkeys([*targets, *positions]):
        pos = positions.get(code, {})
        held = pos.get('quantity', 0)
        q = book['quotes'].get(code)
        weight = targets.get(code, 0)
        reason = book['issues'].get(code, '')
        if not q:
            rows.append(dict(code=code, held=held, weight=weight, target=None, change=0,
                             reason=reason or '请刷新行情', fees=0., slip=0., days=None))
            continue
        price = q['close']
        if held and not weight and not q.get('in_pool',True):
            reason = reason or '池外持仓待核'
        if held and risk_name(q.get('name')):
            reason = '风险警示或缺简称'
        minimum = 200 if code.startswith('sh.688') else 100
        target = int(capital * weight / price // 100)*100
        if 0 < target < minimum and not held:
            target = 0
        gap = target-held
        sell = gap < 0
        capacity = int(q['adv'] * (.0002 if capital >= 3000000 else .0005) / price // 100)*100
        days = math.ceil(held/capacity) if held and capacity else None
        if positions and as_of != book['day']:
            reason = reason or '持仓与行情异日'
        if not sell and cash is None and gap:
            reason = reason or '待填可用现金'
        if not sell and missing and gap:
            reason = reason or '持仓估值不全'
        if sell and pos['sellable_quantity'] is None:
            reason = reason or '可卖数待核'
        qty = min(capacity, math.ceil(abs(gap)*share/100)*100, abs(gap))
        if sell:
            qty = min(qty, pos['sellable_quantity'] or 0)
        if not (sell and qty == held):
            qty = qty//100*100
        if sell and minimum == 200 and qty < minimum and qty != held:
            qty = 0
        if not sell:
            if 0 < qty < minimum and min(capacity, gap) >= minimum:
                qty = minimum
            available = min(cash or 0,buy_budget)
            affordable = int(available/(price*(1+bp/10000))//100)*100
            qty = min(qty, affordable)
            while qty >= minimum and sum(cost(code, qty, price, book['day'], False, bp)) > available:
                qty -= 100
            if qty < minimum:
                qty = 0
        if qty*price > limit:
            qty = int(limit/price//100)*100
            if qty < minimum:
                qty = 0
                reason = reason or '换手额度不足'
        if not qty and gap and not reason:
            reason = ('容量不足一手' if not capacity else '可卖量或零股受限' if sell
                      else '现金或起购量受限')
        if not held and not target and weight:
            reason = reason or '预算不足起购量'
        if reason:
            qty = 0
        gross, fees, slip = cost(code, qty, price, book['day'], sell, bp) if qty else (0., 0., 0.)
        limit = max(0.,limit-gross)
        if qty and not sell:
            cash -= gross + fees + slip
            buy_budget -= gross + fees + slip
        rows.append(dict(code=code, weight=weight, held=held, target=target, change=-qty if sell else qty,
                         fees=fees, slip=slip, days=days, reason=reason or ('分批减持' if sell else
                         '分批增加' if qty else '维持')))
    return rows, cash


def exposure(book, positions):
    import numpy as np
    rows, sectors_total = {}, Counter()
    for code, p in positions.items():
        q = book['quotes'].get(code)
        if not q:
            continue
        value = q['close'] * p['quantity']
        rows[code] = dict(value=value)
        sectors_total[q['sector']] += value
    total = sum(sectors_total.values())
    if not total or len(rows) != len(positions):
        return rows, None, None, None
    series = np.array([book['quotes'][k]['ret'] for k in rows])
    w = np.array([r['value']/total for r in rows.values()])
    portfolio = w @ series
    variance = portfolio.var()
    for i, row in enumerate(rows.values()):
        row.update(weight=w[i], contribution=(float(np.mean((series[i]-series[i].mean()) *
                   (portfolio-portfolio.mean()))/variance*w[i]) if variance else None))
    sector, val = sectors_total.most_common(1)[0]
    corr = None
    if len(rows)>1 and np.all(series.std(axis=1)>0):
        corr = float(np.corrcoef(series)[np.triu_indices(len(rows),1)].mean())
    return rows, total, (sector, val/total), corr


def last_seal(store):
    seals = store.records('evening_seal')
    return seals[-1][1] if seals else {}


def saved(store):
    records = [row for _, row, _ in store.records('desk_observation') if row.get('version') == VERSION]
    results = {day: result for r in records for day,result in r.get('matured',{}).items()}
    return [dict(row, result=results.get(row['day'])) for row in records]


def freeze(store, book, seal):
    now = clock().astimezone(CHINA)
    if (book['day'] != now.date().isoformat() or now.time() < NUMERIC_START
            or book['day'] != book['expected'] or book['version'] != VERSION):
        raise ValueError('只登记当日 15:45 之后已完成的行情')
    basket = weights(book, 4)
    if len(basket) != 20 or BENCH not in book['quotes'] or BENCH in book['issues']:
        raise ValueError('观察篮子或基准资料不完整')
    previous = saved(store)
    if any(r['day']==book['day'] for r in previous):
        return False
    h20 = [r['security'] for r in seal.get('references', []) if r['group'] is not None]
    if (seal.get('session') != book['day'] or len(h20) != 30 or len(set(h20)) != 30
            or any(k in book['issues'] or k not in book['quotes'] for k in h20)):
        h20 = []
    matured = {}
    for prior in previous:
        if prior['day'] >= book['day'] or prior['result'] is not None:
            continue
        n, values = forward(book, prior)
        if n == 20 and all(v is not None for v in values[:2]):
            matured[prior['day']] = values
    body = dict(version=VERSION, day=book['day'], basket=basket, h20=h20, matured=matured,
                ranks=book['ordered'], roster=ROSTER_SHA, covered=book['covered'],
                inputs=digest({k: book['quotes'][k] for k in [*basket, *h20, BENCH]}))
    key = VERSION + ':' + book['day']
    return store.put('desk_observation', key, body)


def forward(book, record):
    """20 completed close-to-close sessions. Strictly signal quality, no paper fills."""
    if record.get('result') is not None:
        return 20,record['result']
    if record['day'] not in book['dates']:
        return None, []
    start = book['dates'].index(record['day'])
    n = min(20, len(book['dates'])-1-start)
    groups = [record['basket'], {BENCH: 1}, {k: 1/30 for k in record['h20']}]
    values = []
    for group in groups:
        if not n or not group or not group.keys() <= book['quotes'].keys():
            values.append(None)
            continue
        values.append(sum(w*(math.prod(1+x for x in book['quotes'][k]['ret'][start:start+n])-1)
                          for k,w in group.items()))
    return n, values


def executions(store, account):
    unique = {}
    conflicts = set()
    for _, body, _ in store.records('evening_executions'):
        if body['account_alias'] != account:
            continue
        for r in body['executions']:
            key = r['row_id']
            if key in unique and unique[key] != r:
                conflicts.add(key)
            unique[key] = r
    return sorted((r for key,r in unique.items() if key not in conflicts),
                  key=lambda r: r['execution_date'], reverse=True), len(conflicts)


def shortfall(book, row):
    q = book['quotes'].get(row['security'])
    if not q or row['execution_date'] not in book['dates']:
        return None, None
    price = q['opens'][book['dates'].index(row['execution_date'])]
    return price, (float(row['price'])/price-1)*10000*(1 if row['side']=='buy' else -1)



def historical_comparisons(project):
    """Strictly read scenario medians from the indexed research table."""
    path = project / '文档/20261217第九轮股本换手率CH4与综合深度探索/第九轮核心实证汇总表.csv'
    try:
        raw = path.read_bytes()
    except OSError:
        return {}
    if sha256(raw).hexdigest() != 'bd38a91d6c2039b80b6f2a46337d6b1d6febd315d13b34a868738fe065593ba4':
        return {}
    output = {}
    for r in csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))):
        for amount, track, pool, strategy in (
                (30000, 'P2-1_Synthesis', 'ETF_ONLY', 'BENCH_512890'),
                (300000, 'P2-2_RedTeam', 'PIT_3000', 'TR2_O1_70_T60_30_ITV'),
                (3000000, 'P2-2_RedTeam', 'PIT_3000', 'TR4_O1_70_T60_30_ITV')):
            if (r['track'],r['pool'],r['strategy'],r['capital_rmb']) != (track,pool,strategy,str(amount)):
                continue
            if r['window'] != ('20220105..20261207' if amount == 30000 else 'G1_G2_AUDIT'):
                continue
            key = amount, int(float(r['slip_bp']))
            output[key] = (float(r['cagr_liq_med_pct']),float(r['max_dd_med_pct']),
                           int(r['complete_paths']),int(r['total_paths']))
    return output



def event_queue(macro_store, watched):
    """Join only in memory. The macro side never receives account names or positions."""
    import json
    import sqlite3
    if not watched:
        return {}
    try:
        rows = macro_store.rows(
            "SELECT scope,status,payload,created_at FROM facts WHERE kind='event' "
            "AND status IN ('confirmed','pending') AND scope LIKE 'security:%' ORDER BY created_at DESC")
    except (OSError,sqlite3.Error):
        return None
    result = {}
    for row in rows:
        code = row['scope'].removeprefix('security:')
        if code not in watched:
            continue
        try:
            payload = json.loads(row['payload'])
            title = str(payload['title']).strip()
        except (ValueError,TypeError,KeyError):
            continue
        if not re.search('风险警示|退市|减持|解禁|质押|问询|立案|业绩预告|业绩下修|业绩修正|亏损|调出|调入',title):
            continue
        status = '已核验' if row['status']=='confirmed' else '待核验'
        result.setdefault(code,[]).append(f"{status} · {title} · 生效 {payload.get('effective_at') or '日期未知'}")
    return result
