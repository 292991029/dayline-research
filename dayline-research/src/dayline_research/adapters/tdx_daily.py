"""Official dated daily packages, without launching a TDX client.

Format reference: jing2uo/tdx2db, tdx/merge.go (MIT). The 150-byte code
records address 512-byte quote blocks. See docs/TDX_DIRECT_DOWNLOAD.md for
source links, field verification and the distinction from history ZIPs.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import struct
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path


URL_TEMPLATE = 'https://www.tdx.com.cn/products/data/data/g4day/{day}.zip'
MAX_DOWNLOAD = 12_000_000
MAX_EXPANDED = 64_000_000


class PackageNotPublished(ValueError):
    """HTTP 404 is pending/unavailable, not a successful empty update."""


@dataclass(frozen=True)
class DailyQuote:
    instrument: str
    session: date
    open: float
    high: float
    low: float
    close: float
    amount: float
    volume: int
    up_count: int
    down_count: int

    def day_record(self, divisor: int, index: bool = False) -> bytes | None:
        # Zero OHLC/turnover is not a completed bar (e.g. a suspended security).
        if min(self.open, self.high, self.low, self.close) <= 0:
            return None
        if self.volume == 0 and self.amount == 0:
            return None
        if divisor not in (100, 1000):
            raise ValueError('未核验的日线价格精度')
        if self.high < max(self.open, self.close, self.low) or self.low > min(self.open, self.close):
            raise ValueError(f'{self.instrument} 盘后包OHLC关系无效')
        if self.amount < 0:
            raise ValueError(f'{self.instrument} 盘后包成交额无效')
        prices = [int(math.floor(value * divisor + .5)) for value in
                  (self.open, self.high, self.low, self.close)]
        volume, reserved = self.volume, 0x10000
        if index:
            if max(self.up_count, self.down_count) > 65535:
                raise ValueError('指数涨跌家数超出已核验格式')
            reserved = self.up_count | (self.down_count << 16)
        elif volume > 0xffffffff:
            volume, remainder = divmod(volume, 100)
            reserved = 0xc3640000 | remainder
        if volume > 0xffffffff or any(value > 0xffffffff for value in prices):
            raise ValueError('日线整数超出已核验格式')
        return struct.pack('<5If2I', int(self.session.strftime('%Y%m%d')),
                           *prices, self.amount, volume, reserved)


def parse_package(content: bytes, session: date) -> dict[str, DailyQuote]:
    if len(content) > MAX_DOWNLOAD or not content.startswith(b'PK'):
        raise ValueError('不是已核验的单日ZIP包，或超过12MB上限')
    suffix = session.strftime('%y%m%d')
    quotes = {}
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
            names = [item.filename for item in entries]
            expected = {f'{market}{suffix}.{ext}' for market in ('sh', 'sz', 'bj') for ext in ('cod', 'md1')}
            if set(names) != expected or len(names) != len(expected):
                raise ValueError('单日包文件名/日期/市场集合不符；拒绝完整历史包和重复条目')
            if sum(item.file_size for item in entries) > MAX_EXPANDED:
                raise ValueError('单日包解压后超过64MB上限')
            for market in ('sh', 'sz', 'bj'):
                cod = archive.read(f'{market}{suffix}.cod')
                data = archive.read(f'{market}{suffix}.md1')
                if not cod or len(cod) % 150 or len(data) % 512 or len(cod) // 150 != len(data) // 512:
                    raise ValueError(f'{market} 代码表和行情块长度不符')
                sequences = set()
                for offset in range(0, len(cod), 150):
                    code = cod[offset:offset+6].decode('ascii')
                    if len(code) != 6 or not code.isdigit():
                        raise ValueError('单日包代码不是六位ASCII数字')
                    ident = f'{market}.{code}'
                    seq = struct.unpack_from('<H', cod, offset+32)[0]
                    if ident in quotes or seq in sequences or (seq+1)*512 > len(data):
                        raise ValueError('单日包代码/行情块重复或越界')
                    sequences.add(seq)
                    start = seq * 512
                    prices = struct.unpack_from('<4d', data, start+12)
                    amount = struct.unpack_from('<d', data, start+72)[0]
                    if not all(math.isfinite(value) for value in (*prices, amount)):
                        raise ValueError('单日包出现非有限量价')
                    quotes[ident] = DailyQuote(ident, session, *prices, amount,
                        struct.unpack_from('<Q', data, start+56)[0],
                        struct.unpack_from('<I', data, start+152)[0],
                        struct.unpack_from('<I', data, start+232)[0])
    except (zipfile.BadZipFile, UnicodeError, struct.error) as exc:
        raise ValueError('单日包损坏或格式未核验') from exc
    return quotes


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_package(session: date, cache: Path, opener=None, *, checkpoint=lambda: None) -> tuple[dict, dict]:
    """One bounded HTTP GET, no login, redirect, automatic retry or history ZIP."""
    cache = Path(cache)
    path = cache / f'{session:%Y%m%d}.zip'
    url = URL_TEMPLATE.format(day=f'{session:%Y%m%d}')
    cached = path.is_file()
    if cached:
        with path.open('rb') as stream:
            content = stream.read(MAX_DOWNLOAD+1)
    else:
        request = urllib.request.Request(url, headers={'User-Agent': 'DaylineResearch/0.1 (daily delta)'})
        transport = opener or urllib.request.build_opener(NoRedirect)
        try:
            deadline = time.monotonic() + 25
            with transport.open(request, timeout=25) as response:
                length = response.headers.get('Content-Length')
                if length and int(length) > MAX_DOWNLOAD:
                    raise ValueError('单日包超过下载上限')
                read = getattr(response, 'read1', response.read)
                parts = bytearray()
                while len(parts) <= MAX_DOWNLOAD:
                    checkpoint()
                    if time.monotonic() >= deadline:
                        raise TimeoutError('单日包下载超过时限')
                    block = read(min(64 * 1024, MAX_DOWNLOAD + 1 - len(parts)))
                    if not block:
                        break
                    parts.extend(block)
                content = bytes(parts)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise PackageNotPublished(f'{session} 单日盘后包尚未发布或不可用，下次启动重试') from None
            raise ValueError(f'单日包请求失败（HTTP {exc.code}）') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ValueError('无法连接通达信单日包接口，保留已有本地日线') from None
    checkpoint()
    quotes = parse_package(content, session)
    digest = hashlib.sha256(content).hexdigest()
    if not cached:
        cache.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.zip.tmp')
        temporary.write_bytes(content)
        os.replace(temporary, path)
    evidence = {'session': session.isoformat(), 'url': url, 'bytes': len(content),
                'sha256': digest, 'cached': cached, 'quote_count': len(quotes)}
    (cache / f'{session:%Y%m%d}.json').write_text(json.dumps(evidence, indent=2), 'utf8')
    return quotes, evidence
