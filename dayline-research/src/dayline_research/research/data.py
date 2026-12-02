"""Local immutable market-data readers and causal corporate-action transforms.

GBBQ layout and expanded key material reference: rainx/pytdx GbbqReader.
The reference is parsed as an AST literal, never executed or imported.
"""
from __future__ import annotations

import ast
import hashlib
import struct
from pathlib import Path

import numpy as np
import pandas as pd

DAY_DTYPE = np.dtype([(n, t) for n, t in zip(
    ['date', 'open', 'high', 'low', 'close', 'amount', 'volume', 'reserved'],
    ['<u4'] * 5 + ['<f4', '<u4', '<u4'])])


def read_stable(path: Path) -> bytes:
    before = path.stat()
    blob = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f'Source changed during read: {path}')
    return blob


def fingerprint(path: Path) -> dict:
    blob = read_stable(path)
    return {'path': str(path), 'bytes': len(blob), 'sha256': hashlib.sha256(blob).hexdigest()}


def read_day(path: Path, divisor: int) -> pd.DataFrame:
    blob = read_stable(path)
    if not blob or len(blob) % 32:
        raise ValueError(f'Invalid DAY length: {path}')
    frame = pd.DataFrame(np.frombuffer(blob, dtype=DAY_DTYPE))
    frame.index = pd.to_datetime(frame.pop('date').astype(str), format='%Y%m%d')
    if frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
        raise ValueError(f'Invalid date sequence: {path}')
    for col in ['open', 'high', 'low', 'close']:
        frame[col] = frame[col].astype(float) / divisor
    if not np.isfinite(frame[['open', 'high', 'low', 'close', 'amount']]).all().all():
        raise ValueError(f'Nonfinite DAY: {path}')
    invalid = (frame.low <= 0) | (frame.high < frame[['open', 'close', 'low']].max(axis=1)) | (frame.low > frame[['open', 'close']].min(axis=1))
    if invalid.any():
        raise ValueError(f'Invalid OHLC: {path}, count={invalid.sum()}')
    return frame


def read_names(root: Path, market: str) -> dict[str, str]:
    blob = read_stable(root / 'T0002/hq_cache' / f'{market}s.tnf')
    if (len(blob) - 50) % 360:
        raise ValueError('Unknown TNF format')
    names = {}
    for off in range(50, len(blob), 360):
        rec = blob[off:off+360]
        try:
            code = rec[:6].decode('ascii')
            name = rec[31:47].split(b'\0')[0].decode('gb18030')
        except UnicodeDecodeError:
            continue
        if code.isdigit() and len(code) == 6:
            names[code] = name
    return names


def decrypt_gbbq(path: Path, reference: Path) -> pd.DataFrame:
    tree = ast.parse(reference.read_text('utf8'))
    literals = [ast.literal_eval(n.value) for n in ast.walk(tree)
                if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id == 'hexdump_keys']
    if len(literals) != 1:
        raise ValueError('Missing reference key literal')
    keys = np.frombuffer(bytes.fromhex(literals[0]), dtype='<u4')
    blob = read_stable(path)
    count = struct.unpack_from('<I', blob)[0]
    if len(blob) != 4 + count * 29 or len(keys) < 1042:
        raise ValueError('Unknown GBBQ format')
    records = np.frombuffer(blob, dtype=np.uint8, offset=4).reshape(-1, 29).copy()
    blocks = records[:, :24].copy().reshape(-1, 8).copy().view('<u4').reshape(-1, 2)
    left = blocks[:, 0] ^ keys[17]
    right = blocks[:, 1].copy()
    for j in range(16, 0, -1):
        val = keys[18 + (left >> 24)] + keys[274 + ((left >> 16) & 255)]
        val = (val ^ keys[530 + ((left >> 8) & 255)]) + keys[786 + (left & 255)]
        left, right = right ^ val ^ keys[j], left
    blocks[:, 0] = right ^ keys[0]
    blocks[:, 1] = left
    records[:, :24] = blocks.view('u1').reshape(-1, 24)
    dtype = np.dtype([('market', 'u1'), ('code', 'S7'), ('date', '<u4'), ('category', 'u1'),
                      ('cash', '<f4'), ('rights_price', '<f4'), ('bonus', '<f4'), ('rights', '<f4')])
    frame = pd.DataFrame(np.frombuffer(records.tobytes(), dtype=dtype))
    frame['code'] = frame.code.str.decode('ascii').str.rstrip('\0')
    valid = frame.code.str.fullmatch(r'\d{6}') & frame.market.isin([0, 1, 2]) & frame.date.between(19000101, 21001231)
    if not valid.all() or not np.isfinite(frame[['cash', 'rights_price', 'bonus', 'rights']]).all().all():
        raise ValueError(f'GBBQ decryption failed validation: {int((~valid).sum())}')
    return frame


def apply_actions(raw: pd.DataFrame, actions: pd.DataFrame, kind: str = 'stock') -> pd.DataFrame:
    """Forward-only price index. Unsupported events reset features from that date.

    Cash and bonus events use ex-right theoretical reference. Dividend tax is
    charged in the execution ledger, not in the feature index. No future event
    changes an earlier feature. Category 1 rights and split categories 11/12
    need a fuller settlement adapter and are explicitly marked unsupported.
    """
    out = raw.copy()
    out['cash_div'] = 0.0
    out['bonus_ratio'] = 0.0
    out['unsupported'] = False
    factor = np.ones(len(raw))
    unsupported_dates = set()
    for rec in actions.to_dict('records'):
        date = pd.Timestamp(str(rec['date']))
        if date < raw.index[0] or date > raw.index[-1]:
            continue
        idx = raw.index.searchsorted(date)
        if rec['category'] == 1:
            if rec['rights'] != 0 or rec['cash'] < 0 or rec['bonus'] < 0:
                unsupported_dates.add(idx)
                continue
            cash, bonus = rec['cash'] / 10, rec['bonus'] / 10
            out.iloc[idx, out.columns.get_loc('cash_div')] += cash
            out.iloc[idx, out.columns.get_loc('bonus_ratio')] += bonus
        elif rec['category'] == 11 and kind == 'etf' and 0.01 < rec['bonus'] < 100:
            # GBBQ fund split field is new shares per old share, not per ten.
            old = out.iloc[idx, out.columns.get_loc('bonus_ratio')]
            out.iloc[idx, out.columns.get_loc('bonus_ratio')] = (1+old)*rec['bonus']-1
        elif rec['category'] in [11, 12]:
            unsupported_dates.add(idx)
    scale = 1.0
    for i in range(len(raw)):
        if i and (out.cash_div.iloc[i] or out.bonus_ratio.iloc[i]):
            theoretical = (raw.close.iloc[i-1] - out.cash_div.iloc[i]) / (1 + out.bonus_ratio.iloc[i])
            if theoretical <= 0:
                raise ValueError('Invalid corporate-action reference')
            scale *= raw.close.iloc[i-1] / theoretical
        factor[i] = scale
        if i in unsupported_dates:
            out.iloc[i, out.columns.get_loc('unsupported')] = True
    out['reference'] = raw.close.shift(1) * pd.Series(factor, index=raw.index).shift(1) / factor
    for col in ['open', 'high', 'low', 'close']:
        out['adj_' + col] = out[col] * factor
    # Flag an unverified discontinuity when no supported adjustment explains it.
    unexplained = out.adj_close.pct_change(fill_method=None).abs() > (.35 if kind == 'etf' else .25)
    out.loc[unexplained, 'unsupported'] = True
    out['segment'] = out.unsupported.cumsum()
    return out
