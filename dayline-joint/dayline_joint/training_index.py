"""Read-only index of offline studies. Does not instantiate an experiment registry."""
from datetime import date
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sys

DIRECTORY = Path('文档/训练索引')
FIELDS = {'id', 'title', 'scope', 'last_signal', 'label_end', 'score_end',
          'maturity', 'decision', 'report', 'files'}
DATES = ('last_signal', 'label_end', 'score_end')


def digest(path):
    with path.open('rb') as stream:
        h = hashlib.sha256()
        for b in iter(lambda: stream.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), '索引含重复字段')
    return obj


def local(project, relative):
    require(isinstance(relative, str) and relative.startswith('文档/') and
            not any(c in relative for c in ('\\', ':', '\0')), '证据应在项目文档内')
    parts = PurePosixPath(relative).parts
    require(all(part not in ('', '.', '..') for part in relative.split('/')), '证据路径无效')
    path = project.joinpath(*parts).resolve()
    require(path.is_relative_to(project / '文档') and path.is_file(), f'证据缺失或越界 {relative}')
    return path


def calendar_day(value):
    require(isinstance(value, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', value), '日期须含年月日')
    return date.fromisoformat(value)


def validate(project, obj):
    require(isinstance(obj, dict) and set(obj) - {'revision'} == {'version', 'as_of', 'research_only', 'studies'}
            and type(obj['version']) is int and obj['version'] == 1 and obj['research_only'] is True,
            '只接受离线研究记录版本 1')
    require(type(obj.get('revision', 1)) is int and obj.get('revision', 1) >= 1, '研究版次无效')
    day = calendar_day(obj['as_of'])
    require(isinstance(obj['studies'], list) and obj['studies'], '无研究记录')
    seen = set()
    for row in obj['studies']:
        require(isinstance(row, dict) and set(row) == FIELDS, '研究字段不完整')
        require(all(isinstance(row[k], str) and row[k].strip() and '\n' not in row[k]
                    for k in FIELDS - set(DATES) - {'files'}), '研究说明为空或含换行')
        require(row['id'] not in seen, '研究编号重复')
        seen.add(row['id'])
        require(row['report'].endswith('.md') and isinstance(row['files'], dict)
                and row['report'] in row['files'] and len(row['files']) >= 2, '须有定稿及其证据')
        for key in DATES:
            if row[key] is not None:
                require(calendar_day(row[key]) <= day, '本轮不能引用未来已完成记录')
        signal, end, score = (row[k] for k in DATES)
        require((not signal and not end) or (signal and end and signal < end), '末个训练信号须先于标签日')
        if end and score:
            require(end <= score, '标签晚于末次评分')
        for name, expected in row['files'].items():
            require(isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected), '文件指纹无效')
            require(digest(local(project, name)) == expected, f'证据已变化 {name}')
    return obj


def filename(day, data):
    return f'{day}-{hashlib.sha256(data).hexdigest()[:16]}.json'


ERRORS = (OSError, ValueError, TypeError, OverflowError, RecursionError, RuntimeError)


def read(project, *, warnings=None):
    """Default to strict validation. The viewer may isolate entire invalid receipts."""
    project = project.resolve()
    folder = project / DIRECTORY
    if not folder.exists():
        return []
    require(folder.resolve() == folder and folder.is_dir(), '训练索引目录无效')
    entries = []
    for path in sorted(folder.glob('*.json'), reverse=True):
        try:
            require(path.resolve().parent == folder and path.is_file(), '索引文件越界')
            raw = path.read_bytes()
            obj = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
            require(isinstance(obj, dict) and filename(obj.get('as_of'), raw) == path.name, '训练索引摘要不符')
            validate(project, obj)
        except ERRORS as exc:
            if warnings is None:
                raise
            warnings.append(f'{path.name}  {exc}')
            continue
        for row in obj['studies']:
            entries.append(dict(row, as_of=obj['as_of'], source=path.name, revision=obj.get('revision', 1)))
    return sorted(entries, key=lambda row: (row['as_of'], row['revision']), reverse=True)


def summary(project):
    issues = []
    try:
        rows = read(project, warnings=issues)
    except ERRORS as exc:
        return [], f'离线研究待复核。{exc}'
    if issues:
        return rows, f'已核 {len(rows)} 项，{len(issues)} 份索引待复核。{issues[0]}'
    if not rows:
        return [], ''
    return rows, f"{rows[0]['as_of']} 更新，共 {len(rows)} 项离线研究。"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args()
    try:
        rows = read(args.project)
    except ERRORS as exc:
        print(f'离线研究待复核。{exc}', file=sys.stderr)
        return 2
    if not rows:
        print('暂无离线研究索引。', file=sys.stderr)
        return 2
    print(json.dumps(dict(research_only=True, records=rows), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
