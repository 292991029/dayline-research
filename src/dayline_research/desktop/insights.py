"""Read-only explanations of saved technical reports; never rewrite history."""

from __future__ import annotations

import re


def rating_label(value):
    return {"偏买入": "趋势偏强", "偏卖出": "趋势偏弱", "中性观察": "中性"}.get(value, value)


def rating_summary(payload):
    label = rating_label(payload["rating"])
    if payload.get("rating_method") == "trend_ma20_ma60_v1":
        return f"{label} · 均线条件 {payload['conditions_met']}/2 项"
    return f"{label} · 历史试行评分 {payload.get('technical_score', '未知')}（非胜率）"


def parse_codes(text):
    codes = [code for code in re.split(r"[\s,，;；、]+", text.strip()) if code]
    if not codes or any(not re.fullmatch(r"[0-9]{6}", code) for code in codes):
        raise ValueError("请用空格、换行或逗号分隔六位数字代码，保留前导零。")
    return list(dict.fromkeys(codes))


def evidence(payload):
    f = payload["features"]
    if payload.get("rating_method") == "trend_ma20_ma60_v1":
        return [
            (name, f"{f[key]:+.2%}", bool(f[key] > 0))
            for name, key in [("价格 > MA20", "ma20_gap"), ("MA20 > MA60", "ma20_ma60")]
        ]
    rules = [
        ("价格 / MA20", "ma20_gap", 15),
        ("MA20 / MA60", "ma20_ma60", 15),
        ("MA20五日斜率", "slope20", 10),
        ("20日涨跌", "r20", 10),
    ]
    rows = [
        (name, f"{f[key]:+.2%}", points if f[key] > 0 else -points) for name, key, points in rules
    ]
    return rows


def comparison(current, previous):
    if not previous:
        return ["首次记录，尚无前次报告可比较。"]
    if current.get("instrument") != previous.get("instrument"):
        raise ValueError("只能比较同一证券的报告")
    method_changed = current.get("rating_method") != previous.get("rating_method")
    lines = [
        f"{previous['data_date']} → {current['data_date']}："
        f"{rating_label(previous['rating'])} → {rating_label(current['rating'])}"
    ]
    if method_changed:
        lines[0] += "；方法已变更，标签不作趋势升降比较。"
    for key, label in [("r20", "20日涨跌"), ("ma20_gap", "价格偏离MA20"), ("atr14", "ATR14波动")]:
        a, b = previous["features"][key], current["features"][key]
        lines.append(f"{label} {a:+.2%} → {b:+.2%}（变化 {(b - a) * 100:+.2f} 个百分点）")
    crossed = [
        label
        for key, label in [
            ("ma20_gap", "价格与MA20关系"),
            ("ma20_ma60", "均线排列"),
            ("slope20", "MA20斜率"),
            ("r20", "20日动量"),
        ]
        if (previous["features"][key] > 0) != (current["features"][key] > 0)
    ]
    lines.append("规则条件改变：" + ("、".join(crossed) if crossed else "四项方向条件均未改变"))
    if any(
        previous["data_date"] < d <= current["data_date"] for d in current.get("action_dates", [])
    ):
        lines.append("期间存在企业行为或异常跳变，暂停跨价格坐标比较参考价位。")
    else:
        for key, label in [
            ("support", "支撑"),
            ("resistance", "压力"),
            ("stop", "参考止损"),
            ("target", "参考止盈"),
        ]:
            a, b = previous["levels"].get(key), current["levels"].get(key)
            if a is not None and b is not None:
                lines.append(f"{label} {a:.3f} → {b:.3f}（{b - a:+.3f}）")
            else:
                lines.append(f"{label}：" + ("暂无可靠参考" if b is None else f"新增参考 {b:.3f}"))
        bars = [
            r
            for r in current.get("chart", [])
            if previous["data_date"] < r["date"] <= current["data_date"]
        ]
        if bars:
            stop, target = previous["levels"].get("stop"), previous["levels"].get("target")
            hit_stop = stop is not None and any(r["low"] <= stop for r in bars)
            hit_target = target is not None and any(r["high"] >= target for r in bars)
            lines.append(
                f"可见区间内前次参考：止损{'曾触及' if hit_stop else '未触及'}；止盈{'曾触及' if hit_target else '未触及'}。日线无法确定盘中先后。"
            )
            if bars[0]["date"] > previous["data_date"] and len(bars) == len(
                current.get("chart", [])
            ):
                lines.append("图表窗口未覆盖全部比较区间，触及检查仅针对可见数据。")
    a, b = previous.get("auxiliary"), current.get("auxiliary")
    if b:
        if not a or a.get("version") != b.get("version"):
            lines.append(
                "新增技术辅助版本：" + b["summary"] + "；旧版缺少同口径数据，不补造历史对比。"
            )
        else:
            lines.append("技术辅助：" + a["summary"] + " → " + b["summary"])
            if a["clock"]["status"] == b["clock"]["status"] == "available":
                lines.append(
                    "逆时钟："
                    + a["clock"]["latest"]["label"]
                    + " → "
                    + b["clock"]["latest"]["label"]
                )
            if a["indicators"]["status"] == b["indicators"]["status"] == "available":
                lines.append(
                    f"MACD双倍柱 {a['indicators']['macd']['histogram']:+.4f} → {b['indicators']['macd']['histogram']:+.4f}"
                )
            lines.append("筹码价位受报告日复权坐标、历史范围及栅格影响，请在各自报告内查看。")
    return lines
