"""Append-only prediction/outcome ledger and explicit challenger promotion gates.

Learning is data/model versioning. Recording observations never changes weights.
No scheduler, external API or brokerage connection is created here.
"""

from __future__ import annotations

import json
import base64
import hashlib
import math
from datetime import date, datetime, timezone
import sqlite3
from pathlib import Path


class ObservationStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS predictions (
            id TEXT PRIMARY KEY, as_of TEXT NOT NULL, instrument TEXT NOT NULL,
            model_id TEXT NOT NULL, horizon INTEGER NOT NULL CHECK(horizon BETWEEN 1 AND 30),
            probability REAL NOT NULL CHECK(probability BETWEEN 0 AND 1),
            payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outcomes (
            prediction_id TEXT PRIMARY KEY REFERENCES predictions(id),
            evaluated_at TEXT NOT NULL, label_end TEXT NOT NULL,
            net_return REAL NOT NULL, basis TEXT NOT NULL);
        """)
        self.connection.execute("PRAGMA foreign_keys=ON")

    def close(self):
        self.connection.close()

    def record(
        self,
        ident: str,
        as_of: str,
        instrument: str,
        model_id: str,
        horizon: int,
        probability: float,
        payload: dict,
    ):
        values = (
            ident,
            as_of,
            instrument,
            model_id,
            horizon,
            probability,
            json.dumps(payload, sort_keys=True, ensure_ascii=False),
        )
        existing = self.connection.execute(
            "SELECT * FROM predictions WHERE id=?", (ident,)
        ).fetchone()
        if existing:
            if tuple(existing) != values:
                raise ValueError("Cannot rewrite an earlier prediction")
            return
        with self.connection:
            self.connection.execute("INSERT INTO predictions VALUES (?,?,?,?,?,?,?)", values)

    def settle(
        self,
        ident: str,
        evaluated_at: str,
        label_end: str,
        net_return: float,
        basis: str,
        calendar: list[str],
    ):
        row = self.connection.execute(
            "SELECT as_of,horizon FROM predictions WHERE id=?", (ident,)
        ).fetchone()
        if row is None:
            raise ValueError("Unknown prediction")
        as_of, horizon = row
        if as_of not in calendar or label_end not in calendar:
            raise ValueError("Calendar does not cover the observation")
        if (
            calendar.index(label_end) - calendar.index(as_of) != horizon + 1
            or evaluated_at < label_end
        ):
            raise ValueError("Outcome not mature at the declared horizon")
        values = (ident, evaluated_at, label_end, float(net_return), basis)
        existing = self.connection.execute(
            "SELECT * FROM outcomes WHERE prediction_id=?", (ident,)
        ).fetchone()
        if existing:
            if tuple(existing) != values:
                raise ValueError("Cannot rewrite a settled outcome")
            return
        with self.connection:
            self.connection.execute("INSERT INTO outcomes VALUES (?,?,?,?,?)", values)


def promotion_check(candidate: dict) -> dict:
    """Predeclared conservative gates; an actual approval is still separate."""
    required = [
        "fresh_test_after_training",
        "matured_trades",
        "brier",
        "champion_brier",
        "max_drawdown",
        "champion_max_drawdown",
        "cost_stress_return",
        "unsupported_held",
        "t1_violations",
    ]
    missing = [key for key in required if key not in candidate]
    if missing:
        return {
            "eligible": False,
            "reasons": ["missing: " + ",".join(missing)],
            "automatic_promotion": False,
        }
    numeric = [
        "matured_trades",
        "brier",
        "champion_brier",
        "max_drawdown",
        "champion_max_drawdown",
        "cost_stress_return",
        "unsupported_held",
        "t1_violations",
    ]
    if type(candidate["fresh_test_after_training"]) is not bool or any(
        type(candidate[key]) not in (int, float) or not math.isfinite(candidate[key])
        for key in numeric
    ):
        return {
            "eligible": False,
            "reasons": ["invalid metric types or non-finite values"],
            "automatic_promotion": False,
        }
    if (
        any(
            type(candidate[key]) is not int or candidate[key] < 0
            for key in ["matured_trades", "unsupported_held", "t1_violations"]
        )
        or any(not 0 <= candidate[key] <= 1 for key in ["brier", "champion_brier"])
        or any(not -1 <= candidate[key] <= 0 for key in ["max_drawdown", "champion_max_drawdown"])
    ):
        return {
            "eligible": False,
            "reasons": ["metrics outside valid ranges"],
            "automatic_promotion": False,
        }
    reasons = []
    if not candidate["fresh_test_after_training"]:
        reasons.append("no fresh forward holdout")
    if candidate["matured_trades"] < 100:
        reasons.append("under 100 matured trades")
    if candidate["brier"] >= candidate["champion_brier"]:
        reasons.append("probability calibration did not improve")
    if candidate["max_drawdown"] < candidate["champion_max_drawdown"] - 0.02:
        reasons.append("drawdown worsened over 2 percentage points")
    if candidate["cost_stress_return"] <= 0:
        reasons.append("cost stress not positive")
    if candidate["unsupported_held"] or candidate["t1_violations"]:
        reasons.append("execution/data invariant failed")
    return {"eligible": not reasons, "reasons": reasons, "automatic_promotion": False}


def model_validation(experiment: Path, model_path: Path, kind: str, horizon: int) -> dict:
    """Check exact evidence bytes and return a lossless snapshot for the observation ledger.

    This reads once, performs no file writes, and cannot promote a model or trade.
    Both rejected and accepted artifacts retain the same evidence provenance.
    """
    rejected = {"eligible": False, "automatic_promotion": False}
    provenance = {"evidence_sha256": None, "evidence_snapshot": None}
    path = experiment / "validation_status.json"
    if not path.exists():
        return dict(
            rejected,
            **provenance,
            status="缺少新留出验证证据",
            reasons=["validation_status.json missing"],
        )
    try:
        raw = path.read_bytes()
        provenance = {
            "evidence_sha256": hashlib.sha256(raw).hexdigest(),
            "evidence_snapshot": {
                "encoding": "base64",
                "content": base64.b64encode(raw).decode("ascii"),
            },
        }
        record = json.loads(raw)
        if (
            not isinstance(record, dict)
            or type(record.get("schema_version")) is not int
            or record["schema_version"] != 1
        ):
            raise ValueError("invalid evidence schema version")
        if record["model_sha256"] != hashlib.sha256(model_path.read_bytes()).hexdigest():
            raise ValueError("model fingerprint mismatch")
        evidence = record["evaluations"][kind]
        if type(evidence["horizon"]) is not int or evidence["horizon"] != horizon:
            raise ValueError("horizon mismatch")
        trained = date.fromisoformat(evidence["training_label_end"])
        start = date.fromisoformat(evidence["holdout_start"])
        end = date.fromisoformat(evidence["holdout_end"])
        evaluated = datetime.fromisoformat(evidence["evaluated_at"])
        if (
            evaluated.tzinfo is None
            or not trained < start <= end <= evaluated.date()
            or evaluated > datetime.now(timezone.utc)
        ):
            raise ValueError("invalid forward holdout/evaluation dates")
        metrics = evidence["metrics"]
        if not isinstance(metrics, dict):
            raise ValueError("metrics must be an object")
        result = promotion_check(metrics)
        return dict(
            result,
            **provenance,
            status="通过研究门槛，仍为影子输出" if result["eligible"] else "未通过验证",
        )
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        return dict(rejected, **provenance, status="验证证据无效", reasons=[str(exc)])
