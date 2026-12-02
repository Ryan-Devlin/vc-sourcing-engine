"""Weekly release timing, membership, score ordering, one row per startup, idempotency."""

from datetime import date, datetime, timezone

from intel import entities, jobs, pipeline, weekly


def _pair(conn, monkeypatch, key, when, person_score, company_score, role="founder"):
    monkeypatch.setattr(entities, "utc_now", lambda: when)
    p = entities.upsert_person(conn, full_name=f"Founder {key}")[0]
    c = entities.upsert_company(conn, domain=f"weekly-{key}-synthetic.ai")[0]
    conn.execute("UPDATE people SET quality_score=?,quality_state='scored' WHERE person_id=?", (person_score, p))
    conn.execute("UPDATE companies SET quality_score=?,quality_state='provisional' WHERE company_id=?", (company_score, c))
    rel = entities.link_person_company(conn, person_id=p, company_id=c, relationship_type=role)
    return rel, p, c


def _founder(conn, monkeypatch, company_id, key, when, *, score=None, title="", role="co_founder"):
    monkeypatch.setattr(entities, "utc_now", lambda: when)
    p = entities.upsert_person(conn, full_name=f"Founder {key}")[0]
    if score is not None:
        conn.execute("UPDATE people SET quality_score=?,quality_state='scored' WHERE person_id=?", (score, p))
    entities.link_person_company(conn, person_id=p, company_id=company_id, relationship_type=role, title=title)
    return p


def _publish_all(conn, now):
    published = []
    while (release := weekly.due_release(conn, now)) is not None:
        published.append((release, weekly.publish(conn, release, now=now)["startups"]))
    return published


def test_weekly_list_freezes_scores_and_excludes_current_week_until_monday(intel_conn, monkeypatch):
    conn = intel_conn
    last_week = "2026-11-25T14:00:00Z"
    _, _, low = _pair(conn, monkeypatch, "low", last_week, 50, 30)
    _, founder, high = _pair(conn, monkeypatch, "high", last_week, 96, 80)
    _, _, partial = _pair(conn, monkeypatch, "partial", last_week, 65, None)
    _, _, unscored = _pair(conn, monkeypatch, "missing", last_week, None, None)
    _, _, boundary = _pair(conn, monkeypatch, "boundary", "2026-11-30T05:00:00.000001Z", 90, 90)
    _pair(conn, monkeypatch, "employee", last_week, 100, 100, role="employee")
    release = date(2026, 11, 30)
    now = datetime(2026, 11, 30, 5, 0, 1, tzinfo=timezone.utc)
    assert weekly.read_release(conn)["rows"] == []
    assert weekly.due_release(conn, now) == release
    assert weekly.publish(conn, release, now=now)["startups"] == 4
    assert weekly.due_release(conn, now) is None
    assert weekly.publish(conn, release, now=now)["status"] == "already_published"
    current = weekly.read_release(conn)
    assert [row["company_id"] for row in current["rows"]] == [high, partial, low, unscored]
    assert [row["score"] for row in current["rows"]] == [88, 65, 40, None]
    assert weekly.read_release(conn, limit=1, offset=1)["rows"][0]["company_id"] == partial
    assert (current["rows"][0]["person_id"], current["rows"][0]["full_name"]) == (founder, "Founder high")
    conn.execute("UPDATE people SET quality_score=1 WHERE person_id=?", (founder,))
    nxt = date(2026, 12, 7)
    assert weekly.publish(conn, nxt, now=datetime(2026, 12, 7, 5, tzinfo=timezone.utc))["startups"] == 1
    assert weekly.read_release(conn)["rows"][0]["company_id"] == boundary
    assert weekly.read_release(conn, release)["rows"][0]["score"] == 88
    everything = weekly.read_release(conn, all_weeks=True)
    assert everything["total"] == 5 and everything["rows"][0]["company_id"] == boundary


def test_weekly_pairs_legacy_and_promoted_roles_once(intel_conn, monkeypatch):
    conn = intel_conn
    _, p, promoted = _pair(conn, monkeypatch, "promoted", "2026-11-03T00:00:00Z", 50, 70, role="executive")
    monkeypatch.setattr(entities, "utc_now", lambda: "2026-11-25T00:00:00Z")
    entities.link_person_company(conn, person_id=p, company_id=promoted, relationship_type="co_founder")
    monkeypatch.setattr(entities, "utc_now", lambda: "2026-11-29T03:00:00Z")
    entities.link_person_company(conn, person_id=p, company_id=promoted, relationship_type="founder")
    legacy_rel, _, legacy = _pair(conn, monkeypatch, "legacy", "2026-11-26T13:00:00Z", 80, 80)
    conn.execute("DELETE FROM weekly_deal_flow_pairs WHERE rel_id=?", (legacy_rel,))
    release = date(2026, 11, 30)
    assert weekly.publish(conn, release, now=datetime(2026, 12, 2, 12, tzinfo=timezone.utc))["startups"] == 2
    rows = {row["company_id"]: row for row in weekly.read_release(conn)["rows"]}
    assert rows[promoted]["paired_at"] == "2026-11-25T00:00:00Z"
    assert rows[legacy]["paired_at"] == "2026-11-26T13:00:00Z"


def test_one_row_per_startup_shows_its_strongest_founder(intel_conn, monkeypatch):
    conn = intel_conn
    week = "2026-11-25T14:00:00Z"
    monkeypatch.setattr(entities, "utc_now", lambda: week)
    team = entities.upsert_company(conn, domain="weekly-team-synthetic.ai")[0]
    unscored = entities.upsert_company(conn, domain="weekly-unscored-synthetic.ai")[0]
    _founder(conn, monkeypatch, team, "ceo", week, score=60, title="CEO", role="founder")
    cracked = _founder(conn, monkeypatch, team, "cracked", week, score=92, title="CTO")
    ceo = _founder(conn, monkeypatch, unscored, "unscored-ceo", week, title="Co-founder & CEO")
    _founder(conn, monkeypatch, unscored, "unscored-founder", week, role="founder")
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    assert _publish_all(conn, now) == [(date(2026, 11, 30), 2)]
    rows = {row["company_id"]: row for row in weekly.read_release(conn)["rows"]}
    assert (rows[team]["person_id"], rows[team]["founders"], rows[team]["title"]) == (cracked, 2, "CTO")
    assert rows[team]["founder_score"] == 92
    # Nobody scored: the CEO represents the startup.
    assert rows[unscored]["person_id"] == ceo

    # A co-founder found the next week joins the existing row; the startup is not listed again.
    _founder(conn, monkeypatch, team, "late", "2026-12-03T14:00:00Z", score=99)
    assert _publish_all(conn, datetime(2026, 12, 9, 12, tzinfo=timezone.utc)) == [(date(2026, 12, 7), 0)]
    everything = weekly.read_release(conn, all_weeks=True)
    assert everything["total"] == 2
    assert [row["person_id"] for row in everything["rows"] if row["company_id"] == team] == [cracked]
    pending = conn.execute("SELECT COUNT(*) AS n FROM weekly_deal_flow_pairs WHERE release_date=''").fetchone()["n"]
    assert pending == 0


def test_weekly_schedule_uses_eastern_monday_even_after_dst(intel_conn, monkeypatch):
    conn = intel_conn
    before = datetime(2026, 3, 9, 3, 59, 59, tzinfo=timezone.utc)
    after = datetime(2026, 3, 9, 4, 0, 0, tzinfo=timezone.utc)
    assert weekly.due_release(conn, before) == date(2026, 3, 2)
    release = weekly.due_release(conn, after)
    assert release == date(2026, 3, 9)
    monkeypatch.setattr(weekly, "due_release", lambda c: release)
    pipeline.tick(conn)
    pipeline.tick(conn)
    [job] = [job for job in jobs.list_jobs(conn) if job["job_type"] == "publish_weekly_deal_flow"]
    assert job["payload"] == {"release_date": release.isoformat()}
    weekly.publish(conn, release, now=after)
    row = conn.execute("SELECT starts_at,ends_at FROM weekly_deal_flow_weeks").fetchone()
    assert dict(row) == {"starts_at": "2026-03-02T05:00:00.000000Z", "ends_at": "2026-03-09T04:00:00.000000Z"}


def test_dead_weekly_job_is_retried_on_a_later_tick(intel_conn, monkeypatch):
    conn = intel_conn
    release = date(2026, 11, 30)
    monkeypatch.setattr(weekly, "due_release", lambda c: release)
    pipeline.tick(conn)
    [job] = [j for j in jobs.list_jobs(conn) if j["job_type"] == "publish_weekly_deal_flow"]
    jobs.fail(conn, job["job_id"], "synthetic outage", retryable=False)
    pipeline.tick(conn)
    waiting = [j for j in jobs.list_jobs(conn) if j["job_type"] == "publish_weekly_deal_flow" and j["status"] == "queued"]
    assert len(waiting) == 1 and waiting[0]["job_id"] != job["job_id"]
    assert waiting[0]["payload"] == {"release_date": release.isoformat()}


def test_first_release_starts_at_the_oldest_waiting_pair(intel_conn, monkeypatch):
    conn = intel_conn
    _, _, early = _pair(conn, monkeypatch, "early", "2026-11-04T15:00:00Z", 70, 70)
    _, _, late = _pair(conn, monkeypatch, "late", "2026-11-25T15:00:00Z", 80, 80)
    now = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    assert _publish_all(conn, now) == [(date(2026, 11, 9), 1), (date(2026, 11, 16), 0), (date(2026, 11, 23), 0),
                                       (date(2026, 11, 30), 1)]
    everything = weekly.read_release(conn, all_weeks=True)
    assert everything["total"] == 2 and {row["company_id"] for row in everything["rows"]} == {early, late}
    pending = conn.execute("SELECT COUNT(*) AS n FROM weekly_deal_flow_pairs WHERE release_date=''").fetchone()["n"]
    assert pending == 0
