"""Local batch engine and immutable technical reports; UI-independent entry."""

from __future__ import annotations

from dayline_research.desktop.task_control import TaskCancelled

import json
import math
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dayline_research.desktop.store import Store, atomic_text

VERSION = "desktop_v3_trend2"  # Two descriptive MA conditions; historical reports stay immutable.
TZ = timezone(timedelta(hours=8))


def candidates(project: Path, code: str):
    from dayline_research.domain.symbols import normalize_code
    from dayline_research.adapters.tdx_catalog import Tdx360NameCatalog
    from dayline_research.domain.models import Market

    code = normalize_code(code)
    from dayline_research.desktop.paths import market_paths

    source, directories = market_paths(project)
    verified = set(
        tomllib.loads((project / "config/experiment_v1.toml").read_text("utf8"))["etf_codes"]
    )
    matches = []
    for market in [Market.SH, Market.SZ]:
        directory = directories[market.value]
        catalog = Tdx360NameCatalog(
            source / "T0002/hq_cache" / f"{market.value}s.tnf", directory, market
        ).read()
        for item in catalog.entries:
            if item.code != code or not item.day_file_available:
                continue
            stock = (
                market == Market.SH and code.startswith(("600", "601", "603", "605", "688", "689"))
            ) or (
                market == Market.SZ and code.startswith(("000", "001", "002", "003", "300", "301"))
            )
            etf = code in verified
            possible_etf = (
                code.startswith(("15", "51", "56", "58"))
                and item.name
                and "ETF" in item.name.upper()
            )
            if not stock and not etf and not possible_etf:
                continue
            matches.append(
                {
                    "id": item.instrument_id,
                    "code": code,
                    "name": item.name or "名称待核实",
                    "kind": "stock" if stock else "etf",
                    "requires_confirmation": not stock and not etf,
                }
            )
    if not matches:
        raise ValueError("未找到有日线的支持品种。支持沪深股票与已核实的境内股票ETF。")
    return matches


def make_payload(frame, facts, calendar, instrument, replay, previous, actions=None):
    """All inputs end at this report's date. Prices normalize to raw latest C."""
    date = frame.index[-1]
    f = facts.loc[date]
    if f.isna().any():
        raise ValueError("有效历史不足或企业行为需要核查，暂不评级")
    factor = float(frame.adj_close.iloc[-1] / frame.close.iloc[-1])
    c = float(frame.close.iloc[-1])
    highs = frame.adj_high / factor
    lows = frame.adj_low / factor
    closes = frame.adj_close / factor
    atr = float(f.atr14 * c)
    if not math.isfinite(atr) or atr <= 0:
        raise ValueError("波动数据无效")
    support_candidates = []
    resistance_candidates = []
    # Pivots need two following observed bars; only confirmed past pivots count.
    h, l = highs.iloc[-62:].to_numpy(), lows.iloc[-62:].to_numpy()
    for i in range(2, len(h) - 2):
        if l[i] <= min(l[i - 2 : i]) and l[i] <= min(l[i + 1 : i + 3]) and l[i] < c:
            support_candidates.append(float(l[i]))
        if h[i] >= max(h[i - 2 : i]) and h[i] >= max(h[i + 1 : i + 3]) and h[i] > c:
            resistance_candidates.append(float(h[i]))
    support = max(support_candidates) if support_candidates else float(lows.iloc[-20:].min())
    if support >= c:
        support = None
    resistance = min(resistance_candidates) if resistance_candidates else None
    stop = min(c - 2 * atr, support * 0.995) if support else c - 2 * atr
    stop = max(0.001, stop)
    target = c + 2 * (c - stop)
    conditions = {
        "price_above_ma20": bool(f.ma20_gap > 0),
        "ma20_above_ma60": bool(f.ma20_ma60 > 0),
    }
    matched = sum(conditions.values())
    rating = "上行条件满足" if matched == 2 else "上行条件未齐"
    warnings = []
    if bool(frame.unsupported.iloc[-61:].any()):
        warnings.append("最近有未支持企业行为或未解释跳变，评级暂停")
    if instrument["code"].startswith(("300", "301", "688", "689")):
        warnings.append("该板块个股未在首轮主板回测验证")
    if (c - stop) / c > 0.10:
        warnings.append("参考止损距离超过现价10%，波动风险较高")
    if c - float(closes.rolling(20).mean().iloc[-1]) > 2 * atr:
        warnings.append("价格偏离MA20超过2×ATR14，仅作位置提示，不改变均线状态")
    if any("暂停" in w for w in warnings):
        rating = "暂不评级"
    change = "首次记录"
    if previous:
        from dayline_research.desktop.insights import rating_label

        if previous["version"] != VERSION:
            change = f"方法变更：{previous['version']} → {VERSION}；两版标签不作趋势升降比较"
        else:
            change = f"前次 {previous['data_date']}：{rating_label(previous['payload']['rating'])} → 本次：{rating}"

    display = frame.iloc[-500:]
    ma20 = closes.rolling(20).mean()
    ma60 = closes.rolling(60).mean()
    chart = []
    for d, row in display.iterrows():
        chart.append(
            {
                "date": str(d.date()),
                "open": float(row.adj_open / factor),
                "high": float(row.adj_high / factor),
                "low": float(row.adj_low / factor),
                "close": float(row.adj_close / factor),
                "ma20": float(ma20.loc[d]) if math.isfinite(ma20.loc[d]) else None,
                "ma60": float(ma60.loc[d]) if math.isfinite(ma60.loc[d]) else None,
                "volume": float(row.volume),
            }
        )
    events = [
        str(d.date())
        for d in frame.index[(frame.cash_div != 0) | (frame.bonus_ratio != 0) | frame.unsupported]
    ]
    from dayline_research.research.technical_auxiliary import build_auxiliary

    auxiliary = build_auxiliary(frame, actions, instrument["kind"], f)
    return {
        "instrument": instrument["id"],
        "name": instrument["name"],
        "code": instrument["code"],
        "kind": instrument["kind"],
        "data_date": str(date.date()),
        "version": VERSION,
        "replay": replay,
        "rating": rating,
        "conditions": conditions,
        "conditions_met": matched,
        "rating_method": "trend_ma20_ma60_v1",
        "technical_score": None,
        "close": c,
        "horizon": 20,
        "change": change,
        "warnings": warnings,
        "features": {k: float(v) for k, v in f.items()},
        "levels": {
            "support": support,
            "resistance": resistance,
            "stop": stop,
            "target": target,
            "atr14": atr,
        },
        "chart": chart,
        "calendar": [str(d.date()) for d in calendar if d <= date],
        "action_dates": events,
        "auxiliary": auxiliary,
        "text_interface": {"enabled": False, "weight": 0, "evidence": []},
    }


def markdown(payload):
    p = payload
    f = p["features"]
    level = lambda k: "暂无可靠参考" if p["levels"][k] is None else f"{p['levels'][k]:.3f}"
    warnings = "；".join(p["warnings"]) or "本次未发现需要暂停评级的数据异常。"
    from dayline_research.research.technical_auxiliary import auxiliary_markdown

    return (
        f"""# {p["name"]} {p["code"]}｜20交易日技术研究

行情日期：{p["data_date"]}；方法版本：{p["version"]}；记录类型：{"历史补算，不是当时发出的预测" if p["replay"] else "本次实际记录"}。

## 技术状态

**{p["rating"]}**，均线条件满足 {p["conditions_met"]}/2 项。状态与参考价位均不对应买卖指令，不表示胜率。{p["change"]}。

收盘 {p["close"]:.3f}；5日变化 {f["r5"]:.2%}，20日变化 {f["r20"]:.2%}，60日变化 {f["r60"]:.2%}。
价格相对MA20 {f["ma20_gap"]:.2%}；MA20相对MA60 {f["ma20_ma60"]:.2%}；MA20五日斜率 {f["slope20"]:.2%}。
ATR14占价格 {f["atr14"]:.2%}；相对前20日均量变化 {f["volume_ratio"]:.2%}。

## 关键价位（以本行情日实际价格为坐标）

| 项目 | 参考价格 | 依据 |
|---|---:|---|
| 支撑位 | {level("support")} | 最近60根日线已确认低点，或20日低点 |
| 压力位 | {level("resistance")} | 已确认、位于现价上方的最近高点；新高时可能无参考 |
| 参考止损 | {level("stop")} | 现价减2×ATR14与支撑下方0.5%取更低值 |
| 参考止盈 | {level("target")} | 现价加2倍参考风险距离，不是未来价格预测 |

状态仅描述价格>MA20、MA20>MA60两项条件，与首轮回测基线的入场条件一致；这不代表已验证当前止损止盈方案或收益优势。MA20斜率、20日变化和偏离提示只作说明。参考价位仍是未经最优性验证的试行规则。机器学习不参与桌面状态与价位计算。

## 风险与条件

{warnings}

计划观察20个市场交易日，持仓接近30日需复核。证券T+1，当日新买数量不能当日卖出；价格触发不保证能够成交。日线不能判定同一天先止盈还是先止损。

持仓成本不参与证券本身评级。买入时附带的参考方案单独冻结；后续报告不会覆盖原方案。遇到分红、送转或拆合时，旧方案及手工成本需要核对，不能直接比较不同价格坐标。
"""
        + "\n"
        + auxiliary_markdown(p.get("auxiliary"))
    )


class Engine:
    def __init__(self, project: Path, store: Store):
        self.project = Path(project)
        self.store = store

    def context(self):
        import pandas as pd
        from dayline_research.research.data import read_day, decrypt_gbbq
        from dayline_research.desktop.paths import market_paths

        source, directories = market_paths(self.project)
        now = datetime.now(TZ)
        cutoff = pd.Timestamp(now.date())
        if (now.hour, now.minute) < (15, 45):
            cutoff -= pd.Timedelta(days=1)
        sh = read_day(directories["sh"] / "sh000001.day", 100).loc[:cutoff]
        sz = read_day(directories["sz"] / "sz399001.day", 100).loc[:cutoff]
        if not sh.index.equals(sz.index):
            raise ValueError("沪深日历不同步，请先完成行情下载")
        acts = decrypt_gbbq(
            source / "T0002/hq_cache/gbbq",
            self.project / "var/research/references/gbbq_reader.py.reference",
        )
        return directories, sh, acts

    def run(self, progress=lambda value: None):
        from PySide6.QtCore import QLockFile

        lock = QLockFile(str(self.store.root / "batch.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise ValueError("已有分析任务运行中，请等待它完成")
        try:
            summary = self._run(progress)
            from dayline_research.research.alpha.runtime import registry,LEGACY,infer
            if self.store.watches() and registry(self.project)['active'] != LEGACY:
                try:
                    summary['model_reference'] = infer(self.project,
                        [w['id'] for w in self.store.watches()],progress,data_root=self.store.root)
                except TaskCancelled:
                    raise
                except Exception as exc:
                    summary['model_reference_error'] = str(exc)
            return summary
        finally:
            lock.unlock()

    def _run(self, progress):
        from dayline_research.research.data import read_day, apply_actions
        from dayline_research.research.model import features
        import pandas as pd

        watches = self.store.watches()
        if not watches:
            return {"updated": 0, "skipped": 0, "failed": 0, "message": "请先添加六位代码"}
        try:
            directories, benchmark, actions = self.context()
        except Exception as exc:
            for w in watches:
                self.store.status(w["id"], "检查失败", str(exc))
            raise
        summary = {"updated": 0, "skipped": 0, "failed": 0, "reports": 0, "items": []}
        for num, w in enumerate(watches):
            progress(f"{num + 1}/{len(watches)} {w['name']}：检查行情")
            try:
                raw = read_day(
                    directories[w["id"][:2]] / f"{w['id'].replace('.', '')}.day",
                    100 if w["kind"] == "stock" else 1000,
                ).loc[: benchmark.index[-1]]
                if raw.index[-1] != benchmark.index[-1]:
                    self.store.status(
                        w["id"],
                        "行情未更新",
                        f"本证券{raw.index[-1].date()}，市场{benchmark.index[-1].date()}；不能仅凭缺失确认停牌",
                    )
                    summary["skipped"] += 1
                    continue
                if raw.volume.iloc[-1] <= 0:
                    self.store.status(w["id"], "无有效成交", "保留原报告；停牌原因尚未核实")
                    summary["skipped"] += 1
                    continue
                subset = actions[
                    (actions.market == (1 if w["id"].startswith("sh") else 0))
                    & (actions.code == w["code"])
                ]
                frame = apply_actions(raw, subset, w["kind"])
                self._record_quality_events(w, raw, subset, frame)
                facts = features(frame, benchmark.close)
                old = self.store.report(w["id"])
                dates = (
                    frame.index[frame.index >= pd.Timestamp(old["data_date"])]
                    if old
                    else frame.index[-1:]
                )
                count = 0
                latest_rejection = None
                for day in dates:
                    progress(f"{num + 1}/{len(watches)} {w['name']}：分析 {day:%Y-%m-%d}")
                    part = frame.loc[:day]
                    if part.volume.iloc[-1] <= 0:
                        continue
                    if facts.loc[day].isna().any() or bool(part.unsupported.iloc[-61:].any()):
                        if day == raw.index[-1]:
                            latest_rejection = "当前行情存在未核实跳变或企业行为，或有效历史不足；旧报告仅作历史参考"
                        continue
                    from dayline_research.research.technical_auxiliary import (
                        PARAMETERS,
                        VERSION as AUX_VERSION,
                        CAPITAL_CATEGORIES,
                    )

                    current_actions = subset[
                        (subset.date <= int(day.strftime("%Y%m%d")))
                        & subset.category.isin([1, 11, 12, *CAPITAL_CATEGORIES])
                    ]
                    snapshot = {
                        "instrument": w["id"],
                        "divisor": 100 if w["kind"] == "stock" else 1000,
                        "raw": json.loads(raw.loc[:day].to_json(orient="table", date_format="iso")),
                        "benchmark": json.loads(
                            benchmark.close.loc[:day].to_json(date_format="iso")
                        ),
                        "actions": json.loads(current_actions.to_json(orient="records")),
                        "auxiliary_method": {"version": AUX_VERSION, "parameters": PARAMETERS},
                    }
                    sha = self.store.snapshot(snapshot)
                    latest = self.store.report(w["id"])
                    if (
                        latest
                        and latest["data_date"] == str(day.date())
                        and latest["input_hash"] == sha
                        and latest["version"] == VERSION
                    ):
                        continue
                    payload = make_payload(
                        part,
                        facts,
                        benchmark.index,
                        w,
                        day < benchmark.index[-1],
                        latest,
                        current_actions,
                    )
                    if payload["rating"] == "暂不评级":
                        if day == raw.index[-1]:
                            latest_rejection = "；".join(payload["warnings"])
                        continue
                    self.store.save_report(
                        w["id"],
                        str(day.date()),
                        VERSION,
                        sha,
                        payload["replay"],
                        payload,
                        markdown(payload),
                    )
                    self.store.track_plans(w["id"], payload)
                    count += 1
                if count:
                    summary["updated"] += 1
                    summary["reports"] += count
                else:
                    summary["skipped"] += 1
                if latest_rejection:
                    summary["blocked"] = summary.get("blocked", 0) + 1
                    self.store.status(w["id"], "待核查", latest_rejection)
                elif count:
                    self.store.status(
                        w["id"], "已更新", f"生成{count}份报告，行情截至{raw.index[-1].date()}"
                    )
                else:
                    latest = self.store.report(w["id"])
                    if latest and latest["data_date"] == str(raw.index[-1].date()):
                        self.store.status(
                            w["id"], "无新数据", "沿用已保存报告；检查时间不等于行情日期"
                        )
                    else:
                        self.store.status(
                            w["id"], "待核查", "历史不足或近期企业行为未核实，保留原报告"
                        )
                self._settle_outcomes(w, frame, benchmark)
                if not latest_rejection:
                    self._track_position(w)
                summary.setdefault("rating_feedback", {})[w["id"]] = self.store.rating_outcomes(
                    w["id"]
                )
                summary["items"].append({"id": w["id"], "reports": count})
            except TaskCancelled:
                raise
            except Exception as exc:
                summary["failed"] += 1
                self.store.status(w["id"], "处理失败", str(exc))
        return self._save_summary(summary)

    def _record_quality_events(self, w, raw, actions, frame):
        """Keep the evidence prefix ending at each anomaly; later bars cannot change its id."""
        for day in frame.index[frame.unsupported]:
            known_actions = actions[actions.date <= int(day.strftime("%Y%m%d"))]
            source_hash = self.store.snapshot(
                {
                    "instrument": w["id"],
                    "kind": w["kind"],
                    "through": str(day.date()),
                    "raw": json.loads(raw.loc[:day].to_json(orient="table", date_format="iso")),
                    "actions": json.loads(known_actions.to_json(orient="records")),
                    "quality_method": "apply_actions_v1",
                }
            )
            self.store.record_quality_event(
                w["id"],
                str(day.date()),
                source_hash,
                {
                    "reason": "未支持企业行为或未解释价格跳变",
                    "source": "desktop",
                    "status": "pending",
                },
            )

    def _settle_outcomes(self, w, frame, benchmark):
        """Settle fixed-horizon observations without changing their original report."""
        import pandas as pd
        from dayline_research.research.model import fixed_labels

        snapshot_hash = self.store.snapshot(
            {
                "instrument": w["id"],
                "maturity_source": json.loads(
                    frame[["adj_open", "adj_high", "adj_low", "unsupported"]].to_json(
                        orient="table", date_format="iso"
                    )
                ),
            }
        )
        done = {o["report_id"] for o in self.store.outcomes(w["id"])}
        labels = fixed_labels(frame, benchmark.index, 20, w["kind"])
        for rec in self.store.history(w["id"]):
            if rec["id"] in done:
                continue
            d = pd.Timestamp(rec["data_date"])
            if d not in labels.index or pd.isna(labels.loc[d, "net"]):
                continue
            label = labels.loc[d]
            entry = label.entry_date
            end = label.label_end
            origin = self.store.report(w["id"], rec["id"])["payload"]
            factor = float(frame.adj_close.loc[d] / frame.close.loc[d])
            stop, target = origin["levels"]["stop"] * factor, origin["levels"]["target"] * factor
            window = frame.loc[entry:end]
            both = (window.adj_low <= stop) & (window.adj_high >= target)
            outcome = {
                "net_proxy": float(label.net),
                "gross_proxy": float(label.gross),
                "label_end": str(end.date()),
                "max_adverse": float(window.adj_low.min() / frame.adj_open.loc[entry] - 1),
                "stop_touched": bool((window.adj_low <= stop).any()),
                "target_touched": bool((window.adj_high >= target).any()),
                "same_day_order_unknown": bool(both.any()),
                "basis": "20日定开盘代理收益；不代表真实成交或个人持仓结果",
            }
            self.store.save_outcome(rec["id"], snapshot_hash, outcome)

    def _track_position(self, w):
        """Track frozen personal references separately from research observations."""
        latest = self.store.report(w["id"])
        if latest:
            self.store.track_plans(w["id"], latest["payload"])
            from dayline_research.desktop.positions import position

            pos = position(
                self.store.trades(w["id"]),
                latest["payload"]["calendar"],
                latest["data_date"],
                latest["payload"]["close"],
            )
            self.store.save_position_note(w["id"], latest["data_date"], pos)

    def _save_summary(self, summary):
        from dayline_research.research.data_quality_review import backlog

        summary["quality_review"] = backlog(
            self.project / "var/research/longonly_v1",
            self.project / "docs/data_quality_reviews.json",
            self.store.path,
        )
        day = datetime.now(TZ).strftime("%Y-%m-%d")
        atomic_text(
            self.store.root / "runs" / f"{datetime.now(TZ):%Y%m%d_%H%M%S}.json",
            json.dumps(summary, ensure_ascii=False, indent=2),
        )
        atomic_text(
            self.store.root / "runs" / f"{day}_汇总.md",
            f"# 全清单研究检查 {day}\n\n更新 {summary['updated']}，跳过 {summary['skipped']}，失败 {summary['failed']}。\n\n"
            + "\n".join(
                f"- {w['name']} {w['code']}：{w['status']}；{w['detail']}"
                for w in self.store.watches()
            ),
        )
        self.store.backup(self.store.root / "backups" / f"{day}_自动备份.zip")
        return summary
