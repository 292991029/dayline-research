
"""Replay qualified batches with an explicit common capital and date range."""
from collections import defaultdict
from datetime import time
import math

from .evening import decision_status
from .evening_protocol import FIXED, ID, boundary, latest_calendar, schedule
from .portfolio import simulate, verify
from .store import CHINA, clock, digest


class RecordedMarket:
    def __init__(self, source, dates, frames):
        self.calendar = dates
        self._frames = frames
        self.source = source

    def bars(self, code):
        return self._frames.get(code, {})

    def fee(self, *args):
        return self.source.fee(*args)

    def can_fill(self, *args):
        return self.source.can_fill(*args)

    def label(self, code, entry, exit_day):
        days = self.calendar[self.calendar.index(entry):self.calendar.index(exit_day) + 1]
        bars = self.bars(code)
        benchmark = self.bars(FIXED['benchmark'])
        if any(day not in values or values[day]['unsupported']
               for values in (bars, benchmark) for day in days):
            return None
        p = [values[day]['adj_open'] for values in (bars, benchmark) for day in (entry, exit_day)]
        if any(not math.isfinite(value) or value <= 0 for value in p):
            return None
        return p[1] / p[0] - p[3] / p[2]


def freeze_frames(market, codes, start, end):
    dates = market.calendar[market.calendar.index(start):market.calendar.index(end)+1]
    fields = ('open', 'close', 'volume', 'reference', 'unsupported', 'cash_div', 'bonus_ratio',
              'capacity', 'adj_open', 'adj_close')
    frames = {}
    for code in sorted(codes):
        frames[code] = {}
        for day, bar in market.bars(code).items():
            if not start <= day <= end:
                continue
            row = {}
            for field in fields:
                raw = bar[field]
                if hasattr(raw, 'item'):
                    raw = raw.item()
                # Preserve nonfinite inputs without emitting nonstandard JSON.
                row[field] = None if isinstance(raw, float) and not math.isfinite(raw) else raw
            frames[code][day] = row
    return dict(dates=dates, frames=frames)


def thaw_frames(body):
    return {code: {day: {field: math.nan if value is None else value
                         for field, value in row.items()} for day, row in values.items()}
            for code, values in body['frames'].items()}


def contribution(account, start_cash):
    total = defaultdict(float)
    fees = defaultdict(float)
    dividends = defaultdict(float)
    for item in account['journal']:
        code = item['security']
        total[code] += item['cash_delta'] + item['receivable_delta']
        fees[code] += item.get('fee', 0.0)
        dividends[code] += item['receivable_delta']
    end = account['equity'][-1]
    for mark in account['marks']:
        if mark['day'] == end['day']:
            total[mark['security']] += mark['price'] * mark['quantity']
    if not math.isclose(sum(total.values()), end['nav'] - start_cash, abs_tol=.01):
        raise ValueError('逐证券净损益无法与账户净值勾稽')
    return {code: dict(net_pnl=value, fees_included=fees[code], dividends_included=dividends[code])
            for code, value in sorted(total.items())}


def evaluate(store, protocol, market, end=None):
    local = clock().astimezone(CHINA)
    complete = [day for day in market.calendar if day < local.date().isoformat() or
                (day == local.date().isoformat() and local.time() >= time(15, 45))]
    if not complete or (end is not None and end not in complete):
        raise ValueError('评价截止没有已完成的可用日线')
    end = end or complete[-1]
    market_dates = latest_calendar(store, protocol)
    start = schedule(protocol, market_dates, protocol['anchor'])['entry']
    if start is None or start > end or start not in complete:
        return dict(status='awaiting_forward_data', entry=start, end=end, groups=[])
    expected = [day for day in market_dates['sessions'] if start <= day <= end]
    actual = [day for day in complete if start <= day <= end]
    if actual != expected:
        raise ValueError('评价区间内本地与有来源日历不一致')
    decisions, batches = [], defaultdict(list)
    codes = {FIXED['benchmark']}
    for key, item, _ in store.records('evening_decision'):
        if item['session'] > end:
            continue
        status = decision_status(store, key, item)
        decisions.append(dict(id=key, session=item['session'], status=status))
        if status != 'prospective_paper' or item['entry'] > end:
            continue
        resolved = schedule(protocol, market_dates, item['session'])
        if resolved['entry'] != item['entry'] or item['entry'] not in actual:
            raise ValueError('冻结进入日与评价日历不一致')
        for group in item['groups']:
            if group['status'] != 'frozen':
                continue
            batch = dict(group, session=item['session'], entry=item['entry'],
                         maturity=item['maturity'] or resolved['maturity'])
            batches[group['group']].append(batch)
            codes.update(code for plan in group['plans'].values() for code in plan)

    frames = freeze_frames(market, codes, start, end)
    frame_id = digest(frames)
    store.put('evening_market_inputs', frame_id, frames)
    recorded = RecordedMarket(market, frames['dates'], thaw_frames(frames))
    closures, groups = [], []
    start_cash = FIXED['initial_cash']
    benchmark = recorded.bars(FIXED['benchmark'])
    left = benchmark.get(start, {}).get('adj_open', math.nan)
    right = benchmark.get(end, {}).get('adj_close', math.nan)
    benchmark_return = right / left - 1 if left > 0 and right > 0 else None
    for group in range(3):
        group_batches = batches[group]
        accounts = {}
        for policy, stress in [('A', 1), ('B', 1), ('C', 1), ('D', 1), ('A', 3), ('B', 3)]:
            account = simulate(recorded, group_batches, policy, FIXED, end, stress,
                               start_session=start)
            verify(account, start_cash)
            account['contributions'] = contribution(account, start_cash)
            accounts[policy if stress == 1 else f'{policy}_stress'] = account
        metrics = {name: a['metrics'] for name, a in accounts.items()}
        a, b, d = (metrics[name]['net_return'] for name in 'ABD')
        reviews = []
        for batch in group_batches:
            for code in batch['plans']['A']:
                maturity = batch['maturity']
                label = recorded.label(code, batch['entry'], maturity) if maturity in recorded.calendar else None
                reviews.append(dict(security=code, session=batch['session'], maturity=maturity,
                                    excluded=code not in batch['plans']['B'], label=label,
                                    status='pending' if maturity not in recorded.calendar else
                                    'data_limited' if label is None else 'matured'))
        groups.append(dict(group=group, valid_batches=len(group_batches),
                           status='proxy_limited' if group_batches else 'no_valid_batch',
                           metrics=metrics, b_minus_a=b-a, b_minus_d=b-d,
                           a_minus_benchmark=a-benchmark_return if benchmark_return is not None else None,
                           b_minus_benchmark=b-benchmark_return if benchmark_return is not None else None,
                           unknown_events=sum(signal['status'] == 'unknown' for batch in group_batches
                                              for signal in batch['events'].values()),
                           reviews=reviews))
        closures.append(accounts)
    missed = []
    observed = {item['session'] for item in decisions}
    for day in market_dates['sessions']:
        if protocol['anchor'] <= day <= end and boundary(day, time(22, 15)) <= local:
            if schedule(protocol, market_dates, day)['is_batch'] and day not in observed:
                missed.append(day)
    totals = {name: sum(group['metrics'][name]['net_return'] for group in groups) / 3
              for name in groups[0]['metrics']}
    body = dict(status='paper_evaluation' if any(batches.values()) else 'awaiting_forward_data',
                mode='prospective_paper', protocol_sha256=protocol['sha256'],
                start=start, end=end, calendar_sha256=digest(market_dates), market_inputs=frame_id,
                decisions=decisions, missed_batches=missed, benchmark_return=benchmark_return,
                equal_capital_net_returns=totals, groups=groups)
    ident = digest(body)
    store.put('evening_ledger', ident, dict(accounts=closures, summary=body))
    store.put('evening_evaluation', ident, body)
    return dict(id=ident, **body)
