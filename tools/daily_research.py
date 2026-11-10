"""Six-digit input, fixed local page, immutable shadow predictions and feedback.

No scheduled task or API call is created. ML outputs are research-only and failed
the first holdout gate; this tool records them without turning them into orders.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import pandas as pd
from dayline_research.research.data import (
    read_names,
    read_day,
    decrypt_gbbq,
    apply_actions,
    fingerprint,
)
from dayline_research.research.model import FEATURES, features, fixed_labels, predict
from dayline_research.research.context import overlay
from dayline_research.research.learning import ObservationStore, model_validation
from dayline_research.domain.symbols import normalize_code

# BEGIN PATH-REDACTED: TDX_ROOT; see docs/PATH_REDACTION.md
SOURCE = Path("%TDX_ROOT%")
# END PATH-REDACTED: TDX_ROOT
EXPERIMENT = ROOT / "var/research/longonly_v1"
TZ = timezone(timedelta(hours=8))


def load_json(path):
    return json.loads(path.read_text("utf8"))


def homepage(rows: list[dict], as_of: str):
    body = "".join(
        "<tr>"
        + "".join(
            "<td>" + html.escape(str(row[key])) + "</td>"
            for key in [
                "code",
                "name",
                "state",
                "r5",
                "r20",
                "ml_probability",
                "horizon",
                "last_completed_week",
            ]
        )
        + "</tr>"
        for row in rows
    )
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>日线研究首页</title><style>body{font:16px/1.7 system-ui;max-width:1150px;margin:40px auto;padding:0 20px;background:#f6f8fb;color:#152638}a{color:#07559d}table{border-collapse:collapse;width:100%;background:white}th,td{border-bottom:1px solid #dde4eb;padding:10px;text-align:left}aside{padding:18px;background:#fff2d8}h1{font-size:30px}.scroll{overflow:auto}</style>
    <h1>日线研究首页</h1><p>数据截至 ASOF · 单边做多参考 · 证券 T+1 · 计划持有不超过30交易日</p>
    <aside>机器学习按模型对应的独立验证证据显示状态；无证据时不判通过。概率始终为影子研究输出，不触发交易。行业文本权重当前为0。</aside>
    <p><a href="策略审阅.md">查看策略与真实回测报告（Markdown）</a> · <a href="docs/RESEARCH_METHOD_V1.md">公式与计算口径</a> · <a href="docs/LONG_TERM_LEARNING.md">长期学习与使用方法</a></p>
    <div class="scroll"><table><thead><tr><th>六位代码</th><th>名称</th><th>技术状态</th><th>5日变化</th><th>20日变化</th><th>影子模型正收益概率</th><th>模型窗口</th><th>最近完成周</th></tr></thead><tbody>ROWS</tbody></table></div>
    <p>状态由 MA20/MA60 与价格关系给出。预测标签为下一交易日开盘起指定窗口的成本后正收益，不代表保证胜率。最新未完成周不纳入完成周状态。</p>
    <p>本页是本地文件。行情由你手动更新；生成记录不会自行训练或修改模型。</p></html>"""
    (ROOT / "研究首页.html").write_text(
        page.replace("ASOF", html.escape(as_of)).replace("ROWS", body), "utf8"
    )


def run(
    codes: list[str], selected_name: str | None = None, preview_only: bool = False, legacy=False
):
    from dayline_research.research.alpha.runtime import registry, LEGACY, infer

    if not legacy and registry(ROOT)["active"] != LEGACY:
        from dayline_research.desktop.service import candidates
        from dayline_research.domain.symbols import normalize_code

        requested = []
        for code in codes:
            matches = candidates(ROOT, normalize_code(code))
            if selected_name:
                matches = [r for r in matches if r["name"] == selected_name]
            if len(matches) != 1:
                raise ValueError(f"{code} 存在歧义，请使用 --name 指定名称")
            requested.append(matches[0]["id"])
        result = infer(
            ROOT, requested or None, record=not preview_only, data_root=ROOT / "var/desktop"
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    from dayline_research.research.task_lock import research_lock

    with research_lock(ROOT, "shadow_observation"):
        return _run(codes, selected_name, preview_only)


def _run(codes: list[str], selected_name: str | None = None, preview_only: bool = False):
    codes = list(dict.fromkeys(normalize_code(c) for c in codes))
    if not codes:
        raise ValueError("请提供六位代码，例如：python tools/daily_research.py 600519 510300")
    model_path = EXPERIMENT / "final_models.json"
    models = load_json(model_path)
    choices = load_json(EXPERIMENT / "selection.json")["choices"]
    model_id = hashlib.sha256(model_path.read_bytes()).hexdigest()[:16]
    validations = {
        kind: model_validation(EXPERIMENT, model_path, kind, choice["horizon"])
        for kind, choice in choices.items()
    }
    now = datetime.now(TZ)
    # Treat today's bars as incomplete until after 15:45 local time.
    cutoff = pd.Timestamp(now.date())
    if (now.hour, now.minute) < (15, 45):
        cutoff -= pd.Timedelta(days=1)
    benchmark = read_day(SOURCE / "vipdoc/sh/lday/sh000001.day", 100).loc[:cutoff]
    as_of = benchmark.index[-1]
    calendar = list(benchmark.index.strftime("%Y-%m-%d"))
    names = {m: read_names(SOURCE, m) for m in ["sh", "sz"]}
    acts = decrypt_gbbq(
        SOURCE / "T0002/hq_cache/gbbq", ROOT / "var/research/references/gbbq_reader.py.reference"
    )
    studied = {x["id"] for x in load_json(EXPERIMENT / "universe.json")}
    rows, observations = [], []
    choices_path = ROOT / "var/data/code_choices.json"
    saved = load_json(choices_path) if choices_path.exists() else {}
    for code in codes:
        matches = [m for m in ["sh", "sz"] if code in names[m]]
        if selected_name and len(codes) == 1:
            matches = [m for m in matches if names[m][code] == selected_name]
        elif code in saved:
            matches = [m for m in matches if m + "." + code == saved[code]]
        if len(matches) != 1:
            options = [names[m].get(code) for m in matches]
            raise ValueError(f"{code} 名称存在歧义或缺失，请指定想研究的证券名称：{options}")
        market = matches[0]
        if selected_name and len(codes) == 1 and not preview_only:
            saved[code] = market + "." + code
        configured = load_json(EXPERIMENT / "manifest.json")["config"]["etf_codes"]
        if code in configured:
            kind = "etf"
        elif (market == "sh" and code.startswith(("600", "601", "603", "605"))) or (
            market == "sz" and code.startswith(("000", "001", "002", "003"))
        ):
            kind = "stock"
        else:
            raise ValueError(f"{code} 尚未验证为本轮主板股票或境内股票ETF，需要补充品种元数据")
        path = SOURCE / "vipdoc" / market / "lday" / f"{market}{code}.day"
        raw = read_day(path, 100 if kind == "stock" else 1000).loc[:as_of]
        if raw.index[-1] != as_of:
            raise ValueError(f"{code} 行情落后于市场截至日，不能生成正常研究状态")
        if raw.volume.iloc[-1] <= 0:
            raise ValueError(f"{code} 当日无有效成交量")
        a = acts[(acts.market == (1 if market == "sh" else 0)) & (acts.code == code)]
        frame = apply_actions(raw, a, kind)
        fact = features(frame, benchmark.close)
        latest = fact.loc[as_of]
        if latest[FEATURES].isna().any():
            raise ValueError(f"{code} 历史长度或企业行为核查未满足特征条件")
        prob = float(predict(models[kind], latest[FEATURES].to_numpy().reshape(1, -1))[0])
        state = (
            "价格位于20日均线上方，20日均线高于60日均线"
            if latest.ma20_gap > 0 and latest.ma20_ma60 > 0
            else "价格与均线关系尚未同时满足上行条件"
        )
        week = frame.adj_close.resample("W-FRI").last()
        complete = week[week.index <= as_of]
        h = choices[kind]["horizon"]
        rows.append(
            {
                "code": code,
                "name": names[market][code],
                "state": state,
                "r5": f"{latest.r5:.2%}",
                "r20": f"{latest.r20:.2%}",
                "ml_probability": f"{prob:.1%}（{validations[kind]['status']}）",
                "horizon": f"{h}交易日",
                "last_completed_week": str(complete.index[-1].date()) if len(complete) else "不足",
            }
        )
        validation_id = hashlib.sha256(
            json.dumps(validations[kind], sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:16]
        payload = {
            "kind": kind,
            "features": {k: float(latest[k]) for k in FEATURES},
            "source": {
                "path": str(path),
                "through": str(as_of.date()),
                "consumed_sha256": hashlib.sha256(raw.to_csv().encode()).hexdigest(),
            },
            "in_training_universe": market + "." + code in studied,
            "model_holdout_passed": validations[kind]["eligible"],
            "model_validation": validations[kind],
            "overlay": overlay(prob, [], now),
            "formula_version": "longonly_v1_shadow_v3",
            "validation_id": validation_id,
            "industry_evidence": [],
        }
        observations.append(
            (
                f"{as_of.date()}:{market}.{code}:{model_id}:shadow_v3:{validation_id}",
                str(as_of.date()),
                market + "." + code,
                model_id,
                h,
                prob,
                payload,
                frame,
                kind,
            )
        )
    if preview_only:
        preview = ROOT / "var/research/daily_smoke_preview.json"
        preview.write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf8")
        print(
            json.dumps(
                {
                    "preview_only": True,
                    "rows": len(rows),
                    "output": str(preview),
                    "observations_recorded": 0,
                },
                ensure_ascii=False,
            )
        )
        return
    choices_path.parent.mkdir(parents=True, exist_ok=True)
    choices_path.write_text(json.dumps(saved, ensure_ascii=False, indent=2), "utf8")
    store = ObservationStore(ROOT / "var/research/observations.sqlite3")
    settled = 0
    try:
        for obs in observations:
            store.record(*obs[:7])
        # Settle only observations with exact entry/exit bars and matured labels.
        for obs in observations:
            instrument = obs[2]
            pending = store.connection.execute(
                "SELECT id,as_of,horizon FROM predictions WHERE instrument=? AND id NOT IN (SELECT prediction_id FROM outcomes)",
                (instrument,),
            ).fetchall()
            for ident, pred_date, horizon in pending:
                labels = fixed_labels(obs[7], benchmark.index, horizon, obs[8])
                date = pd.Timestamp(pred_date)
                if date not in labels.index:
                    continue
                label = labels.loc[date]
                if pd.notna(label.net) and pd.notna(label.label_end) and label.label_end <= as_of:
                    store.settle(
                        ident,
                        str(as_of.date()),
                        str(label.label_end.date()),
                        float(label.net),
                        "fixed_horizon_adjusted_price_cost_proxy",
                        calendar,
                    )
                    settled += 1
    finally:
        store.close()
    report_dir = ROOT / "var/reports" / str(as_of.date())
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "observations.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), "utf8"
    )
    homepage(rows, str(as_of.date()))
    print(
        json.dumps(
            {
                "as_of": str(as_of.date()),
                "recorded": len(rows),
                "matured": settled,
                "homepage": str(ROOT / "研究首页.html"),
                "training_performed": False,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("codes", nargs="*")
    parser.add_argument("--name", help="歧义代码首次选择证券名称；以后自动记住，不需要市场前缀")
    parser.add_argument("--legacy", action="store_true", help="显式使用保留的原H30概率模型")
    parser.add_argument(
        "--preview-only", action="store_true", help="只核验真实输入，不写正式观察或首页"
    )
    args = parser.parse_args()
    run(args.codes, args.name, args.preview_only, args.legacy)
