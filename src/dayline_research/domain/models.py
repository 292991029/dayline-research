"""Version-1 contracts. Construction is not validation; schemas/gates own validation.

All datetime values must be timezone-aware. Instrument IDs use market.code.
Money/price serialization uses decimal strings; unknown values stay null.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum


class Market(StrEnum):
    SH = "sh"
    SZ = "sz"
    BJ = "bj"


class SecurityKind(StrEnum):
    STOCK = "stock"
    INDEX = "index"
    ETF = "etf"
    FUND = "fund"
    BOND = "bond"
    OTHER = "other"


class DataState(StrEnum):
    READY = "ready"
    UNVERIFIED = "unverified"
    STALE = "stale"
    MISSING = "missing"
    INSUFFICIENT = "insufficient-history"
    INVALID = "invalid"


class WatchState(StrEnum):
    OBSERVING = "observing"
    WAITING = "waiting-confirmation"
    CONFIRMED = "confirmed"
    WEAKENING = "weakening"
    INVALIDATED = "invalidated"
    EXPIRED = "expired"


class RunState(StrEnum):
    PLANNED = "planned"
    RUNNING = "running"
    DATA_NOT_READY = "data-not-ready"
    VALIDATION_FAILED = "validation-failed"
    FAILED = "failed"
    COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class Instrument:
    instrument_id: str
    market: Market
    code: str
    kind: SecurityKind
    metadata_state: DataState
    name: str | None = None
    benchmark_id: str | None = None
    price_divisor: Decimal | None = None
    volume_unit: str | None = None
    currency: str = "CNY"


@dataclass(frozen=True, slots=True)
class DailyBar:
    instrument_id: str
    session: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    amount: Decimal
    volume_raw: int
    volume_unit: str
    raw_ohlc: tuple[int, int, int, int]
    adjustment_basis: str
    source_digest: str
    available_at: datetime


@dataclass(frozen=True, slots=True)
class WeeklyBar:
    instrument_id: str
    week_start: date
    last_session: date
    expected_last_session: date
    complete: bool
    observed_session_count: int
    expected_session_count: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    amount: Decimal
    volume_raw: int
    volume_unit: str
    adjustment_basis: str
    available_at: datetime


@dataclass(frozen=True, slots=True)
class QualityIssue:
    code: str
    severity: str
    detail: str
    instrument_id: str | None = None


@dataclass(frozen=True, slots=True)
class QualityReport:
    report_id: str
    target_session: date
    state: DataState
    publication_allowed: bool
    expected_instrument_ids: tuple[str, ...]
    valid_instrument_ids: tuple[str, ...]
    issues: tuple[QualityIssue, ...]


@dataclass(frozen=True, slots=True)
class SnapshotRef:
    snapshot_id: str
    as_of: datetime
    target_session: date
    universe_version: str
    calendar_version: str
    indicator_version: str
    source_digest: str
    quality_report_id: str


@dataclass(frozen=True, slots=True)
class TechnicalFact:
    fact_id: str
    snapshot_id: str
    instrument_id: str
    session: date
    timeframe: str
    metric: str
    value: Decimal | None
    unit: str
    state: DataState
    available_at: datetime
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Condition:
    condition_id: str
    metric: str
    timeframe: str
    operator: str
    threshold: Decimal
    consecutive_closes: int
    frozen_at: datetime
    rule_version: str


@dataclass(frozen=True, slots=True)
class WatchItem:
    item_id: str
    instrument_id: str
    state: WatchState
    data_state: DataState
    thesis: str
    confirmation: tuple[Condition, ...]
    invalidation: tuple[Condition, ...]
    evidence_ids: tuple[str, ...]
    review_windows_sessions: tuple[int, ...]
    expires_on: date


@dataclass(frozen=True, slots=True)
class WeeklyPlan:
    schema_version: str
    plan_id: str
    revision: int
    created_at: datetime
    snapshot_id: str
    rule_version: str
    valid_from: date
    review_on: date
    items: tuple[WatchItem, ...]
    supersedes_plan_id: str | None = None


@dataclass(frozen=True, slots=True)
class PlanChange:
    change_id: str
    plan_id: str
    plan_revision: int
    item_id: str
    occurred_at: datetime
    previous_state: WatchState
    new_state: WatchState
    reason: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SearchQuery:
    query: str
    instrument_ids: tuple[str, ...]
    as_of: datetime
    count: int = 5


@dataclass(frozen=True, slots=True)
class SourceDocument:
    source_id: str
    title: str
    url: str
    retrieved_at: datetime
    content: str | None
    published_at: datetime | None = None
    event_at: datetime | None = None
    provider: str = "external"


@dataclass(frozen=True, slots=True)
class MarketEvent:
    event_id: str
    instrument_ids: tuple[str, ...]
    summary: str
    source_ids: tuple[str, ...]
    known_at: datetime
    event_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class EvidencePack:
    schema_version: str
    pack_id: str
    snapshot: SnapshotRef
    quality: QualityReport
    facts: tuple[TechnicalFact, ...]
    current_plan: WeeklyPlan | None
    changes: tuple[PlanChange, ...]
    source_documents: tuple[SourceDocument, ...] = ()
    market_events: tuple[MarketEvent, ...] = ()
    context_state: str = "disabled"


@dataclass(frozen=True, slots=True)
class ReportClaim:
    claim_id: str
    text: str
    evidence_ids: tuple[str, ...]
    category: str  # technical / context; never merge provenance.


@dataclass(frozen=True, slots=True)
class ResearchReport:
    schema_version: str
    report_id: str
    kind: str
    pack_id: str
    as_of: datetime
    plan_id: str | None
    claims: tuple[ReportClaim, ...]
    markdown: str
    prompt_version: str


@dataclass(frozen=True, slots=True)
class RunManifest:
    schema_version: str
    run_id: str
    workflow: str
    target_session: date
    input_digest: str
    rule_version: str
    idempotency_key: str
    state: RunState
    attempt: int = 1
    snapshot_id: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    output_refs: tuple[str, ...] = ()
    error_code: str | None = None
    metadata: tuple[tuple[str, str], ...] = ()
