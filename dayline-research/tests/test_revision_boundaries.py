"""Focused v3 regressions: rejected revisions, point-in-time plans and desktop review persistence."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
import pandas as pd
from dayline_research.desktop.service import Engine
from dayline_research.desktop.store import Store, report_predates_trade
from dayline_research.research.data import DAY_DTYPE
from dayline_research.research.data_quality_review import backlog, desktop_events
from dayline_research.research.learning import model_validation
import base64
import hashlib


class RevisionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.store = Store(self.root / "state")
        self.store.add("sh.600000", "600000", "测试", "stock")
        self.calendar = pd.bdate_range(end="2026-10-29", periods=130)
        self.benchmark = pd.DataFrame({"close": np.linspace(3000, 3500, 130)}, index=self.calendar)
        self.actions = pd.DataFrame(
            columns=[
                "market",
                "code",
                "date",
                "category",
                "cash",
                "rights_price",
                "bonus",
                "rights",
            ]
        )
        self.engine = Engine(self.root, self.store)
        self.context(100)

    def tearDown(self):
        self.temp.cleanup()

    def context(self, n):
        self.engine.context = lambda: (
            {"sh": self.source, "sz": self.source},
            self.benchmark.iloc[:n],
            self.actions,
        )

    def write(self, n=100, jump_at=None, revision=0):
        arr = np.zeros(n, dtype=DAY_DTYPE)
        arr["date"] = [int(d.strftime("%Y%m%d")) for d in self.calendar[:n]]
        for col in ["open", "close"]:
            arr[col] = 1000 + np.arange(n)
        if jump_at is not None:
            for col in ["open", "close"]:
                arr[col][jump_at:] += 1000
            arr["close"][jump_at] += revision
        arr["high"] = np.maximum(arr["close"], arr["open"]) + 10
        arr["low"] = np.minimum(arr["close"], arr["open"]) - 10
        arr["volume"] = 10000
        arr["amount"] = 100000
        (self.source / "sh600000.day").write_bytes(arr.tobytes())

    def test_rejected_same_day_revision_keeps_pending_and_old_report_unchanged(self):
        self.write()
        self.engine.run()
        old = self.store.report("sh.600000")
        self.write(jump_at=99)
        result = self.engine.run()
        self.assertEqual(self.store.watches()[0]["status"], "待核查")
        self.assertEqual(result["blocked"], 1)
        self.assertEqual(result["reports"], 0)
        self.assertEqual(self.store.report("sh.600000"), old)
        self.assertEqual(result["quality_review"]["pending"], 1)
        self.assertEqual(result["quality_review"]["events"][0]["sources"], ["desktop"])
        self.assertEqual(self.engine.run()["blocked"], 1)
        self.assertEqual(len(desktop_events(self.store.path)), 1)
        self.write()
        self.engine.run()
        self.assertEqual(self.store.watches()[0]["status"], "无新数据")
        self.assertEqual(len(desktop_events(self.store.path)), 1)

    def test_partial_backfill_cannot_hide_rejected_latest_day(self):
        self.context(97)
        self.write(97)
        self.engine.run()
        self.context(100)
        self.write(100, jump_at=99)
        result = self.engine.run()
        self.assertEqual(result["reports"], 2)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["blocked"], 1)
        self.assertEqual(self.store.watches()[0]["status"], "待核查")
        self.assertEqual(self.store.report("sh.600000")["data_date"], str(self.calendar[98].date()))

    def test_event_prefix_id_is_stable_for_future_bars_but_changes_for_source_revision(self):
        self.write(jump_at=99)
        self.engine.run()
        first = desktop_events(self.store.path)
        self.context(101)
        self.write(101, jump_at=99)
        self.engine.run()
        self.assertEqual(desktop_events(self.store.path), first)
        review = self.root / "reviews.json"
        review.write_text(
            json.dumps(
                [
                    dict(
                        instrument="sh.600000",
                        date=str(self.calendar[99].date()),
                        status="resolved",
                        evidence="reviewed source",
                        source_hashes=[first[0]["source_hash"]],
                    )
                ]
            ),
            "utf8",
        )
        self.assertEqual(backlog(self.root / "experiment", review, self.store.path)["pending"], 0)
        self.write(101, jump_at=99, revision=1)
        self.engine.run()
        result = backlog(self.root / "experiment", review, self.store.path)
        self.assertEqual(result["pending"], 1)
        self.assertEqual(len(result["events"][0]["desktop_observations"]), 2)

    def test_quality_events_survive_backup_and_pre_v3_restore_allows_new_capture(self):
        source_hash = self.store.snapshot({"source": "synthetic"})
        old = self.store.backup(self.root / "legacy.zip")
        payload = {"reason": "test anomaly", "source": "desktop", "status": "pending"}
        self.store.record_quality_event("sh.600000", "2026-01-01", source_hash, payload)
        backup = self.store.backup(self.root / "current.zip")
        fresh = Store(self.root / "restored")
        fresh.restore(backup)
        self.assertEqual(len(desktop_events(fresh.path)), 1)
        fresh.restore(old)
        self.assertEqual(desktop_events(fresh.path), [])
        fresh.record_quality_event("sh.600000", "2026-01-01", source_hash, payload)
        self.assertEqual(len(desktop_events(fresh.path)), 1)
        with self.assertRaises(ValueError):
            fresh.record_quality_event(
                "sh.600000", "2026-01-01", source_hash, dict(payload, reason="rewritten")
            )

    def test_pending_ui_marks_cached_report_and_levels_as_history(self):
        from PySide6.QtWidgets import QApplication
        from dayline_research.desktop.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        self.write()
        self.engine.run()
        old = self.store.report("sh.600000")
        self.write(jump_at=99)
        self.engine.run()
        with (
            patch("dayline_research.desktop.ui.QTimer.singleShot"),
            patch.object(MainWindow, "submit"),
        ):
            window = MainWindow(self.root, self.store.root)
            try:
                window.current = "sh.600000"
                window.history_cache[window.current] = self.store.history(window.current)
                for status in ["待核查", "处理失败", "检查失败", "行情未更新", "无有效成交"]:
                    self.store.status("sh.600000", status, "new analysis unavailable")
                    window.display(old)
                    self.assertIn("当前行情待核查", window.rating.text())
                self.assertIn("历史报告参考价位", window.level_label.text())
                self.assertIn("不能视为本次有效结论", window.report_browser.toPlainText())
                self.assertEqual(window.displayed_report["markdown"], old["markdown"])
            finally:
                window.close()


class PlanTimeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name))
        self.store.add("sh.600000", "600000", "测试", "stock")
        self.payload = {"rating": "上行条件满足", "levels": {"stop": 9, "target": 12}}

    def tearDown(self):
        self.temp.cleanup()

    def report(self, created, replay=False, marker=1):
        with patch("dayline_research.desktop.store.now_iso", return_value=created):
            return self.store.save_report(
                "sh.600000",
                "2026-10-20",
                "v3",
                self.store.snapshot({"marker": marker}),
                replay,
                self.payload,
                "original",
            )

    def attach(self):
        row = dict(day="2026-10-21", side="buy", quantity=100, price="10", fees="0", note="test")
        tid = self.store.save_trades("sh.600000", [row], "add")[0]
        self.store.attach_plan(tid, "sh.600000")
        return self.store.plans("sh.600000")[0]

    def test_replay_is_never_classified_as_existing_before_buy(self):
        self.report("2026-10-20T00:00:00+08:00", replay=True)
        self.assertIn("录入时参考", self.attach()["payload"]["basis"])

    def test_late_report_cannot_displace_genuine_prior_evidence(self):
        earlier = self.report("2026-10-20T23:59:59+08:00")
        self.report("2026-11-08T00:00:00+00:00", marker=2)
        plan = self.attach()
        self.assertEqual(plan["report_id"], earlier)
        self.assertEqual(plan["payload"]["basis"], "买入前已有报告")
        self.assertFalse(plan["payload"]["report_replay"])

    def test_local_midnight_and_unknown_time_are_conservative(self):
        base = dict(replay=False, data_date="2026-10-20")
        for created in [
            "2026-10-20T16:00:00+00:00",
            "2026-10-21T00:00:00+08:00",
            "2026-10-20T15:00:00",
            "broken",
        ]:
            with self.subTest(created=created):
                self.assertFalse(
                    report_predates_trade(dict(base, created_at=created), "2026-10-21")
                )
        self.assertTrue(
            report_predates_trade(dict(base, created_at="2026-10-20T15:59:59+00:00"), "2026-10-21")
        )
        self.report("2026-11-08T00:00:00+00:00")
        self.assertIn("录入时参考", self.attach()["payload"]["basis"])

    def test_legacy_plan_warning_is_derived_without_rewriting_original(self):
        self.report("2026-11-08T00:00:00+00:00", replay=True)
        plan = self.attach()
        with self.store.connect() as c:
            original = dict(plan["payload"], basis="买入前已有报告")
            raw = json.dumps(original, ensure_ascii=False)
            c.execute("UPDATE plans SET payload=? WHERE id=?", (raw, plan["id"]))
        result = self.store.plans("sh.600000")[0]
        self.assertIn("缺少时间依据", result["basis_display"])
        self.assertEqual(result["payload"]["basis"], "买入前已有报告")
        with self.store.connect() as c:
            self.assertEqual(
                c.execute("SELECT payload FROM plans WHERE id=?", (plan["id"],)).fetchone()[0], raw
            )


class ReviewReaderBoundaryTests(unittest.TestCase):
    def test_absent_desktop_database_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "absent/research.sqlite3"
            result = backlog(root / "experiment", root / "reviews.json", db)
            self.assertEqual(result["events"], [])
            self.assertFalse(db.parent.exists())
            self.assertFalse(result["sources"]["desktop_database_available"])

    def test_whitespace_is_not_resolution_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data_quality.json").write_text(
                json.dumps({"assets": [{"id": "sh.600000", "unsupported_events": ["2026-01-01"]}]}),
                "utf8",
            )
            review = root / "reviews.json"
            review.write_text(
                json.dumps(
                    [
                        {
                            "instrument": "sh.600000",
                            "date": "2026-01-01",
                            "status": "resolved",
                            "evidence": "   ",
                        }
                    ]
                ),
                "utf8",
            )
            self.assertEqual(backlog(root, review)["pending"], 1)


class EvidenceSnapshotBoundaryTests(unittest.TestCase):
    def test_rejected_artifacts_keep_exact_bytes_and_missing_evidence_has_no_fake_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = root / "final_models.json"
            model.write_bytes(b"{}")
            result = model_validation(root, model, "stock", 30)
            self.assertFalse(result["eligible"])
            self.assertIsNone(result["evidence_sha256"])
            self.assertIsNone(result["evidence_snapshot"])
            for raw in [b"{", bytes([255]), b'{"schema_version":true}', b"[]"]:
                with self.subTest(raw=raw):
                    (root / "validation_status.json").write_bytes(raw)
                    result = model_validation(root, model, "stock", 30)
                    self.assertFalse(result["eligible"])
                    self.assertEqual(result["evidence_sha256"], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(base64.b64decode(result["evidence_snapshot"]["content"]), raw)


if __name__ == "__main__":
    unittest.main()
