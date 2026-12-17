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
    acquired = False
    try:
        with path.open("a+b") as stream:
            stream.seek(0, 2)
            if not stream.tell():
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            if os.name == "nt":
                import msvcrt

                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    raise ValueError("研究或备份任务正在运行，请等待当前任务结束。") from None
            else:
                import fcntl

                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    raise ValueError("研究或备份任务正在运行，请等待当前任务结束。") from None
            acquired = True
            try:
                payload = json.dumps(
                    {
                        "token": token,
                        "pid": os.getpid(),
                        "task": task,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    },
                    ensure_ascii=False,
                ).encode("utf8")
                stream.seek(1)
                stream.truncate(1)
                stream.write(payload)
                stream.flush()
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    finally:
        if acquired:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
