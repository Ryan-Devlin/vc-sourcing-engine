"""Publish a score-sorted weekly list of new startups from evidence already in the intel store.

Each startup appears once, ever: in the release for the week its first
founder was identified. It is shown with one founder, the highest-scoring
one ("most cracked"); when nobody is scored yet, the CEO, then a founder
over a co-founder. Co-founders found in later weeks join the startup's
existing row instead of re-listing it.
"""

import re
from datetime import date, datetime, timedelta, timezone

from .util import EASTERN, eastern_midnight, parse_time

WEEK = timedelta(days=7)
_CEO = re.compile(r"\b(?:ceo|chief executive)\b", re.I)
_SCORED = ("scored", "provisional")


def _monday(now: datetime) -> date:
    local_day = now.astimezone(EASTERN).date()
    return local_day - timedelta(days=local_day.weekday())


def due_release(conn, now: datetime | None = None) -> date | None:
    latest_monday = _monday(now or datetime.now(timezone.utc))
    last = conn.execute("SELECT MAX(release_date) AS date FROM weekly_deal_flow_weeks").fetchone()["date"]
    if last:
        next_release = date.fromisoformat(last) + WEEK
        return next_release if next_release <= latest_monday else None
    # First release: start from the week of the oldest waiting pair, so pairs
    # found before the worker first ran are published in their own week rather
    # than left pending forever. Later weeks follow one per tick.
    oldest = conn.execute(
        "SELECT MIN(paired_at) AS paired_at FROM weekly_deal_flow_pairs WHERE release_date=''"
    ).fetchone()["paired_at"]
    first_week = parse_time(oldest) if oldest else None
    if first_week is not None:
        return min(_monday(first_week) + WEEK, latest_monday)
    return latest_monday


def record_pair(conn, rel_id: str, paired_at: str) -> None:
    conn.execute(
        "INSERT INTO weekly_deal_flow_pairs(rel_id,paired_at) VALUES (?,?) ON CONFLICT(rel_id) DO NOTHING",
        (rel_id, paired_at),
    )


def publish(conn, release_date: date, *, now: datetime | None = None) -> dict:
    """Freeze a completed week and its scores in the caller's transaction."""
    now = now or datetime.now(timezone.utc)
    if release_date.weekday() != 0 or release_date > _monday(now):
        raise ValueError("Weekly deal flow releases must be on a reached Monday")
    starts_at = eastern_midnight(release_date - WEEK)
    ends_at = eastern_midnight(release_date)
    release = release_date.isoformat()
    claimed = conn.execute(
        "INSERT INTO weekly_deal_flow_weeks(release_date,starts_at,ends_at,published_at) VALUES (?,?,?,?) "
        "ON CONFLICT(release_date) DO NOTHING",
        (release, starts_at, ends_at, now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")),
    ).rowcount
    if not claimed:
        return {"release_date": release, "status": "already_published"}

    # Existing relationships predate the pairing clock. Seed just this
    # cohort, keeping any explicit founder-promotion time already recorded.
    conn.execute(
        "INSERT INTO weekly_deal_flow_pairs(rel_id,paired_at) SELECT rel_id,created_at FROM company_people "
        "WHERE relationship_type IN ('founder','co_founder') AND is_current=1 AND created_at>=? AND created_at<? "
        "ON CONFLICT(rel_id) DO NOTHING",
        (starts_at, ends_at),
    )
    first_start = conn.execute("SELECT MIN(starts_at) AS start FROM weekly_deal_flow_weeks").fetchone()["start"]
    ready = conn.execute(
        "SELECT w.rel_id, w.paired_at, cp.company_id FROM weekly_deal_flow_pairs w "
        "JOIN company_people cp ON cp.rel_id=w.rel_id "
        "JOIN people p ON p.person_id=cp.person_id AND p.status='active' "
        "JOIN companies c ON c.company_id=cp.company_id AND c.status='active' "
        "WHERE w.release_date='' AND w.paired_at>=? AND w.paired_at<? AND cp.is_current=1 "
        "AND cp.relationship_type IN ('founder','co_founder') ORDER BY w.paired_at, w.rel_id",
        (first_start, ends_at),
    ).fetchall()
    first_paired: dict[str, str] = {}
    for row in ready:
        first_paired.setdefault(row["company_id"], row["paired_at"])
    for company_id, paired_at in first_paired.items():
        _add_startup(conn, company_id, release, paired_at)
    # Every consumed pair is marked, including co-founders of a startup that
    # an earlier week already listed, so nothing is left pending or re-listed.
    for row in ready:
        conn.execute("UPDATE weekly_deal_flow_pairs SET release_date=? WHERE rel_id=? AND release_date=''",
                     (release, row["rel_id"]))
    count = conn.execute(
        "SELECT COUNT(*) AS n FROM weekly_deal_flow_startups WHERE release_date=?", (release,),
    ).fetchone()["n"]
    return {"release_date": release, "status": "published", "startups": int(count)}


def _founder_order(row) -> tuple:
    """Sort key, best first: scored, highest score, CEO, founder, earliest link."""
    scored = row["quality_state"] in _SCORED and row["quality_score"] is not None
    return (
        not scored,
        -float(row["quality_score"]) if scored else 0.0,
        not _CEO.search(row["title"] or ""),
        row["relationship_type"] != "founder",
        row["created_at"],
        row["person_id"],
    )


def representative_founder(conn, company_id: str) -> tuple[dict | None, int]:
    """The founder shown for a startup, and how many current founders it has."""
    rows = conn.execute(
        "SELECT cp.person_id, cp.title, cp.relationship_type, cp.created_at, p.quality_score, p.quality_state "
        "FROM company_people cp JOIN people p ON p.person_id=cp.person_id AND p.status='active' "
        "WHERE cp.company_id=? AND cp.is_current=1 AND cp.relationship_type IN ('founder','co_founder')",
        (company_id,),
    ).fetchall()
    if not rows:
        return None, 0
    return dict(min(rows, key=_founder_order)), len(rows)


def _add_startup(conn, company_id: str, release: str, paired_at: str) -> None:
    founder, founders = representative_founder(conn, company_id)
    company = conn.execute("SELECT quality_score, quality_state FROM companies WHERE company_id=?",
                           (company_id,)).fetchone()
    founder_score = (founder["quality_score"] if founder and founder["quality_state"] in _SCORED else None)
    company_score = (company["quality_score"] if company and company["quality_state"] in _SCORED else None)
    available = [float(v) for v in (founder_score, company_score) if v is not None]
    score = sum(available) / len(available) if available else None
    conn.execute(
        "INSERT INTO weekly_deal_flow_startups(company_id,release_date,person_id,founders,paired_at,score,founder_score,"
        "company_score) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(company_id) DO NOTHING",
        (company_id, release, founder["person_id"] if founder else "", max(founders, 1), paired_at, score,
         founder_score, company_score),
    )


def read_release(conn, release_date: date | None = None, *, all_weeks: bool = False, limit: int = 50, offset: int = 0) -> dict:
    weeks = [dict(row) for row in conn.execute(
        "SELECT release_date, published_at FROM weekly_deal_flow_weeks ORDER BY release_date DESC"
    )]
    selected = weeks[0] if weeks else None
    if release_date is not None:
        selected = next((week for week in weeks if week["release_date"] == release_date.isoformat()), None)
        if selected is None:
            raise LookupError("Weekly release not found")
    if not selected:
        return {"weeks": weeks, "release": None, "total": 0, "rows": []}

    where, params = ("s.release_date<>''", ()) if all_weeks else ("s.release_date=?", (selected["release_date"],))
    # A startup later merged into another drops out: the surviving record is
    # the one that represents it, so one real startup is never listed twice.
    active = "JOIN companies c ON c.company_id=s.company_id AND c.status='active' "
    total = conn.execute(f"SELECT COUNT(*) AS n FROM weekly_deal_flow_startups s {active}WHERE {where}",
                         params).fetchone()["n"]
    rows = conn.execute(
        "SELECT s.company_id, s.founders, s.paired_at, s.release_date, s.score, s.founder_score, s.company_score, "
        "c.name AS company_name, c.primary_domain, COALESCE(sp.person_id, s.person_id) AS person_id, "
        "COALESCE(sp.full_name, '') AS full_name, COALESCE(cp.title, '') AS title, "
        "COALESCE(cp.relationship_type, 'founder') AS relationship_type "
        f"FROM weekly_deal_flow_startups s {active}"
        # The shown founder, followed through a merge to the surviving person.
        "LEFT JOIN people p ON p.person_id=s.person_id "
        "LEFT JOIN people sp ON sp.person_id=COALESCE(NULLIF(p.merged_into,''), s.person_id) "
        "LEFT JOIN company_people cp ON cp.company_id=s.company_id AND cp.person_id=sp.person_id "
        f"WHERE {where} ORDER BY CASE WHEN s.score IS NULL THEN 1 ELSE 0 END, s.score DESC, s.paired_at DESC, "
        "s.company_id LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    return {"weeks": weeks, "release": selected, "total": int(total), "rows": [dict(row) for row in rows]}
