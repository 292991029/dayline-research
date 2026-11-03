"""Long-only cash ledger: next-open orders, T+1, reusable sale proceeds.

Daily bars cannot establish queue priority. A conservative opening-change gate
is an explicit approximation, not a reconstruction of exchange limit prices.
Dividends remain a non-spendable receivable; bonus shares wait 10 sessions.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def fee(value: float, kind: str, date: pd.Timestamp, sell: bool, cfg: dict) -> float:
    total = max(cfg['minimum_commission'], value * cfg['commission'])
    if kind == 'stock':
        total += value * cfg['stock_transfer_fee']
        if sell:
            total += value * (.001 if date < pd.Timestamp('2023-08-28') else .0005)
    return total


def can_fill(row: dict | None, kind: str, sell: bool) -> bool:
    if row is None or row['open'] <= 0 or row['volume'] <= 0 or not np.isfinite(row['reference']):
        return False
    change = row['open']/row['reference'] - 1
    # Conservative proxies for missing historical ST flags and exact limits.
    gate = .045 if kind == 'stock' else .095
    return change > -gate if sell else change < gate


def summarize_equity(equity: list[dict], trades: list[dict], initial: float) -> dict:
    nav = np.array([initial] + [r['nav'] for r in equity])
    returns = nav[1:] / nav[:-1] - 1
    days = len(equity)
    dd = nav / np.maximum.accumulate(nav) - 1
    rets = np.array([t['return'] for t in trades])
    return {'total_return': float(nav[-1]/initial-1),
            'annualized_return': float((nav[-1]/initial)**(252/max(days,1))-1),
            'max_drawdown': float(dd.min()),
            'sharpe': float(returns.mean()/returns.std()*np.sqrt(252)) if returns.std() > 1e-12 else 0.,
            'trades': len(trades), 'win_rate': float((rets > 0).mean()) if len(rets) else None,
            'mean_trade_return': float(rets.mean()) if len(rets) else None,
            'mean_holding_sessions': float(np.mean([t['holding_sessions'] for t in trades])) if trades else None,
            'over_30_sessions': sum(t['holding_sessions'] > 30 for t in trades),
            't1_violations': sum(t['holding_sessions'] < 1 for t in trades),
            'min_cash': float(min([initial] + [r['cash'] for r in equity])),
            'mean_exposure': float(np.mean([r['exposure'] for r in equity])) if equity else 0.}


def simulate(bars: dict[str, pd.DataFrame], signals: pd.DataFrame, calendar: pd.DatetimeIndex,
             start: str, end: str, horizon: int, kind: str, cfg: dict,
             threshold: float = .5, mode: str = 'ml', slip_multiplier: float = 1.) -> dict:
    dates = calendar[(calendar >= pd.Timestamp(start)) & (calendar <= pd.Timestamp(end))]
    calendar_pos = {d: i for i, d in enumerate(calendar)}
    records = {code: f.to_dict('index') for code, f in bars.items()}
    prior = {calendar[i]: calendar[i-1] for i in range(1, len(calendar))}
    signals_by_date = {d: g for d, g in signals.groupby('date', sort=False)}
    cash, receivable = cfg['initial_cash'], 0.
    positions, trades, equity, blocked = {}, [], [], {'entry': 0, 'exit': 0, 'unsupported_held': 0}
    for date in dates:
        idx = calendar_pos[date]
        # Events affect yesterday's holdings, before any new orders.
        for code, pos in list(positions.items()):
            row = records[code].get(date)
            if row is not None:
                if row['unsupported']:
                    blocked['unsupported_held'] += 1
                div = pos['shares'] * row['cash_div'] * (.8 if kind == 'stock' else 1.)
                receivable += div
                pos['dividends'] += div
                bonus = pos['shares'] * row['bonus_ratio']
                if bonus:
                    # Fractional bonus shares kept as economic entitlement.
                    pos['shares'] += bonus
                    pos['bonus_release'] = max(pos['bonus_release'], idx+(10 if kind == 'stock' else 1))
        # Sells go first: sale proceeds are immediately available to buy.
        for code, pos in list(positions.items()):
            if idx < pos['entry_idx'] + horizon or idx <= pos['entry_idx'] or idx < pos['bonus_release']:
                continue
            row = records[code].get(date)
            if not can_fill(row, kind, True):
                blocked['exit'] += 1
                continue
            value = pos['shares'] * row['open'] * (1-cfg['slippage']*slip_multiplier)
            proceeds = value - fee(value, kind, date, True, cfg)
            cash += proceeds
            trades.append({'code': code, 'entry': str(pos['date'].date()), 'exit': str(date.date()),
                           'holding_sessions': idx-pos['entry_idx'], 'cost': pos['cost'],
                           'proceeds': proceeds, 'dividends': pos['dividends'],
                           'return': (proceeds+pos['dividends'])/pos['cost']-1})
            del positions[code]
        # No forced sale on final sample day; reserve 30-session runway for new entries.
        candidate = signals_by_date.get(prior.get(date))
        if candidate is not None and idx + 30 <= calendar_pos[dates[-1]]:
            if mode == 'ml':
                candidate = candidate[candidate.probability >= threshold]
                candidate = candidate.sort_values(['probability', 'code'], ascending=[False, True])
            elif mode == 'trend':
                candidate = candidate[(candidate.ma20_gap > 0) & (candidate.ma20_ma60 > 0)]
                candidate = candidate.sort_values(['r20', 'code'], ascending=[False, True])
            elif mode == 'passive':
                candidate = candidate.sort_values('code')
            else:
                raise ValueError(mode)
            for row_sig in candidate.to_dict('records'):
                code = row_sig['code']
                if len(positions) >= cfg['slots']:
                    break
                if code in positions:
                    continue
                row = records[code].get(date)
                if not can_fill(row, kind, False):
                    blocked['entry'] += 1
                    continue
                # Budget uses previous close marks; no today's close in sizing.
                previous = prior.get(date)
                marked = sum(p['shares'] * records[c].get(date, {}).get('reference',
                    records[c].get(previous, {}).get('close', p['last'])) for c,p in positions.items())
                budget = min(cash, (cash+receivable+marked)/cfg['slots'])
                price = row['open']*(1+cfg['slippage']*slip_multiplier)
                shares = int((budget-cfg['minimum_commission'])/price/100)*100
                while shares > 0 and shares*price + fee(shares*price, kind, date, False, cfg) > budget:
                    shares -= 100
                if shares <= 0:
                    continue
                cost = shares*price + fee(shares*price, kind, date, False, cfg)
                cash -= cost
                if row['unsupported']:
                    blocked['unsupported_held'] += 1
                positions[code] = {'shares': shares, 'entry_idx': idx, 'date': date,
                    'cost': cost, 'dividends': 0., 'last': row['close'], 'bonus_release': idx}
        if cash < -1e-7:
            raise AssertionError('Negative cash / leverage')
        value = sum(pos['shares']*records[code].get(date, {}).get('close',pos['last']) for code,pos in positions.items())
        nav = cash+receivable+value
        equity.append({'date': str(date.date()), 'nav': nav, 'cash': cash,
                       'dividend_receivable': receivable, 'exposure': value/nav, 'positions': len(positions)})
        for code, pos in positions.items():
            if date in records[code]:
                pos['last'] = records[code][date]['close']
    metrics = summarize_equity(equity, trades, cfg['initial_cash'])
    metrics.update({'open_positions': len(positions), 'blocked': blocked,
                    'unrealized_over_30': sum(calendar_pos[dates[-1]]-p['entry_idx'] > 30 for p in positions.values())})
    return {'metrics': metrics, 'equity': equity, 'trades': trades,
            'open_positions': {c: {'entry': str(p['date'].date()), 'shares': p['shares'],
                                  'age': calendar_pos[dates[-1]]-p['entry_idx']} for c,p in positions.items()}}
