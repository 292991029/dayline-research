"""Per-installation market paths, separate from portable research backups."""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

from dayline_research.desktop.store import atomic_text


def market_paths(project):
    project = Path(project)
    override = project / 'config/desktop-paths.json'
    if override.exists():
        root = Path(json.loads(override.read_text('utf8'))['source_root']).expanduser()
        if not root.is_absolute():
            root = project / root
        directories = {m: root / 'vipdoc' / m / 'lday' for m in ('sh', 'sz')}
    else:
        cfg = tomllib.loads((project / 'config/project.toml').read_text('utf8'))
        directories = {m: Path(cfg['sources'][m]['path']) for m in ('sh', 'sz')}
        directories = {m: p if p.is_absolute() else project / p for m, p in directories.items()}
        root = directories['sh'].parents[2]
    return root, directories


def configure_source(project, root):
    root = Path(root).resolve()
    required = ['vipdoc/sh/lday/sh000001.day', 'vipdoc/sz/lday/sz399001.day',
                'T0002/hq_cache/shs.tnf', 'T0002/hq_cache/szs.tnf', 'T0002/hq_cache/gbbq']
    missing = [p for p in required if not (root / p).is_file()]
    if missing:
        raise ValueError('目录缺少必要文件：\n' + '\n'.join(missing))
    atomic_text(Path(project) / 'config/desktop-paths.json', json.dumps({'source_root': str(root)}, ensure_ascii=False, indent=2))


def diagnostics(project):
    import importlib.metadata
    import sys
    root, directories = market_paths(project)
    packages = {}
    for name in ('PySide6', 'numpy', 'pandas', 'scipy'):
        try: packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError: packages[name] = '未安装'
    files = [directories['sh']/'sh000001.day', directories['sz']/'sz399001.day',
             root/'T0002/hq_cache/shs.tnf', root/'T0002/hq_cache/szs.tnf', root/'T0002/hq_cache/gbbq',
             Path(project)/'var/research/references/gbbq_reader.py.reference']
    return {'python': sys.version.split()[0], 'executable': sys.executable, 'packages': packages,
            'source_root': str(root), 'required_files': {str(p): p.is_file() for p in files}}
