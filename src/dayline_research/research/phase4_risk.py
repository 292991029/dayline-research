"""Descriptive research from date-aligned raw daily prices."""
from datetime import datetime
import math
from pathlib import Path

from dayline_research.desktop.freshness import expected_session
from dayline_research.desktop.paths import market_paths
from .data import read_day
from .source_selection import records


def describe(project, security, cutoff, *, sessions=20, industry=None, industry_snapshot=None):
    if not 2 <= sessions <= 120:
        raise ValueError('观察窗口须为2至120个交易日')
    cutoff = datetime.fromisoformat(cutoff)
    session = expected_session(cutoff)
    _, paths = market_paths(project)

    def prices(key):
        market, code = key.split('.')
        path = paths[market] / (market + code + '.day')
        return read_day(path, 1000 if key == 'sh.510300' else 100).loc[:str(session), 'close']

    benchmark = prices('sh.510300')
    if benchmark.empty or benchmark.index[-1].date() != session or len(benchmark) < sessions + 1:
        raise ValueError('宽基覆盖不足或与决策日不一致')
    window = benchmark.index[-sessions - 1:]

    def stats(series):
        values = series.reindex(window)
        if values.isna().any() or not all(math.isfinite(v) and v > 0 for v in values):
            return {'status': 'insufficient_data'}
        return {'status': 'available', 'return': float(values.iloc[-1] / values.iloc[0] - 1),
                'annualized_volatility': float(values.pct_change().dropna().std() * math.sqrt(252)),
                'max_drawdown': float((values / values.cummax() - 1).min())}

    ma = benchmark.rolling(60).mean().dropna()
    regime = None
    if len(ma) >= 21:
        regime = {'above_ma60': bool(benchmark.iloc[-1] >= ma.iloc[-1]),
                  'ma60_up_20_sessions': bool(ma.iloc[-1] > ma.iloc[-21])}
    stock, broad = stats(prices(security)), stats(benchmark)
    industry_stats = {'status': 'source_missing'}
    if industry:
        try:
            industry_stats = stats(prices(industry))
        except (OSError, ValueError):
            industry_stats = {'status': 'unavailable'}
    concentration = {'status': 'requires_complete_comparable_weights'}
    if industry_snapshot:
        try:
            source, rows = records(Path(industry_snapshot))
            fetched = datetime.fromisoformat(source['retrieved_at'])
            weights = [float(row['最新权重']) for row in rows]
            total = sum(weights)
            codes = {row['证券代码'] for row in rows}
            if (source['status'] == 'ok' and source['requested_security'] == security
                    and fetched <= cutoff and 99.5 <= total <= 100.5 and len(codes) == len(weights)
                    and all(math.isfinite(weight) and weight >= 0 for weight in weights)):
                shares = sorted((weight / total for weight in weights), reverse=True)
                concentration = {'status': 'available', 'index': source['parameters']['symbol'],
                                 'snapshot_at': fetched.isoformat(), 'sha256': source['sha256'],
                                 'top_five': sum(shares[:5]), 'hhi': sum(share ** 2 for share in shares),
                                 'members': len(shares), 'method': '采集时点成份权重归一化'}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return {'schema_version': 1, 'as_of': cutoff.isoformat(), 'security': security,
            'benchmark': 'sh.510300', 'industry_benchmark': industry,
            'start': window[0].date().isoformat(), 'end': window[-1].date().isoformat(),
            'market_state': regime, 'stock': stock, 'market': broad, 'industry': industry_stats,
            'market_excess': stock['return'] - broad['return'] if stock['status'] == 'available' else None,
            'industry_excess': stock['return'] - industry_stats['return']
            if stock['status'] == industry_stats['status'] == 'available' else None,
            'industry_concentration': concentration,
            'method': 'vipdoc 不复权收盘价描述；含除权影响；收益差用于描述，不用于事件归因。'}
