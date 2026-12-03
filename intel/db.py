"""Connection and migration management for the ``intel`` store.

Backend selection follows the rest of the codebase: SQLite by default,
PostgreSQL when a connection-string variable is present.

- ``INTEL_DATABASE_URL`` selects Postgres explicitly.
- Otherwise the classification store's variables are reused
  (``CLASSIFICATION_DATABASE_URL``, ``DATABASE_URL``,
  ``PIPELINE_DATABASE_URL``), so every Railway service shares one store.
  This fallback is safe only because the ``intel`` schema is new: it cannot
  silently redirect an already-populated subsystem to an empty database,
  which is the failure the other subsystems guard against.
- ``INTEL_DATABASE_URL=sqlite`` forces local SQLite even when the others are
  set (useful for local experiments against a production-like env).

Postgres connections come from a dedicated pool whose sessions are pinned to
``SET search_path TO intel``. The legacy pools are never touched, so a pinned
search_path cannot leak into classification or pipeline queries.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from db_backend import PostgresConnection, acquire_advisory_lock_with_timeout

from .schema import MIGRATIONS
from .util import utc_now

DEFAULT_SCHEMA = "intel"


def schema_name() -> str:
    """Postgres schema for the intel store (``INTEL_DB_SCHEMA``, default intel).

    Configurable so tests can use a throwaway schema and drop only that.
    """
    name = os.getenv("INTEL_DB_SCHEMA", DEFAULT_SCHEMA).strip() or DEFAULT_SCHEMA
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
        raise ValueError(f"Invalid INTEL_DB_SCHEMA {name!r}")
    return name
_FALLBACK_ENV_VARS = ("CLASSIFICATION_DATABASE_URL", "DATABASE_URL", "PIPELINE_DATABASE_URL")
_MIGRATED: set[str] = set()
_MIGRATION_LOCK = threading.Lock()
_POOLS: dict[tuple[str, str, str, bool], Any] = {}
_POOLS_LOCK = threading.Lock()


def _default_sqlite_path() -> Path:
    try:
        from common import DATA
    except Exception:  # pragma: no cover - common always importable in-repo
        DATA = Path(__file__).resolve().parent.parent / "data"
    configured = os.getenv("INTEL_SQLITE_PATH") or os.getenv("GLASSWING_INTEL_DB")
    return Path(configured or str(DATA / "intel.sqlite3")).expanduser()


def database_env_var() -> str:
    explicit = os.getenv("INTEL_DATABASE_URL", "").strip()
    if explicit.lower() == "sqlite":
        return ""
    if explicit:
        return "INTEL_DATABASE_URL"
    for name in _FALLBACK_ENV_VARS:
        if os.getenv(name, "").strip():
            return name
    return ""


def using_postgres() -> bool:
    return bool(database_env_var())


def is_postgres(conn: Any) -> bool:
    return isinstance(conn, PostgresConnection)


def _pool(env_var: str, read_only: bool):
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    schema = schema_name()
    # The URL is part of the key: one process can point the same variable at a
    # different database (a transfer, a test) and must not reuse the old pool.
    key = (env_var, os.environ.get(env_var, ""), schema, read_only)
    with _POOLS_LOCK:
        pool = _POOLS.get(key)
        if pool is not None:
            return pool

        idle_ms = max(0, int(float(os.getenv("GLASSWING_DB_IDLE_TX_TIMEOUT_SECONDS", "900")) * 1000))

        def configure(raw) -> None:
            with raw.cursor() as cursor:
                # A search_path naming a not-yet-created schema is legal; the
                # one-time migration creates it.
                cursor.execute(f"SET search_path TO {schema}")
                if idle_ms:
                    cursor.execute(f"SET idle_in_transaction_session_timeout = {idle_ms}")
                if read_only:
                    cursor.execute("SET default_transaction_read_only = on")
            raw.commit()

        pool = ConnectionPool(
            conninfo=os.environ[env_var],
            min_size=0,
            max_size=max(1, int(os.getenv("INTEL_DB_POOL_SIZE", "4"))),
            timeout=10,
            max_idle=300,
            kwargs={
                "row_factory": dict_row,
                "autocommit": False,
                "keepalives": 1,
                "keepalives_idle": 30,
                "keepalives_interval": 10,
                "keepalives_count": 3,
            },
            configure=configure,
        )
        _POOLS[key] = pool
        return pool


def connect(path: Path | str | None = None, *, read_only: bool = False):
    """Return a sqlite3-style connection to the intel store, migrated."""
    env_var = database_env_var()
    if env_var:
        if not read_only:
            _ensure_postgres_migrated(env_var)
        pool = _pool(env_var, read_only)
        raw = pool.getconn()
        return PostgresConnection(raw, release=pool.putconn)
    target = Path(path) if path else _default_sqlite_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    key = f"sqlite:{target.resolve()}"
    if key not in _MIGRATED:
        with _MIGRATION_LOCK:
            if key not in _MIGRATED:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                migrate(conn)
                _MIGRATED.add(key)
    if read_only:
        conn.execute("PRAGMA query_only=ON")
    return conn


def _ensure_postgres_migrated(env_var: str) -> None:
    # The resolved URL, not just the variable: one process can point the same
    # variable at a different database (a transfer, a test).
    key = f"pg:{env_var}:{os.environ.get(env_var, '')}:{schema_name()}"
    if key in _MIGRATED:
        return
    with _MIGRATION_LOCK:
        if key in _MIGRATED:
            return
        pool = _pool(env_var, False)
        raw = pool.getconn()
        conn = PostgresConnection(raw, release=pool.putconn)
        try:
            locked = acquire_advisory_lock_with_timeout(
                conn, "intel_schema_migration", transactional=True
            )
            migrate(conn)
            if not locked:
                # Another process held the lock; migrate() is idempotent and
                # ran anyway. Nothing else to do.
                pass
        finally:
            conn.close()
        _MIGRATED.add(key)


def migrate(conn) -> list[int]:
    """Apply pending migrations in order. Returns versions applied."""
    if is_postgres(conn):
        schema = schema_name()
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        conn.execute(f"SET search_path TO {schema}")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    applied = {
        int(row["version"])
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    done: list[int] = []
    for version, name, script in MIGRATIONS:
        if version in applied:
            continue
        conn.executescript(script)
        conn.execute(
            "INSERT INTO schema_migrations(version,name,applied_at) VALUES (?,?,?) "
            "ON CONFLICT(version) DO NOTHING",
            (version, name, utc_now()),
        )
        conn.commit()
        done.append(version)
    return done


def reset_migration_cache() -> None:
    """Test hook: forget which databases have been migrated in-process."""
    with _MIGRATION_LOCK:
        _MIGRATED.clear()


@contextmanager
def session(path: Path | str | None = None, *, read_only: bool = False) -> Iterator[Any]:
    """Connection that commits on success, rolls back on error, always closes."""
    conn = connect(path, read_only=read_only)
    try:
        yield conn
        if not read_only:
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def rows(cursor) -> list[dict[str, Any]]:
    return [dict(row) for row in cursor.fetchall()]


def one(cursor) -> dict[str, Any] | None:
    row = cursor.fetchone()
    return dict(row) if row is not None else None


def table_counts(conn, tables: list[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for table in tables:
        result[table] = int(conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"])
    return result


def close_pools() -> None:
    """Close the intel Postgres pools (tests and graceful shutdown)."""
    with _POOLS_LOCK:
        for pool in _POOLS.values():
            try:
                pool.close()
            except Exception:
                pass
        _POOLS.clear()
