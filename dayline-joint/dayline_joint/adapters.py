"""Read original versioned records. Project code is imported only on explicit actions."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tomllib

from .store import digest, envelope, moment, write_bundle


def technical_rows(data):
    rows = []
    for row in data['rows']:
        horizon = row.get('horizon') or (30 if row.get('model_version') == 'legacy_h30'
                                        else data.get('horizon', 30))
        probability = row.get('is_probability', horizon == 30)
        horizon = 30 if probability else 20
        status = row.get('status', 'unavailable')
        value = row.get('probability', row.get('score')) if probability else row.get('score')
        if status != 'available':
            status, value = 'unavailable', None
        version = row.get('model_version', data['model_version'])
        model_hash = row.get('model_sha256')
        if not model_hash and version == data['model_version']:
            model_hash = data['model_sha256']
        rows.append(dict(security=row['code'], kind=row.get('kind') or (
            'stock' if not probability else 'unknown'), session=row.get('as_of', data['as_of']),
            horizon=horizon, unit='probability' if probability else 'return_fraction',
            metric='positive_return_probability' if probability else 'gross_excess_vs_510300',
            value=value, status=status, reason=row.get('reason'), model_version=version,
            model_sha256=model_hash, input_digest=data['source_digest'],
            group=row.get('group'), rank=row.get('rank'), group_size=row.get('group_size'),
            momentum=row.get('joint_momentum'), source_kind=data['record_kind'],
            source_forward_eligible=data.get('forward_eligible', False)))
    return rows


def export_technical(project, out, *, record=None, securities=None, progress=lambda s: None):
    if record:
        data = json.loads(Path(record).read_bytes())
    else:
        project = Path(project)
        sys.path.insert(0, str(project / 'src'))
        try:
            # Call the official runtime and capture its baseline feature through a
            # scoped wrapper in this process, preserving its entire pool and formula.
            from dayline_research.research.alpha import runtime
            from dayline_research.desktop.service import candidates
            import pandas as pd
            momentum = {}
            original = runtime.score_frames

            def capture(*args, **kwargs):
                ranked, excluded = original(*args, **kwargs)
                if 'M' in ranked:
                    momentum.update(zip(ranked['code'], ranked['M']))
                return ranked, excluded

            if securities:
                securities = [s.strip() for s in securities]
                resolved = []
                for s in securities:
                    if '.' in s:
                        resolved.append(s)
                    else:
                        matches = candidates(project, s)
                        if len(matches) != 1:
                            raise ValueError(f'{s} 需指定市场代码')
                        resolved.append(matches[0]['id'])
                securities = resolved
            runtime.score_frames = capture
            try:
                data = runtime.infer(project, instruments=securities, progress=progress, record=False)
            finally:
                runtime.score_frames = original
            legacy_rows = [r for r in data['rows'] if r.get('is_probability')]
            if legacy_rows and data['model_version'] != runtime.LEGACY:
                # Runtime's mixed envelope carries the H20 hash at top level.
                old_path = project / 'var/research/longonly_v1/final_models.json'
                old_hash = runtime.sha(old_path)
                for row in legacy_rows:
                    row['model_sha256'] = old_hash
            for row in data['rows']:
                row['kind'] = 'stock' if not row.get('is_probability', data.get('is_probability')) else 'unknown'
                if row['code'] in momentum and pd.notna(momentum[row['code']]):
                    row['joint_momentum'] = float(momentum[row['code']])
        finally:
            sys.path.pop(0)
    rows = technical_rows(data)
    if record and securities:
        allowed = set(securities)
        rows = [row for row in rows if row['security'] in allowed]
        if len(rows) != len(allowed):
            raise ValueError('所选证券未全部包含在保存记录中，请检查市场代码')
    identity = digest({k: data[k] for k in ('model_version', 'model_sha256', 'as_of',
                                           'source_digest')} | {'rows': rows})
    return write_bundle(out, envelope('technical', identity, data['generated_at'], rows))


def open_macro(path, immutable=False):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError('宏观数据库不存在')
    if immutable:
        wal = path.with_name(path.name + '-wal')
        if wal.exists() and wal.stat().st_size:
            raise ValueError('宏观库 WAL 有内容，需要正常只读连接读取完整快照')
    conn = sqlite3.connect(path.as_uri() + '?mode=ro' + ('&immutable=1' if immutable else ''), uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    return conn


def macro_path(project):
    project = Path(project)
    settings = project / 'config/settings.toml'
    if not settings.is_file():
        return project / 'var/macro/macro.sqlite3'
    config = tomllib.loads(settings.read_text('utf-8'))
    return project / config.get('data_directory', 'var/macro') / 'macro.sqlite3'


def macro_bodies(db, *, run=None, immutable=False):
    with closing(open_macro(db, immutable)) as conn:
        conn.execute('BEGIN')
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'tracking_runs' not in tables:
            raise ValueError('宏观库尚未保存研究跟踪表，请先在宏观研究台执行本地检查')
        query = ('SELECT * FROM tracking_runs WHERE id=?' if run else
                 "SELECT r.* FROM tracking_runs r WHERE scope LIKE 'security:%' "
                 "AND rowid=(SELECT MAX(rowid) FROM tracking_runs WHERE scope=r.scope)")
        records = conn.execute(query, (run,) if run else ()).fetchall()
        if not records and run:
            raise ValueError('指定宏观快照不存在')
        for row in records:
            scope = row['scope']
            if not scope.startswith('security:'):
                continue
            snap = json.loads(row['snapshot'])
            # Use only observations embedded in this immutable snapshot.
            observations = {item['id']: item for item in snap.get('observations', [])}
            for result in snap['results']:
                for item in result['inputs']:
                    observations[item['id']] = item
            facts = [{k: f.get(k) for k in (
                'id', 'scope', 'status', 'created_at', 'confirmed_at', 'payload', 'sources')}
                for f in snap['facts']]
            valid_facts = {f['id'] for f in facts}
            observations = [o for o in observations.values() if o['fact_id'] in valid_facts]
            item = dict(security=scope.split(':', 1)[1], facts=facts,
                        observations=observations, hypotheses=snap['hypotheses'],
                        conditions=snap['results'], sources=snap['sources'],
                        review_queue=snap.get('review_queue', []))
            if snap.get('source_research'):
                item['source_research'] = snap['source_research']
            yield envelope('macro', row['id'], row['as_of'], [item])


def export_macro(db, out, *, run=None, immutable=False):
    return [write_bundle(out, body) for body in macro_bodies(db, run=run, immutable=immutable)]
