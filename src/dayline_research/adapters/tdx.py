"""TDX source boundary. No files are read by this scaffold."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from dayline_research.domain.errors import NotImplementedStage
from dayline_research.domain.models import DailyBar, Instrument


@dataclass(frozen=True, slots=True)
class TdxDaySource:
    directory: Path

    def read_daily(self, instrument: Instrument, as_of: datetime) -> Sequence[DailyBar]:
        raise NotImplementedStage(
            "Implement stable reads, instrument-specific units, revision detection, "
            "price-basis checks and as-of filtering before using TDX files."
        )
