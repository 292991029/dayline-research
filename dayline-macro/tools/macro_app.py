"""Standalone desktop and batch entrypoint; no technical project dependency."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))


def main():
    from dayline_macro.config import Settings
    from dayline_macro.core import MacroError
    from dayline_macro.store import Store
    from dayline_macro.service import Service
    parser = argparse.ArgumentParser(description='Independent macro research desk')
    parser.add_argument('--data', type=Path, help='Independent macro data directory')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--check', action='store_true', help='Check environment, without loading keys or sending requests')
    action.add_argument('--run', help='Run one existing pending task, e.g. from a local scheduler')
    action.add_argument('--source-update', nargs='+', metavar='SECURITY', help='Collect public research sources for 1-10 watched stocks')
    action.add_argument('--backup-research', type=Path, metavar='DIRECTORY')
    action.add_argument('--restore-research', type=Path, metavar='BACKUP_DIRECTORY')
    action.add_argument('--compare-sources', type=Path, metavar='REVIEW_JSON')
    parser.add_argument('--with-deepseek', action='store_true', help='Also organize new source materials with DeepSeek')
    parser.add_argument('--with-minutes', action='store_true', help='Also archive 1m and 5m snapshots')
    action.add_argument('--worksheet', metavar='SCOPE', help='Create a local Markdown worksheet, e.g. global or security:sh.600519')
    action.add_argument('--review-task', metavar='ID', help='Open a saved extraction answer for number review')
    args = parser.parse_args()
    if args.review_task and not args.data:
        parser.error('--review-task requires --data')
    if args.restore_research and not args.data:
        parser.error('--restore-research requires a new --data directory')
    try:
        settings = Settings.load(PROJECT, args.data)
        if args.compare_sources:
            from dayline_macro.source_evaluation import compare
            reviewed = json.loads(args.compare_sources.read_text('utf-8-sig'))
            print(json.dumps(compare(reviewed['plan'], reviewed['inventory']), ensure_ascii=False, indent=2))
            return 0
        if args.check:
            import importlib.util
            import shutil
            print(json.dumps({'python': sys.version.split()[0],
                              'desktop_available': importlib.util.find_spec('PySide6') is not None,
                              'codex_available': shutil.which('codex') is not None,
                              'deepseek_enabled': settings.deepseek['enabled'],
                              'data_directory': str(settings.data),
                              'scheduled_jobs_created': False}, ensure_ascii=False, indent=2))
            return 0
        if args.restore_research:
            from dayline_macro.source_backup import restore
            print(f'已恢复 {restore(args.restore_research, settings.data)} 份文件到 {settings.data}')
            return 0
        store = Store(settings.data)
        if args.backup_research:
            from dayline_macro.source_backup import backup
            result = backup(store, args.backup_research)
            print(f'已备份 {len(result["files"])} 份研究文件')
            return 0
        if args.worksheet:
            from dayline_macro.worksheets import create_worksheet
            print(create_worksheet(store, args.worksheet))
            return 0
        store.recover()
        if args.source_update:
            from dayline_macro.source_jobs import queue
            service = Service(settings, store)
            task = queue(service, ['security:' + key for key in args.source_update],
                         auto_extract=args.with_deepseek, minutes=args.with_minutes)
            print(json.dumps({'task_id': task, 'detail': service.run(task)}, ensure_ascii=False))
            return 0
        if args.run:
            print(Service(settings, store).run(args.run))
            return 0
        from dayline_macro.ui import launch
        return launch(settings, store, review_task=args.review_task)
    except MacroError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except OSError as exc:
        if not args.worksheet:
            raise
        print(f'底稿写入失败（{type(exc).__name__}）。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
