"""Read-only names/market adapter for the locally inspected 360-byte TNF format.

This adapter confirms names and market only. It does not assert asset class,
price divisor, volume units or adjustment basis. Other formats fail explicitly.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from dayline_research.domain.errors import ConfigurationIncomplete, DataNotReady
from dayline_research.domain.models import Market
from dayline_research.domain.symbols import CodeCandidate


@dataclass(frozen=True, slots=True)
class CatalogIssue:
    record_index: int | None
    code: str | None
    detail: str


@dataclass(frozen=True, slots=True)
class CatalogRead:
    entries: tuple[CodeCandidate, ...]
    issues: tuple[CatalogIssue, ...]
    source_path: str
    record_size: int


def parse_tnf360(data: bytes, market: Market, day_codes: frozenset[str],
                 source_label: str) -> CatalogRead:
    if len(data) < 50 or (len(data) - 50) % 360:
        raise ConfigurationIncomplete("证券缓存不符合已验证的50字节头+360字节记录，需检查版本。")
    entries = []
    issues = []
    for index, offset in enumerate(range(50, len(data), 360)):
        record = data[offset:offset+360]
        try:
            code = record[:6].decode("ascii")
        except UnicodeDecodeError:
            issues.append(CatalogIssue(index, None, "代码不是ASCII。"))
            continue
        if not re.fullmatch(r"[0-9]{6}", code):
            issues.append(CatalogIssue(index, code, "代码不是六位数字。"))
            continue
        try:
            name = record[31:47].split(b"\0", 1)[0].decode("gb18030").strip()
        except UnicodeDecodeError:
            issues.append(CatalogIssue(index, code, "名称编码无法严格解析。"))
            name = None
        entries.append(CodeCandidate(market, code, name or None, code in day_codes, source_label))
    if not entries:
        raise ConfigurationIncomplete("证券缓存为空或没有可识别的六位代码。")
    return CatalogRead(tuple(entries), tuple(issues), source_label, 360)


def include_day_only_codes(result: CatalogRead, market: Market,
                           day_codes: frozenset[str]) -> CatalogRead:
    """A name-cache omission must not erase an existing price-file identity."""
    existing = {entry.code for entry in result.entries}
    extras = tuple(sorted(day_codes - existing))
    entries = result.entries + tuple(CodeCandidate(market, code, None, True,
                                                   "day-file-name-only") for code in extras)
    issues = result.issues + tuple(CatalogIssue(None, code,
                         "存在日线文件但名称缓存缺项，名称和品种待补充。") for code in extras)
    return CatalogRead(entries, issues, result.source_path, result.record_size)


@dataclass(frozen=True, slots=True)
class Tdx360NameCatalog:
    cache_path: Path
    day_directory: Path
    market: Market

    def read(self) -> CatalogRead:
        before = self.cache_path.stat()
        data = self.cache_path.read_bytes()
        after = self.cache_path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise DataNotReady("读取期间证券缓存发生变化，请稍后重试。")
        if not self.day_directory.is_dir():
            raise ConfigurationIncomplete("日线目录不可用，不能将其静默解释为没有日线。")
        prefix = self.market.value
        codes = frozenset(p.stem[len(prefix):] for p in self.day_directory.glob(f"{prefix}*.day")
                          if p.is_file() and re.fullmatch(r"[0-9]{6}", p.stem[len(prefix):]))
        result = parse_tnf360(data, self.market, codes, str(self.cache_path))
        return include_day_only_codes(result, self.market, codes)
