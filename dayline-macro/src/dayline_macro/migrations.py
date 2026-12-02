"""Versioned, transactional additions to the local macro database."""
import sqlite3
from contextlib import closing
from uuid import uuid4

from .core import MacroError, utcnow


STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS schema_migrations (
       version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL, description TEXT NOT NULL)""",
    """CREATE TABLE profile_versions (
       scope TEXT NOT NULL, version INTEGER NOT NULL, payload TEXT NOT NULL,
       created_at TEXT NOT NULL, PRIMARY KEY(scope,version))""",
    """CREATE TABLE hypotheses (
       id TEXT PRIMARY KEY, scope TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE INDEX hypotheses_scope ON hypotheses(scope)""",
    """CREATE TABLE hypothesis_versions (
       hypothesis_id TEXT NOT NULL REFERENCES hypotheses(id), version INTEGER NOT NULL,
       payload TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(hypothesis_id,version))""",
    """CREATE TABLE metric_observations (
       id TEXT PRIMARY KEY, scope TEXT NOT NULL, fact_id TEXT NOT NULL REFERENCES facts(id),
       slot_key TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE INDEX metric_slot ON metric_observations(scope,slot_key)""",
    """CREATE TABLE observation_replacements (
       old_id TEXT PRIMARY KEY REFERENCES metric_observations(id),
       new_id TEXT NOT NULL REFERENCES metric_observations(id))""",
    """CREATE TABLE tracking_runs (
       id TEXT PRIMARY KEY, scope TEXT NOT NULL, as_of TEXT NOT NULL, fingerprint TEXT NOT NULL,
       previous_id TEXT REFERENCES tracking_runs(id), snapshot TEXT NOT NULL)""",
    """CREATE INDEX tracking_scope ON tracking_runs(scope,as_of)""",
    """CREATE TABLE tracking_checks (scope TEXT PRIMARY KEY, checked_at TEXT NOT NULL)""",
    """CREATE TABLE review_items (
       id TEXT PRIMARY KEY, scope TEXT NOT NULL, hypothesis_id TEXT NOT NULL REFERENCES hypotheses(id),
       condition_id TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES tracking_runs(id),
       trigger_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE review_actions (
       item_id TEXT PRIMARY KEY REFERENCES review_items(id), action TEXT NOT NULL,
       note TEXT NOT NULL, version INTEGER NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE tracking_evidence (
       document_id TEXT PRIMARY KEY REFERENCES documents(id))""",
)


def migrate(conn, path, *, existing):
    backup = None
    conn.execute('BEGIN IMMEDIATE')
    try:
        present = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        version = conn.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] if present else 0
        if version == 1:
            return
        if version:
            raise MacroError('本地数据库版本较新，请用对应版本的研究台打开。')
        if existing:
            folder = path.parent / 'migration-backups'
            folder.mkdir(exist_ok=True)
            candidate = folder / f'pre-tracking-v1-{uuid4().hex}.sqlite3'
            # A reserved write lock prevents new writers while a separate read connection
            # copies a consistent committed snapshot, including content in the WAL.
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source:
                with closing(sqlite3.connect(candidate)) as target:
                    source.backup(target)
                    if target.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                        raise MacroError('迁移前备份校验未通过。')
            backup = candidate
        for statement in STATEMENTS:
            conn.execute(statement)
        conn.execute('INSERT INTO schema_migrations VALUES (?,?,?)',
                     (1, utcnow(), '本地研究跟踪、观测口径和快照'))
    except (sqlite3.Error, OSError, MacroError) as exc:
        conn.rollback()
        if isinstance(exc, MacroError) and not backup:
            raise
        recovery = f'。迁移前备份位于 {backup}' if backup else '。本次升级已回滚'
        raise MacroError(f'本地研究库升级失败（{type(exc).__name__}）{recovery}') from exc
