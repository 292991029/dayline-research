"""Repository boundary; construction never opens or creates a database."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dayline_research.domain.errors import NotImplementedStage
from dayline_research.domain.models import PlanChange, RunManifest, WeeklyPlan


@dataclass(frozen=True, slots=True)
class SqliteResearchRepository:
    database_path: Path

    def latest_plan(self, as_of: datetime) -> WeeklyPlan | None:
        raise NotImplementedStage("Versioned repository and migrations pending.")

    def save_plan(self, plan: WeeklyPlan, expected_revision: int | None) -> None:
        raise NotImplementedStage("Immutable plan revisions and atomic writes pending.")

    def append_changes(self, changes: Sequence[PlanChange], expected_revision: int) -> None:
        raise NotImplementedStage("Append-only events and optimistic concurrency pending.")

    def find_run(self, idempotency_key: str) -> RunManifest | None:
        raise NotImplementedStage("Persistent idempotency lookup pending.")

    def save_run(self, run: RunManifest) -> None:
        raise NotImplementedStage("Run journal persistence pending.")
