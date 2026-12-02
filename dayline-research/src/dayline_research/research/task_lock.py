"""Cooperative lock shared by research writers and backup; no work on import."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import uuid


@contextmanager
def research_lock(project: Path, task: str):
    path = project / "var/locks/research-maintenance.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise ValueError(
            "研究或备份任务正在运行；若程序曾异常退出，请确认没有任务后清理 var/locks/research-maintenance.lock"
        ) from None
    try:
        with os.fdopen(fd, "w", encoding="utf8") as stream:
            json.dump(
                {
                    "token": token,
                    "pid": os.getpid(),
                    "task": task,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                stream,
            )
        yield
    finally:
        if path.exists() and json.loads(path.read_text("utf8")).get("token") == token:
            path.unlink()
