"""Read only the public TDX identity/industry files, with no technical imports."""
from pathlib import Path

from .core import MacroError


def candidates(root, code):
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
        raise MacroError('证券代码必须是六位数字。')
    root = Path(root)
    result = {}
    for market, filename in [('sh', 'shs.tnf'), ('sz', 'szs.tnf'), ('bj', 'bjs.tnf')]:
        path = root / 'T0002/hq_cache' / filename
        if path.exists():
            raw = path.read_bytes()
            if len(raw) < 50 or (len(raw) - 50) % 360:
                raise MacroError(f'{filename} 格式尚不支持；请手动确认证券身份。')
            for offset in range(50, len(raw), 360):
                record = raw[offset:offset + 360]
                if record[:6] == code.encode('ascii'):
                    name = record[31:47].split(b'\0', 1)[0].decode('gb18030', errors='replace').strip()
                    result[market] = {'id': f'{market}.{code}', 'code': code, 'market': market,
                                      'name': name or '名称待补充', 'kind': 'unverified',
                                      'industry': '', 'industry_name': '',
                                      'identity_source': f'通达信本地名称目录 {filename}'}
        if market in {'sh', 'sz'} and market not in result:
            if (root / f'vipdoc/{market}/lday/{market}{code}.day').exists():
                result[market] = {'id': f'{market}.{code}', 'code': code, 'market': market,
                                  'name': '名称待补充', 'kind': 'unverified', 'industry': '',
                                  'industry_name': '', 'identity_source': '本地行情文件名，仅确认市场和代码'}
    names = {}
    path = root / 'incon.dat'
    if path.exists():
        for line in path.read_text('gb18030', errors='replace').splitlines():
            fields = line.split('|')
            if len(fields) >= 2:
                names[fields[0]] = fields[1]
    path = root / 'T0002/hq_cache/tdxhy.cfg'
    if path.exists():
        for line in path.read_text('gb18030', errors='replace').splitlines():
            fields = line.split('|')
            if len(fields) >= 3 and fields[1] == code:
                market = {'0': 'sz', '1': 'sh', '2': 'bj'}.get(fields[0])
                if market in result and fields[2]:
                    result[market]['industry'] = 'tdx:' + fields[2]
                    result[market]['industry_name'] = names.get(fields[2], fields[2])
    return list(result.values())
