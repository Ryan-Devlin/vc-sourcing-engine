"""Storage hygiene: retention for operational data, a storage report, and a
duplicate review list.

What is kept forever (it is the product): companies, people, relationships,
identifiers, signals, score runs, evaluations, mandates and their versions.

What is pruned (operational exhaust with no value after its window):
- finished jobs (14 days), dead-lettered jobs (90 days);
- provider run logs older than 30 days (the latest per provider is kept);
- provider usage older than ~13 months (budgets are monthly);
- failed LLM calls after 30 days (valid ones are the cache and stay).

Website snapshots and domain events are bounded at write time (two
snapshots per URL; one event row per domain/event/source), so they need no
pruning here.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import is_postgres, schema_name
from .util import loads

RETENTION_DAYS = {
    "finished_jobs": int(os.getenv("INTEL_RETAIN_FINISHED_JOBS_DAYS", "14")),
    "dead_jobs": int(os.getenv("INTEL_RETAIN_DEAD_JOBS_DAYS", "90")),
    "provider_runs": int(os.getenv("INTEL_RETAIN_PROVIDER_RUNS_DAYS", "30")),
    "provider_usage": int(os.getenv("INTEL_RETAIN_PROVIDER_USAGE_DAYS", "400")),
    "failed_llm_calls": int(os.getenv("INTEL_RETAIN_FAILED_LLM_DAYS", "30")),
}


def _cutoff(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat().replace("+00:00", "Z")


def prune(conn) -> dict[str, int]:
    deleted: dict[str, int] = {}

    def run(key: str, sql: str, params: tuple) -> None:
        cursor = conn.execute(sql, params)
        deleted[key] = max(0, int(cursor.rowcount or 0))

    run("finished_jobs", "DELETE FROM jobs WHERE status IN ('succeeded','cancelled') AND updated_at<?",
        (_cutoff(RETENTION_DAYS["finished_jobs"]),))
    run("dead_jobs", "DELETE FROM jobs WHERE status='dead' AND updated_at<?", (_cutoff(RETENTION_DAYS["dead_jobs"]),))
    run("provider_runs",
        "DELETE FROM provider_runs WHERE started_at<? AND started_at<(SELECT MAX(p2.started_at) FROM provider_runs p2 "
        "WHERE p2.provider=provider_runs.provider)", (_cutoff(RETENTION_DAYS["provider_runs"]),))
    run("provider_usage", "DELETE FROM provider_usage WHERE occurred_at<?", (_cutoff(RETENTION_DAYS["provider_usage"]),))
    run("failed_llm_calls", "DELETE FROM llm_calls WHERE valid=0 AND created_at<?",
        (_cutoff(RETENTION_DAYS["failed_llm_calls"]),))
    conn.commit()
    return deleted


def storage_report(conn) -> dict[str, Any]:
    tables = [r["name"] for r in conn.execute(
        "SELECT tablename AS name FROM pg_tables WHERE schemaname=? ORDER BY tablename", (schema_name(),)
    ).fetchall()] if is_postgres(conn) else [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
    rows = []
    for table in tables:
        count = int(conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"])
        size = None
        if is_postgres(conn):
            size = int(conn.execute("SELECT pg_total_relation_size(?::regclass) AS b",
                                    (f"{schema_name()}.{table}",)).fetchone()["b"])
        rows.append({"table": table, "rows": count, "bytes": size})
    total_bytes = None
    if is_postgres(conn):
        total_bytes = sum(r["bytes"] or 0 for r in rows)
    else:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        total_bytes = int(page) * int(pages)
    rows.sort(key=lambda r: (-(r["bytes"] or 0), -r["rows"]))
    return {"tables": rows, "total_bytes": total_bytes, "retention_days": RETENTION_DAYS,
            "bounded_at_write": {"website_snapshots_per_url": 2, "domain_events": "one row per domain, event and source",
                                 "score_inputs": "content-addressed (shared by identical runs)"}}


def duplicate_candidates(conn, limit: int = 100) -> dict[str, Any]:
    """Records that *might* be the same entity. For review, never auto-merged:
    a shared name alone is not evidence of identity."""
    people = []
    for row in conn.execute(
        "SELECT normalized_name, count(*) AS n FROM people WHERE status='active' AND normalized_name<>'' "
        "GROUP BY normalized_name HAVING count(*)>1 ORDER BY count(*) DESC LIMIT ?", (int(limit),)
    ).fetchall():
        members = []
        for p in conn.execute(
            "SELECT person_id, full_name, headline, linkedin_url, created_at FROM people WHERE status='active' "
            "AND normalized_name=?", (row["normalized_name"],)).fetchall():
            companies = [r["primary_domain"] for r in conn.execute(
                "SELECT c.primary_domain FROM company_people cp JOIN companies c ON c.company_id=cp.company_id "
                "WHERE cp.person_id=?", (p["person_id"],)).fetchall()]
            schemes = sorted({r["scheme"] for r in conn.execute(
                "SELECT scheme FROM person_identifiers WHERE person_id=?", (p["person_id"],)).fetchall()})
            members.append({**dict(p), "companies": companies, "identifier_schemes": schemes})
        strong = [m for m in members if m["linkedin_url"]]
        people.append({
            "normalized_name": row["normalized_name"], "count": int(row["n"]), "members": members,
            # Two different LinkedIn profiles prove two people; that is not a duplicate.
            "likely_distinct": len({m["linkedin_url"] for m in strong}) > 1,
        })
    companies = []
    for row in conn.execute(
        "SELECT LOWER(name) AS key, count(*) AS n FROM companies WHERE status='active' AND name<>'' "
        "GROUP BY LOWER(name) HAVING count(*)>1 ORDER BY count(*) DESC LIMIT ?", (int(limit),)
    ).fetchall():
        members = [dict(c) for c in conn.execute(
            "SELECT company_id, name, primary_domain, created_at FROM companies WHERE status='active' AND LOWER(name)=?",
            (row["key"],)).fetchall()]
        companies.append({"name": members[0]["name"], "count": int(row["n"]), "members": members})
    return {"people": [p for p in people if not p["likely_distinct"]], "companies": companies,
            "note": "Review and merge from the entity pages; nothing here is merged automatically."}
