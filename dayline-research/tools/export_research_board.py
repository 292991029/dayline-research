"""Export a content-addressed, research-only H20 technical board."""

import argparse
from collections import Counter
from contextlib import closing
import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

if __name__ == '__main__':
    # Set limits before loading NumPy and keep source directories read-only.
    sys.dont_write_bytecode = True
    for variable in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS',
                     'BLIS_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        os.environ[variable] = '1'

import numpy as np
import pandas as pd

from dayline_research.research.alpha.runtime import predict
from dayline_research.research.experiments import market_calendar, market_repair, snapshot, train, training_pool
from dayline_research.research.experiments.contracts import (
    atomic, checked, digest, encode, identifier, inside, lock, sha, sha_bytes,
)
from dayline_research.research.experiments.registry import TRAINING_TEMPLATE

SCHEMA = 'dayline.research-technical-board.v1'
EXCLUSIONS_SCHEMA = 'dayline.research-exclusions.v1'
FEATURES = tuple(snapshot.FEATURES)
CS_TIME = timezone(timedelta(hours=8))
PROJECT = Path(__file__).resolve().parents[1]
HASH = re.compile(r'[0-9a-f]{64}')
EXCLUSION_REASONS = {'risk_warning', 'delisted', 'suspended'}
REQUIRED_MEMBERS = {'board.csv', 'audit.json', 'candidate_model.json', 'scoring_roster.json',
                    'training_roster.csv', 'training_coverage.csv'}
TOLERANCE = 1e-10


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked_bytes(path, expected):
    require(isinstance(expected, str) and HASH.fullmatch(expected), 'SHA-256 必须是 64 位小写十六进制')
    raw = path.read_bytes()
    require(sha_bytes(raw) == expected, f'材料摘要不符：{path.name}')
    return raw


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f'JSON 包含重复字段：{key}')
        result[key] = value
    return result


def parse_json(raw):
    def invalid_number(value):
        raise ValueError(f'JSON 包含非有限值：{value}')
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_number)


def timestamp(value):
    stamp = datetime.fromisoformat(value)
    require(stamp.utcoffset() is not None, '证据时钟缺少时区')
    return stamp.astimezone(CS_TIME)


def read_protocol(root, experiment_id, expected):
    experiment = inside(root, f'experiments/{identifier(experiment_id)}')
    db = inside(root, 'experiments.sqlite3')
    wal = inside(root, 'experiments.sqlite3-wal')
    # immutable=1 does not read WAL. A live or uncheckpointed catalog is unsuitable.
    require(not wal.exists() or wal.stat().st_size == 0, '实验目录含未收回的 WAL，请使用已检查点的冻结副本')
    before = sha(db)
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
        row = conn.execute('SELECT state, protocol_hash, snapshot FROM experiments WHERE id=?',
                           (experiment_id,)).fetchone()
        events = conn.execute(
            "SELECT kind, at, payload FROM events WHERE experiment=? AND kind IN ('frozen','snapshot') ORDER BY seq",
            (experiment_id,),
        ).fetchall()
    require(sha(db) == before and (not wal.exists() or wal.stat().st_size == 0), '读取期间实验目录改变')
    require(row is not None and row[0] != 'draft' and row[1] == expected and row[2],
            '实验尚未冻结，或目录协议摘要与外部摘要不符')
    spec = parse_json(checked_bytes(inside(experiment, 'protocol.json'), expected))
    require(spec.get('schema_version') == 1 and spec.get('experiment_id') == experiment_id
            and spec.get('template') == TRAINING_TEMPLATE,
            '仅支持已核验行情的 768 训练 / 原 384 评分 H20 冻结协议')
    freeze_events = [(at, parse_json(raw)) for kind, at, raw in events if kind == 'frozen']
    snapshot_events = [(at, parse_json(raw)) for kind, at, raw in events if kind == 'snapshot']
    require(len(freeze_events) == 1 and freeze_events[0][1] == {'sha256': expected}
            and snapshot_events and snapshot_events[-1][1] == spec['snapshot'] == parse_json(row[2]),
            '实验目录冻结事件或快照记录不一致')
    frozen_event_at = timestamp(freeze_events[0][0])
    require(timestamp(snapshot_events[-1][0]) <= timestamp(spec['frozen_at']) <= frozen_event_at,
            '快照和冻结事件时钟顺序不一致')
    return experiment, spec, frozen_event_at


def scoring_roster(experiment, spec):
    reference = spec['reference']
    files = reference['files']
    require(set(files) == {'groups.json', 'model.json', 'release.json'}, '冻结评分参考文件集合不完整')
    checked(experiment / 'reference', files)
    raw = checked_bytes(inside(experiment, 'reference/groups.json'), files['groups.json'])
    groups = parse_json(raw)
    require(groups == reference['groups'] and digest(groups) == spec['groups_hash']
            and len(groups) == spec['scoring_issuers'] == 384,
            '评分名册和冻结协议不一致')
    require(all(training_pool.STOCK_CODE.fullmatch(item['id']) and type(item['group']) is int
                for item in groups), '评分名册代码或分组无效')
    members = {item['id']: item['group'] for item in groups}
    require(len(members) == 384 and Counter(members.values()) == {0: 128, 1: 128, 2: 128},
            '原 384 评分名册需要不同代码且每组 128 只')
    return members, files['groups.json'], raw


def package_receipt(raw, session, package_source, captured):
    receipt = parse_json(raw)
    if 'sessions' in receipt:
        matches = [row for row in receipt['sessions'] if row['session'] == session]
        require(len(matches) == 1, '批录取收凭据缺少唯一日期记录')
        package = matches[0]
        times = {'batch_checked_at': receipt['checked_at']}
        shape = 'manual_batch'
    else:
        package = receipt
        times = {key: receipt[key] for key in ('received', 'known_at') if receipt.get(key)}
        shape = 'dated_receipt'
    hexdigest = package.get('hash') or package.get('sha256', '')
    require(hexdigest.lower() == package_source['sha256'] and package.get('bytes') == package_source['size']
            and package.get('session', session) == session,
            f'{session} 补包取收凭据的会话、包摘要或长度不一致')
    require(all(timestamp(stamp) <= captured for stamp in times.values()), '补包的取收时间晚于快照捕获')
    return {'receipt_type': shape, 'receipt_times': times}


def approved_market(root, experiment, spec, manifest, frozen_event_at):
    audit = manifest['market_bar_audit']
    cutoff = manifest['last_session']
    captured = timestamp(manifest['captured_at'])
    require(audit == spec['market_bar_audit'] == spec['snapshot']['market_bar_audit']
            and not audit.get('blockers') and audit.get('status') == 'no_unresolved_market_gaps'
            and spec['final_cutoff'] == cutoff == audit['snapshot_last_session']
            and cutoff == manifest['calendar'][-1] == audit['expected_last_session']
            and captured <= timestamp(spec['frozen_at']),
            '行情审计、冻结日或捕获时钟不一致')
    # Check the archived recipe against its own signature. Refit uses only the
    # signed trainer and the saved panels, so changes to the UI or runner do not matter.
    code_hashes = spec['code_hashes']
    require('trainer' in code_hashes and 'feature' in code_hashes
            and spec['trainer_recipe'] == train.RECIPE and spec['label_version'] == snapshot.LABEL
            and spec['feature_order'] == list(FEATURES), '冻结训练配方、标签或特征契约不兼容')
    require(all(re.fullmatch(r'[a-z_]+', key) for key in code_hashes), '归档源码名无效')
    checked(inside(experiment, 'recipe_source'), {f'{name}.py': h for name, h in code_hashes.items()})
    require(sha(Path(train.__file__)) == code_hashes['trainer'], '现行拟合器与本版归档不同，请恢复对应环境')
    market_repair.require_current(manifest, timestamp(spec['frozen_at']))

    # FrozenMarket verifies each referenced original and repaired object even
    # though the exporter scores the sealed, already engineered panels.
    market = snapshot.FrozenMarket(root, manifest)
    require(market.calendar == manifest['calendar']
            and market.benchmark.index.intersection(market.index).equals(market.index),
            '冻结基准缺档或日历与快照不一致')
    sources = manifest['files']
    packages = {}
    for session, item in sorted(audit['packages'].items()):
        package_source = sources[f"package_{session.replace('-', '')}.zip"]
        receipt_source = sources[f"market_evidence_{item['receipt_sha256']}"]
        require(package_source['sha256'] == item['sha256'] and receipt_source['sha256'] == item['receipt_sha256'],
                '补包或取收凭据与冻结行情审核不一致')
        raw = checked_bytes(market.object(receipt_source), item['receipt_sha256'])
        packages[session] = {'sha256': item['sha256'], 'receipt_sha256': item['receipt_sha256'],
                             **package_receipt(raw, session, package_source, captured)}
    return {
        'captured_at': captured.isoformat(),
        'protocol_frozen_at': timestamp(spec['frozen_at']).isoformat(),
        'freeze_recorded_at': frozen_event_at.isoformat(),
        'available_time_policy': manifest['available_time_policy'],
        'supplement_packages': packages,
        'corporate_actions_object_sha256': sources['gbbq']['sha256'],
        'corporate_actions_reference_sha256': sources['gbbq.reference']['sha256'],
        'market_audit_status': audit['status'],
        'calendar_sha256': manifest['calendar_hash'],
        'daily_coverage_sha256': audit['daily_coverage_sha256'],
        'required_market_series': audit['required'],
        'frozen_source_index_sha256': digest(sources),
        'verified_source_entries': len(sources),
        'verified_original_object_entries': sum('original_size' in item for item in sources.values()),
    }


def validate_dates(panel, calendar):
    dates = pd.Series(pd.to_datetime(calendar))
    session_positions = {session: index for index, session in enumerate(dates)}
    positions = panel.date.map(session_positions)
    require(positions.notna().all(), '面板包含交易历外的决策日')
    calendar_index = pd.DatetimeIndex(dates)
    for name, distance in (('entry_date', 1), ('label_end', 21)):
        expected = calendar_index.to_series(index=range(len(dates))).shift(-distance)
        endpoints = positions.map(expected)
        actual = pd.to_datetime(panel[name])
        require((actual.eq(endpoints) | (actual.isna() & endpoints.isna())).all(),
                f'H20 面板的 {name} 与冻结交易历不一致')
    require(panel.loc[panel.label_end.isna(), 'excess_return'].isna().all(),
            '冻结面板含标签未到期的训练值')


def reproduce_candidate(candidate, panel, cutoff, members, source_hash, scoring_hash, spec):
    require(candidate.get('usage') == 'research_only' and candidate.get('promoted') is False,
            '模型必须是未采用的离线研究候选')
    require(candidate.get('roster') == source_hash and candidate.get('scoring') == scoring_hash,
            '候选模型的训练名册或评分名册摘要不匹配')
    compact = int(cutoff.replace('-', ''))
    record = candidate['training']
    require(candidate['score_date'] == record['cutoff'] == compact
            and candidate['recipe'] == spec['trainer_recipe']
            and candidate['rows'] == len(members),
            '候选评分日、拟合截止日、配方或原评分名册行数不匹配')
    mature = train.training_rows(panel, cutoff)
    require(len(mature) > 0, '拟合没有到期且可用的 H20 标签')
    actual = {
        'cutoff': compact,
        'rows': len(mature),
        'first_signal_fit': int(mature.date.min().strftime('%Y%m%d')),
        'last_signal_fit': int(mature.date.max().strftime('%Y%m%d')),
        'last_label': int(mature.label_end.max().strftime('%Y%m%d')),
        'days': int(mature.date.nunique()),
        'issuers': int(mature.code.nunique()),
        'groups': {str(group): int(size) for group, size in mature.groupby('group').code.nunique().items()},
    }
    require(all(record.get(key) == value for key, value in actual.items()),
            '候选模型声称的训练覆盖或标签时点与冻结面板不匹配')
    model = record['model']
    require(model.get('kind') == 'H' and model.get('features') == list(FEATURES), '候选模型的特征顺序或种类不匹配')
    rebuilt = train.fit(mature)
    field_sizes = {'mean': len(FEATURES), 'std': len(FEATURES), 'ym': None, 'ys': None, 'coef': len(FEATURES)+1}
    errors = {}
    for field, size in field_sizes.items():
        stored = np.asarray(model[field], dtype=float)
        expected_shape = () if size is None else (size,)
        require(stored.shape == expected_shape and np.isfinite(stored).all(), f'无效候选模型参数：{field}')
        require(field not in ('std', 'ys') or (stored > 0).all(), f'候选标准差必须大于零：{field}')
        error = float(np.max(np.abs(stored - rebuilt[field])))
        require(error <= TOLERANCE, f'候选模型复拟不一致：{field}，最大绝对差 {error:.6g}')
        errors[field] = error
    require(type(model['iterations']) is int and model['iterations'] == rebuilt['iterations'],
            '候选模型与同一面板复拟的迭代数不一致')
    stable = actual | {'refit_parameters_within_tolerance': True, 'refit_tolerance_abs': TOLERANCE,
                       'iterations': rebuilt['iterations'], 'unusable_or_immature_rows': len(panel) - len(mature)}
    return model, mature, stable, errors


def training_coverage(panel, mature, roster, cutoff):
    eligible = mature.groupby('code').agg(
        mature_h20_rows=('date', 'size'), first_fit_decision=('date', 'min'),
        last_fit_decision=('date', 'max'), last_label_end=('label_end', 'max'),
    )
    for column in ('first_fit_decision', 'last_fit_decision', 'last_label_end'):
        eligible[column] = eligible[column].dt.strftime('%Y-%m-%d')
    eligible_records = eligible.to_dict(orient='index')
    feature_counts = panel.groupby('code').size().to_dict()
    same_day = set(panel.loc[panel.date.eq(pd.Timestamp(cutoff)), 'code'])
    absence = {'mature_h20_rows': 0, 'first_fit_decision': None, 'last_fit_decision': None, 'last_label_end': None}
    return [
        {'code': item['id'], 'group': item['group'], 'feature_rows': feature_counts.get(item['id'], 0),
         'features_on_score_date': item['id'] in same_day, **eligible_records.get(item['id'], absence)}
        for item in roster
    ]


def normalize_exclusions(raw, path, cutoff, frozen_event_at, scoring_hash, members):
    if raw is None:
        return {}, {}, None
    evidence = parse_json(raw)
    require(evidence['schema'] == EXCLUSIONS_SCHEMA and evidence['score_date'] == cutoff
            and evidence['scoring_roster_sha256'] == scoring_hash,
            '排除证据范围、评分日或评分名册摘要不匹配')
    execution_day = date.fromisoformat(evidence['assessed_execution_date'])
    as_of = timestamp(evidence['as_of'])
    score_day = date.fromisoformat(cutoff)
    intervening = range(1, (execution_day - score_day).days)
    require(execution_day > score_day and market_calendar.is_session(execution_day)
            and not any(market_calendar.is_session(score_day + timedelta(days=offset)) for offset in intervening)
            and as_of.date() >= date.fromisoformat(cutoff) and as_of <= frozen_event_at,
            '排除证据时钟或下一交易日不匹配')
    raw_sources = {}
    sources = evidence['source_files']
    for name, hexdigest in sources.items():
        require(Path(name).name == name and re.fullmatch(r'proof-[a-z0-9_.-]+', name),
                '排除证据原件名必须以 proof- 开头')
        raw_sources[name] = checked_bytes(inside(path.parent, name), hexdigest)
    exclusions = {}
    for row in evidence['exclusions']:
        code, reason = row['code'], row['category']
        require(code in members and code not in exclusions and reason in EXCLUSION_REASONS
                and row['reason'].strip() and row['source'] in raw_sources,
                '排除证据必须唯一指向评分名册、明确排除原因和本地原件')
        known = timestamp(row['known_at'])
        require(known <= as_of, '逐股排除证据可知时间晚于证据截点')
        exclusions[code] = row
    return exclusions, raw_sources, evidence['assessed_execution_date']


def board_rows(same_day, members, latest, market_events, score_day, exclusions, assessed_execution_date):
    actual = same_day.set_index('code', verify_integrity=True)
    absent = {item['code']: item['status'] for item in latest['absent']}
    no_features = set(latest['bar_without_technical_feature'])
    require(len(absent) == len(latest['absent']) and len(no_features) == len(latest['bar_without_technical_feature'])
            and latest['requested'] == len(members) and latest['valid_bars'] == len(members) - len(absent)
            and latest['technical_feature_count'] == len(actual)
            and latest['technical_feature_groups'] == {str(group): int(size)
                                                        for group, size in same_day.groupby('group').size().items()}
            and set(members) == set(actual.index) | set(absent) | no_features
            and len(members) == len(actual) + len(absent) + len(no_features),
            '最新评分股的逐股行情状态、分组或无分记录与冻结审核不一致')
    event_by_code = {}
    for event in market_events:
        code = event['code']
        if code in absent and event['first'] <= score_day <= (event['through'] or score_day):
            require(code not in event_by_code, '同股同日存在多个行情状态凭据')
            event_by_code[code] = event
    require(set(event_by_code) == set(absent)
            and all(absent[code] == row['state'] in ('delisted', 'suspended')
                    for code, row in event_by_code.items()),
            '评分日缺行情证券缺少同日冻结凭据')

    rows = []
    for code, group in sorted(members.items(), key=lambda item: (item[1], item[0])):
        ranked = code in actual.index
        event = event_by_code.get(code)
        exclusion = exclusions.get(code)
        # Delisting in the audited snapshot is permanent. A signal-day suspension
        # alone does not establish suspension at a later assessed execution.
        if exclusion is None and absent.get(code) == 'delisted':
            exclusion = {'category': 'delisted', 'reason': '冻结行情证据显示已终止上市',
                         'source': event['evidence_sha256'], 'known_at': event['known_at']}
        rows.append({
            'date': score_day,
            'code': code,
            'group': group,
            'technical_status': 'scored' if ranked else 'unscored',
            'no_score_reason': '' if ranked else ('bar_missing_' + absent[code] if event else 'bar_without_features'),
            'bar_status': absent.get(code, 'bar_present'),
            'bar_status_evidence_sha256': event['evidence_sha256'] if event else '',
            'bar_status_known_at': event['known_at'] if event else '',
            **{feature: float(actual.at[code, feature]) if ranked else None for feature in FEATURES},
            'technical_score': float(actual.at[code, 'technical_score']) if ranked else None,
            'technical_group_rank': int(actual.at[code, 'technical_group_rank']) if ranked else None,
            'assessed_execution_date': assessed_execution_date,
            'execution_status': 'excluded' if exclusion else 'unknown',
            'execution_exclusion': exclusion['category'] if exclusion else '',
            'eligibility_reason': exclusion['reason'] if exclusion else '未核齐执行日资格与账户执行证据',
            'eligibility_source': exclusion['source'] if exclusion else '',
            'eligibility_known_at': exclusion['known_at'] if exclusion else '',
            'execution_rank': None,
            'account_action': 'not_generated',
        })
    return rows


def render_csv(rows):
    output = io.StringIO(newline='')
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode('utf-8-sig')


def verify_archive(folder, expected):
    manifest = parse_json(checked_bytes(inside(folder, 'manifest.json'), expected))
    files = manifest['members']
    require(manifest['schema'] == SCHEMA and REQUIRED_MEMBERS <= files.keys(),
            '留档清单缺少必需成员或格式不支持')
    require(all(name in REQUIRED_MEMBERS or name == 'exclusions.json'
                or re.fullmatch(r'proof-[a-z0-9_.-]+', name) for name in files),
            '留档清单引用未支持的文件')
    require(set(item.name for item in folder.iterdir()) == set(files) | {'manifest.json'}, '留档文件集合已改变')
    checked(folder, files)
    return manifest


def archive(root, experiment_id, cutoff, values):
    manifest = {'schema': SCHEMA, 'experiment': experiment_id, 'score_date': cutoff,
                'members': {name: sha_bytes(raw) for name, raw in values.items()}}
    raw = encode(manifest)
    expected = sha_bytes(raw)
    subfolder = f'technical-board/{experiment_id}/{cutoff}'
    parent = inside(root, subfolder)
    folder = inside(parent, expected)
    require(parent == root / subfolder and folder == parent / expected,
            '研究留档的生成路径不能经由重解析点重定向')
    parent.mkdir(parents=True, exist_ok=True)
    with lock(inside(parent, '.archive.lock')):
        if folder.exists():
            verify_archive(folder, expected)
            status = 'existing'
        else:
            with tempfile.TemporaryDirectory(prefix='.board-', dir=parent) as staging:
                partial = Path(staging) / 'v'
                for name, payload in (values | {'manifest.json': raw}).items():
                    atomic(inside(partial, name), payload)
                verify_archive(partial, expected)
                partial.rename(folder)
            status = 'created'
    return {'status': status, 'archive': str(folder), 'manifest_sha256': expected}


def export(args):
    root = args.root.resolve()
    output = args.output.resolve()
    require(not output.is_relative_to(root) and not output.is_relative_to(PROJECT / 'var'),
            '留档目录必须位于冻结实验目录和项目正式缓存之外')
    experiment, spec, frozen_event_at = read_protocol(root, args.experiment, args.protocol_sha256)
    members, scoring_hash, scoring_roster_raw = scoring_roster(experiment, spec)
    training, manifest, training_roster = training_pool.load_panel(experiment, spec)
    source_meta = approved_market(root, experiment, spec, manifest, frozen_event_at)
    cutoff = manifest['last_session']
    training_hash = spec['training_pool']['source_sha256']
    candidate_raw = checked_bytes(args.model, args.model_sha256)
    candidate = parse_json(candidate_raw)
    validate_dates(training, manifest['calendar'])
    model, mature, fit_meta, parameter_errors = reproduce_candidate(
        candidate, training, cutoff, members, training_hash, scoring_hash, spec,
    )
    fit_coverage = training_coverage(training, mature, training_roster, cutoff)
    del training, mature

    scoring, scoring_manifest, _ = snapshot.load_snapshot(root, experiment, spec)
    require(scoring_manifest == manifest and scoring.code.map(members).eq(scoring.group).all()
            and scoring.code.nunique() == manifest['scoring_feature_issuers'],
            '评分面板和冻结评分名册不一致')
    validate_dates(scoring, manifest['calendar'])
    latest = scoring.loc[scoring.date.eq(pd.Timestamp(cutoff)), ['code', 'group', *FEATURES]].copy()
    latest['technical_score'] = predict(model, latest)
    require(np.isfinite(latest['technical_score']).all() and len(latest) == candidate['scored'],
            '评分存在非有限值或评分覆盖与模型记录不匹配')
    latest = latest.sort_values(['group', 'technical_score', 'code'], ascending=[True, False, True])
    latest['technical_group_rank'] = latest.groupby('group').cumcount() + 1

    proof = checked_bytes(args.exclusions, args.exclusions_sha256) if args.exclusions else None
    exclusions, proof_files, assessed_date = normalize_exclusions(
        proof, args.exclusions, cutoff, frozen_event_at, scoring_hash, members,
    )
    audit = manifest['market_bar_audit']
    rows = board_rows(latest, members, audit['latest_coverage']['scoring'], audit['security_events'],
                      cutoff, exclusions, assessed_date)
    meta = {
        'schema': SCHEMA,
        'experiment': args.experiment,
        'board_use': 'offline_technical_research',
        'execution_policy': None,
        'formal_signal': None,
        'score_date': cutoff,
        'score_known_at_original': None,
        'candidate_fit_at_original': None,
        'scores_recomputed_from_frozen_panel': True,
        'assessed_execution_date': assessed_date,
        'technical_rank_order': 'score descending within group, code ascending for exact ties',
        'technical_status': dict(Counter(row['technical_status'] for row in rows)),
        'execution_status': dict(Counter(row['execution_status'] for row in rows)),
        'unscored_reasons': dict(Counter(row['no_score_reason'] for row in rows if row['no_score_reason'])),
        'technical_feature_groups': audit['latest_coverage']['scoring']['technical_feature_groups'],
        'account_action': 'not_generated',
        'score_formula': 'ym + ys * (coef[0] + standardized_features @ coef[1:])',
        'feature_order': list(FEATURES),
        'label_version': spec['label_version'],
        'label_open_endpoints': ['signal_plus_1', 'signal_plus_21'],
        'label_benchmark': snapshot.BENCH,
        'training_recipe': spec['trainer_recipe'],
        'training_fit': fit_meta,
        'training_latest_coverage': audit['latest_coverage']['training'],
        'training_roster_groups': {str(group): count for group, count in
                                   Counter(item['group'] for item in training_roster).items()},
        'scoring_roster_groups': {str(group): count for group, count in Counter(members.values()).items()},
        'data_availability': source_meta,
        'source_sha256': {
            'protocol': args.protocol_sha256,
            'snapshot_manifest': spec['snapshot']['sha256'],
            'training_roster': training_hash,
            'scoring_roster': scoring_hash,
            'training_panel': manifest['training_panel_hash'],
            'scoring_panel': manifest['panel_hash'],
            'candidate_model': args.model_sha256,
            'exclusions': args.exclusions_sha256,
            'refit_trainer': spec['code_hashes']['trainer'],
        },
    }
    values = {
        'audit.json': encode(meta),
        'board.csv': render_csv(rows),
        'candidate_model.json': candidate_raw,
        'scoring_roster.json': scoring_roster_raw,
        'training_roster.csv': checked_bytes(inside(experiment, training_pool.ARCHIVE), training_hash),
        'training_coverage.csv': render_csv(fit_coverage),
    }
    if proof is not None:
        values.update(proof_files | {'exclusions.json': proof})
    return archive(output, args.experiment, cutoff, values) | {
        'technical_status': meta['technical_status'],
        'execution_status': meta['execution_status'],
        'refit_parameter_max_abs': parameter_errors,
        'recomputed_at': datetime.now(CS_TIME).isoformat(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('export', help='复拟并重新评分，生成技术研究留档')
    run.add_argument('--root', type=Path, required=True, help='已冻结且 WAL 已收回的实验目录')
    run.add_argument('--experiment', required=True)
    run.add_argument('--protocol-sha256', required=True, help='从独立保管的冻结回执取得')
    run.add_argument('--model', type=Path, required=True)
    run.add_argument('--model-sha256', required=True, help='从独立保管的候选模型回执取得')
    run.add_argument('--output', type=Path, required=True)
    run.add_argument('--exclusions', type=Path, help='可选，复验过的排除证据清单')
    run.add_argument('--exclusions-sha256', help='与 --exclusions 同时提供')
    verify = commands.add_parser('verify', help='凭外部清单摘要校验一份已有技术留档')
    verify.add_argument('archive', type=Path)
    verify.add_argument('--manifest-sha256', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'verify':
            result = {'status': 'verified',
                      'manifest': verify_archive(args.archive.resolve(), args.manifest_sha256)}
        else:
            require(bool(args.exclusions) == bool(args.exclusions_sha256), '排除清单与外部摘要必须同时提供')
            result = export(args)
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as error:
        parser.exit(2, f'技术留档失败：{error}\n')
    print(encode(result).decode('utf8'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
