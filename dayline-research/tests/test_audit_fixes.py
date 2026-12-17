"""Regression coverage for method changes, feedback revisions and final-evidence gates."""

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from dayline_research.desktop.service import make_payload, markdown, VERSION
from dayline_research.desktop.insights import rating_summary, comparison
from dayline_research.desktop.store import Store
from dayline_research.research.learning import model_validation, promotion_check
from dayline_research.research.model import features
from dayline_research.research.data import apply_actions
try:
    from tests.test_technical_auxiliary import bars, actions
except ImportError:
    from test_technical_auxiliary import bars, actions


class AuditFixTests(unittest.TestCase):
    def test_trend_conditions_ignore_descriptive_signals_and_keep_distance_as_warning(self):
        frame = apply_actions(
            bars()[["open", "high", "low", "close", "volume", "amount"]], actions()
        )
        frame.loc[frame.index[-1], ["close", "adj_close", "high", "adj_high"]] *= 1.3
        facts = features(frame, frame.close)
        day = frame.index[-1]
        facts.loc[day, ["ma20_gap", "ma20_ma60", "slope20", "r20", "atr14"]] = [
            0.03,
            0.02,
            -0.03,
            -0.02,
            0.0001,
        ]
        instrument = dict(id="sh.600000", code="600000", name="测试", kind="stock")
        payload = make_payload(frame, facts, frame.index, instrument, False, None)
        self.assertEqual(payload["rating"], "上行条件满足")
        self.assertEqual(payload["conditions_met"], 2)
        self.assertIsNone(payload["technical_score"])
        self.assertTrue(any("不改变均线状态" in text for text in payload["warnings"]))
        text = markdown(payload)
        self.assertNotIn("/100", text)
        self.assertNotIn("偏买入", text)
        self.assertIn("不对应买卖指令", text)
        facts.loc[day, "ma20_gap"] = 0
        result = make_payload(
            frame,
            facts,
            frame.index,
            instrument,
            False,
            dict(version="desktop_v2_aux2", payload=payload),
        )
        self.assertEqual(result["conditions_met"], 1)
        self.assertEqual(result["rating"], "上行条件未齐")
        self.assertIn("方法变更", result["change"])
        self.assertIn("1/2", rating_summary(result))
        self.assertIn("历史试行评分", rating_summary(dict(rating="偏买入", technical_score=100)))

    def test_feedback_separates_versions_replay_and_latest_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            store.add("sh.600000", "600000", "测试", "stock")

            def add(day, version, replay, value, settled=True):
                payload = {"rating": "上行条件满足"}
                sha = store.snapshot(
                    {"value": value, "day": day, "version": version, "replay": replay}
                )
                rid = store.save_report("sh.600000", day, version, sha, replay, payload, "original")
                if settled:
                    store.save_outcome(rid, sha, {"net_proxy": value, "max_adverse": -0.1})
                return rid

            add("2026-01-01", "old", False, -0.5)
            rid = add("2026-01-01", "old", False, 0.2)
            before = store.report("sh.600000", rid)
            add("2026-01-02", "old", True, 0.1)
            add("2026-01-03", "new", False, -0.1)
            add("2026-01-04", "old", False, -0.4)
            add("2026-01-04", "old", False, 0.5, False)
            groups = store.rating_outcomes("sh.600000")
            self.assertEqual(len(groups), 3)
            actual = next(x for x in groups if x["version"] == "old" and not x["replay"])
            self.assertEqual(actual["n"], 1)
            self.assertAlmostEqual(actual["mean_net_proxy"], 0.2)
            self.assertEqual(actual["positive_rate"], 1)
            self.assertEqual(store.report("sh.600000", rid), before)

    def test_final_gate_never_uses_selection_eligible(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = root / "final_models.json"
            model.write_text("{}")
            (root / "selection.json").write_text('{"choices":{"stock":{"eligible":true}}}')
            self.assertFalse(model_validation(root, model, "stock", 30)["eligible"])
            metrics = dict(
                fresh_test_after_training=True,
                matured_trades=120,
                brier=0.2,
                champion_brier=0.25,
                max_drawdown=-0.1,
                champion_max_drawdown=-0.1,
                cost_stress_return=0.1,
                unsupported_held=0,
                t1_violations=0,
            )
            evidence = dict(
                horizon=30,
                training_label_end="2024-12-31",
                holdout_start="2025-01-01",
                holdout_end="2025-12-31",
                evaluated_at="2026-01-01T00:00:00+00:00",
                metrics=metrics,
            )
            record = dict(
                schema_version=1,
                model_sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
                evaluations={"stock": evidence},
            )
            path = root / "validation_status.json"

            def check(value):
                path.write_text(json.dumps(value))
                return model_validation(root, model, "stock", 30)

            self.assertTrue(check(record)["eligible"])
            self.assertFalse(check(record)["automatic_promotion"])
            bad = copy.deepcopy(record)
            bad["evaluations"]["stock"]["metrics"]["matured_trades"] = 99
            self.assertFalse(check(bad)["eligible"])
            bad = copy.deepcopy(record)
            bad["evaluations"]["stock"]["holdout_start"] = "2024-01-01"
            self.assertFalse(check(bad)["eligible"])
            bad = copy.deepcopy(record)
            bad["evaluations"]["stock"]["horizon"] = 20
            self.assertFalse(check(bad)["eligible"])
            bad = copy.deepcopy(record)
            bad["model_sha256"] = "stale"
            self.assertFalse(check(bad)["eligible"])
            path.write_text("[]")
            self.assertFalse(model_validation(root, model, "stock", 30)["eligible"])
            path.write_text("{")
            self.assertFalse(model_validation(root, model, "stock", 30)["eligible"])

    def test_nonfinite_and_invalid_metrics_cannot_pass(self):
        metrics = dict(
            fresh_test_after_training=True,
            matured_trades=120,
            brier=0.2,
            champion_brier=0.25,
            max_drawdown=-0.1,
            champion_max_drawdown=-0.1,
            cost_stress_return=0.1,
            unsupported_held=0,
            t1_violations=0,
        )
        for key, value in [
            ("brier", float("nan")),
            ("max_drawdown", float("inf")),
            ("fresh_test_after_training", "false"),
            ("matured_trades", 120.5),
            ("brier", -0.1),
            ("unsupported_held", -1),
        ]:
            with self.subTest(key=key, value=value):
                bad = dict(metrics)
                bad[key] = value
                self.assertFalse(promotion_check(bad)["eligible"])

    def test_daily_shadow_path_uses_evidence_without_training_or_overwriting(self):
        import importlib.util
        import sqlite3
        from contextlib import ExitStack, redirect_stdout
        from io import StringIO
        from unittest.mock import patch

        spec = importlib.util.spec_from_file_location(
            "daily_under_test", Path(__file__).resolve().parents[1] / "tools/daily_research.py"
        )
        daily = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(daily)
        frame = apply_actions(
            bars()[["open", "high", "low", "close", "volume", "amount"]], actions()
        )
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            experiment = root / "experiment"
            experiment.mkdir()
            model = experiment / "final_models.json"
            model.write_text('{"stock":{},"etf":{}}')
            (experiment / "selection.json").write_text(
                '{"choices":{"stock":{"horizon":30},"etf":{"horizon":30}}}'
            )
            (experiment / "manifest.json").write_text('{"config":{"etf_codes":[]}}')
            (experiment / "universe.json").write_text('[{"id":"sh.600000"}]')
            (root / "var/research").mkdir(parents=True)
            for name, value in [
                ("ROOT", root),
                ("EXPERIMENT", experiment),
                ("read_day", lambda *a: frame),
                ("read_names", lambda source, market: {"600000": "测试"} if market == "sh" else {}),
                ("decrypt_gbbq", lambda *a: actions()),
                ("apply_actions", lambda *a: frame),
                ("predict", lambda *a: [0.6]),
            ]:
                stack.enter_context(patch.object(daily, name, value))
            stack.enter_context(redirect_stdout(StringIO()))
            daily.run(["600000"])
            daily.run(["600000"])
            db = sqlite3.connect(root / "var/research/observations.sqlite3")
            try:
                self.assertEqual(db.execute("SELECT count(*) FROM predictions").fetchone()[0], 1)
                before = db.execute("SELECT payload FROM predictions").fetchone()[0]
                self.assertFalse(json.loads(before)["model_holdout_passed"])
                metrics = dict(
                    fresh_test_after_training=True,
                    matured_trades=120,
                    brier=0.2,
                    champion_brier=0.25,
                    max_drawdown=-0.1,
                    champion_max_drawdown=-0.1,
                    cost_stress_return=0.1,
                    unsupported_held=0,
                    t1_violations=0,
                )
                record = dict(
                    schema_version=1,
                    model_sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
                    evaluations={
                        "stock": dict(
                            horizon=30,
                            training_label_end="2024-12-31",
                            holdout_start="2025-01-01",
                            holdout_end="2025-12-31",
                            evaluated_at="2026-01-01T00:00:00+00:00",
                            metrics=metrics,
                        )
                    },
                )
                (experiment / "validation_status.json").write_text(json.dumps(record))
                daily.run(["600000"])
                records = [json.loads(x[0]) for x in db.execute("SELECT payload FROM predictions")]
                self.assertEqual(len(records), 2)
                self.assertEqual(sum(x["model_holdout_passed"] for x in records), 1)
                self.assertIn(before, [x[0] for x in db.execute("SELECT payload FROM predictions")])
                self.assertIn("仍为影子输出", (root / "研究首页.html").read_text("utf8"))
                self.assertEqual(model.read_text(), '{"stock":{},"etf":{}}')
                import base64

                original_bytes = (experiment / "validation_status.json").read_bytes()
                metrics["brier"] = 0.24
                (experiment / "validation_status.json").write_text(json.dumps(record))
                daily.run(["600000"])
                daily.run(["600000"])
                revised = [json.loads(x[0]) for x in db.execute("SELECT payload FROM predictions")]
                self.assertEqual(len(revised), 3)
                accepted = [x for x in revised if x["model_holdout_passed"]]
                self.assertEqual(len(accepted), 2)
                self.assertNotEqual(accepted[0]["validation_id"], accepted[1]["validation_id"])
                self.assertEqual(
                    base64.b64decode(
                        accepted[0]["model_validation"]["evidence_snapshot"]["content"]
                    ),
                    original_bytes,
                )
                self.assertEqual(
                    accepted[0]["model_validation"]["evidence_sha256"],
                    hashlib.sha256(original_bytes).hexdigest(),
                )
                self.assertEqual(
                    json.loads(
                        base64.b64decode(
                            accepted[0]["model_validation"]["evidence_snapshot"]["content"]
                        )
                    )["evaluations"]["stock"]["metrics"]["brier"],
                    0.2,
                )
            finally:
                db.close()

    def test_quality_review_cannot_close_without_evidence_and_new_events_stay_pending(self):
        from dayline_research.research.data_quality_review import backlog

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reviews = root / "reviews.json"
            (root / "data_quality.json").write_text(
                json.dumps(
                    {
                        "assets": [
                            {"id": "sh.600000", "unsupported_events": ["2026-01-02", "2026-01-03"]}
                        ]
                    }
                )
            )
            (root / "stock_ml_ledger.json").write_text(
                json.dumps(
                    {
                        "trades": [
                            {"code": "sh.600000", "entry": "2026-01-01", "exit": "2026-01-04"}
                        ],
                        "open_positions": {},
                    }
                )
            )
            reviews.write_text(
                json.dumps(
                    [
                        {
                            "instrument": "sh.600000",
                            "date": "2026-01-02",
                            "status": "resolved",
                            "evidence": "",
                        }
                    ]
                )
            )
            self.assertEqual(backlog(root, reviews)["pending"], 2)
            reviews.write_text(
                json.dumps(
                    [
                        {
                            "instrument": "sh.600000",
                            "date": "2026-01-02",
                            "status": "resolved",
                            "evidence": "reviewed source",
                        }
                    ]
                )
            )
            result = backlog(root, reviews)
            self.assertEqual(result["pending"], 1)
            self.assertEqual(
                result["events"][0]["completed_trades_spanning_event"], {"stock_ml_ledger.json": 1}
            )


if __name__ == "__main__":
    unittest.main()
