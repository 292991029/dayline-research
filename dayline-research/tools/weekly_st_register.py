"""First dated positive ST observations for the weekly publication and research."""
from datetime import date
from pathlib import Path
import re
import sqlite3
import unicodedata
import zipfile

import pandas as pd

from weekly_fullpool import ROOT


DATA = ROOT / 'var/research/data_sources'
SEED = DATA / 'weekly_st_first.csv'
LEDGER = DATA / 'weekly_st_observations.sqlite'
ARCHIVES = (ROOT / 'var/research/weekly_walk_v3/packages', ROOT / 'var/desktop/source-downloads/packages')
STOCK = re.compile(r'(sh(?:60|688)\d+|sz(?:00|30)\d+)')


def has_st(name):
    if not isinstance(name, str):
        return False
    return 'ST' in ''.join(unicodedata.normalize('NFKC', name).upper().split())


def read_names(package, day):
    names = {}
    try:
        with zipfile.ZipFile(package) as archive:
            for market in ('sh', 'sz'):
                member = archive.getinfo(f'{market}{day:%y%m%d}.cod')
                if not 0 < member.file_size <= 12_000_000 or member.file_size % 150:
                    raise ValueError(f'{day} 的证券简称表格式无效')
                blob = archive.read(member)
                for offset in range(0, len(blob), 150):
                    record = blob[offset:offset+150]
                    code = record[:6].decode('ascii')
                    symbol = market + code
                    if not code.isdigit() or symbol in names:
                        raise ValueError(f'{day} 的证券代码无效或重复')
                    names[symbol] = record[40:64].split(b'\0', 1)[0].decode('gb18030', errors='replace').strip()
    except (KeyError, zipfile.BadZipFile) as error:
        raise ValueError(f'{day} 的证券简称表不可读') from error
    return names


def first_observations(day, seed=SEED, ledger=LEDGER, archives=ARCHIVES):
    historical = pd.read_csv(seed, dtype=str, keep_default_na=False)
    if historical.empty or not {'symbol','known_since'} <= set(historical):
        raise ValueError('历史风险证据表缺失或为空')
    if historical.symbol.duplicated().any() or not historical.symbol.str.fullmatch(r'(sh|sz)\d{6}').all():
        raise ValueError('历史风险证据表中的代码无效')
    pd.to_datetime(historical.known_since, format='%Y-%m-%d', errors='raise')
    first = historical.set_index('symbol').known_since.to_dict()
    supplement=seed.with_name(seed.stem+'_supplement.csv')
    if supplement.exists():
        extra=pd.read_csv(supplement,dtype=str,keep_default_na=False)
        if extra.symbol.duplicated().any() or not extra.symbol.str.fullmatch(r'(sh|sz)\d{6}').all():
            raise ValueError('历史风险补档中的代码无效')
        pd.to_datetime(extra.known_since,format='%Y-%m-%d',errors='raise')
        for code,known in extra[['symbol','known_since']].itertuples(index=False,name=None):
            first[code]=min(known,first.get(code,known))
    stamp = day.isoformat()
    db = sqlite3.connect(ledger, timeout=60)
    try:
        with db:
            db.execute('create table if not exists packages(path text primary key, size integer, modified integer)')
            db.execute('create table if not exists warnings(symbol text primary key, known_since text not null)')
            upsert=('insert into warnings values (?,?) on conflict(symbol) do update set '
                    'known_since=excluded.known_since where excluded.known_since<warnings.known_since')
            db.executemany(upsert,first.items())
            for folder in archives:
                for path in sorted(folder.glob('[0-9]' * 8 + '.zip')):
                    observed = date.fromisoformat(path.stem[:4]+'-'+path.stem[4:6]+'-'+path.stem[6:])
                    if observed > day:
                        continue
                    info = path.stat()
                    key = str(path.resolve())
                    cached = db.execute('select size,modified from packages where path=?',(key,)).fetchone()
                    if cached == (info.st_size, info.st_mtime_ns):
                        continue
                    names = read_names(path, observed)
                    positives = [(s,observed.isoformat()) for s,n in names.items() if STOCK.fullmatch(s) and has_st(n)]
                    db.executemany(upsert, positives)
                    db.execute('insert or replace into packages values (?,?,?)',(key,info.st_size,info.st_mtime_ns))
            for symbol, known in db.execute('select symbol,known_since from warnings where known_since<=?', (stamp,)):
                first[symbol] = min(known, first.get(symbol, known))
    except sqlite3.Error as error:
        raise ValueError('本地历史风险记录无法更新') from error
    finally:
        db.close()
    return {s:t for s,t in first.items() if t <= stamp}
