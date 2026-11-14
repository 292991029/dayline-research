"""Collect or inspect the optional second research source."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import time

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
CACHE = PROJECT / 'var/research/data_sources'

PROBES = {
    'minute1-sina': ('stock_zh_a_hist_min_sina', 'sina', {'period': '1', 'adjust': ''}),
    'minute5-sina': ('stock_zh_a_hist_min_sina', 'sina', {'period': '5', 'adjust': ''}),
    'industry-em': ('stock_individual_info_em', 'em-push2', {}),
    'industry-sw': ('index_component_sw', 'sw', {'symbol': '801120'}),
    'industry-ths': ('stock_board_industry_name_ths', 'ths', {}),
    'concept-ths': ('stock_board_concept_name_ths', 'ths', {}),
    'concept-members-em': ('stock_board_concept_cons_em', 'em-push2', {'symbol': '白酒概念'}),
    'notice-em': ('stock_individual_notice_report', 'em-notices', {'indicator': '全部'}),
    'notice-cninfo': ('stock_zh_a_disclosure_report_cninfo', 'cninfo', {}),
    'news-em': ('stock_news_em', 'em-news', {}),
    'dividend-cninfo': ('stock_dividend_cninfo', 'cninfo', {}),
    'daily-tx': ('stock_zh_a_hist_tx', 'tencent', {'adjust': ''}),
    'daily-sina': ('stock_zh_a_daily_sina', 'sina', {'adjust': ''}),
}


def day(value):
    try:
        if not re.fullmatch(r'\d{8}', value):
            raise ValueError(value)
        return datetime.strptime(value, '%Y%m%d').strftime('%Y%m%d')
    except ValueError as exc:
        raise argparse.ArgumentTypeError('日期格式为 YYYYMMDD') from exc


def fetch(args):
    root = args.output or CACHE
    run = root / (args.run_id or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    run.mkdir(parents=True, exist_ok=False)
    blocked = set(args.blocked_group)
    group_budgets = json.loads(args.group_budgets)
    failed = False
    remaining = args.max_requests
    for name in dict.fromkeys(args.feed):
        function, group, defaults = PROBES[name]
        params = dict(defaults)
        if name == 'industry-sw':
            params['symbol'] = args.industry_code or params['symbol']
        if name == 'concept-members-em' and args.concept_name:
            params['symbol'] = args.concept_name
        if 'symbol' not in params and name not in ('industry-ths', 'concept-ths'):
            params['symbol'] = (args.security.replace('.', '') if name.startswith(('minute', 'daily'))
                                else args.security[3:])
        if name.startswith(('daily', 'notice')):
            params.update(start_date=args.start, end_date=args.end)
        if group in blocked:
            result = {'status': 'skipped_after_rejection', 'function': function, 'parameters': params}
        elif not remaining or group_budgets.get(group, 20) <= 0:
            result = {'status': 'budget_exhausted', 'function': function, 'parameters': params}
        else:
            allowance = min(remaining, group_budgets.get(group, 20), 28 if name == 'concept-ths' else 8)
            command = [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '_fetch', name,
                       json.dumps(params, ensure_ascii=False), '--budget', str(allowance)]
            try:
                timeout = 55 if name == 'concept-ths' else 40
                completed = subprocess.run(command, timeout=timeout, encoding='utf8',
                                           capture_output=True, check=True)
                result = json.loads(completed.stdout)
            except subprocess.TimeoutExpired:
                result = {'status': 'failed', 'error_type': 'Timeout', 'function': function,
                          'parameters': params}
            except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
                result = {'status': 'failed', 'error_type': type(exc).__name__, 'function': function,
                          'parameters': params, 'error': (getattr(exc, 'stderr', '') or str(exc))[-600:]}
            attempts = len(result['requests']) if 'requests' in result else allowance
            remaining -= attempts
            group_budgets[group] = group_budgets.get(group, 20) - attempts
            if result.get('stop_source'):
                blocked.add(group)
            time.sleep(2)
        result.update(feed=name, requested_security=args.security, source_group=group,
                      attempt_charge=attempts if result['status'] not in ('skipped_after_rejection', 'budget_exhausted') else 0)
        failed |= result['status'] not in ('ok', 'empty')
        target = run / f'{name}.json'
        temporary = target.with_suffix('.tmp')
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
        temporary.replace(target)
        print(json.dumps({k: v for k, v in result.items() if k != 'data'}, ensure_ascii=False), flush=True)
    print(run, flush=True)
    return int(failed)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest='command', required=True)
    f = commands.add_parser('collect')
    f.add_argument('security', help='市场与代码，例如 sh.600519')
    f.add_argument('--feed', choices=PROBES, action='append', required=True)
    f.add_argument('--start', type=day)
    f.add_argument('--end', type=day)
    f.add_argument('--output', type=Path)
    f.add_argument('--run-id')
    f.add_argument('--max-requests', type=int, default=60)
    f.add_argument('--group-budgets', default='{}')
    f.add_argument('--blocked-group', action='append', default=[])
    f.add_argument('--industry-code')
    f.add_argument('--concept-name')
    d = commands.add_parser('daily', help='读取本地盘后日线并比对已缓存的 AKShare 样本')
    d.add_argument('security')
    d.add_argument('--start', type=day, required=True)
    d.add_argument('--end', type=day, required=True)
    d.add_argument('--cache', type=Path, default=CACHE)
    m = commands.add_parser('minutes', help='Archive and reconcile stored minute snapshots')
    m.add_argument('security')
    m.add_argument('--cache', type=Path, default=CACHE)
    m.add_argument('--daily-json', type=Path)
    m.add_argument('--output', type=Path, required=True)
    r = commands.add_parser('risk', help='Describe market state and aligned risk from vipdoc')
    r.add_argument('security')
    r.add_argument('--as-of', required=True)
    r.add_argument('--sessions', type=int, default=20)
    r.add_argument('--industry')
    r.add_argument('--industry-snapshot', type=Path)
    e = commands.add_parser('evidence', help='导出可供检索的公告、新闻及行业线索')
    e.add_argument('security')
    e.add_argument('--cache', type=Path, default=CACHE)
    e.add_argument('--package', type=Path, help='Write v2 package beside raw snapshot folders')
    e.add_argument('--snapshot')
    w = commands.add_parser('_fetch')
    w.add_argument('feed', choices=PROBES)
    w.add_argument('parameters')
    w.add_argument('--budget', type=int)
    args = p.parse_args()
    if args.command == '_fetch':
        from dayline_research.adapters.akshare_source import collect
        budget = args.budget or (28 if args.feed == 'concept-ths' else 8)
        function, _, _ = PROBES[args.feed]
        params = json.loads(args.parameters)
        print(json.dumps(collect(function, params, budget), ensure_ascii=False))
        return
    if not re.fullmatch(r'(sh|sz)\.\d{6}', args.security):
        p.error('请使用已知沪深证券 ID，如 sh.600519')
    if args.command == 'risk':
        from dayline_research.research.phase4_risk import describe
        if args.industry and not re.fullmatch(r'(sh|sz)\.\d{6}', args.industry):
            p.error('行业指数须为完整市场代码')
        try:
            result = describe(PROJECT, args.security, args.as_of, sessions=args.sessions, industry=args.industry,
                              industry_snapshot=args.industry_snapshot)
        except (ValueError, OSError) as exc:
            p.error(str(exc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command in ('evidence', 'daily', 'minutes'):
        snapshots = tuple(path for path in args.cache.iterdir() if path.is_dir()) if args.cache.is_dir() else ()
    if args.command == 'minutes':
        from dayline_research.research.minute_archive import archive
        daily = json.loads(args.daily_json.read_text('utf8')) if args.daily_json else None
        result = archive(args.security, snapshots, daily)
        temporary = args.output.with_suffix('.tmp')
        temporary.write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')), encoding='utf8')
        temporary.replace(args.output)
        print(json.dumps({k: {'days': len(v['days']), 'complete': sum(d['status'] == 'complete' for d in v['days']),
                              'issues': len(v['issues'])} for k, v in result['frequencies'].items()}))
        return
    if args.command == 'evidence':
        from dayline_research.research.source_evidence import evidence
        if args.snapshot:
            snapshots = tuple(path for path in snapshots if path.name == args.snapshot)
        pack = evidence(args.security, snapshots)
        if args.package:
            if args.package.resolve().parent != args.cache.resolve():
                p.error('证据包必须与采集快照目录位于同一位置。')
            pack['schema_version'] = 2
            for item in pack['items']:
                item['file'] = Path(item['file']).resolve().relative_to(args.cache.resolve()).as_posix()
            temporary = args.package.with_suffix('.tmp')
            temporary.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding='utf8')
            temporary.replace(args.package)
        else:
            print(json.dumps(pack, ensure_ascii=False, indent=2))
        return
    if args.command == 'daily':
        from dayline_research.research.source_selection import resolve_daily
        start, end = (datetime.strptime(value, '%Y%m%d').date() for value in (args.start, args.end))
        if start > end:
            p.error('开始日期须早于或等于结束日期')
        print(json.dumps(resolve_daily(PROJECT, args.security, start, end, snapshots,
                                       datetime.now(timezone.utc)), ensure_ascii=False, indent=2))
        return
    if any(name.startswith(('daily', 'notice')) for name in args.feed):
        if not args.start or not args.end or args.start > args.end:
            p.error('日线及公告需要 --start 和 --end')
        start, end = (datetime.strptime(value, '%Y%m%d') for value in (args.start, args.end))
        if (end - start).days > 31:
            p.error('单次试采区间最多 32 个日历日')
    if (not 1 <= args.max_requests <= 60 or
            (args.run_id and not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', args.run_id)) or
            (args.industry_code and not re.fullmatch(r'\d{6}', args.industry_code))):
        p.error('采集编号、预算或行业指数代码无效。')
    groups = json.loads(args.group_budgets)
    if not isinstance(groups, dict) or any(type(v) != int or not 0 <= v <= 20 for v in groups.values()):
        p.error('单来源组预算须在 0—20 次之间。')
    return fetch(args)


if __name__ == '__main__':
    sys.exit(main())
