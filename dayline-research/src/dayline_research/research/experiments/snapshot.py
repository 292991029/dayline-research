"""Capture a consistent batch of local files and construct causal H20 features."""
from datetime import datetime, time
from pathlib import Path
import shutil
from uuid import uuid4

import numpy as np
import pandas as pd

from dayline_research.desktop.paths import market_paths
from dayline_research.research import data, execution
from dayline_research.research.alpha import runtime
from dayline_research.research.alpha.features import FEATURES, prepare_frame, rank_features
from .contracts import NotReady, atomic, checked, digest, inside, now, read, sha, sha_bytes, write

BENCH = 'sh.510300'
INDICES = ('sh.000001', 'sz.399001')
LABEL = 'h20_gross_excess_t1_t21_v1'


def capture(project, root, groups):
    source, dirs = market_paths(project)
    paths = {}
    for code in sorted({x['id'] for x in groups} | {BENCH, *INDICES}):
        m, c = code.split('.')
        paths[f'{code}.day'] = dirs[m] / f'{m}{c}.day'
    paths['gbbq'] = source / 'T0002/hq_cache/gbbq'
    paths['gbbq.reference'] = project / 'var/research/references/gbbq_reader.py.reference'
    for _ in range(2):
        files, missing = {}, {}
        started = now()
        try:
            for name, path in paths.items():
                try:
                    raw = data.read_stable(path)
                except FileNotFoundError:
                    missing[name] = '本地来源缺失'
                    continue
                h = sha_bytes(raw)
                obj = inside(root, f'objects/{h}')
                if not obj.exists():
                    atomic(obj, raw)
                elif sha(obj) != h:
                    raise ValueError('快照对象摘要不符')
                files[name] = dict(sha256=h, size=len(raw), source=str(path))
            unchanged = all(sha(paths[n]) == r['sha256'] for n, r in files.items())
            if unchanged and not any(paths[n].exists() for n in missing):
                if any(k not in files for k in ('gbbq', 'gbbq.reference', *(c+'.day' for c in (*INDICES, BENCH)))):
                    raise NotReady('缺少沪深指数、510300或公司行为文件')
                return dict(schema_version=1, captured_at=now(), started_at=started, files=files,
                            missing=missing, groups_hash=digest(groups),
                            available_time_policy='本地归档；历史公司行为无公告可知时间，不具备完整点时证明')
        except FileNotFoundError:
            continue
        except ValueError as exc:
            if isinstance(exc, NotReady) or 'Source changed during read' not in str(exc):
                raise
    raise NotReady('行情在快照期间变化，请稍后重试')


class FrozenMarket:
    fee = staticmethod(execution.fee)
    can_fill = staticmethod(execution.can_fill)

    def __init__(self, root, manifest):
        self.root = Path(root)
        self.manifest = manifest
        self.frames = {}
        self._bars = {}
        self.errors = {}
        self.sources = manifest['files']
        if manifest.get('schema_version') != 1:
            raise ValueError('不支持的数据快照版本')
        for r in self.sources.values():
            self.object(r)
            if 'original_size' in r:
                self.object(dict(sha256=r['original_sha256'], size=r['original_size']))
        sh, sz = (self.raw(code).index for code in INDICES)
        if 'calendar' in manifest:
            saved = pd.DatetimeIndex(pd.to_datetime(manifest['calendar']))
            if (saved.empty or not saved.equals(sh[sh <= saved[-1]])
                    or not saved.equals(sz[sz <= saved[-1]])):
                raise ValueError('归档日历与源文件不一致')
            self.index = saved
        elif 'expected_last_session' in manifest.get('market_bar_audit', {}):
            audit = manifest['market_bar_audit']
            if audit['status'] != 'no_unresolved_market_gaps':
                raise NotReady('行情诊断快照不可构建训练市场')
            expected = pd.Timestamp(audit['expected_last_session'])
            self.index = sh[sh <= expected]
            if not self.index.equals(sz[sz <= expected]):
                raise NotReady('沪深交易日历与独立核验不一致')
        else:
            if sh.empty or not sh.equals(sz):
                raise NotReady('沪深交易日历缺失或不一致')
            current = datetime.now(runtime.TZ)
            limit = pd.Timestamp(current.date()) - pd.Timedelta(days=int(current.time() < time(15, 45)))
            self.index = sh[sh <= limit]
        if self.index.empty:
            raise NotReady('没有已完成行情')
        self.calendar = self.index.strftime('%Y-%m-%d').tolist()
        self.actions = data.decrypt_gbbq(*(self.object(self.sources[n]) for n in ('gbbq', 'gbbq.reference')))
        self.benchmark = self.frame(BENCH)
        if self.benchmark.empty:
            raise NotReady('510300行情无法读取')

    def object(self, info):
        h = info['sha256']
        if len(h) != 64 or any(c not in '0123456789abcdef' for c in h):
            raise ValueError('无效快照摘要')
        p = inside(self.root, f'objects/{h}')
        if not p.is_file() or sha(p) != h or p.stat().st_size != info['size']:
            raise ValueError(f'输入快照摘要不符：{h}')
        return p

    def raw(self, code):
        return data.read_day(self.object(self.sources[code+'.day']), 1000 if code == BENCH else 100)

    def frame(self, code):
        if code not in self.frames:
            m, c = code.split('.')
            try:
                raw = self.raw(code).loc[:self.index[-1]]
                if 'expected_last_session' in self.manifest.get('market_bar_audit', {}):
                    # A stray non-session close must not become the previous
                    # close used by a following ex-date adjustment.
                    raw = raw.loc[raw.index.isin(self.index) & ((raw.amount > 0) | (raw.volume > 0))]
                acts = self.actions[(self.actions.market == (1 if m == 'sh' else 0)) &
                                    (self.actions.code == c)]
                self.frames[code] = data.apply_actions(raw, acts, 'etf' if code == BENCH else 'stock') if len(raw) else raw
            except (KeyError, ValueError) as exc:
                # Integrity errors are checked before any frame is built.
                if '摘要不符' in str(exc):
                    raise
                self.errors[code] = '行情缺失' if isinstance(exc, KeyError) else str(exc)
                self.frames[code] = pd.DataFrame()
        return self.frames[code]

    def bars(self, code):
        if code not in self._bars:
            frame = self.frame(code)
            if frame.empty:
                self._bars[code] = {}
            else:
                frame = frame.reindex(self.index)
                frame['capacity'] = frame.amount.shift().rolling(20).mean() * .01
                frame = frame.dropna(subset=['close'])
                frame.index = frame.index.strftime('%Y-%m-%d')
                self._bars[code] = frame.to_dict('index')
        return self._bars[code]

    def features(self, groups, last_only=False):
        _, benchmark_f = prepare_frame(self.benchmark, self.benchmark, self.index)
        available = benchmark_f.notna().all(axis=1)
        pieces = []
        for g in groups:
            f = self.frame(g['id'])
            if f.empty:
                continue
            _, x = prepare_frame(f, self.benchmark, self.index)
            if last_only:
                x = x.iloc[-1:]
            x = x.loc[available.reindex(x.index)].dropna().copy()
            x['code'], x['group'], x['date'] = g['id'], g['group'], x.index
            pieces.append(x)
        if not pieces:
            raise NotReady('固定组没有有效因果特征')
        x = pd.concat(pieces, ignore_index=True)
        x['group_size'] = x.groupby(['date', 'group']).code.transform('size')
        return rank_features(x[x.group_size >= 50]).sort_values(['date', 'group', 'code']).reset_index(drop=True)

    def targets(self, code):
        """Match original H20 endpoints and unsupported-event window exactly."""
        a = self.frame(code).reindex(self.index)
        b = self.benchmark.reindex(self.index)
        y = a.adj_open.shift(-21)/a.adj_open.shift(-1) - b.adj_open.shift(-21)/b.adj_open.shift(-1)
        bad = a.unsupported.eq(True) | b.unsupported.eq(True)
        invalid = sum(bad.shift(-i, fill_value=False).astype('int8') for i in range(1, 22)) > 0
        y = y.mask(invalid | ~np.isfinite(y))
        reasons = np.where(invalid, 'unsupported_action_window', np.where(y.isna(), 'missing_open_endpoint', ''))
        dates = self.index.to_series()
        return pd.DataFrame(dict(date=self.index, code=code, entry_date=dates.shift(-1),
                                 label_end=dates.shift(-21), excess_return=y, label_status=reasons))


def build_snapshot(project, root, experiment, reference):
    groups = reference['groups']
    manifest = capture(project, root, groups)
    market = FrozenMarket(root, manifest)
    manifest['calendar'] = market.calendar
    manifest['calendar_hash'] = digest(market.calendar)
    panel = market.features(groups)
    codes = sorted(set(panel.code))
    y = pd.concat([market.targets(code) for code in codes], ignore_index=True)
    panel = panel.merge(y, on=['date', 'code'], how='left', validate='one_to_one')
    folder = experiment / 'snapshots' / uuid4().hex
    folder.mkdir(parents=True)
    panel.to_csv(folder/'panel.csv.gz', index=False, compression={'method': 'gzip', 'mtime': 0})
    manifest.update(panel_hash=sha(folder/'panel.csv.gz'), rows=len(panel),
                    feature_order=FEATURES, label_version=LABEL, errors=market.errors,
                    missing_by_status={k:int(v) for k,v in panel.label_status.value_counts().items()},
                    last_session=market.calendar[-1])
    write(folder/'manifest.json', manifest)
    return dict(folder=folder.relative_to(experiment).as_posix(), sha256=sha(folder/'manifest.json'))


def load_snapshot(root, experiment, spec, with_market=False):
    ref = spec['snapshot']
    folder = inside(experiment, ref['folder'])
    checked(folder, {'manifest.json':ref['sha256']})
    m = read(folder/'manifest.json')
    checked(folder, {'panel.csv.gz':m['panel_hash']})
    if m['groups_hash'] != spec['groups_hash'] or m['feature_order'] != FEATURES or m['label_version'] != LABEL:
        raise ValueError('面板契约与冻结协议不一致')
    if digest(m['calendar']) != m['calendar_hash']:
        raise ValueError('日历摘要不符')
    p = pd.read_csv(folder/'panel.csv.gz', parse_dates=['date', 'entry_date', 'label_end'],
                    float_precision='round_trip', keep_default_na=False, na_values={'excess_return':['']})
    if len(p) != m['rows'] or p.duplicated(['date','code']).any():
        raise ValueError('面板行数或主键不一致')
    return p, m, FrozenMarket(root,m) if with_market else None


def archive_reference(project, experiment):
    b = runtime.load_release(project)
    source = b['folder']
    dest = experiment/'reference'
    dest.mkdir(exist_ok=False)
    for name in ('groups.json', 'model.json', 'release.json'):
        shutil.copyfile(source/name, dest/name)
    return dict(version=b['version'], manifest_hash=sha(source/'manifest.json'),
                files={n:sha(dest/n) for n in ('groups.json','model.json','release.json')},
                groups=b['groups'], final_label_end=b['metadata']['final_label_end'])
