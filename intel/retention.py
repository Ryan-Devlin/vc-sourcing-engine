"""Keep what people reviewed; delete the rest once it has had its chance.

The data worth keeping is human judgement. A company or founder that someone
in a workspace evaluated, commented on, saved to a collection, contacted or
labelled with an outcome is kept indefinitely, together with the companies and
founders it is linked to. Deleting someone's written review is the one mistake
here that cannot be undone, so anything a person touched counts.

Everything else exists to be screened and reviewed, and is deleted:

- ``DISQUALIFIED_DAYS`` (14) after it is disqualified, i.e. taken off every
  list early because its website has never loaded; and
- ``UNREVIEWED_DAYS`` (90) after it was first found, if nobody has reviewed it.

A deleted company's domains go on ``pruned_domains`` so automatic sources do
not re-create, re-crawl or re-enrich it for ``PRUNED_DOMAIN_DAYS`` (365). A
manual add, or a new funding filing, brings the domain back.

People are deleted with their company only when nothing kept links to them.
People found on their own (academic and talent monitoring) have no company and
are left alone.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from .entities import audit
from .util import as_bool, parse_time, utc_now

UNREVIEWED_DAYS = int(os.getenv("INTEL_RETAIN_UNREVIEWED_DAYS", "90"))
DISQUALIFIED_DAYS = int(os.getenv("INTEL_RETAIN_DISQUALIFIED_DAYS", "14"))
PRUNED_DOMAIN_DAYS = int(os.getenv("INTEL_PRUNED_DOMAIN_DAYS", "365"))
BATCH = int(os.getenv("INTEL_RETENTION_BATCH", "500"))


def enabled() -> bool:
    return as_bool(os.getenv("INTEL_DELETE_UNREVIEWED", "true"))


def _cutoff(days: int, now: datetime | None = None) -> str:
    moment = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


# ------------------------------------------------------------ what is kept

def _touched(conn, entity_type: str) -> set[str]:
    """Entities a person in any workspace reviewed, noted, saved, contacted or labelled."""
    ids: set[str] = set()
    for sql in (
        "SELECT entity_id AS id FROM investor_evaluations WHERE entity_type=?",
        "SELECT entity_id AS id FROM comments WHERE entity_type=? AND deleted=0",
        "SELECT entity_id AS id FROM collection_items WHERE entity_type=?",
        "SELECT entity_id AS id FROM outcome_labels WHERE entity_type=?",
        "SELECT entity_id AS id FROM outreach_records WHERE entity_type=?",
    ):
        ids.update(r["id"] for r in conn.execute(sql, (entity_type,)).fetchall())
    column = "company_id" if entity_type == "company" else "person_id"
    ids.update(r["id"] for r in conn.execute(
        f"SELECT {column} AS id FROM outreach_records WHERE {column}<>''").fetchall())
    return ids


def kept(conn) -> tuple[set[str], set[str]]:
    """(company ids, person ids) that retention never deletes."""
    companies, people = _touched(conn, "company"), _touched(conn, "person")
    for chunk in _chunks(sorted(people)):
        marks = ",".join("?" * len(chunk))
        companies.update(r["company_id"] for r in conn.execute(
            f"SELECT company_id FROM company_people WHERE person_id IN ({marks})", tuple(chunk)).fetchall())
    for chunk in _chunks(sorted(companies)):
        marks = ",".join("?" * len(chunk))
        people.update(r["person_id"] for r in conn.execute(
            f"SELECT person_id FROM company_people WHERE company_id IN ({marks})", tuple(chunk)).fetchall())
    return companies, people


def _touched_one(conn, entity_type: str, entity_id: str) -> bool:
    column = "company_id" if entity_type == "company" else "person_id"
    for sql in (
        "SELECT 1 FROM investor_evaluations WHERE entity_type=? AND entity_id=? LIMIT 1",
        "SELECT 1 FROM comments WHERE entity_type=? AND entity_id=? AND deleted=0 LIMIT 1",
        "SELECT 1 FROM collection_items WHERE entity_type=? AND entity_id=? LIMIT 1",
        "SELECT 1 FROM outcome_labels WHERE entity_type=? AND entity_id=? LIMIT 1",
        "SELECT 1 FROM outreach_records WHERE entity_type=? AND entity_id=? LIMIT 1",
    ):
        if conn.execute(sql, (entity_type, entity_id)).fetchone():
            return True
    return bool(conn.execute(f"SELECT 1 FROM outreach_records WHERE {column}=? LIMIT 1", (entity_id,)).fetchone())


def is_kept(conn, entity_type: str, entity_id: str) -> bool:
    """Same rule as ``kept`` for one entity, without loading every kept id."""
    if _touched_one(conn, entity_type, entity_id):
        return True
    if entity_type == "company":
        linked = _ids(conn, "SELECT person_id FROM company_people WHERE company_id=?", (entity_id,))
        return any(_touched_one(conn, "person", person_id) for person_id in linked)
    linked = _ids(conn, "SELECT company_id FROM company_people WHERE person_id=?", (entity_id,))
    return any(_touched_one(conn, "company", company_id) for company_id in linked)


def schedule(conn, company: dict[str, Any]) -> dict[str, Any]:
    """What retention will do with one company, for its profile page."""
    if is_kept(conn, "company", company["company_id"]):
        return {"kept": True, "deletes_at": ""}
    if company.get("status") == "disqualified" and company.get("disqualified_at"):
        base, days = company["disqualified_at"], DISQUALIFIED_DAYS
    else:
        base, days = company.get("created_at") or utc_now(), UNREVIEWED_DAYS
    deletes_at = (parse_time(base) or datetime.now(timezone.utc)) + timedelta(days=days)
    return {"kept": False, "enabled": enabled(),
            "deletes_at": deletes_at.isoformat(timespec="seconds").replace("+00:00", "Z")}


def _chunks(items: list[str], size: int = 500):
    for start in range(0, len(items), size):
        yield items[start:start + size]


# ------------------------------------------------------- early disqualification

def disqualify(conn, company_id: str, reason: str, *, actor: str = "system") -> bool:
    """Take a company off every list now. Never overrides a person's review."""
    if is_kept(conn, "company", company_id):
        return False
    now = utc_now()
    cursor = conn.execute(
        "UPDATE companies SET status='disqualified', disqualified_reason=?, disqualified_at=?, updated_at=? "
        "WHERE company_id=? AND status='active'", (reason, now, now, company_id))
    if cursor.rowcount:
        audit(conn, "company_disqualified", entity_type="company", entity_id=company_id, actor=actor,
              after={"reason": reason})
    return bool(cursor.rowcount)


def reinstate(conn, company_id: str, *, actor: str) -> bool:
    now = utc_now()
    cursor = conn.execute(
        "UPDATE companies SET status='active', disqualified_reason='', disqualified_at='', updated_at=? "
        "WHERE company_id=? AND status='disqualified'", (now, company_id))
    if cursor.rowcount:
        audit(conn, "company_reinstated", entity_type="company", entity_id=company_id, actor=actor)
    return bool(cursor.rowcount)


def check_website(conn, company_id: str) -> str:
    """Disqualify a company whose website has never loaded in two attempts.

    Failed crawls are retried on the normal refresh cycle, so two failures are
    weeks apart; one network blip cannot disqualify anyone. A site that only
    blocks crawlers (robots.txt) exists, so it does not count as a failure.
    """
    ever_loaded = conn.execute(
        "SELECT 1 FROM website_crawls WHERE company_id=? AND status NOT IN ('failed','running','queued') LIMIT 1",
        (company_id,)).fetchone()
    if ever_loaded:
        return ""
    latest = conn.execute(
        "SELECT status, error FROM website_crawls WHERE company_id=? ORDER BY created_at DESC LIMIT 2",
        (company_id,)).fetchall()
    if len(latest) == 2 and all(r["status"] == "failed" and r["error"] != "robots_disallowed" for r in latest):
        return "website_unreachable" if disqualify(conn, company_id, "website_unreachable") else ""
    return ""


# ------------------------------------------------------------- pruned domains

def domain_pruned(conn, domain: str) -> bool:
    if not domain:
        return False
    row = conn.execute("SELECT pruned_at FROM pruned_domains WHERE domain=?", (domain,)).fetchone()
    return bool(row) and row["pruned_at"] >= _cutoff(PRUNED_DOMAIN_DAYS)


def forget_pruned_domain(conn, domain: str) -> None:
    conn.execute("DELETE FROM pruned_domains WHERE domain=?", (domain,))


# ------------------------------------------------------------------ deletion

def due(conn, *, now: datetime | None = None, limit: int = BATCH) -> list[dict[str, Any]]:
    """Companies retention would delete now, oldest first."""
    keep_companies, _ = kept(conn)
    rows = conn.execute(
        "SELECT company_id, primary_domain, status, disqualified_reason, created_at FROM companies "
        "WHERE (status='disqualified' AND disqualified_at<>'' AND disqualified_at<?) "
        "OR (status='active' AND created_at<?) ORDER BY created_at, company_id LIMIT ?",
        (_cutoff(DISQUALIFIED_DAYS, now), _cutoff(UNREVIEWED_DAYS, now), int(limit) + len(keep_companies)),
    ).fetchall()
    return [dict(r) for r in rows if r["company_id"] not in keep_companies][:limit]


def prune(conn, *, now: datetime | None = None, limit: int = BATCH) -> dict[str, Any]:
    if not enabled():
        return {"enabled": False, "companies": 0, "people": 0}
    keep_companies, keep_people = kept(conn)
    totals = {"enabled": True, "companies": 0, "people": 0, "disqualified": 0, "unreviewed": 0}
    for company in due(conn, now=now, limit=limit):
        reason = company["disqualified_reason"] or "unreviewed"
        totals["people"] += purge_company(conn, company["company_id"], reason=reason, keep_people=keep_people)
        totals["companies"] += 1
        totals["disqualified" if company["status"] == "disqualified" else "unreviewed"] += 1
    if totals["companies"]:
        conn.execute("DELETE FROM pruned_domains WHERE pruned_at<?", (_cutoff(PRUNED_DOMAIN_DAYS, now),))
    conn.commit()
    return totals


def _ids(conn, sql: str, params: tuple) -> list[str]:
    """First column of each row (SQLite rows and Postgres dict rows alike)."""
    return [next(iter(dict(r).values())) for r in conn.execute(sql, params).fetchall()]


def _delete_in(conn, table: str, column: str, values: list[str]) -> None:
    for chunk in _chunks(values):
        conn.execute(f"DELETE FROM {table} WHERE {column} IN ({','.join('?' * len(chunk))})", tuple(chunk))


def _delete_entity_rows(conn, entity_type: str, entity_ids: list[str]) -> None:
    """Rows any entity owns: signals, score runs, mandate results, observations, audit, jobs."""
    for chunk in _chunks(entity_ids):
        marks = ",".join("?" * len(chunk))
        params = (entity_type, *chunk)
        signal_ids = _ids(conn, f"SELECT signal_id FROM signals WHERE entity_type=? AND entity_id IN ({marks})", params)
        _delete_in(conn, "signal_evidence", "signal_id", signal_ids)
        _delete_in(conn, "signals", "signal_id", signal_ids)
        runs = conn.execute(
            f"SELECT run_id, inputs_hash FROM score_runs WHERE entity_type=? AND entity_id IN ({marks})", params).fetchall()
        _delete_in(conn, "score_contributions", "run_id", [r["run_id"] for r in runs])
        _delete_in(conn, "score_runs", "run_id", [r["run_id"] for r in runs])
        # Score inputs are content-addressed and shared between identical runs.
        for inputs_hash in {r["inputs_hash"] for r in runs if r["inputs_hash"]}:
            if not conn.execute("SELECT 1 FROM score_runs WHERE inputs_hash=? LIMIT 1", (inputs_hash,)).fetchone():
                conn.execute("DELETE FROM score_inputs WHERE inputs_hash=?", (inputs_hash,))
        for table in ("mandate_evaluations", "discovery_observations", "audit_log"):
            conn.execute(f"DELETE FROM {table} WHERE entity_type=? AND entity_id IN ({marks})", params)
        conn.execute(f"DELETE FROM entity_merges WHERE entity_type=? AND (survivor_id IN ({marks}) "
                     f"OR merged_id IN ({marks}))", (entity_type, *chunk, *chunk))
    for entity_id in entity_ids:
        # Only waiting work: finished jobs age out on their own, and a running
        # one skips entities that are no longer active. Ids are random and
        # unique, so a payload mentioning one is about it.
        conn.execute("DELETE FROM jobs WHERE status='queued' AND payload_json LIKE ?", (f"%{entity_id}%",))


def purge_company(conn, company_id: str, *, reason: str, keep_people: set[str] | None = None) -> int:
    """Delete one company and everything only it owns. Returns people deleted."""
    company = conn.execute("SELECT company_id, primary_domain FROM companies WHERE company_id=?", (company_id,)).fetchone()
    if not company:
        return 0
    if keep_people is None:
        keep_people = kept(conn)[1]
    # Merged duplicates of this company go with it.
    ids = [company_id, *_ids(conn, "SELECT company_id FROM companies WHERE merged_into=?", (company_id,))]
    domains = sorted({company["primary_domain"], *(d for cid in ids for d in _ids(
        conn, "SELECT domain FROM domains WHERE company_id=?", (cid,)))} - {""})
    people = sorted({p for cid in ids for p in _ids(
        conn, "SELECT person_id FROM company_people WHERE company_id=?", (cid,))})
    rels = [r for cid in ids for r in _ids(conn, "SELECT rel_id FROM company_people WHERE company_id=?", (cid,))]
    _delete_in(conn, "weekly_deal_flow_pairs", "rel_id", rels)
    _delete_in(conn, "weekly_deal_flow_startups", "company_id", ids)
    _delete_entity_rows(conn, "company", ids)
    for table in ("company_people", "company_identifiers", "funding_events", "company_snapshots", "website_snapshots",
                  "person_extractions", "website_crawls"):
        _delete_in(conn, table, "company_id", ids)
    _delete_in(conn, "domain_events", "domain", domains)
    _delete_in(conn, "discovery_observations", "domain", domains)
    _delete_in(conn, "domains", "domain", domains)
    _delete_in(conn, "companies", "company_id", ids)
    now = utc_now()
    for domain in domains:
        conn.execute("INSERT INTO pruned_domains(domain,reason,pruned_at) VALUES (?,?,?) "
                     "ON CONFLICT(domain) DO UPDATE SET reason=excluded.reason, pruned_at=excluded.pruned_at",
                     (domain, reason, now))
    audit(conn, "company_pruned", entity_type="pruned_domain", entity_id=company["primary_domain"] or company_id,
          after={"reason": reason, "domains": domains})
    orphans = [p for p in people if p not in keep_people and not conn.execute(
        "SELECT 1 FROM company_people WHERE person_id=? LIMIT 1", (p,)).fetchone()]
    for person_id in orphans:
        purge_person(conn, person_id)
    return len(orphans)


def purge_person(conn, person_id: str) -> None:
    ids = [person_id, *_ids(conn, "SELECT person_id FROM people WHERE merged_into=?", (person_id,))]
    _delete_entity_rows(conn, "person", ids)
    for table in ("person_identifiers", "employment_history", "education_history", "publications", "achievements",
                  "person_enrichment", "person_snapshots", "career_events", "person_extractions", "company_people"):
        _delete_in(conn, table, "person_id", ids)
    _delete_in(conn, "people", "person_id", ids)
