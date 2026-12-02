"""Static dependency ordering for later workflow implementation."""

from dataclasses import dataclass
from datetime import datetime

from dayline_research.domain.errors import NotImplementedStage
from dayline_research.domain.models import EvidencePack


@dataclass(frozen=True, slots=True)
class WorkflowSpec:
    name: str
    version: str
    steps: tuple[str, ...]


DAILY = WorkflowSpec("daily", "v1-draft", (
    "validate-configuration-and-explicit-universe",
    "resolve-calendar-and-target-session",
    "acquire-run-lock-and-check-idempotency",
    "read-user-updated-price-files",
    "apply-metadata-and-data-quality-gates",
    "build-versioned-daily-and-weekly-snapshot",
    "compute-technical-facts-as-of-cutoff",
    "evaluate-frozen-weekly-plan",
    "optionally-collect-separate-market-context",
    "build-evidence-pack-for-codex",
    "receive-and-validate-codex-report",
    "atomically-persist-changes-and-report",
    "record-run-and-notify-meaningful-change",
))

WEEKLY = WorkflowSpec("weekly", "v1-draft", (
    "validate-configuration-calendar-and-completed-week",
    "acquire-run-lock-and-check-idempotency",
    "select-or-build-qualified-snapshot",
    "review-previous-plan-and-append-only-changes",
    "build-weekly-evidence-pack-for-codex",
    "receive-proposed-plan-and-weekly-report",
    "validate-conditions-evidence-and-plan-revisions",
    "atomically-save-new-plan-report-and-run",
    "notify-weekly-review",
))


class WorkflowRunner:
    """Future composition root will inject adapters. No background work on import."""

    def prepare(self, workflow: WorkflowSpec, as_of: datetime) -> EvidencePack:
        raise NotImplementedStage("Workflow execution is outside the architecture-only stage.")
