"""Local research receipts. The reader never opens feedback, portfolio or trading stores."""
from __future__ import annotations

import csv
from datetime import date, datetime
from hashlib import sha256
import io
import json
from math import isfinite
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .store import CHINA, clock, digest, encode

ROOT = Path('文档/研究周报')
RULES = {30000: 'R13-2-1.40', 300000: 'R15-8-1.12-D1', 3000000: 'R15-8-1.12-D1'}
STAGES = {'pending': '待到期', 'unverified': '待补证', 'observed': '已核观察值',
          'not_issued': '未签发', 'historical': '历史检验', 'calendar': '待跨年日历'}
WEEK = re.compile(r'\d{4}-W\d{2}\Z')
VERSION = re.compile(r'(\d{4})-([0-9a-f]{16})\Z')


def need(ok, why):
    if not ok:
        raise ValueError(why)


def iso_week(value):
    d = date.fromisoformat(value)
    return d.strftime('%G-W%V')


def valid_week(week):
    need(isinstance(week, str) and WEEK.fullmatch(week), '研究周格式无效')
    date.fromisocalendar(int(week[:4]), int(week[-2:]), 1)
    return week


def document(project, name, *, weekly=None):
    rel = Path(name)
    need(not rel.is_absolute() and not rel.drive and '..' not in rel.parts
         and not any(':' in s for s in rel.parts), '证据路径必须在本地研究目录内')
    root = project.resolve()
    path = (root / rel).resolve()
    if weekly:
        allowed = root / 'Dayline周度同步包' / '每周' / valid_week(weekly) / '冻结记录'
        need(path.parent == allowed and re.fullmatch(r'候选-[0-9a-f]{16}\.json', path.name), '只接收当周四仓候选快照')
    else:
        need(path.is_relative_to(root / '文档') and not path.is_relative_to(root / ROOT),
             '只接收本地结论文档或定版数据')
    return path.read_bytes()


def four_reference(raw, signal):
    x = json.loads(raw)
    if x.get('category') == 'private_research_replay':
        need(x.get('published') is False and x.get('accepted_as_forward') is False
             and x.get('observed_positions') is None and x.get('reported_fills') is None, '四仓复演与发布状态混淆')
        source = '本地复演，未发布'
    else:
        record = x['record']
        h = sha256(json.dumps(record, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        need(h == x['sha256'] and datetime.fromisoformat(x['first_saved']).utcoffset() is not None,
             '四仓记录内容与摘要或时区不符')
        x = record
        source = '已有本机候选留档，不推断签收或成交'
    codes = x['mechanical_four']
    need(x['signal'] == signal and date.fromisoformat(x['model_cut']) <= date.fromisoformat(signal)
         and x['weight_per_slot'] == .25 and len(codes) == len(set(codes)) == 4
         and all(re.fullmatch(r'(?:sz00|sz30|sh60)\d{4}', c) for c in codes), '四仓日期、版本或席位不符')
    return f"{source}。模型截点 {x['model_cut']}。四席各 25%，顺序为 {'、'.join(codes)}。"


def tier_rows(raw, signal):
    rows = {}
    for x in csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))):
        capital = int(x['capital'])
        need(capital in RULES and x['protocol'] == RULES[capital] and capital not in rows, '资金档重复或研究版本混用')
        need(x['week_signal'] == signal and x['weekly_status'] in ('not_generated', 'research_only')
             and x['reason'].strip(), '缺少当周状态或原因')
        history = '暂无可配对的历史清算结果'
        if x['history_status'] == 'cleared':
            start, end = date.fromisoformat(x['start']), date.fromisoformat(x['end'])
            need(start < end <= date.fromisoformat(signal) and x['comparison'].strip(), '历史日期或对照错误')
            need(all(float(x[f]) == 0 for f in ('pending_a', 'pending_b', 'positions_a', 'positions_b')), '持仓或应收尚未结清')
            a, b = float(x['cash_a']), float(x['cash_b'])
            need(min(a, b) > 0 and isfinite(a) and isfinite(b), '清算金额无效')
            base = '原两席' if capital == 30000 else '主动八席'
            subject, change = (x['comparison'], b-a) if capital == 30000 else (base, a-b)
            difference = ('两者相同' if abs(change) < .005 else
                          f"{subject}{'多' if change > 0 else '少'} {abs(change):,.2f} 元")
            history = (f"{start} 至 {end}，{base} {a:,.2f} 元，{x['comparison']} {b:,.2f} 元。"
                       f"{difference}。")
        else:
            need(x['history_status'] == 'unknown' and not x['cash_a'] and not x['cash_b'],
                 '未核清算不得显示现金终值')
        label = '未生成当周方案' if x['weekly_status'] == 'not_generated' else '仅本地研究'
        rows[capital] = (f"{capital//10000} 万元 · {RULES[capital]}", history, f"{label}。{x['reason']}")
    need(set(rows) == set(RULES), '三档研究账户缺项，请逐档标记缺证原因')
    return [rows[k] for k in RULES]


def make(project, spec):
    """Read explicitly declared local evidence. No trading decisions are inferred."""
    need(isinstance(spec, dict) and spec['schema'] == 1, '不认识的研究周报版本')
    need(isinstance(spec['sources'], dict) and isinstance(spec['observations'], list),
         '资料索引或观察列表格式错误')
    when = spec['signal']
    day = date.fromisoformat(when)
    week = iso_week(when)
    need(week == spec['week'] and day <= clock().astimezone(CHINA).date(), '日期跨周或尚未发生')
    hashes = {}

    def lookup(key, *, frozen=False):
        path = spec['sources'][key]
        data = document(project, path, weekly=week if frozen else None)
        hashes[key] = sha256(data).hexdigest()
        return data

    cal = json.loads(lookup('calendar'))['sessions']
    need(cal == sorted(set(cal)) and when in cal, '当期交易日历缺失或乱序')
    for d in cal:
        date.fromisoformat(d)
    if spec['four'] == 'missing':
        reason = spec['four_reason'].strip()
        need(reason, '四仓缺档须说明原因')
        four = '未生成。' + reason
    else:
        need(spec['four'] in ('replay', 'frozen'), '四仓类型不符')
        blob = lookup('four', frozen=spec['four']=='frozen')
        need((json.loads(blob).get('category') == 'private_research_replay') == (spec['four']=='replay'), '四仓留档来源不符')
        if spec['four'] == 'frozen':
            need(Path(spec['sources']['four']).stem == '候选-' + json.loads(blob)['sha256'][:16], '候选文件名不符')
        four = four_reference(blob, when)
    accounts = tier_rows(lookup('accounts'), when)
    need(spec['decision'].strip() and spec['observations'], '缺少结论或前向状态')
    lines = [f"# Dayline 研究周报 · {week}", '', f"资料日 {when}。限本地模拟和研究复盘。", '',
             spec['decision'], '', '## 周度四仓参考', '', four, '',
             '## 三档独立研究账户', '', '各档按本行起点比较已清算现金，两席和八席沿用各自原规则。', '']
    for title, history, status in accounts:
        lines.extend([f"**{title}**", '', history, '', status, ''])
    lines.extend(['## 独立观察与后续核验', ''])
    seen = set()
    for row in spec['observations']:
        key, phase = row['id'], row['stage']
        need(key not in seen and key and phase in STAGES and row['title'].strip() and row['detail'].strip(),
             '重复观察、未知状态或缺少原因')
        seen.add(key)
        lookup(row['source'])
        due = row.get('session')
        if due is not None:
            need(due in cal, '不得为未核交易日安排验收')
            if phase == 'observed':
                need(due <= when, '观察日期未到')
            if phase == 'pending':
                need(due > when, '已到期的项目须核实或记为待补证')
        else:
            need(phase not in ('observed','pending'), '缺少观察日期')
        when_text = f" · {due}" if due else ''
        lines.append(f"- **{row['title']}{when_text}**　{STAGES[phase]}。{row['detail']}")
    lines.extend(['', '## 核验记录', '',
                  '周报独立存放，单独记录四仓、资金档和前向进度。本地摘要不能替代独立签收。', ''])
    for key, path in sorted(spec['sources'].items()):
        if key not in hashes:
            lookup(key)
        lines.append(f"- {key}　{path}　`{hashes[key][:12]}`")
    return {'spec': spec, 'hashes': hashes}, ('\n'.join(lines)+'\n').encode('utf-8')


def folders(project, week):
    root = project.resolve()
    base = root / ROOT / valid_week(week)
    need(base.resolve() == base, '周报目录指向其他位置')
    return base, sorted((d for d in base.glob('*') if VERSION.fullmatch(d.name)), key=lambda d:d.name)


def _check_sources(history, record):
    """A correction may cite a new path, but must never give an old path a second digest."""
    for key, name in record['spec']['sources'].items():
        checksum = record['hashes'][key]
        need(history.setdefault(Path(name), checksum) == checksum,
             '旧版证据已被改动，请保留原件，用新路径登记更正')


def _chain(project, week=None):
    """Read and authenticate all stored versions independent of today's source files."""
    if week is None:
        week = max((d.name for d in (project / ROOT).glob('*') if WEEK.fullmatch(d.name)
                    and d.is_dir() and any(VERSION.fullmatch(c.name) for c in d.iterdir())), default=None)
    if week is None:
        return None
    _, versions = folders(project, week)
    if not versions:
        return None
    previous = None
    history = {}
    for i, folder in enumerate(versions, 1):
        need(folder.resolve() == folder and folder.is_dir(), '周报路径无效')
        info = json.loads((folder/'登记.json').read_bytes())
        need(info['previous'] == previous and info['record']['spec']['week']==week
             and datetime.fromisoformat(info['saved']).utcoffset() is not None, '周报版本链或时区无效')
        previous = digest(info)
        need(folder.name == f'{i:04d}-{previous[:16]}', '版本摘要或顺序不符')
        report = folder/'研究周报.md'
        need(sha256(report.read_bytes()).hexdigest() == info['markdown'], '研究周报已被修改')
        _check_sources(history, info['record'])
    receipt = dict(week=week, signal=info['record']['spec']['signal'], versions=len(versions), path=str(report),
                   saved=info['saved'], sha256=previous, research_only=True)
    return receipt, info['record'], history


def verify(project, week=None):
    """Verify the receipt chain and the latest version's source bytes. Read-only."""
    result = _chain(project, week)
    if result is None:
        return None
    receipt, record, _ = result
    rebuilt, body = make(project, record['spec'])
    need(rebuilt == record and body == Path(receipt['path']).read_bytes(),
         '引用的资料或周报内容已变化，请核实后使用新路径另记版本')
    return receipt


def register(project, spec):
    """Append a version to the local journal. Existing versions remain intact."""
    record, md = make(project, spec)
    week = spec['week']
    directory, _ = folders(project, week)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory/'.writing').open('x',encoding='utf8') as stream:
        stream.write(clock().isoformat())
    try:
        chain = _chain(project, week)
        previous = None
        if chain:
            previous, last, history = chain
            if last == record:
                return verify(project, week)
            _check_sources(history, record)
        now = clock().astimezone(CHINA).isoformat()
        info = dict(record=record, markdown=sha256(md).hexdigest(), saved=now,
                    previous=previous['sha256'] if previous else None)
        number = previous['versions'] + 1 if previous else 1
        target = directory / f"{number:04d}-{digest(info)[:16]}"
        with TemporaryDirectory(dir=directory) as stage:
            parent = Path(stage)/'snapshot'
            parent.mkdir()
            (parent/'登记.json').write_bytes(encode(info))
            (parent/'研究周报.md').write_bytes(md)
            parent.rename(target)
        return verify(project,week)
    finally:
        (directory/'.writing').unlink(missing_ok=True)
