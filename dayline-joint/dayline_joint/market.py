"""Adapter for local day bars and official Dayline adjustment helpers."""
from pathlib import Path
import sys


class Market:
    def __init__(self, project, *, capacity_window=20, capacity_fraction=.01):
        import pandas as pd
        self.pd = pd
        self.project = Path(project)
        sys.path.insert(0, str(self.project / 'src'))
        try:
            from dayline_research.desktop.paths import market_paths
            from dayline_research.research import data
            from dayline_research.research.execution import fee, can_fill
        finally:
            sys.path.pop(0)
        self.data = data
        self.fee = fee
        self.can_fill = can_fill
        self.source, self.dirs = market_paths(self.project)
        sh = data.read_day(self.dirs['sh'] / 'sh000001.day', 100)
        sz = data.read_day(self.dirs['sz'] / 'sz399001.day', 100)
        if not sh.index.equals(sz.index):
            raise ValueError('沪深交易日历不同步')
        self.calendar = [d.date().isoformat() for d in sh.index]
        if not self.calendar:
            raise ValueError('缺少本地交易日历')
        self._actions = None
        self._frames = {}
        self._capacity_window = capacity_window
        self._capacity_fraction = capacity_fraction

    def bars(self, code):
        if code in self._frames:
            return self._frames[code]
        market, symbol = code.split('.')
        kind = 'etf' if code == 'sh.510300' else 'stock'
        try:
            raw = self.data.read_day(self.dirs[market] / f'{market}{symbol}.day',
                                     1000 if kind == 'etf' else 100)
        except FileNotFoundError:
            self._frames[code] = {}
            return {}
        if raw.empty:
            self._frames[code] = {}
            return {}
        if self._actions is None:
            self._actions = self.data.decrypt_gbbq(
                self.source / 'T0002/hq_cache/gbbq',
                self.project / 'var/research/references/gbbq_reader.py.reference')
        actions = self._actions
        rows = actions[(actions.market == (1 if market == 'sh' else 0)) & (actions.code == symbol)]
        frame = self.data.apply_actions(raw, rows, kind).reindex(self.pd.to_datetime(self.calendar))
        frame['capacity'] = (frame.amount.shift().rolling(self._capacity_window).mean()
                             * self._capacity_fraction)
        frame = frame.dropna(subset=['close'])
        out = {d.date().isoformat(): row for d, row in frame.to_dict('index').items()}
        self._frames[code] = out
        return out

    def label(self, code, entry, exit):
        prices, benchmark = self.bars(code), self.bars('sh.510300')
        start, end = self.calendar.index(entry), self.calendar.index(exit)
        for bars in (prices, benchmark):
            if any(not bars.get(day) or bars[day]['unsupported'] for day in self.calendar[start:end + 1]):
                return None
        values = [bars[day].get('adj_open') for bars in (prices, benchmark) for day in (entry, exit)]
        import math
        if any(v is None or v <= 0 or not math.isfinite(v) for v in values):
            return None
        a, b, c, d = values
        return (b / a - 1) - (d / c - 1)
