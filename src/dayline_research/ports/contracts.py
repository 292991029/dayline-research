"""No concrete implementation or dependency wiring is performed here."""

from collections.abc import Sequence
from contextlib import AbstractContextManager
from datetime import date, datetime
from typing import Protocol

from dayline_research.domain.models import (
    DailyBar, EvidencePack, Instrument, Market, MarketEvent, PlanChange,
    QualityReport, ResearchReport, RunManifest, SearchQuery, SnapshotRef,
    SourceDocument, TechnicalFact, WeeklyBar, WeeklyPlan,
)


class PriceSource(Protocol):
    def read_daily(self, instrument: Instrument, as_of: datetime) -> Sequence[DailyBar]: ...


class TradingCalendar(Protocol):
    def expected_session(self, market: Market, as_of: datetime) -> date: ...
    def sessions(self, market: Market, start: date, end: date) -> Sequence[date]: ...
    def is_week_complete(self, market: Market, as_of: datetime) -> bool: ...


class QualityGate(Protocol):
    def evaluate(self, instruments: Sequence[Instrument], bars: Sequence[DailyBar],
                 target: date) -> QualityReport: ...


class WeeklyAggregator(Protocol):
    def aggregate(self, instrument: Instrument, bars: Sequence[DailyBar],
                  calendar: TradingCalendar, as_of: datetime) -> Sequence[WeeklyBar]: ...


class TechnicalEngine(Protocol):
    def calculate(self, snapshot: SnapshotRef, daily: Sequence[DailyBar],
                  weekly: Sequence[WeeklyBar]) -> Sequence[TechnicalFact]: ...


class PlanEvaluator(Protocol):
    def evaluate(self, plan: WeeklyPlan, facts: Sequence[TechnicalFact],
                 as_of: datetime) -> Sequence[PlanChange]: ...


class ResearchRepository(Protocol):
    def latest_plan(self, as_of: datetime) -> WeeklyPlan | None: ...
    def save_plan(self, plan: WeeklyPlan, expected_revision: int | None) -> None: ...
    def append_changes(self, changes: Sequence[PlanChange], expected_revision: int) -> None: ...
    def find_run(self, idempotency_key: str) -> RunManifest | None: ...
    def save_run(self, run: RunManifest) -> None: ...


class RunLock(Protocol):
    def acquire(self, scope: str) -> AbstractContextManager[None]: ...


class DocumentRetriever(Protocol):
    def search(self, query: SearchQuery) -> Sequence[SourceDocument]: ...
    def fetch(self, document: SourceDocument) -> SourceDocument: ...


class ContextSummarizer(Protocol):
    def summarize(self, documents: Sequence[SourceDocument],
                  as_of: datetime) -> Sequence[MarketEvent]: ...


class EvidencePackBuilder(Protocol):
    def build(self, snapshot: SnapshotRef, quality: QualityReport,
              facts: Sequence[TechnicalFact], plan: WeeklyPlan | None,
              changes: Sequence[PlanChange],
              events: Sequence[MarketEvent]) -> EvidencePack: ...


class ReportValidator(Protocol):
    def validate(self, report: ResearchReport, pack: EvidencePack) -> None: ...


class ReportPublisher(Protocol):
    def publish(self, report: ResearchReport) -> str: ...
