"""RDAP and CZDS usage, and storage efficiency: nothing duplicated, nothing
bulky or stale kept without a reason."""

from __future__ import annotations

import gzip
import io
import json
import sqlite3
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from intel import (discovery, entities, jobs, maintenance, mandates, rdap, scoring, signals, website, workspaces,
                   zone_bridge)
from intel.discovery import Observation
from intel_synthetic import FakeFetcher, PAGES, days_ago

BOOTSTRAP = {"services": [
    [["com", "net"], ["https://rdap.registry-a.example/com/v1/"]],
    [["ai", "io"], ["http://insecure.example/", "https://rdap.registry-b.example/"]],
]}


def _rdap_payload(domain, registered="2026-10-01T00:00:00Z", expires="2027-10-01T00:00:00Z"):
    return {"objectClassName": "domain", "ldhName": domain, "status": ["active"],
            "events": [{"eventAction": "registration", "eventDate": registered},
                       {"eventAction": "expiration", "eventDate": expires}],
            "entities": [{"roles": ["registrar"], "vcardArray": ["vcard", [["fn", {}, "text", "Synthetic Registrar LLC"]]]}]}


class FakeRDAP:
    """Stands in for urllib's opener: IANA bootstrap plus registry answers."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.urls: list[str] = []

    def __call__(self, request, timeout=0):
        url = request.full_url
        self.urls.append(url)
        if url == rdap.BOOTSTRAP_URL:
            return _Resp(BOOTSTRAP)
        domain = url.rsplit("/domain/", 1)[-1]
        answer = self.answers.get(domain, 404)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "status", {}, None)
        return _Resp(answer)


class _Resp(io.BytesIO):
    def __init__(self, body):
        super().__init__(json.dumps(body).encode())

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def no_throttle(monkeypatch):
    monkeypatch.setenv("INTEL_RDAP_MIN_INTERVAL_SECONDS", "0")
    monkeypatch.setattr("intel.providers.legacy.rdap_observations", lambda domains: [])


def _company(conn, domain):
    return entities.upsert_company(conn, domain=domain)[0]


# --------------------------------------------------------------------- RDAP

def test_bootstrap_covers_every_tld_and_prefers_https(intel_conn):
    services = rdap.bootstrap(intel_conn, opener=FakeRDAP())
    assert services["ai"] == "https://rdap.registry-b.example/" and services["net"].startswith("https://")
    # Cached: a second call does not refetch.
    opener = FakeRDAP()
    rdap.bootstrap(intel_conn, opener=opener)
    assert opener.urls == []


def test_rdap_records_structured_fields_once_and_rechecks_only_at_expiry(intel_conn, no_throttle):
    _company(intel_conn, "vexlor.ai")
    opener = FakeRDAP({"vexlor.ai": _rdap_payload("vexlor.ai")})
    result = rdap.run_batch(intel_conn, opener=opener)
    assert result["registered"] == 1
    row = intel_conn.execute("SELECT * FROM domains WHERE domain='vexlor.ai'").fetchone()
    assert row["registered_at"] == "2026-10-01T00:00:00Z" and row["registrar"] == "Synthetic Registrar LLC"
    assert row["rdap_status"] == "ok" and row["rdap_next_at"] == "2027-10-01T00:00:00Z"
    # The RDAP document itself is not stored anywhere.
    blob = json.dumps([dict(r) for r in intel_conn.execute("SELECT * FROM domain_events")])
    assert "vcardArray" not in blob and "objectClassName" not in blob
    # Not looked up again before expiry.
    again = FakeRDAP({"vexlor.ai": _rdap_payload("vexlor.ai")})
    assert rdap.run_batch(intel_conn, opener=again)["status"] == "nothing_to_do"
    assert not any("/domain/" in u for u in again.urls)


def test_rdap_handles_not_found_unsupported_rate_limits_and_daily_cap(intel_conn, no_throttle, monkeypatch):
    # Newest first: odd.xyz, other.com, slow.com, later.com, gone.com.
    for d in ("gone.com", "later.com", "slow.com", "other.com", "odd.xyz"):
        _company(intel_conn, d)
    opener = FakeRDAP({"gone.com": 404, "slow.com": 429, "other.com": _rdap_payload("other.com")})
    result = rdap.run_batch(intel_conn, opener=opener)
    status = {r["domain"]: r["rdap_status"] for r in intel_conn.execute("SELECT domain, rdap_status FROM domains")}
    assert status["odd.xyz"] == "unsupported" and status["other.com"] == "ok" and status["slow.com"] == "retry"
    # A 429 stops further calls to that registry in this batch: later .com
    # domains wait for the next run instead of hammering it.
    assert status["later.com"] == "" and status["gone.com"] == ""
    assert result["looked_up"] == 2
    rdap.run_batch(intel_conn, opener=opener)
    assert intel_conn.execute("SELECT rdap_status FROM domains WHERE domain='gone.com'").fetchone()[0] == "not_found"
    monkeypatch.setenv("INTEL_RDAP_DAILY_LIMIT", "0")
    assert rdap.run_batch(intel_conn, opener=FakeRDAP())["status"] == "daily_limit_reached"


def test_rdap_uses_zone_worker_cache_before_calling_registries(intel_conn, monkeypatch):
    monkeypatch.setenv("INTEL_RDAP_MIN_INTERVAL_SECONDS", "0")
    _company(intel_conn, "cached-synthetic.com")
    monkeypatch.setattr("intel.providers.legacy.rdap_observations", lambda domains: [Observation(
        provider="rdap", external_id="x", domain="cached-synthetic.com", event_at="2026-09-09T00:00:00Z",
        payload={"registrar": "Cached Registrar"})])
    opener = FakeRDAP()
    result = rdap.run_batch(intel_conn, opener=opener)
    assert result["from_zone_cache"] == 1 and not any("/domain/" in u for u in opener.urls)
    assert intel_conn.execute("SELECT registered_at FROM domains WHERE domain='cached-synthetic.com'").fetchone()[0] \
        == "2026-09-09T00:00:00Z"


def test_rdap_only_covers_tracked_companies(intel_conn, no_throttle):
    entities.ensure_domain(intel_conn, "loose-domain.com")  # a domain with no company
    assert rdap.candidates(intel_conn, 10) == []


# --------------------------------------------------------------------- CZDS

def _delta(tmp_path, names):
    path = tmp_path / "added.txt.gz"
    with gzip.open(path, "wt", encoding="ascii") as handle:
        handle.write("".join(f"{n}\n" for n in names))
    return path


def test_zone_delta_records_only_known_domains(intel_conn, tmp_path):
    _company(intel_conn, "vexlor.com")
    path = _delta(tmp_path, [f"junk{i}.com" for i in range(5000)] + ["vexlor.com"])
    result = zone_bridge.record_zone_additions(intel_conn, tld="com", snapshot_day="2026-11-28", added_path=path)
    assert result == {"tld": "com", "day": "2026-11-28", "status": "ok", "known": 1, "scanned": 5001, "matched": 1}
    assert intel_conn.execute("SELECT first_zone_seen_at FROM domains WHERE domain='vexlor.com'").fetchone()[0] == "2026-11-28"
    # None of the 5,000 other names were stored.
    assert intel_conn.execute("SELECT count(*) FROM domains").fetchone()[0] == 1
    # Idempotent: replaying the same file adds nothing.
    zone_bridge.record_zone_additions(intel_conn, tld="com", snapshot_day="2026-11-28", added_path=path)
    assert intel_conn.execute("SELECT count(*) FROM domain_events WHERE event_type='zone_first_seen'").fetchone()[0] == 1


def test_zone_worker_hook_never_raises_and_skips_without_shared_store(intel_conn, tmp_path):
    assert zone_bridge.record_from_zone_worker("com", "2026-11-28", str(tmp_path / "missing.gz"))["status"] == "skipped"
    assert zone_bridge.record_zone_additions(intel_conn, tld="com", snapshot_day="d", added_path=tmp_path / "nope")[
        "status"] == "missing_file"


def test_zone_worker_calls_the_bridge_after_a_successful_import():
    from zone_universe import worker

    source = open(worker.__file__, encoding="utf-8").read()
    hook = source.index("_intel_zone_bridge, tld, schedule_day")
    assert source.index("set_state(conn, snapshot_day_key(tld), schedule_day)") < hook
    assert "repeated_snapshot" in source[:hook]  # a repeated snapshot returns before the hook


# ----------------------------------------------------------------- storage

def test_score_inputs_are_shared_and_freshness_checkpoints_are_lightweight(intel_conn):
    pid, _ = entities.upsert_person(intel_conn, full_name="Tobias Wrenfield")
    signals.upsert_signal(intel_conn, entity_type="person", entity_id=pid, signal_type="founded_company",
                          correlation_key="org:vexlor", event_at=days_ago(10), confidence=0.8)
    signals.upsert_signal(intel_conn, entity_type="person", entity_id=pid, signal_type="technical_depth", confidence=0.8)
    std = scoring.score_with_config(intel_conn, "person", pid, "founder_temperature:standard:v1")
    legacy = scoring.score_with_config(intel_conn, "person", pid, "founder_temperature:legacy-585:v1")
    assert intel_conn.execute("SELECT count(*) FROM score_inputs").fetchone()[0] == 1  # one context, two configs
    # Small drift in freshness: no new run at all.
    later = datetime.now(timezone.utc) + timedelta(days=3)
    same = scoring.score_with_config(intel_conn, "person", pid, "founder_temperature:standard:v1", as_of=later)
    assert not same["created"]
    # Large drift: a checkpoint run with no duplicated contribution rows...
    far = scoring.score_with_config(intel_conn, "person", pid, "founder_temperature:standard:v1",
                                    as_of=datetime.now(timezone.utc) + timedelta(days=400))
    assert far["created"]
    assert intel_conn.execute("SELECT count(*) FROM score_contributions WHERE run_id=?", (far["run_id"],)).fetchone()[0] == 0
    # ...whose explanation is recomputed exactly and which still reproduces.
    detail = scoring.run_detail(intel_conn, far["run_id"])
    assert detail["contributions_recomputed"] and len(detail["contributions"]) == 8
    assert scoring.reproduce_run(intel_conn, far["run_id"])["matches"]
    assert intel_conn.execute("SELECT count(*) FROM score_inputs").fetchone()[0] == 1
    # Signal-backed contributions store a pointer, not a copy of the signal.
    evidence = [r[0] for r in intel_conn.execute("SELECT evidence_json FROM score_contributions WHERE run_id=?",
                                                  (std["run_id"],))]
    assert all(e == "[]" for e in evidence)


def test_repeated_crawls_do_not_accumulate_rows(intel_conn):
    cid = _company(intel_conn, "vexlor.ai")
    tables = ("people", "company_people", "person_extractions", "website_snapshots", "domain_events", "signals")

    def counts():
        return {t: intel_conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}

    website.deep_crawl_company(intel_conn, cid, fetcher=FakeFetcher())
    first = counts()
    assert first["people"] == 4 and first["person_extractions"] == 4 and first["website_snapshots"] == 4
    for _ in range(3):
        website.deep_crawl_company(intel_conn, cid, fetcher=FakeFetcher())
    assert counts() == first  # unchanged sites add no rows anywhere
    assert intel_conn.execute("SELECT count(*) FROM website_crawls").fetchone()[0] == 4  # only the crawl log grows


def test_queued_crawl_releases_database_before_fetching_and_checks_robots(intel_conn):
    cid = _company(intel_conn, "vexlor.ai")
    path = intel_conn.execute("PRAGMA database_list").fetchone()["file"]
    writer = sqlite3.connect(path, timeout=0.1)

    class SlowSite(FakeFetcher):
        def fetch(self, url):
            # A second connection can write while each website request is underway.
            writer.execute("UPDATE companies SET name='Concurrent update' WHERE company_id=?", (cid,))
            writer.commit()
            return super().fetch(url)

    fetcher = SlowSite({**PAGES, "https://vexlor.ai/robots.txt": "User-agent: *\nDisallow: /sitemap.xml\n"})
    website.set_fetcher_override(fetcher)
    try:
        jobs.enqueue(intel_conn, "deep_crawl", "deep_crawl", {"company_id": cid, "reason": "manual"})
        [job] = jobs.run_pending(intel_conn, queues=["deep_crawl"], max_jobs=1)
        assert job["result"]["status"] == "succeeded"
        assert fetcher.requested[0] == "https://vexlor.ai/robots.txt"
        assert "https://vexlor.ai/sitemap.xml" not in fetcher.requested
    finally:
        writer.close()


def test_crawl_discards_evidence_when_company_changes_during_fetch(intel_conn):
    cid = _company(intel_conn, "vexlor.ai")
    path = intel_conn.execute("PRAGMA database_list").fetchone()["file"]
    writer = sqlite3.connect(path, timeout=0.1)

    class ChangedSite(FakeFetcher):
        def fetch(self, url):
            if url == "https://vexlor.ai/":
                writer.execute("UPDATE companies SET primary_domain='replacement-synthetic.ai' WHERE company_id=?", (cid,))
                writer.commit()
            return super().fetch(url)

    try:
        result = website.deep_crawl_company(intel_conn, cid, fetcher=ChangedSite(), reason="manual",
                                            release_before_fetch=True)
        assert result == {"status": "skipped", "reason": "company_changed_during_fetch"}
        assert intel_conn.execute("SELECT COUNT(*) FROM website_snapshots").fetchone()[0] == 0
    finally:
        writer.close()


def test_crawl_stops_at_robots_denied_homepage(intel_conn):
    cid = _company(intel_conn, "vexlor.ai")
    fetcher = FakeFetcher({**PAGES, "https://vexlor.ai/robots.txt": "User-agent: *\nDisallow: /\n"})
    result = website.deep_crawl_company(intel_conn, cid, fetcher=fetcher, reason="manual")
    assert result["error"] == "robots_disallowed"
    assert fetcher.requested == ["https://vexlor.ai/robots.txt"]
    assert intel_conn.execute("SELECT COUNT(*) FROM website_snapshots").fetchone()[0] == 0


def test_crawl_follows_nested_team_links_and_reads_named_linkedin_anchors_within_budget(intel_conn):
    cid = _company(intel_conn, "vexlor.ai")
    fetcher = FakeFetcher({
        "https://vexlor.ai/": '<a href="/about">About</a><a href="/careers">Careers</a>',
        "https://vexlor.ai/about": '<a href="/about/people/team">Our team</a>',
        "https://vexlor.ai/about/people/team": (
            '<p><a href="https://www.linkedin.com/in/aria-synthetic">Aria Synthetic</a>, Co-founder</p>'
        ),
        "https://vexlor.ai/careers": "<p>Careers</p>",
    })
    result = website.deep_crawl_company(intel_conn, cid, fetcher=fetcher, reason="manual", max_pages=3)
    assert result["pages_fetched"] == 3 and result["linkedin_found"] == 1
    [founder] = entities.team_for_company(intel_conn, cid)
    assert founder["relationship_type"] == "co_founder"
    assert "https://vexlor.ai/careers" not in fetcher.requested


def test_changing_pages_keep_only_two_snapshots(intel_conn):
    cid = _company(intel_conn, "vexlor.ai")
    for i in range(5):
        pages = {"https://vexlor.ai/": f"<html><body><p>Version {i} of the homepage with enough words.</p></body></html>"}
        website.deep_crawl_company(intel_conn, cid, fetcher=FakeFetcher(pages))
    assert intel_conn.execute("SELECT count(*) FROM website_snapshots WHERE url='https://vexlor.ai/'").fetchone()[0] == 2


def test_observation_payloads_are_compact(intel_conn):
    discovery.ingest_observation(intel_conn, Observation(
        provider="csv_import", external_id="big", domain="big-synthetic.ai",
        payload={"note": "x" * 5000, "nested": {"raw": "document"}, "rows": [1, 2, 3], "count": 7}))
    stored = json.loads(intel_conn.execute("SELECT payload_json FROM discovery_observations").fetchone()[0])
    assert stored == {"note": "x" * 300, "count": 7}


def test_funding_reported_by_two_sources_is_one_row(intel_conn):
    for provider in ("sec_form_d", "licensed_feed"):
        discovery.ingest_observation(intel_conn, Observation(
            provider=provider, external_id=f"{provider}-1", domain="vexlor.ai",
            funding={"round_type": "seed", "amount_usd": 2_000_000, "announced_on": "2026-10-01"}))
    assert intel_conn.execute("SELECT count(*) FROM funding_events").fetchone()[0] == 1


def test_automated_creation_does_not_flood_the_audit_log(intel_conn):
    for i in range(20):
        discovery.ingest_observation(intel_conn, Observation(provider="certstream", external_id=f"d{i}",
                                                             domain=f"auto{i}-synthetic.ai"))
    assert intel_conn.execute("SELECT count(*) FROM audit_log").fetchone()[0] == 0
    from intel.providers import manual
    manual.add_company(intel_conn, domain="human-synthetic.ai", actor="analyst")
    assert intel_conn.execute("SELECT count(*) FROM audit_log WHERE action='company_created'").fetchone()[0] == 1


def test_stored_mandate_results_do_not_copy_page_text(intel_conn):
    ws = workspaces.ensure_default_workspace(intel_conn)
    cid, _ = entities.upsert_company(intel_conn, domain="vexlor.ai", fields={
        "description": "Proprietary patented detection " * 40, "sectors": ["cybersecurity"]})
    mandate = mandates.create_from_template(intel_conn, ws["workspace_id"], "deep_tech", actor="t")
    mandates.evaluate_and_store(intel_conn, ws["workspace_id"], mandate["mandate_id"], [cid])
    stored = intel_conn.execute("SELECT result_json FROM mandate_evaluations").fetchone()[0]
    assert "company.description" not in json.loads(stored)["evidence"]
    assert len(stored) < 6000


def test_prune_removes_only_expired_operational_rows(intel_conn):
    old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    for status, when in (("succeeded", old), ("succeeded", ""), ("dead", old), ("queued", old)):
        job_id = jobs.enqueue(intel_conn, "deep_crawl", "deep_crawl", {})
        intel_conn.execute("UPDATE jobs SET status=?, updated_at=COALESCE(NULLIF(?,''),updated_at) WHERE job_id=?",
                           (status, when, job_id))
    pruned = maintenance.prune(intel_conn)
    assert pruned["finished_jobs"] == 1 and pruned["dead_jobs"] == 0
    assert {r[0] for r in intel_conn.execute("SELECT status FROM jobs")} == {"succeeded", "dead", "queued"}


def test_storage_report_and_duplicate_review(intel_conn):
    a, _ = entities.upsert_person(intel_conn, full_name="Sam Lee")
    b, _ = entities.upsert_person(intel_conn, full_name="Sam Lee")
    entities.upsert_person(intel_conn, full_name="Ana Diaz", identifiers={"linkedin": "https://www.linkedin.com/in/ana-1"})
    entities.upsert_person(intel_conn, full_name="Ana Diaz", identifiers={"linkedin": "https://www.linkedin.com/in/ana-2"})
    report = maintenance.storage_report(intel_conn)
    assert report["total_bytes"] > 0 and any(t["table"] == "companies" for t in report["tables"])
    dupes = maintenance.duplicate_candidates(intel_conn)
    names = [p["normalized_name"] for p in dupes["people"]]
    assert names == ["sam lee"]  # the two Ana Diaz have different LinkedIn profiles: distinct people
    assert intel_conn.execute("SELECT count(*) FROM people WHERE status='active'").fetchone()[0] == 4  # nothing merged
