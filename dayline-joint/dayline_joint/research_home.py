"""Display research entries supplied by the local operator."""
import html
import json
from pathlib import Path

TASK_LABELS = {}


def training_items(project, store):
    try:
        records = read_index(project, store.root)
    except (OSError, ValueError):
        return []
    return [(entry['status'], entry['question'], entry['next_step'], f'record:{index}' if source else None)
            for index, (entry, source) in enumerate(records[:6])]


def read_index(project, data):
    path = data / 'research-index.json'
    if not path.is_file():
        return []
    records = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(records, list):
        raise ValueError('研究索引应为一个 JSON 数组。')
    result = []
    root = project.resolve()
    for entry in records:
        fields = ('question', 'status', 'next_step')
        if not isinstance(entry, dict) or any(not isinstance(entry.get(k), str) for k in fields):
            raise ValueError('研究记录须填写 question、status 和 next_step。')
        reference = entry.get('source')
        source = None
        if reference is not None:
            if not isinstance(reference, str) or Path(reference).is_absolute():
                raise ValueError('来源须使用项目内的相对路径。')
            source = (root / reference).resolve()
            if not source.is_relative_to(root):
                raise ValueError('来源须位于项目目录内。')
            if source.suffix.lower() not in {'.md', '.txt', '.csv', '.tsv', '.json', '.pdf', '.zip', '.docx'}:
                raise ValueError('来源须为报告、数据表或归档文件。')
        result.append((entry, source))
    return result


def render(project, store):
    body = ['<h1>训练与复盘</h1>', '<p><a href="daily">打开每日研究</a></p>']
    try:
        records = read_index(project, store.root)
    except (OSError, ValueError) as exc:
        return ''.join(body) + f'<p>{html.escape(str(exc))}</p>'
    if not records:
        return ''.join(body) + '<p>暂无本地研究记录。可以先在技术台运行模型实验，或在每日研究导入快照。</p>'
    for index, (entry, source) in enumerate(records):
        body.append(f"<h2>{html.escape(entry['question'])}</h2>"
                    f"<p>{html.escape(entry['status'])}</p><p>{html.escape(entry['next_step'])}</p>")
        if source is not None and source.is_file():
            body.append(f'<p><a href="record:{index}">打开原件</a></p>')
        elif source is not None:
            body.append(f'<p>找不到原件 {html.escape(str(source.relative_to(project.resolve())))}</p>')
    return ''.join(body)


def open_link(window, key):
    if not key.startswith('record:'):
        return
    try:
        records = read_index(window.project, window.data)
        index = int(key.split(':', 1)[1])
        if 0 <= index < len(records) and records[index][1] is not None:
            window.open_local(records[index][1])
    except (OSError, ValueError) as exc:
        window.status.setText(str(exc))
