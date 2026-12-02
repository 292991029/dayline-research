"""Simulated long-only accounts with verifiable transaction and valuation journals."""
from collections import defaultdict
from decimal import Decimal
import math


def simulate(market, batches, policy, protocol, end, stress=1, *, start_session=None):
    from pandas import Timestamp
    dates = market.calendar
    entries = {b['entry']: b for b in batches if b['entry'] <= end}
    initial = protocol['initial_cash']
    slots = protocol['slots']
    fees = protocol['fees']
    cash = initial
    receivable = 0.
    holdings, journal, orders, equity, marks, closed = {}, [], [], [], [], []
    flags = set()
    last_nav = initial
    if not entries and start_session is None:
        return dict(status='awaiting_entry', journal=[], orders=[], equity=[], marks=[], closed=[], metrics={})
    start = dates.index(start_session or min(entries))
    stop = dates.index(end)
    codes = {c for b in entries.values() for c in b['plans'][policy]}
    bars = {code: market.bars(code) for code in codes}

    def book(day, code, kind, qty=0, cash_change=0., accrued=0., **details):
        nonlocal cash, receivable
        cash += cash_change
        receivable += accrued
        journal.append(dict(day=day, security=code, type=kind, quantity=qty,
                            cash_delta=cash_change, receivable_delta=accrued, **details))

    def order(day, code, side, requested, filled, reason, batch):
        orders.append(dict(day=day, security=code, side=side, requested=requested,
                           filled=filled, reason=reason, batch=batch))

    for i in range(start, stop + 1):
        day = dates[i]
        for code, lot in list(holdings.items()):
            bar = bars[code].get(day)
            age = i - lot['entry_index']
            if age > protocol['maximum_holding_sessions']:
                flags.add('risk_constraint_breached')
            if bar is None:
                flags.add('missing_held_bar')
            elif bar['unsupported']:
                flags.add('unsupported_corporate_action')
            elif bar['cash_div'] or bar['bonus_ratio']:
                dividend = lot['quantity'] * bar['cash_div'] * .8
                bonus = int(round(lot['quantity'] * bar['bonus_ratio']))
                if not math.isclose(bonus, lot['quantity'] * bar['bonus_ratio'], abs_tol=1e-8):
                    flags.add('unsupported_corporate_action')
                    bonus = 0
                lot['quantity'] += bonus
                lot['accrued'] += dividend
                if bonus:
                    lot['release'] = max(lot['release'], i + 10)
                book(day, code, 'corporate_action', bonus, accrued=dividend, batch=lot['batch'])
            if age < protocol['horizon']:
                continue
            qty = lot['quantity']
            cap = bar['capacity'] if bar and math.isfinite(bar['capacity']) else 0.
            max_qty = int(cap / bar['open']) if bar and bar['open'] > 0 else 0
            # An odd lot can be sold together with the whole remaining position.
            sell = qty if qty <= max_qty else (max_qty // 100) * 100
            if i < lot['release']:
                order(day, code, 'sell', qty, 0, 'bonus_release_pending', lot['batch'])
            elif not bar or bar['unsupported'] or not market.can_fill(bar, 'stock', True):
                order(day, code, 'sell', qty, 0, 'opening_proxy_or_missing', lot['batch'])
            elif sell <= 0:
                order(day, code, 'sell', qty, 0, 'exit_capacity', lot['batch'])
            else:
                gross = sell * bar['open'] * (1 - fees['slippage'] * stress)
                charge = market.fee(gross, 'stock', Timestamp(day), True, fees)
                proceeds = gross - charge
                order(day, code, 'sell', qty, sell, 'filled' if sell == qty else 'partial_capacity', lot['batch'])
                book(day, code, 'sell', -sell, proceeds, gross=gross, fee=charge,
                     price=gross / sell, batch=lot['batch'])
                lot['quantity'] -= sell
                lot['proceeds'] += proceeds
                if not lot['quantity']:
                    closed.append(dict(security=code, batch=lot['batch'], entry=dates[lot['entry_index']],
                                       exit=day, holding_sessions=age,
                                       cost=lot['cost'], proceeds=lot['proceeds'], accrued=lot['accrued'],
                                       return_value=(lot['proceeds'] + lot['accrued']) / lot['cost'] - 1))
                    del holdings[code]
        if day in entries:
            batch = entries[day]
            for code in batch['plans'][policy]:
                bar = bars[code].get(day)
                if code in holdings or len(holdings) >= slots:
                    order(day, code, 'buy', None, 0, 'occupied_slot', batch['session'])
                    continue
                if not bar or bar['unsupported'] or not market.can_fill(bar, 'stock', False):
                    order(day, code, 'buy', None, 0, 'opening_proxy_or_missing', batch['session'])
                    continue
                cap = bar['capacity'] if math.isfinite(bar['capacity']) else 0.
                budget = min(cash, last_nav / slots, cap)
                price = bar['open'] * (1 + fees['slippage'] * stress)
                qty = max(0, int(budget / price / 100) * 100)
                while qty and qty * price + market.fee(qty * price, 'stock', Timestamp(day), False, fees) > budget:
                    qty -= 100
                order(day, code, 'buy', None, qty, 'filled' if qty else 'cash_capacity_or_lot', batch['session'])
                if not qty:
                    continue
                gross = qty * price
                charge = market.fee(gross, 'stock', Timestamp(day), False, fees)
                cost = gross + charge
                holdings[code] = dict(quantity=qty, entry_index=i, batch=batch['session'],
                                      release=i, last=bar['close'], cost=cost, proceeds=0., accrued=0.)
                book(day, code, 'buy', qty, -cost, gross=gross, fee=charge, price=price,
                     batch=batch['session'])
        value = 0.
        for code, lot in holdings.items():
            bar = bars[code].get(day)
            if bar:
                lot['last'] = bar['close']
            marks.append(dict(day=day, security=code, quantity=lot['quantity'], price=lot['last'],
                              source='close' if bar else 'previous_close'))
            value += lot['last'] * lot['quantity']
        last_nav = cash + receivable + value
        if cash < -1e-8 or last_nav <= 0:
            raise ValueError('账户现金或净值不符合约束')
        equity.append(dict(day=day, cash=cash, receivable=receivable, nav=last_nav, exposure=value / last_nav))
    peak = initial
    drawdown = 0.
    for row in equity:
        peak = max(peak, row['nav'])
        drawdown = min(drawdown, row['nav'] / peak - 1)
    gross = sum(row.get('gross', 0.) for row in journal)
    fees_total = sum(row.get('fee', 0.) for row in journal)
    metrics = dict(net_return=last_nav / initial - 1, max_drawdown=drawdown,
                   mean_exposure=sum(row['exposure'] for row in equity) / len(equity),
                   turnover=gross / initial, fees=fees_total, open_positions=len(holdings),
                   closed_positions=len(closed), delayed_exit_attempts=sum(
                       row['side'] == 'sell' and row['filled'] < row['requested'] for row in orders))
    status = ('data_limited' if flags - {'risk_constraint_breached'} else
              'risk_constraint_breached' if flags else 'proxy_limited')
    return dict(status=status, flags=sorted(flags), journal=journal, orders=orders, equity=equity,
                marks=marks, closed=closed, metrics=metrics)


def verify(account, initial):
    if not account['equity']:
        return True
    cash, accrued = Decimal(str(initial)), Decimal('0')
    quantities = defaultdict(int)
    by_day, marks = defaultdict(list), defaultdict(list)
    for row in account['journal']:
        by_day[row['day']].append(row)
    for row in account['marks']:
        marks[row['day']].append(row)
    days = [row['day'] for row in account['equity']]
    if days != sorted(set(days)) or not (set(by_day) | set(marks)) <= set(days):
        raise ValueError('账本日期不一致')
    for row in account['equity']:
        day = row['day']
        for entry in by_day[day]:
            if entry['type'] in {'buy', 'sell'}:
                gross = Decimal(str(entry['gross']))
                fee = Decimal(str(entry['fee']))
                if abs(gross - Decimal(str(entry['price'])) * abs(entry['quantity'])) > Decimal('.01'):
                    raise ValueError('成交价格和股数无法重建成交金额')
                expected = -gross - fee if entry['type'] == 'buy' else gross - fee
                if abs(expected - Decimal(str(entry['cash_delta']))) > Decimal('.01'):
                    raise ValueError('成交金额与费用无法重建现金变动')
            cash += Decimal(str(entry['cash_delta']))
            accrued += Decimal(str(entry['receivable_delta']))
            quantities[entry['security']] += entry['quantity']
            if quantities[entry['security']] < 0 or cash < Decimal('-.01'):
                raise ValueError('独立核对发现现金或股数为负')
        values = marks[day]
        observed = {r['security']: r['quantity'] for r in values}
        if len(observed) != len(values) or observed != {c: q for c, q in quantities.items() if q}:
            raise ValueError('独立核对发现持仓数量不一致')
        nav = cash + accrued + sum(Decimal(str(r['price'])) * r['quantity'] for r in values)
        for expected, actual in [(cash, row['cash']), (accrued, row['receivable']), (nav, row['nav'])]:
            if abs(expected - Decimal(str(actual))) > Decimal('.01'):
                raise ValueError('独立核对发现资产金额不一致')
    return True
