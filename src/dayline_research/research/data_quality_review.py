"""Merge frozen experiment reviews and immutable desktop anomaly observations, read-only."""

import json
import hashlib
import sqlite3
from pathlib import Path


def desktop_events(database: Path | None) -> list[dict]:
    if database is None or not database.exists():
        return []
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='quality_events'"
        ).fetchone():
            return []
        rows = connection.execute("SELECT * FROM quality_events ORDER BY event_date,id").fetchall()
        return [
            dict(
                instrument=r["instrument"],
                date=r["event_date"],
                source_hash=r["source_hash"],
                observed_at=r["observed_at"],
                reason=json.loads(r["payload"])["reason"],
            )
            for r in rows
        ]
    finally:
        connection.close()


def runtime_reviews(database: Path | None) -> list[dict]:
    if database is None or not database.exists():
        return []
    c = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if not c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_actions'"
        ).fetchone():
            return []
        return [
            json.loads(row[0])
            for row in c.execute("SELECT payload FROM review_actions ORDER BY id")
        ]
    finally:
        c.close()


def backlog(experiment: Path, review_path: Path, desktop_database: Path | None = None) -> dict:
    quality_path = experiment / "data_quality.json"
    quality = (
        json.loads(quality_path.read_text("utf8")) if quality_path.exists() else {"assets": []}
    )
    reviews = json.loads(review_path.read_text("utf8")) if review_path.exists() else []
    indexed = {(r["instrument"], r["date"]): r for r in reviews}
    runtime = runtime_reviews(desktop_database)
    for record in runtime:
        indexed[(record["instrument"], record["date"])] = record
    audit_hash = (
        hashlib.sha256(quality_path.read_bytes()).hexdigest() if quality_path.exists() else None
    )
    ledgers = {p.name: json.loads(p.read_text("utf8")) for p in experiment.glob("*_ledger.json")}
    merged = {}
    for asset in quality["assets"]:
        for day in asset["unsupported_events"]:
            merged.setdefault((asset["id"], day), {"sources": [], "desktop_observations": []})[
                "sources"
            ].append("experiment")
    for event in desktop_events(desktop_database):
        row = merged.setdefault(
            (event["instrument"], event["date"]), {"sources": [], "desktop_observations": []}
        )
        if "desktop" not in row["sources"]:
            row["sources"].append("desktop")
        row["desktop_observations"].append(
            {k: v for k, v in event.items() if k not in ["instrument", "date"]}
        )
    events = []
    for (instrument, day), row in sorted(merged.items()):
        review = indexed.get((instrument, day), {})
        evidence = review.get("evidence", "")
        reviewed_hashes = review.get("source_hashes", [])
        resolved = (
            review.get("status") == "resolved"
            and isinstance(evidence, str)
            and bool(evidence.strip())
            and isinstance(reviewed_hashes, list)
            and (
                not review.get("runtime")
                or "experiment" not in row["sources"]
                or review.get("experiment_hash") == audit_hash
            )
            and all(x["source_hash"] in reviewed_hashes for x in row["desktop_observations"])
        )
        trades = {
            name: sum(
                t["code"] == instrument and t["entry"] <= day <= t["exit"] for t in ledger["trades"]
            )
            for name, ledger in ledgers.items()
        }
        positions = [
            name
            for name, ledger in ledgers.items()
            if instrument in ledger.get("open_positions", {})
            and ledger["open_positions"][instrument]["entry"] <= day
        ]
        events.append(
            dict(
                instrument=instrument,
                date=day,
                status="resolved"
                if resolved
                else (
                    "deferred"
                    if review.get("status") == "deferred"
                    and all(
                        x["source_hash"] in reviewed_hashes for x in row["desktop_observations"]
                    )
                    and (
                        not review.get("runtime")
                        or "experiment" not in row["sources"]
                        or review.get("experiment_hash") == audit_hash
                    )
                    else "pending"
                ),
                experiment_hash=audit_hash if "experiment" in row["sources"] else None,
                review_history=[
                    r for r in runtime if r["instrument"] == instrument and r["date"] == day
                ],
                review_origin="runtime"
                if review.get("runtime")
                else ("legacy" if review else "none"),
                last_review=review,
                sources=sorted(set(row["sources"])),
                desktop_observations=row["desktop_observations"],
                review_trigger=review.get("review_trigger", "before_next_experiment"),
                evidence=evidence,
                completed_trades_spanning_event={k: v for k, v in trades.items() if v},
                open_position_ledgers=positions,
                impact_limit="Counts cover stored ledger trades only; excluded labels/reports require a separately versioned rerun.",
            )
        )
    pending = sum(x["status"] != "resolved" for x in events)
    return dict(
        pending=pending,
        events=events,
        status="review_required" if pending else "no pending events",
        sources={
            "experiment_audit_available": quality_path.exists(),
            "desktop_database_available": desktop_database is not None
            and desktop_database.exists(),
        },
    )
