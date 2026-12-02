"""Causal, descriptive price/volume evidence. No I/O or rating mutations.

PUCU arithmetic and chip daily shapes follow the locally inspected TDX kernels.
The report-day adjusted inputs and explicit research conventions are our own;
these outputs must not be presented as a captured TDX panel or validated alpha.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd


VERSION = 'technical_auxiliary_v1'
PARAMETERS = {
    'clock_period': 24, 'clock_price_ignore_pct': 0.0,
    'clock_volume_ignore_pct': 0.0, 'chip_mode': 'triangle',
    'chip_decay': 1.0, 'chip_slots': 1000, 'chip_min_sessions': 60,
    'macd': [12, 26, 9], 'rsi_period': 14, 'kdj': [9, 3, 3],
    'boll_period': 20, 'boll_deviations': 2, 'boll_ddof': 1,
}
CAPITAL_CATEGORIES = (2, 3, 5, 7, 8, 9, 10)


def f32(value):
    return float(np.float32(value))


def clock_means(values, period=24):
    """Round every addition, as in the inspected PUCU float32 helper."""
    values = [f32(v) for v in values]
    result = []
    for start in range(len(values)-period+1):
        total = 0.0
        for value in values[start:start+period]:
            total = f32(total+value)
        result.append(f32(total/period))
    return result


def clock_state(p0, p1, v0, v1, price_ignore=0.0, volume_ignore=0.0):
    p0, p1, v0, v1 = map(f32, (p0, p1, v0, v1))
    dp, dv = f32(p1-p0), f32(v1-v0)
    def direction(delta, previous, ignore):
        threshold = f32(previous*f32(ignore)/100)
        return 0 if abs(delta) <= threshold else (1 if delta > 0 else -1)
    price, volume = direction(dp, p0, price_ignore), direction(dv, v0, volume_ignore)
    codes = {(1, 0): 0, (1, 1): 1, (0, 1): 2, (-1, 1): 3,
             (-1, 0): 4, (-1, -1): 5, (0, -1): 6, (1, -1): 7, (0, 0): 8}
    code = codes[price, volume]
    # The native zero-threshold branch returns 0 for completely flat inputs.
    # Retain that raw code, but do not mislabel flat input as rising in the UI.
    native = 0 if code == 8 and price_ignore == volume_ignore == 0 else code
    labels = {0: '均价升 · 均量平', 1: '均价升 · 均量升', 2: '均价平 · 均量升',
              3: '均价降 · 均量升', 4: '均价降 · 均量平', 5: '均价降 · 均量降',
              6: '均价平 · 均量降', 7: '均价升 · 均量降', 8: '均价量均平'}
    return {'code': code, 'native_code': native, 'label': labels[code],
            'price_direction': price, 'volume_direction': volume}


def clock_evidence(frame):
    n = PARAMETERS['clock_period']
    if len(frame) < n+1:
        return {'status': 'unavailable', 'reason': f'至少需要{n+1}根有效日线。', 'points': []}
    prices = clock_means(frame.close, n)
    volumes = clock_means(frame.volume, n)
    points = []
    for i in range(1, len(prices)):
        state = clock_state(prices[i-1], prices[i], volumes[i-1], volumes[i],
                            PARAMETERS['clock_price_ignore_pct'], PARAMETERS['clock_volume_ignore_pct'])
        points.append({'date': str(frame.index[n-1+i].date()), 'price': prices[i],
                       'volume': volumes[i], **state})
    latest = points[-1]
    streak = 1
    for item in reversed(points[:-1]):
        if item['code'] != latest['code']:
            break
        streak += 1
    return {'status': 'available', 'period': n, 'latest': latest,
            'price_change': prices[-1]/prices[-2]-1,
            'volume_change': volumes[-1]/volumes[-2]-1 if volumes[-2] > 0 else None,
            'state_sessions': streak, 'points': points[-60:],
            'explanation': '横轴为24日平均成交量，纵轴为24日平均收盘价；方向描述均值变化，不直接代表资金流入或买卖点。'}


def tdx_sma(values, n, m=1):
    """Research seed = first finite input. Invalid input breaks the recurrence."""
    out = []
    previous = None
    for value in values:
        if not math.isfinite(float(value)):
            out.append(np.nan)
            previous = None
            continue
        previous = float(value) if previous is None else (float(value)*m+previous*(n-m))/n
        out.append(previous)
    return pd.Series(out, index=values.index, dtype=float)


def indicator_evidence(frame):
    if len(frame) < 60:
        return {'status': 'unavailable', 'reason': '至少需要60根连续有效日线。'}
    close, high, low = frame.close, frame.high, frame.low
    dif = close.ewm(span=12, adjust=False).mean()-close.ewm(span=26, adjust=False).mean()
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = 2*(dif-dea)
    delta = close.diff()
    gains = tdx_sma(delta.clip(lower=0), 14)
    movement = tdx_sma(delta.abs(), 14)
    rsi = 100*gains.div(movement.where(movement != 0))
    rsi = rsi.mask(movement.eq(0), 50.0)
    bottom, top = low.rolling(9).min(), high.rolling(9).max()
    spread = top-bottom
    rsv = ((close-bottom)/spread.where(spread != 0)*100).mask(spread.eq(0), 50.0)
    k = tdx_sma(rsv, 3)
    d = tdx_sma(k, 3)
    j = 3*k-2*d
    middle = close.rolling(20).mean()
    std = close.rolling(20).std(ddof=1)
    upper, lower = middle+2*std, middle-2*std
    width = float(upper.iloc[-1]-lower.iloc[-1])
    position = float((close.iloc[-1]-lower.iloc[-1])/width) if width > 0 else None
    last_hist, previous_hist = float(hist.iloc[-1]), float(hist.iloc[-2])
    if abs(last_hist) < 1e-12:
        label = 'MACD柱接近零轴'
    else:
        label = ('正柱' if last_hist > 0 else '负柱')+('扩张' if abs(last_hist) > abs(previous_hist) else '收敛')
    rsi_value = float(rsi.iloc[-1])
    return {'status': 'available', 'macd': {'dif': float(dif.iloc[-1]), 'dea': float(dea.iloc[-1]),
            'histogram': last_hist, 'previous_histogram': previous_hist, 'label': label},
            'rsi': {'period': 14, 'value': rsi_value,
                    'label': '近期高位' if rsi_value >= 70 else ('近期低位' if rsi_value <= 30 else '中间区域')},
            'kdj': {'k': float(k.iloc[-1]), 'd': float(d.iloc[-1]), 'j': float(j.iloc[-1])},
            'boll': {'middle': float(middle.iloc[-1]), 'upper': float(upper.iloc[-1]),
                     'lower': float(lower.iloc[-1]), 'position': position,
                     'bandwidth': width/float(middle.iloc[-1])},
            'conventions': '研究复算：EMA/SMA以首个有效输入起算；平盘RSI与零振幅RSV取50；BOLL用样本标准差(ddof=1)。公式文本已核对，初始化和边界尚未与TDX全链路对齐。'}


def capital_history(index, actions):
    """Use only effective capital records already dated by each observation.

    GBBQ's overloaded bonus field is f2 (post-event float, in 10,000 shares)
    for these categories. Never backfill with a future record's f0 or today's
    static float. Unknown early observations stay unknown.
    """
    capitals = np.full(len(index), np.nan)
    if actions is None or actions.empty:
        return capitals
    end = int(index[-1].strftime('%Y%m%d'))
    records = actions[actions.category.isin(CAPITAL_CATEGORIES) & (actions.date <= end)]
    records = records.sort_values('date', kind='stable')
    current = np.nan
    records = records.to_dict('records')
    cursor = 0
    for i, date in enumerate(index):
        numeric = int(date.strftime('%Y%m%d'))
        while cursor < len(records) and int(records[cursor]['date']) <= numeric:
            value = float(records[cursor]['bonus'])
            if math.isfinite(value) and value > 0:
                current = f32(value)*10000
            cursor += 1
        capitals[i] = current
    return capitals


def add_chip_shape(histogram, low, high, weight, mode='triangle'):
    if not 0 <= low <= high < len(histogram):
        raise ValueError('筹码价格超出计算栅格')
    if mode == 'uniform':
        histogram[low:high+1] += weight/(high-low+1)
        return
    middle = (low+high)//2
    if middle in (low, high):
        histogram[middle] += weight
        return
    peak = weight/(middle-low)
    rising = np.arange(low, middle)
    falling = np.arange(middle, high+1)
    histogram[low:middle] += (rising-low)*peak/(middle-low)
    histogram[middle:high+1] += (falling-high)*peak/(middle-high)


def chip_evidence(frame, actions, kind):
    if kind != 'stock':
        return {'status': 'unavailable', 'reason': 'ETF缺少已核实的历史流通份额，暂不生成筹码估算。', 'histogram': []}
    capitals = capital_history(frame.index, actions)
    known = np.flatnonzero(np.isfinite(capitals) & (capitals > 0))
    if not len(known):
        return {'status': 'unavailable', 'reason': '缺少当时有效的历史流通股本，不用当前股本倒填。', 'histogram': []}
    start = int(known[0])
    used = frame.iloc[start:]
    if len(used) < PARAMETERS['chip_min_sessions']:
        return {'status': 'unavailable', 'reason': f'有历史股本支持的日线仅{len(used)}根，至少需要60根。', 'histogram': []}
    # Research policy: adjusted history in report-day raw-price coordinates.
    # Fix this grid using only the current report's prefix, never future highs.
    scale = 1000 if float(used.low.min()) < 1 else 100
    maximum = int(max(f32(h)*scale+0.503000020980835 for h in used.high))
    step = max(1, (maximum+1000)//1000)
    histogram = np.zeros(1000, dtype=float)
    for (_, row), capital in zip(used.iterrows(), capitals[start:]):
        if not math.isfinite(capital) or capital <= 0:
            return {'status': 'unavailable', 'reason': '历史股本序列有缺口，暂停筹码估算。', 'histogram': []}
        alpha = min(1.0, float(row.volume)*PARAMETERS['chip_decay']/capital)
        histogram *= 1-alpha
        lo, hi = int(f32(row.low)*scale/step), int(f32(row.high)*scale/step)
        add_chip_shape(histogram, lo, hi, float(row.volume), PARAMETERS['chip_mode'])
    total = float(histogram.sum())
    if not math.isfinite(total) or total <= 0:
        return {'status': 'unavailable', 'reason': '没有有效的筹码分布权重。', 'histogram': []}
    proportions = histogram/total
    cumulative = np.cumsum(proportions)
    def quantile(value):
        return int(np.searchsorted(cumulative, value))*step/scale
    close = float(frame.close.iloc[-1])
    cutoff = min(999, max(0, int(f32(close)*scale/step)))
    lower70, upper70 = quantile(.15), quantile(.85)
    label = '位于70%估计成本区间内'
    if close > upper70:
        label = '高于70%估计成本区间'
    elif close < lower70:
        label = '低于70%估计成本区间'
    return {'status': 'available', 'label': label, 'close': close,
            'median_cost': quantile(.5), 'cost70': [lower70, upper70],
            'cost90': [quantile(.05), quantile(.95)],
            'profit_ratio': min(1.0, max(0.0, float(cumulative[cutoff]))), 'capital_shares': float(capitals[-1]),
            'history_start': str(used.index[0].date()), 'sessions': len(used),
            'grid_step': step/scale, 'mode': PARAMETERS['chip_mode'], 'decay': PARAMETERS['chip_decay'],
            'histogram': [{'price': i*step/scale, 'proportion': float(p)} for i, p in enumerate(proportions) if p > 0],
            'limitations': ['成交分布和换手衰减模型估计，不是实际股东持仓或主力成本。',
                            '使用报告日价格坐标与当时有效股本；加载起点、复权输入会改变结果，尚未与TDX实际画面对齐。',
                            '成本中位数为50%分位；区间为分布分位范围，不代表必然支撑或压力。']}


def build_auxiliary(frame, actions, kind, primary):
    """Caller supplies a report-date prefix; future records are also filtered here."""
    part = frame[frame.segment == frame.segment.iloc[-1]].copy() if 'segment' in frame else frame.copy()
    factor = float(part.adj_close.iloc[-1]/part.close.iloc[-1])
    for field in ('open', 'high', 'low', 'close'):
        part[field] = part['adj_'+field]/factor
    clock = clock_evidence(part)
    indicators = indicator_evidence(part)
    chip = chip_evidence(part, actions, kind)
    supporting, conflicts, observe = [], [], []
    strong = primary['ma20_gap'] > 0 and primary['ma20_ma60'] > 0
    weak = primary['ma20_gap'] <= 0 and primary['ma20_ma60'] <= 0
    if strong:
        supporting.append('价格在MA20上方，MA20高于MA60，基础趋势偏强。')
    elif weak:
        supporting.append('价格不高于MA20，MA20不高于MA60，基础趋势偏弱。')
    else:
        observe.append('价格与中短期均线结构尚未同向。')
    if clock['status'] == 'available':
        latest = clock['latest']
        if latest['price_direction'] > 0 and latest['volume_direction'] > 0:
            message=f"24日均价与均量同时上升，该状态持续{clock['state_sessions']}个交易日。"
            if weak:
                conflicts.append(message+'但基础均线结构仍偏弱。')
            else:
                supporting.append(message)
        elif strong and latest['volume_direction'] < 0:
            conflicts.append('基础趋势偏强，但24日均量下降，量能尚未同步。')
        elif latest['price_direction'] < 0 and latest['volume_direction'] > 0:
            message='24日均价下降、均量增加，需要观察下行量价状态能否缓解。'
            (conflicts if strong else observe).append(message)
        elif strong and latest['price_direction'] < 0:
            conflicts.append('基础趋势偏强，但24日平均价格下降，两个观察窗口存在分歧。')
        else:
            observe.append('量价状态：'+latest['label']+'。')
    if indicators['status'] == 'available':
        macd = indicators['macd']
        if strong and macd['histogram'] < 0:
            conflicts.append('均线趋势偏强，但MACD为负柱，趋势与短期动量有分歧。')
        elif macd['histogram'] > 0:
            if weak:
                conflicts.append('MACD出现正柱修复，但基础均线结构仍偏弱，尚未确认趋势反转。')
            else:
                supporting.append('MACD为正柱；它与均线同源，不作为独立票数加分。')
        elif weak and macd['histogram'] < 0:
            supporting.append('MACD为负柱，与偏弱的基础趋势同向。')
        if indicators['rsi']['value'] >= 70:
            observe.append('RSI14处于近期高位，观察动量能否持续；不据此直接判定下跌。')
        elif indicators['rsi']['value'] <= 30:
            observe.append('RSI14处于近期低位，观察是否修复；不据此直接判定反弹。')
    if chip['status'] == 'available':
        observe.append(f"估计70%成本区间{chip['cost70'][0]:.3f}—{chip['cost70'][1]:.3f}，观察价格在该区域附近的持续表现。")
    unavailable = [name for name, result in [('筹码', chip), ('逆时钟', clock), ('动量', indicators)] if result['status'] != 'available']
    summary = ('存在分歧，继续观察' if conflicts else '部分证据缺失' if unavailable
               else '趋势偏强，结合量价观察' if strong else '趋势偏弱，关注风险' if weak
               else '趋势未明确，继续观察')
    conditions = ['后续均价与均量能否持续同向；均值变化不等于当日涨跌或放量。',
                  'MACD柱值方向和扩张/收敛是否与基础趋势一致。']
    if chip['status'] == 'available':
        conditions.append('价格进入或离开估计成本密集区后，是否有持续的价格与成交量响应。')
    return {'version': VERSION, 'data_date': str(part.index[-1].date()), 'parameters': dict(PARAMETERS),
            'role': '辅助解释，不加权、不修改基础评级与参考价位；新增证据的样本外增益尚未验证。',
            'price_basis': '沿用项目因果复权序列，归一到本报告日实际价格坐标。',
            'summary': summary, 'supporting': supporting, 'conflicts': conflicts, 'observe': observe,
            'watch_conditions': conditions, 'unavailable': unavailable,
            'clock': clock, 'chip': chip, 'indicators': indicators}


def auxiliary_markdown(auxiliary):
    if not auxiliary:
        return '## 技术辅助\n\n此历史版本尚无辅助证据；更新分析后另存新版本。\n'
    a = auxiliary
    lines = ['## 技术辅助｜量价、成本与动量', '', '**'+a['summary']+'**', '', a['role'], '']
    for title, key in [('支持依据', 'supporting'), ('冲突与风险', 'conflicts'), ('待观察', 'observe'), ('后续确认条件', 'watch_conditions')]:
        lines.extend(['### '+title, ''])
        lines.extend('- '+text for text in a[key])
        if not a[key]:
            lines.append('本次未列出该类证据；不代表风险为零。')
        lines.append('')
    clock, chip, indicators = a['clock'], a['chip'], a['indicators']
    if clock['status'] == 'available':
        last = clock['latest']
        lines.extend([f"逆时钟（24日）：{last['label']}；均价{last['price']:.3f}，均量{last['volume']/10000:.2f}万股/份。", ''])
    else:
        lines.extend(['逆时钟不可用：'+clock['reason'], ''])
    if chip['status'] == 'available':
        lines.extend([f"筹码估算：成本中位数{chip['median_cost']:.3f}；70%区间{chip['cost70'][0]:.3f}—{chip['cost70'][1]:.3f}；90%区间{chip['cost90'][0]:.3f}—{chip['cost90'][1]:.3f}；估计获利比例{chip['profit_ratio']:.2%}。",
                      f"起点{chip['history_start']}，{chip['sessions']}根日线；三角形分布，换手衰减系数{chip['decay']:.1f}。", ''])
        lines.extend('- '+text for text in chip['limitations'])
    else:
        lines.extend(['筹码不可用：'+chip['reason'], ''])
    if indicators['status'] == 'available':
        m, k, b = indicators['macd'], indicators['kdj'], indicators['boll']
        lines.extend(['', f"MACD(12,26,9)：DIF {m['dif']:.4f} / DEA {m['dea']:.4f} / 双倍柱 {m['histogram']:.4f}（{m['label']}）；RSI14 {indicators['rsi']['value']:.2f}。",
                      f"KDJ(9,3,3)：K {k['k']:.2f} / D {k['d']:.2f} / J {k['j']:.2f}；BOLL(20,2)：下轨 {b['lower']:.3f} / 中轨 {b['middle']:.3f} / 上轨 {b['upper']:.3f}。", '', indicators['conventions']])
    else:
        lines.extend(['动量不可用：'+indicators['reason'], ''])
    lines.extend(['', a['price_basis'], '计算只使用所选行情日及之前记录；历史补算使用当前本地资料快照，尚未核验资料首次发布日期。价格与成交量派生指标存在相关性，不能将一致项数解释为胜率。', ''])
    return '\n'.join(lines)
