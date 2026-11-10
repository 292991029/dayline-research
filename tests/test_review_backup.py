"""Review decisions, layered backup, hostile archives and isolated UI workflows."""

import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from dayline_research.desktop.store import Store
from dayline_research.desktop.reviews import ReviewService
from dayline_research.desktop.research_backup import (
    create_bundle,
    inspect_bundle,
    restore_isolated,
    apply_desktop_preview,
    desktop_lock,
)
from dayline_research.research.learning import ObservationStore
from dayline_research.research.task_lock import research_lock


class MaintenanceFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.market = self.root / "market"
        self.market.mkdir()
        self.store = Store(self.project / "var/desktop")
        self.store.add("sh.600000", "600000", "测试", "stock")
        self.exp = self.project / "var/research/longonly_v1"
        self.exp.mkdir(parents=True)
        for name, value in [
            ("selection.json", {}),
            ("final_models.json", {}),
            ("test_results.json", {}),
            ("code_fingerprints.json", []),
        ]:
            (self.exp / name).write_text(json.dumps(value), "utf8")
        self.quality = {"assets": [{"id": "sh.600000", "unsupported_events": ["2026-01-02"]}]}
        (self.exp / "data_quality.json").write_text(json.dumps(self.quality), "utf8")
        self.raw = self.market / "vipdoc/sh/lday/sh600000.day"
        self.raw.parent.mkdir(parents=True)
        self.raw.write_bytes(b"frozen bars")
        self.sha = hashlib.sha256(self.raw.read_bytes()).hexdigest()
        (self.exp / "manifest.json").write_text(
            json.dumps({"sources": [{"path": str(self.raw), "sha256": self.sha}]}), "utf8"
        )
        (self.exp / "panel_30.csv.gz").write_bytes(b"synthetic panel")
        self.project.joinpath("config").mkdir()
        (self.project / "config/deepseek.local.toml").write_text(
            'api_key="SECRET_SHOULD_NOT_COPY"', "utf8"
        )
        (self.exp / "credentials.local.toml").write_text("SECRET_SHOULD_NOT_COPY", "utf8")
        self.shadow = ObservationStore(self.project / "var/research/observations.sqlite3")
        self.shadow.record("one", "2026-01-01", "sh.600000", "m1", 1, 0.6, {"original": True})
        self.shadow.close()
        self.review = ReviewService(self.project, self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def event(self):
        return self.review.listing()["events"][0]

    def anomaly(self, value):
        sha = self.store.snapshot({"input": value})
        self.store.record_quality_event(
            "sh.600000",
            "2026-01-02",
            sha,
            {"reason": "test anomaly", "source": "desktop", "status": "pending"},
        )
        return sha

    def bundle(self, path=None):
        return create_bundle(
            self.project, self.store, path or self.root / "backup.zip", source_root=self.market
        )


class ReviewTests(MaintenanceFixture):
    def test_resolve_requires_actor_evidence_source_and_preserves_legacy_file(self):
        legacy = self.project / "docs/data_quality_reviews.json"
        legacy.parent.mkdir()
        legacy.write_text("[]", "utf8")
        original = legacy.read_bytes()
        event = self.event()
        for evidence, source, actor in [
            (" ", "source", "actor"),
            ("proof", " ", "actor"),
            ("proof", "source", " "),
        ]:
            with self.assertRaises(ValueError):
                self.review.decide(event, "resolved", evidence, source, "", actor)
        self.review.decide(
            event, "resolved", "verified facts", "https://example.org/source", "note", "reviewer"
        )
        current = self.event()
        self.assertEqual(current["status"], "resolved")
        self.assertEqual(current["review_history"][0]["actor"], "reviewer")
        self.assertEqual(legacy.read_bytes(), original)
        self.assertEqual(
            self.quality, json.loads((self.exp / "data_quality.json").read_text("utf8"))
        )

    def test_defer_note_reopen_and_new_input_needs_fresh_confirmation(self):
        self.anomaly(1)
        event = self.event()
        self.review.decide(event, "deferred", "", "", "awaiting source", "actor")
        self.assertEqual(self.event()["status"], "deferred")
        self.review.decide(self.event(), "resolved", "proof", "document", "confirmed", "actor")
        self.assertEqual(self.event()["status"], "resolved")
        old = self.event()
        self.anomaly(2)
        self.assertEqual(self.event()["status"], "pending")
        with self.assertRaises(ValueError):
            self.review.decide(old, "resolved", "proof", "document", "", "actor")
        self.review.decide(self.event(), "note", "", "", "new evidence still unresolved", "actor")
        self.assertEqual(self.event()["status"], "pending")
        self.assertEqual(len(self.event()["review_history"]), 3)
        self.review.decide(self.event(), "resolved", "new proof", "new document", "", "actor")
        self.assertEqual(self.event()["status"], "resolved")

    def test_experiment_revision_reopens_runtime_resolution(self):
        self.review.decide(self.event(), "resolved", "proof", "document", "", "actor")
        self.quality["assets"][0]["revision"] = 2
        (self.exp / "data_quality.json").write_text(json.dumps(self.quality), "utf8")
        self.assertEqual(self.event()["status"], "pending")
        self.assertEqual(len(self.event()["review_history"]), 1)

    def test_review_rejects_update_while_desktop_engine_holds_lock(self):
        with desktop_lock(self.store):
            with self.assertRaises(ValueError):
                self.review.decide(self.event(), "deferred", "", "", "waiting", "actor")
        self.assertEqual(self.event()["review_history"], [])

    def test_legacy_review_is_snapshotted_when_runtime_history_starts(self):
        legacy = self.project / "docs/data_quality_reviews.json"
        legacy.parent.mkdir()
        original = {
            "instrument": "sh.600000",
            "date": "2026-01-02",
            "status": "pending",
            "evidence": "original legacy note",
            "source": "old document",
        }
        legacy.write_text(json.dumps([original]), "utf8")
        record = self.review.decide(self.event(), "note", "", "", "new observation", "actor")
        self.assertEqual(record["legacy_review"], original)
        legacy.write_text(json.dumps([dict(original, evidence="later external edit")]), "utf8")
        self.assertEqual(self.event()["review_history"][0]["legacy_review"], original)


class BackupTests(MaintenanceFixture):
    def test_layered_roundtrip_restores_reviews_shadow_and_exact_input_without_credentials(self):
        self.anomaly(1)
        self.review.decide(self.event(), "resolved", "proof", "document", "", "actor")
        self.store.set_setting("notes", ["remember"])
        result = self.bundle()
        manifest = result["manifest"]
        self.assertTrue(
            any(x["path"] == f"inputs/{self.sha}/sh600000.day" for x in manifest["entries"])
        )
        self.assertIn("credentials.local.toml", manifest["omitted"])
        with zipfile.ZipFile(result["path"]) as z:
            self.assertFalse(any("deepseek.local" in x for x in z.namelist()))
            self.assertFalse(any(b"SECRET_SHOULD_NOT_COPY" in z.read(x) for x in z.namelist()))
        destination = self.root / "restored"
        summary = restore_isolated(result["path"], destination)
        self.assertEqual(summary["counts"]["shadow"]["predictions"], 1)
        self.assertEqual(summary["counts"]["desktop"]["review_actions"], 1)
        restored = Store(destination / "desktop")
        self.assertEqual(restored.setting("notes"), ["remember"])
        restored_review = ReviewService(self.project, restored)
        self.assertEqual(restored_review.listing()["events"][0]["status"], "resolved")
        self.assertEqual(
            (destination / f"inputs/{self.sha}/sh600000.day").read_bytes(), b"frozen bars"
        )

    def test_modified_frozen_input_is_listed_missing_not_backed_up_as_original(self):
        self.raw.write_bytes(b"new bars")
        result = self.bundle()
        self.assertTrue(any(x["layer"] == "raw_input" for x in result["manifest"]["missing"]))
        self.assertFalse(any(x["kind"] == "raw_input" for x in result["manifest"]["entries"]))
        self.assertEqual(self.raw.read_bytes(), b"new bars")

    def test_archives_with_bad_digest_or_unknown_paths_leave_target_absent(self):
        result = self.bundle()
        source = Path(result["path"])
        for mode in ["tamper", "traversal", "extra", "duplicate"]:
            corrupt = self.root / (mode + ".zip")
            with zipfile.ZipFile(source) as zin, zipfile.ZipFile(corrupt, "w") as out:
                for item in zin.infolist():
                    content = zin.read(item.filename)
                    if mode == "tamper" and item.filename == "desktop/research.sqlite3":
                        content = b"x" * len(content)
                    out.writestr(item, content)
                if mode == "traversal":
                    out.writestr("../escaped.txt", "bad")
                if mode == "extra":
                    out.writestr("unexpected.local.toml", "secret")
                if mode == "duplicate":
                    out.writestr("DESKTOP/research.sqlite3", "duplicate")
            target = self.root / ("recover_" + mode)
            with self.assertRaises((ValueError, sqlite3.DatabaseError)):
                restore_isolated(corrupt, target)
            self.assertFalse(target.exists())
        self.assertFalse((self.root / "escaped.txt").exists())

    def test_legacy_desktop_archive_can_be_isolated_then_applied_with_prebackup(self):
        self.store.set_setting("sample", "old")
        legacy = self.store.backup(self.root / "legacy.zip")
        summary = restore_isolated(legacy, self.root / "legacy_restored")
        self.assertTrue(summary["manifest"]["legacy"])
        self.store.set_setting("sample", "new")
        apply_desktop_preview(self.root / "legacy_restored", self.store)
        self.assertEqual(self.store.setting("sample"), "old")
        backups = list((self.store.root / "backups").glob("before_restore_*.zip"))
        self.assertTrue(backups)
        preserved = restore_isolated(backups[0], self.root / "before_restore")
        self.assertEqual(Store(self.root / "before_restore/desktop").setting("sample"), "new")

    def test_preview_tampering_cannot_replace_current_desktop(self):
        result = self.bundle()
        target = self.root / "restored"
        restore_isolated(result["path"], target)
        self.store.set_setting("sample", "keep")
        (target / "desktop/research.sqlite3").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            apply_desktop_preview(target, self.store)
        self.assertEqual(self.store.setting("sample"), "keep")

    def test_writer_lock_and_existing_restore_destination_are_rejected(self):
        with research_lock(self.project, "training"):
            with self.assertRaises(ValueError):
                self.bundle()
        self.assertEqual(self.store.setting("last_research_backup")["status"], "failed")
        result = self.bundle()
        target = self.root / "occupied"
        target.mkdir()
        (target / "keep").write_text("safe")
        with self.assertRaises(ValueError):
            restore_isolated(result["path"], target)
        self.assertEqual((target / "keep").read_text(), "safe")

    def test_source_mutation_does_not_publish_over_previous_backup(self):
        import shutil

        destination = self.root / "previous.zip"
        destination.write_bytes(b"previous backup")
        original = shutil.copyfile

        def mutate(src, dst, *args, **kwargs):
            value = original(src, dst, *args, **kwargs)
            if Path(src).name == "panel_30.csv.gz":
                Path(src).write_bytes(b"changed panel")
            return value

        with patch("dayline_research.desktop.research_backup.shutil.copyfile", side_effect=mutate):
            with self.assertRaises(ValueError):
                self.bundle(destination)
        self.assertEqual(destination.read_bytes(), b"previous backup")

    def test_source_directory_cannot_be_backup_destination(self):
        with self.assertRaises(ValueError):
            self.bundle(self.market / "backup.zip")
        self.assertFalse((self.market / "backup.zip").exists())

    def test_matching_historical_code_is_archived_but_private_manifest_source_is_not_read(self):
        code = self.project / "src/dayline_research/research/model.py"
        code.parent.mkdir(parents=True)
        code.write_text("coefficient = 1\n", "utf8")
        sha = hashlib.sha256(code.read_bytes()).hexdigest()
        (self.exp / "code_fingerprints.json").write_text(
            json.dumps([{"path": str(code), "sha256": sha}]), "utf8"
        )
        manifest = json.loads((self.exp / "manifest.json").read_text("utf8"))
        secret = self.project / "config/deepseek.local.toml"
        manifest["sources"].append(
            {"path": str(secret), "sha256": hashlib.sha256(secret.read_bytes()).hexdigest()}
        )
        (self.exp / "manifest.json").write_text(json.dumps(manifest), "utf8")
        original = Path.open

        def guarded(path, *args, **kwargs):
            if path == secret:
                raise AssertionError("private configuration was read")
            return original(path, *args, **kwargs)

        with patch("pathlib.Path.open", guarded):
            result = self.bundle()
        self.assertTrue(
            any(x["path"] == f"code/{sha}/model.py" for x in result["manifest"]["entries"])
        )
        self.assertTrue(
            any(x.get("name") == "deepseek.local.toml" for x in result["manifest"]["missing"])
        )

    def test_valid_hash_does_not_make_invalid_database_restorable(self):
        result = self.bundle()
        corrupt = self.root / "invalid_db.zip"
        with zipfile.ZipFile(result["path"]) as zin:
            contents = {name: zin.read(name) for name in zin.namelist()}
        raw = b"not a sqlite database"
        manifest = json.loads(contents["manifest.json"])
        entry = next(x for x in manifest["entries"] if x["path"] == "desktop/research.sqlite3")
        entry["sha256"] = hashlib.sha256(raw).hexdigest()
        entry["bytes"] = len(raw)
        contents["desktop/research.sqlite3"] = raw
        contents["manifest.json"] = json.dumps(manifest).encode()
        with zipfile.ZipFile(corrupt, "w") as out:
            for name, content in contents.items():
                out.writestr(name, content)
        with self.assertRaises((ValueError, sqlite3.DatabaseError)):
            restore_isolated(corrupt, self.root / "invalid_restore")
        self.assertFalse((self.root / "invalid_restore").exists())

    def test_invalid_destination_failure_is_recorded_and_desktop_lock_is_respected(self):
        with self.assertRaises(ValueError):
            self.bundle(self.root / "invalid.txt")
        self.assertEqual(self.store.setting("last_research_backup")["status"], "failed")
        with desktop_lock(self.store):
            with self.assertRaises(ValueError):
                self.bundle()
        self.assertFalse((self.project / "var/locks/research-maintenance.lock").exists())


class MaintenanceUITests(MaintenanceFixture):
    def test_pages_filter_resolve_show_history_and_summarize_isolated_backup(self):
        from PySide6.QtWidgets import QApplication
        from dayline_research.desktop.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with (
            patch("dayline_research.desktop.ui.QTimer.singleShot"),
            patch.object(MainWindow, "submit"),
        ):
            window = MainWindow(self.project, self.store.root)
            try:
                self.assertIn(
                    "待复核", [window.tabs.tabText(i) for i in range(window.tabs.count())]
                )
                self.assertIn(
                    "备份与恢复", [window.tabs.tabText(i) for i in range(window.tabs.count())]
                )
                page = window.review_page
                page.loaded(page.service.listing())
                self.assertEqual(page.table.rowCount(), 1)
                page.table.setCurrentCell(0, 0)
                page.show_selected()
                self.assertIn("同证券报告", page.details.toPlainText())
                page.query.setText("999999")
                self.assertEqual(page.table.rowCount(), 0)
                page.query.clear()
                self.assertEqual(page.table.rowCount(), 1)
                page.service.decide(page.events[0], "resolved", "proof", "document", "", "reviewer")
                page.loaded(page.service.listing())
                self.assertEqual(page.table.rowCount(), 0)
                page.state.setCurrentIndex(page.state.findData("resolved"))
                self.assertEqual(page.table.rowCount(), 1)
                page.table.setCurrentCell(0, 0)
                page.show_selected()
                self.assertIn("reviewer", page.details.toPlainText())
                result = self.bundle()
                window.backup_page.show_manifest(result["manifest"])
                self.assertIn("研究备份", window.backup_page.browser.toPlainText())
                self.assertIn("桌面业务记录", window.backup_page.browser.toPlainText())
                self.assertFalse(window.backup_page.apply_button.isEnabled())
            finally:
                window.close()

    def test_new_backup_or_recovery_selection_invalidates_previous_preview(self):
        from PySide6.QtWidgets import QApplication
        from dayline_research.desktop.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with (
            patch("dayline_research.desktop.ui.QTimer.singleShot"),
            patch.object(MainWindow, "submit"),
        ):
            window = MainWindow(self.project, self.store.root)
            try:
                page = window.backup_page
                page.preview = self.root / "old"
                page.archive = self.root / "old.zip"
                page.apply_button.setEnabled(True)
                with (
                    patch.object(page, "execute"),
                    patch(
                        "dayline_research.desktop.maintenance_ui.QFileDialog.getSaveFileName",
                        return_value=(str(self.root / "new.zip"), "ZIP"),
                    ),
                ):
                    page.create()
                self.assertIsNone(page.preview)
                self.assertFalse(page.apply_button.isEnabled())
                page.preview = self.root / "old"
                page.archive = self.root / "new.zip"
                page.apply_button.setEnabled(True)
                with (
                    patch.object(page, "execute"),
                    patch(
                        "dayline_research.desktop.maintenance_ui.QFileDialog.getExistingDirectory",
                        return_value=str(self.root),
                    ),
                ):
                    page.recover()
                self.assertIsNone(page.preview)
                self.assertFalse(page.apply_button.isEnabled())
            finally:
                window.close()

    def test_daily_update_completion_refreshes_review_events(self):
        from PySide6.QtWidgets import QApplication
        from dayline_research.desktop.ui import MainWindow

        app = QApplication.instance() or QApplication([])
        with (
            patch("dayline_research.desktop.ui.QTimer.singleShot"),
            patch.object(MainWindow, "submit"),
        ):
            window = MainWindow(self.project, self.store.root)
            try:
                summary = {
                    "updated": 0,
                    "skipped": 1,
                    "failed": 0,
                    "quality_review": self.review.listing(),
                }
                window.submit = lambda fn, done, operation=False: done(summary)
                with patch.object(window, "warm_cache"):
                    window.update_all()
                self.assertEqual(len(window.review_page.events), 1)
                self.assertFalse(window.busy)
                self.assertEqual(window.review_page.table.rowCount(), 1)
            finally:
                window.close()


if __name__ == "__main__":
    unittest.main()
