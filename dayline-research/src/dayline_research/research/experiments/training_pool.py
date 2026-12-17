"""Frozen 768-stock training data for new H20 experiments."""
import csv
import io
import re
from collections import Counter
from uuid import uuid4

import pandas as pd

from . import market_repair, snapshot
from .contracts import NotReady, checked, digest, inside, read, sha, sha_bytes, write

SIZE = 768
CONFIG = 'config/training_pool_768.csv'
ARCHIVE = 'training_pool.csv'
PANEL = 'training_panel.csv.gz'
STOCK_CODE = re.compile(r'(?:sh\.(?:600|601|603|605|688)|sz\.(?:000|001|002|003|300|301|302))[0-9]{3}')


def parse_roster(raw):
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    headers = reader.fieldnames or []
    if not {'code', 'group'}.issubset(headers) or len(headers) != len(set(headers)):
        raise ValueError('训练名册需要唯一的 code 和 group 列')
    groups = []
    for row in reader:
        code, group = row['code'], row['group']
        if None in row or not code or not STOCK_CODE.fullmatch(code) or group not in ('0', '1', '2'):
            raise ValueError(f'训练名册第 {reader.line_num} 行的沪深 A 股代码或分组无效')
        groups.append({'id': code, 'group': int(group)})
    if len(groups) != SIZE or len({g['id'] for g in groups}) != SIZE:
        raise ValueError(f'训练名册必须包含 {SIZE} 只不同的沪深 A 股')
    if Counter(g['group'] for g in groups) != {0: 256, 1: 256, 2: 256}:
        raise ValueError('训练名册的 0、1、2 组各需 256 只股票')
    return sorted(groups, key=lambda g: (g['group'], g['id']))


def read_config(project):
    path = project / CONFIG
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise NotReady(f'缺少 {CONFIG}，请先冻结新的训练名册') from exc
    parse_roster(raw)
    return raw


def load_roster(experiment, source_hash):
    checked(experiment, {ARCHIVE: source_hash})
    raw = (experiment / ARCHIVE).read_bytes()
    if sha_bytes(raw) != source_hash:
        raise ValueError('训练名册在读取期间改变')
    return parse_roster(raw)


def roster_spec(groups, source_hash):
    return dict(source_sha256=source_hash, groups_hash=digest(groups), requested_issuers=SIZE)


def label_panel(market, groups):
    panel = market.features(groups)
    if panel.empty:
        raise NotReady('缺少达到最小分组样本数量的技术特征')
    targets = pd.concat([market.targets(code) for code in sorted(set(panel.code))], ignore_index=True)
    return panel.merge(targets, on=['date', 'code'], how='left', validate='one_to_one')


def build_snapshot(project, root, experiment, reference, groups, pool):
    scoring_groups = reference['groups']
    # Capture one set of byte-identical sources and rank the two pools separately.
    combined = {g['id']: g for g in scoring_groups + groups}
    manifest = snapshot.capture(project, root, list(combined.values()))
    market_repair.supplement(project, root, manifest, groups, scoring_groups)
    audit = manifest['market_bar_audit']
    folder = experiment / 'snapshots' / uuid4().hex
    if audit.get('status') == 'incomplete':
        manifest.update(snapshot_state='incomplete_market', groups_hash=digest(scoring_groups),
                        training_pool=pool)
        write(folder / 'manifest.json', manifest)
        return dict(folder=folder.relative_to(experiment).as_posix(), sha256=sha(folder / 'manifest.json'),
                    market_bar_audit=audit)
    market = snapshot.FrozenMarket(root, manifest)
    scoring = label_panel(market, scoring_groups)
    training = label_panel(market, groups)
    latest = audit.get('latest_coverage')
    if latest is not None:
        for name, panel, roster in (('training', training, groups), ('scoring', scoring, scoring_groups)):
            day = panel.loc[panel.date == market.index[-1], ['code', 'group']]
            absent = {row['code'] for row in latest[name]['absent']}
            has_features = set(day.code)
            latest[name]['technical_feature_count'] = len(has_features)
            latest[name]['technical_feature_groups'] = {
                str(group): int(count) for group, count in day.group.value_counts().items()
            }
            latest[name]['bar_without_technical_feature'] = sorted(
                {row['id'] for row in roster} - absent - has_features
            )
    folder.mkdir(parents=True)
    compression = {'method': 'gzip', 'mtime': 0}
    scoring.to_csv(folder / 'panel.csv.gz', index=False, compression=compression)
    training.to_csv(folder / PANEL, index=False, compression=compression)
    manifest.update(calendar=market.calendar, calendar_hash=digest(market.calendar),
                    groups_hash=digest(scoring_groups), panel_hash=sha(folder / 'panel.csv.gz'),
                    rows=len(scoring), feature_order=snapshot.FEATURES, label_version=snapshot.LABEL,
                    errors=market.errors, last_session=market.calendar[-1],
                    missing_by_status={k: int(v) for k, v in scoring.label_status.value_counts().items()},
                    training_pool=pool, training_panel_hash=sha(folder / PANEL), training_rows=len(training),
                    training_feature_issuers=int(training.code.nunique()),
                    scoring_feature_issuers=int(scoring.code.nunique()))
    write(folder / 'manifest.json', manifest)
    return dict(folder=folder.relative_to(experiment).as_posix(), sha256=sha(folder / 'manifest.json'),
                market_bar_audit=manifest['market_bar_audit'])


def load_panel(experiment, spec):
    pool = spec['training_pool']
    groups = load_roster(experiment, pool['source_sha256'])
    if roster_spec(groups, pool['source_sha256']) != pool:
        raise ValueError('训练名册与冻结协议不一致')
    ref = spec['snapshot']
    folder = inside(experiment, ref['folder'])
    checked(folder, {'manifest.json': ref['sha256']})
    manifest = read(folder / 'manifest.json')
    if manifest.get('snapshot_state') == 'incomplete_market':
        market_repair.require_complete(manifest['market_bar_audit'])
        raise ValueError('无训练面板的行情快照状态不一致')
    if (manifest['training_pool'] != pool or manifest['feature_order'] != snapshot.FEATURES
            or manifest['label_version'] != snapshot.LABEL
            or manifest['groups_hash'] != spec['groups_hash']
            or digest(manifest['calendar']) != manifest['calendar_hash']):
        raise ValueError('训练面板与冻结协议不一致')
    path = folder / PANEL
    checked(folder, {PANEL: manifest['training_panel_hash'], 'panel.csv.gz': manifest['panel_hash']})
    panel = pd.read_csv(path, parse_dates=['date', 'entry_date', 'label_end'],
                        float_precision='round_trip', keep_default_na=False,
                        na_values={'excess_return': ['']})
    memberships = {g['id']: g['group'] for g in groups}
    if (len(panel) != manifest['training_rows'] or panel.duplicated(['date', 'code']).any()
            or panel.code.nunique() != manifest['training_feature_issuers']
            or not panel.code.map(memberships).eq(panel.group).all()):
        raise ValueError('训练面板行数、主键或证券分组不一致')
    return panel, manifest, groups


def coverage(frame, panel, manifest, groups):
    trained, with_features = set(frame.code), set(panel.code)
    expected_by_group = Counter(g['group'] for g in groups)
    feature_by_group = panel.groupby('group').code.nunique()
    actual_by_group = frame.groupby('group').code.nunique()
    excluded = {}
    for group in groups:
        code = group['id']
        if code in trained:
            continue
        if code + '.day' in manifest['missing']:
            reason = manifest['missing'][code + '.day']
        elif code in manifest['errors']:
            reason = manifest['errors'][code]
        elif code in with_features:
            reason = '训练截止前无成熟有效标签'
        else:
            reason = '无通过因果窗口及最小样本要求的技术特征'
        excluded[code] = reason
    return dict(requested_issuers=len(groups), feature_issuers=len(with_features),
                effective_issuers=len(trained), excluded=excluded,
                groups=[dict(group=g, requested_issuers=expected,
                             feature_issuers=int(feature_by_group.get(g, 0)),
                             effective_issuers=int(actual_by_group.get(g, 0)))
                        for g, expected in sorted(expected_by_group.items())])
