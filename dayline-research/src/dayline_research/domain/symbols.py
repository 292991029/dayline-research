"""User-facing six-digit codes and internal unambiguous security identities.

No exchange-prefix guessing: candidates must originate from a real catalogue.
Transient lookup types, not persisted versioned research contracts.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from dayline_research.domain.errors import ConfigurationIncomplete
from dayline_research.domain.models import Market


@dataclass(frozen=True, slots=True)
class CodeCandidate:
    market: Market
    code: str
    name: str | None
    day_file_available: bool
    metadata_source: str
    kind_hint: str | None = None

    @property
    def instrument_id(self) -> str:
        return f"{self.market.value}.{self.code}"


class CodeNotFound(ConfigurationIncomplete):
    """No catalogue candidate matched the requested code."""


class AmbiguousCode(ConfigurationIncomplete):
    """Display names/options to the user; a prefix must not be required."""

    def __init__(self, code: str, candidates: tuple[CodeCandidate, ...]):
        self.code = code
        self.candidates = candidates
        labels = ", ".join(f"{item.name or '名称待核实'} ({item.market.value})" for item in candidates)
        super().__init__(f"代码 {code} 有多个匹配，请选择证券名称：{labels}")


def normalize_code(value: str) -> str:
    """Accept six ASCII digits, including zeros; reject integers and prefixes."""
    if not isinstance(value, str):
        raise ConfigurationIncomplete("证券代码必须是六位字符串，避免丢失前导零。")
    code = value.strip()
    if re.fullmatch(r"[0-9]{6}", code) is None:
        raise ConfigurationIncomplete("请输入六位数字代码，例如 000001。")
    return code


def resolve_code(value: str, catalogue: Sequence[CodeCandidate], *,
                 selected_id: str | None = None) -> CodeCandidate:
    """selected_id is a persisted UI selection, never required user input.

File presence is shown but does not silently decide a collision; a missing day
file is an ingestion/data-state problem rather than a different security.
"""
    code = normalize_code(value)
    matches: dict[str, CodeCandidate] = {}
    for candidate in catalogue:
        if candidate.code != code:
            continue
        previous = matches.get(candidate.instrument_id)
        if previous is not None and previous != candidate:
            raise ConfigurationIncomplete(f"证券元数据冲突：{candidate.instrument_id}")
        matches[candidate.instrument_id] = candidate
    if not matches:
        raise CodeNotFound(f"本地证券目录未找到 {code}。")
    if selected_id is not None:
        if selected_id not in matches:
            raise ConfigurationIncomplete("保存的证券选择与输入代码不匹配。")
        return matches[selected_id]
    if len(matches) > 1:
        raise AmbiguousCode(code, tuple(matches[key] for key in sorted(matches)))
    return next(iter(matches.values()))
