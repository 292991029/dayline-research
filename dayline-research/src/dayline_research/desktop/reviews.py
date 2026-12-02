"""Versioned review decisions in the desktop database, independent of source documents."""

from datetime import datetime, timezone
import json
from pathlib import Path
from dayline_research.research.data_quality_review import backlog


class ReviewService:
    def __init__(self, project, store):
        self.project = Path(project)
        self.store = store

    def listing(self):
        return backlog(
            self.project / "var/research/longonly_v1",
            self.project / "docs/data_quality_reviews.json",
            self.store.path,
        )

    @staticmethod
    def binding(event):
        return {
            "source_hashes": sorted(x["source_hash"] for x in event["desktop_observations"]),
            "experiment_hash": event.get("experiment_hash"),
        }

    def decide(self, event, status, evidence, source, note, actor):
        if status not in {"pending", "resolved", "deferred", "note"}:
            raise ValueError("未知复核动作")
        evidence = evidence.strip()
        source = source.strip()
        note = note.strip()
        actor = actor.strip()
        if not actor:
            raise ValueError("请填写处理人说明")
        if status == "resolved" and (not evidence or not source):
            raise ValueError("确认核实必须填写依据和来源")
        if status in {"note", "deferred"} and not note:
            raise ValueError("请填写说明或暂缓原因")
        current = next(
            (
                x
                for x in self.listing()["events"]
                if (x["instrument"], x["date"]) == (event["instrument"], event["date"])
            ),
            None,
        )
        if current is None:
            raise ValueError("事件已不可用，请刷新")
        if self.binding(current) != self.binding(event):
            raise ValueError("输入证据已变化，请刷新后重新复核")
        old = current.get("last_review", {})
        record = dict(
            instrument=event["instrument"],
            date=event["date"],
            runtime=True,
            legacy_review=(
                old.get("legacy_review")
                if old.get("runtime")
                else (old if current.get("review_origin") == "legacy" else None)
            ),
            status=(current["status"] if status == "note" else status),
            action=status,
            evidence=evidence or (old.get("evidence", "") if status == "note" else ""),
            source=source or (old.get("source", "") if status == "note" else ""),
            note=note,
            actor=actor,
            created_at=datetime.now(timezone.utc).isoformat(),
            **self.binding(current),
        )
        from dayline_research.desktop.research_backup import desktop_lock

        with desktop_lock(self.store), self.store.connect() as c:
            fresh = next(
                (
                    x
                    for x in self.listing()["events"]
                    if (x["instrument"], x["date"]) == (event["instrument"], event["date"])
                ),
                None,
            )
            if fresh is None or self.binding(fresh) != self.binding(current):
                raise ValueError("输入证据已变化，请刷新")
            c.execute(
                "CREATE TABLE IF NOT EXISTS review_actions(id INTEGER PRIMARY KEY AUTOINCREMENT,payload TEXT NOT NULL)"
            )
            c.execute(
                "INSERT INTO review_actions(payload) VALUES (?)",
                (json.dumps(record, ensure_ascii=False, sort_keys=True),),
            )
        return record

    def details(self, event):
        with self.store.connect() as c:
            reports = [
                dict(r)
                for r in c.execute(
                    "SELECT id,data_date,created_at,version FROM reports WHERE instrument=? ORDER BY data_date DESC,id DESC LIMIT 100",
                    (event["instrument"],),
                )
            ]
            plans = [
                dict(r)
                for r in c.execute(
                    "SELECT id,report_id,created_at FROM plans WHERE instrument=? ORDER BY id DESC LIMIT 100",
                    (event["instrument"],),
                )
            ]
        return dict(
            event=event,
            reports=reports,
            plans=plans,
            relation_note="以下为同证券报告/方案供核对，最多各100项；不代表已确认受影响。已有交易影响为零也不代表无影响。",
        )
