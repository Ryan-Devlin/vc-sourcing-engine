"""Persistent, database-backed job queue.

- Idempotent enqueue via ``idempotency_key`` (UNIQUE): enqueuing the same
  logical job twice returns the original job.
- Claiming uses ``FOR UPDATE SKIP LOCKED`` on Postgres so several workers
  can share a queue; SQLite serialises with ``BEGIN IMMEDIATE``.
- Leases: a claimed job carries ``lease_expires_at``; a crashed worker's job
  is returned to the queue by ``recover_expired_leases``.
- Retries use exponential backoff with jitter; after ``max_attempts`` a job
  is ``dead`` (the dead-letter state) and keeps its last error.
- A handler may return ``{"retry_after_seconds": n}`` to poll an external
  run later without consuming an attempt.
"""

from __future__ import annotations

import os
import random
import socket
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .db import is_postgres
from .util import dumps, loads, new_id, utc_now

QUEUES = (
    "domain_discovery", "domain_verification", "initial_screening", "deep_crawl", "founder_extraction",
    "identity_resolution", "founder_enrichment", "company_enrichment", "signal_detection",
    "score_calculation", "mandate_evaluation", "maintenance",
)
STATUSES = ("queued", "running", "succeeded", "failed", "dead", "cancelled")
Handler = Callable[[Any, dict, dict], dict]
_HANDLERS: dict[str, Handler] = {}


def register(job_type: str) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        _HANDLERS[job_type] = fn
        return fn
    return decorator


def handlers() -> dict[str, Handler]:
    from . import pipeline  # noqa: F401  (registers handlers)
    return dict(_HANDLERS)


def _later(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def enqueue(conn, queue: str, job_type: str, payload: dict | None = None, *, idempotency_key: str | None = None,
            coalesce_key: str = "", priority: int = 100, delay_seconds: float = 0, max_attempts: int = 5) -> str:
    """Add a job.

    ``idempotency_key`` — the job happens at most once, ever (e.g. "the 14:00
    scheduler tick"). ``coalesce_key`` — collapse into an identical job only
    while that one is still waiting; once it has started, new work gets a new
    job (e.g. "re-detect signals for person X" after their profile changes).
    """
    if queue not in QUEUES:
        raise ValueError(f"Unknown queue {queue}")
    if coalesce_key:
        waiting = conn.execute(
            "SELECT job_id FROM jobs WHERE coalesce_key=? AND status='queued' LIMIT 1", (coalesce_key,)
        ).fetchone()
        if waiting:
            return waiting["job_id"]
    now = utc_now()
    job_id = new_id("job")
    cursor = conn.execute(
        "INSERT INTO jobs(job_id,queue,job_type,idempotency_key,coalesce_key,payload_json,status,priority,attempts,"
        "max_attempts,run_after,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(idempotency_key) DO NOTHING",
        (job_id, queue, job_type, idempotency_key, coalesce_key, dumps(payload or {}), "queued", int(priority), 0,
         int(max_attempts), _later(delay_seconds) if delay_seconds else now, now, now),
    )
    if cursor.rowcount == 0 and idempotency_key:
        row = conn.execute("SELECT job_id FROM jobs WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        return row["job_id"]
    return job_id


def claim(conn, *, queues: list[str] | None = None, worker_id: str | None = None,
          lease_seconds: int = 600) -> dict[str, Any] | None:
    queues = list(queues or QUEUES)
    worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
    now = utc_now()
    placeholders = ",".join("?" for _ in queues)
    lock = " FOR UPDATE SKIP LOCKED" if is_postgres(conn) else ""
    if not is_postgres(conn):
        conn.commit()  # close any implicit transaction before taking the write lock
        conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            f"UPDATE jobs SET status='running', attempts=attempts+1, locked_by=?, lease_expires_at=?, updated_at=? "
            f"WHERE job_id = (SELECT job_id FROM jobs WHERE status='queued' AND queue IN ({placeholders}) "
            f"AND run_after<=? ORDER BY priority, run_after LIMIT 1{lock}) RETURNING *",
            (worker_id, _later(lease_seconds), now, *queues, now),
        ).fetchone()
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    if not row:
        return None
    job = dict(row)
    job["payload"] = loads(job.get("payload_json"), {})
    return job


def complete(conn, job_id: str, result: dict | None = None) -> None:
    now = utc_now()
    conn.execute(
        "UPDATE jobs SET status='succeeded', result_json=?, locked_by='', lease_expires_at='', updated_at=?, "
        "finished_at=? WHERE job_id=?", (dumps(result or {})[:20000], now, now, job_id),
    )


def defer(conn, job_id: str, seconds: float, note: str = "") -> None:
    """Re-queue without spending an attempt (polling an external run)."""
    conn.execute(
        "UPDATE jobs SET status='queued', attempts=CASE WHEN attempts>0 THEN attempts-1 ELSE 0 END, run_after=?, "
        "locked_by='', lease_expires_at='', last_error=?, updated_at=? WHERE job_id=?",
        (_later(seconds), note[:500], utc_now(), job_id),
    )


def backoff_seconds(attempts: int, *, base: float = 30.0, cap: float = 3600.0) -> float:
    delay = min(cap, base * (2 ** max(0, attempts - 1)))
    return delay * (0.75 + random.random() * 0.5)


def fail(conn, job_id: str, error: str, *, retryable: bool = True) -> str:
    row = conn.execute("SELECT attempts, max_attempts FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        return "missing"
    attempts, max_attempts = int(row["attempts"]), int(row["max_attempts"])
    now = utc_now()
    if retryable and attempts < max_attempts:
        conn.execute(
            "UPDATE jobs SET status='queued', run_after=?, last_error=?, locked_by='', lease_expires_at='', updated_at=? "
            "WHERE job_id=?", (_later(backoff_seconds(attempts)), error[:2000], now, job_id),
        )
        return "queued"
    conn.execute(
        "UPDATE jobs SET status='dead', last_error=?, locked_by='', lease_expires_at='', updated_at=?, finished_at=? "
        "WHERE job_id=?", (error[:2000], now, now, job_id),
    )
    return "dead"


def cancel(conn, job_id: str) -> bool:
    cursor = conn.execute(
        "UPDATE jobs SET status='cancelled', updated_at=?, finished_at=? WHERE job_id=? AND status IN ('queued','failed','dead')",
        (utc_now(), utc_now(), job_id),
    )
    return bool(cursor.rowcount)


def retry_dead(conn, job_id: str) -> bool:
    cursor = conn.execute(
        "UPDATE jobs SET status='queued', attempts=0, run_after=?, updated_at=? WHERE job_id=? AND status IN ('dead','cancelled')",
        (utc_now(), utc_now(), job_id),
    )
    return bool(cursor.rowcount)


def recover_expired_leases(conn) -> int:
    cursor = conn.execute(
        "UPDATE jobs SET status='queued', locked_by='', lease_expires_at='', updated_at=?, "
        "last_error='lease expired; worker presumed dead' WHERE status='running' AND lease_expires_at<>'' "
        "AND lease_expires_at<?", (utc_now(), utc_now()),
    )
    return int(cursor.rowcount or 0)


def run_job(conn, job: dict[str, Any]) -> dict[str, Any]:
    handler = handlers().get(job["job_type"])
    if handler is None:
        fail(conn, job["job_id"], f"No handler for {job['job_type']}", retryable=False)
        conn.commit()
        return {"job_id": job["job_id"], "status": "dead"}
    try:
        result = handler(conn, job["payload"], job) or {}
        retry_after = result.get("retry_after_seconds") if isinstance(result, dict) else None
        if retry_after:
            conn.commit()
            defer(conn, job["job_id"], float(retry_after), note=str(result.get("reason", "polling")))
            conn.commit()
            return {"job_id": job["job_id"], "status": "deferred", **result}
        complete(conn, job["job_id"], result)
        conn.commit()
        return {"job_id": job["job_id"], "status": "succeeded", "result": result}
    except Exception as exc:
        conn.rollback()
        state = fail(conn, job["job_id"], f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-1500:]}")
        conn.commit()
        return {"job_id": job["job_id"], "status": state, "error": str(exc)}


def run_pending(conn, *, queues: list[str] | None = None, max_jobs: int = 100, worker_id: str | None = None) -> list[dict]:
    recover_expired_leases(conn)
    conn.commit()
    results = []
    for _ in range(max_jobs):
        job = claim(conn, queues=queues, worker_id=worker_id)
        if not job:
            break
        results.append(run_job(conn, job))
    return results


def stats(conn) -> dict[str, Any]:
    rows = conn.execute("SELECT queue, status, count(*) AS n FROM jobs GROUP BY queue, status").fetchall()
    by_queue: dict[str, dict[str, int]] = {}
    for row in rows:
        by_queue.setdefault(row["queue"], {})[row["status"]] = int(row["n"])
    return {"queues": by_queue}


def list_jobs(conn, *, status: str = "", queue: str = "", limit: int = 100) -> list[dict[str, Any]]:
    clauses, params = [], []
    if status:
        clauses.append("status=?")
        params.append(status)
    if queue:
        clauses.append("queue=?")
        params.append(queue)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(f"SELECT * FROM jobs {where} ORDER BY updated_at DESC LIMIT ?", (*params, int(limit))).fetchall()
    return [{**dict(r), "payload": loads(r["payload_json"], {}), "result": loads(r["result_json"], {})} for r in rows]
