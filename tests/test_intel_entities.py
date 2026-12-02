"""Entity resolution, observations, provenance, domain dates, merge/split, migrations."""

from __future__ import annotations

import sqlite3

import pytest

from intel import db, discovery, entities, website
from intel.discovery import Observation, PersonRef
from intel.providers import manual
from intel_synthetic import FakeFetcher, days_ago


def test_migrations_are_idempotent_and_versioned(intel_conn):
    assert db.migrate(intel_conn) == []  # already applied by the fixture
    versions = [r["version"] for r in intel_conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5]
    tables = {r["name"] for r in intel_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("companies", "people", "company_people", "discovery_observations", "signals", "score_runs",
                  "mandates", "mandate_versions", "investor_evaluations", "jobs", "audit_log"):
        assert table in tables


def test_intel_store_does_not_touch_legacy_classification_store(intel_conn, tmp_path):
    """The intel schema lives in its own SQLite file: no legacy table is created there."""
    tables = {r["name"] for r in intel_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "classifications" not in tables and "founder_candidates" not in tables


def test_one_company_many_observations(intel_conn):
    sources = [
        Observation(provider="certstream", external_id="vexlor.ai", domain="vexlor.ai", event_type="ct_observed",
                    event_at=days_ago(30), domain_events=[("ct_observed", days_ago(30))]),
        Observation(provider="czds_delta", external_id="vexlor.ai:x", domain="VEXLOR.AI",
                    domain_events=[("zone_first_seen", days_ago(31))]),
        Observation(provider="rdap", external_id="vexlor.ai:reg", domain="vexlor.ai",
                    domain_events=[("domain_registered", days_ago(45))]),
        Observation(provider="sec_form_d", external_id="0001-26-1", domain="https://www.vexlor.ai/",
                    company_name="Vexlor Inc", company_identifiers={"cik": "000123"}),
        Observation(provider="csv_import", external_id="row1", domain="app.vexlor.ai"),
    ]
    totals = discovery.ingest_observations(intel_conn, sources)
    assert totals == {"observed": 5, "created": 5, "duplicates": 0, "errors": 0, "companies_created": 1}
    companies = intel_conn.execute("SELECT * FROM companies").fetchall()
    assert len(companies) == 1
    company_id = companies[0]["company_id"]
    providers = {r["provider"] for r in intel_conn.execute(
        "SELECT provider FROM discovery_observations WHERE entity_id=?", (company_id,))}
    assert providers == {"certstream", "czds_delta", "rdap", "sec_form_d", "csv_import"}
    # Re-ingesting is idempotent.
    again = discovery.ingest_observations(intel_conn, sources)
    assert again["duplicates"] == 5 and again["created"] == 0


def test_domain_dates_are_distinct_events(intel_conn):
    discovery.ingest_observation(intel_conn, Observation(
        provider="certstream", external_id="d1", domain="vexlor.ai",
        domain_events=[("ct_observed", days_ago(10)), ("domain_registered", days_ago(400)),
                       ("zone_first_seen", days_ago(12)), ("website_live", days_ago(5))]))
    # A later, earlier-dated sighting moves the roll-up earlier; a later one does not.
    entities.record_domain_event(intel_conn, "vexlor.ai", "ct_observed", days_ago(20), source_provider="certstream")
    entities.record_domain_event(intel_conn, "vexlor.ai", "ct_observed", days_ago(1), source_provider="other")
    row = intel_conn.execute("SELECT * FROM domains WHERE domain='vexlor.ai'").fetchone()
    assert row["registered_at"] == days_ago(400)
    assert row["first_ct_observed_at"] == days_ago(20)
    assert row["first_zone_seen_at"] == days_ago(12)
    assert row["first_live_at"] == days_ago(5)
    assert row["first_cert_issued_at"] == ""  # never observed: not conflated with CT sighting
    timeline = entities.domain_timeline(intel_conn, "vexlor.ai")
    ct = {e["source_provider"]: e["event_at"] for e in timeline["events"] if e["event_type"] == "ct_observed"}
    # One row per source, holding that source's earliest sighting -- not a row per sighting.
    assert ct == {"certstream": days_ago(20), "other": days_ago(1)}


def test_people_never_merge_on_name_alone(intel_conn):
    a, _ = entities.upsert_person(intel_conn, full_name="Sam Lee")
    b, created = entities.upsert_person(intel_conn, full_name="Sam Lee")
    assert created and a != b


def test_people_resolve_by_canonical_linkedin(intel_conn):
    a, _ = entities.upsert_person(intel_conn, full_name="Mara Quintel",
                                  identifiers={"linkedin": "https://uk.linkedin.com/in/mara-quintel-synthetic?trk=x"})
    b, created = entities.upsert_person(intel_conn, full_name="Mara Q.",
                                        identifiers={"linkedin": "linkedin.com/in/Mara-Quintel-Synthetic/"})
    assert a == b and not created
    assert "Mara Q." in entities.get_person(intel_conn, a)["aliases"]


def test_people_resolve_by_name_within_same_company_only(intel_conn):
    c1, _ = entities.upsert_company(intel_conn, domain="vexlor.ai")
    c2, _ = entities.upsert_company(intel_conn, domain="other-synthetic.ai")
    p, _ = entities.upsert_person(intel_conn, full_name="Ines Halvorsen", company_id=c1)
    entities.link_person_company(intel_conn, company_id=c1, person_id=p, relationship_type="employee")
    same, _ = entities.upsert_person(intel_conn, full_name="Ines Halvorsen", company_id=c1)
    other, _ = entities.upsert_person(intel_conn, full_name="Ines Halvorsen", company_id=c2)
    assert same == p and other != p


def test_relationship_never_downgrades_but_keeps_evidence(intel_conn):
    c, _ = entities.upsert_company(intel_conn, domain="vexlor.ai")
    p, _ = entities.upsert_person(intel_conn, full_name="Tobias Wrenfield")
    entities.link_person_company(intel_conn, company_id=c, person_id=p, relationship_type="co_founder",
                                 title="Co-founder & CEO", evidence=[{"source": "about"}], confidence=0.8)
    entities.link_person_company(intel_conn, company_id=c, person_id=p, relationship_type="employee",
                                 title="Team", evidence=[{"source": "careers"}], confidence=0.6)
    rel = entities.team_for_company(intel_conn, c)[0]
    assert rel["relationship_type"] == "co_founder" and rel["title"] == "Co-founder & CEO"
    assert {e["source"] for e in rel["evidence"]} == {"about", "careers"}


def test_company_resolves_through_redirect(intel_conn):
    c, _ = entities.upsert_company(intel_conn, domain="vexlor.io")
    entities.ensure_domain(intel_conn, "vexlor-old.ai")
    intel_conn.execute("UPDATE domains SET redirects_to='vexlor.io' WHERE domain='vexlor-old.ai'")
    assert entities.resolve_company(intel_conn, domain="vexlor-old.ai") == c


def test_company_name_alone_never_resolves(intel_conn):
    entities.upsert_company(intel_conn, domain="vexlor.ai", name="Vexlor")
    assert entities.resolve_company(intel_conn, domain="") == ""
    _, created = entities.upsert_company(intel_conn, name="Vexlor")
    assert created


def test_merge_and_revert_companies(intel_conn):
    a, _ = entities.upsert_company(intel_conn, domain="vexlor.ai", name="Vexlor")
    b, _ = entities.upsert_company(intel_conn, domain="vexlorhq.com", name="Vexlor HQ")
    p, _ = entities.upsert_person(intel_conn, full_name="Tobias Wrenfield")
    entities.link_person_company(intel_conn, company_id=b, person_id=p, relationship_type="founder")
    merge_id = entities.merge_companies(intel_conn, a, b, actor="tester", reason="same company")
    assert entities.resolve_company(intel_conn, domain="vexlorhq.com") == a
    assert entities.team_for_company(intel_conn, a)[0]["person_id"] == p
    assert intel_conn.execute("SELECT status FROM companies WHERE company_id=?", (b,)).fetchone()["status"] == "merged"
    entities.revert_merge(intel_conn, merge_id, actor="tester")
    assert entities.resolve_company(intel_conn, domain="vexlorhq.com") == b
    assert entities.team_for_company(intel_conn, b)[0]["person_id"] == p
    actions = [r["action"] for r in intel_conn.execute("SELECT action FROM audit_log ORDER BY created_at")]
    assert "company_merged" in actions and "company_merge_reverted" in actions


def test_split_person_moves_wrong_identifier(intel_conn):
    p, _ = entities.upsert_person(intel_conn, full_name="Sam Lee", identifiers={
        "linkedin": "https://www.linkedin.com/in/sam-lee-1", "github": "samlee-other"})
    new = entities.split_person(intel_conn, p, new_name="Sam Lee", identifiers=[("github", "samlee-other")], actor="t")
    assert entities.resolve_person(intel_conn, identifiers={"github": "samlee-other"})[0] == new
    assert entities.resolve_person(intel_conn, identifiers={"linkedin": "https://www.linkedin.com/in/sam-lee-1"})[0] == p


def test_manual_and_csv_imports_deduplicate_against_discovery(intel_conn):
    discovery.ingest_observation(intel_conn, Observation(provider="certstream", external_id="vexlor.ai", domain="vexlor.ai"))
    manual.add_company(intel_conn, domain="https://vexlor.ai", name="Vexlor", actor="analyst")
    csv_bytes = ("domain,name,country\nvexlor.ai,Vexlor,US\nnewco-synthetic.ai,NewCo,\n,,\n"
                 ",Name Only Co,US\n").encode()
    result = manual.import_csv(intel_conn, csv_bytes, kind="companies", actor="analyst")
    # vexlor (deduplicated), newco, and the deliberate name-only manual row.
    assert intel_conn.execute("SELECT count(*) AS n FROM companies").fetchone()["n"] == 3
    assert result["rejected"] == [{"line": 4, "reason": "no domain or name"}]
    # An automated observation with only a name never creates a company.
    discovery.ingest_observation(intel_conn, Observation(provider="certstream", external_id="nameonly",
                                                         company_name="Ghost Co"))
    assert intel_conn.execute("SELECT count(*) AS n FROM companies").fetchone()["n"] == 3
    people = manual.import_csv(intel_conn, (
        "name,linkedin,title,company website\nMara Quintel,https://linkedin.com/in/mara-quintel-synthetic,CTO,vexlor.ai\n"
        "Bad Link,https://linkedin.com/company/x,CEO,vexlor.ai\n").encode(), kind="people", actor="analyst")
    assert people["created"] == 2
    mara = entities.resolve_person(intel_conn, identifiers={"linkedin": "https://www.linkedin.com/in/mara-quintel-synthetic"})[0]
    assert mara
    assert not entities.resolve_person(intel_conn, identifiers={"linkedin": "https://linkedin.com/company/x"})[0]


def test_manual_person_rejects_company_linkedin(intel_conn):
    with pytest.raises(ValueError, match="Not a personal LinkedIn"):
        manual.add_person(intel_conn, full_name="X Y", linkedin_url="https://www.linkedin.com/company/vexlor", actor="t")


def test_deep_crawl_persists_people_relationships_and_evidence(intel_conn):
    company_id, _ = entities.upsert_company(intel_conn, domain="vexlor.ai")
    result = website.deep_crawl_company(intel_conn, company_id, fetcher=FakeFetcher())
    assert result["status"] == "succeeded"
    assert result["people_found"] == 4 and result["linkedin_found"] == 3
    team = {m["full_name"]: m for m in entities.team_for_company(intel_conn, company_id)}
    assert team["Tobias Wrenfield"]["relationship_type"] == "co_founder"
    assert team["Rolf Ambergast"]["relationship_type"] == "advisor"
    assert team["Ines Halvorsen"]["linkedin_url"] == ""  # retained for future resolution
    assert team["Tobias Wrenfield"]["evidence"][0]["source_url"] == "https://vexlor.ai/team"
    company = entities.get_company(intel_conn, company_id)
    assert "cybersecurity" in company["sectors"] and company["hq_country"] == "US"
    assert intel_conn.execute("SELECT value FROM company_identifiers WHERE scheme='linkedin_company'").fetchone()["value"] \
        == "https://www.linkedin.com/company/vexlor-synthetic"
    # A second crawl adds no duplicate people.
    website.deep_crawl_company(intel_conn, company_id, fetcher=FakeFetcher())
    assert intel_conn.execute("SELECT count(*) AS n FROM people").fetchone()["n"] == 4


@pytest.mark.parametrize("sitemap_finds_team", [True, False])
def test_recent_crawler_evidence_saves_a_homepage_fetch_with_team_coverage(
    intel_conn, monkeypatch, sitemap_finds_team,
):
    import filter as legacy_screening
    from intel.util import utc_now

    domain = "vexlor.ai"
    company_id, _ = entities.upsert_company(intel_conn, domain=domain)
    home = f"https://{domain}/"
    cache = legacy_screening.Fetch(url=home, status=200, crawled_at=utc_now(),
                                   text="Vexlor builds cybersecurity software for enterprise teams.")
    monkeypatch.setattr(legacy_screening, "load_crawler_fetches", lambda _: {domain: cache})
    fetcher = FakeFetcher()
    sitemap = f"https://{domain}/sitemap.xml"
    fetcher.pages[sitemap] = f"<urlset><url><loc>https://{domain}/team</loc></url></urlset>" if sitemap_finds_team else ""
    result = website.deep_crawl_company(intel_conn, company_id, fetcher=fetcher)
    assert result["homepage_reused"] == sitemap_finds_team
    assert (home in fetcher.requested) != sitemap_finds_team
    assert fetcher.requested.count(sitemap) == 1
    assert result["linkedin_found"] >= 2
    snapshots = intel_conn.execute("SELECT page_kind FROM website_snapshots WHERE company_id=?", (company_id,)).fetchall()
    assert any(s["page_kind"] == "home" for s in snapshots) != sitemap_finds_team


def test_crawl_priority_and_exploration_queue(intel_conn):
    for i in range(30):
        cid, _ = entities.upsert_company(intel_conn, domain=f"synthetic-{i}.ai")
        intel_conn.execute("UPDATE companies SET facts_json=? WHERE company_id=?",
                           ('{"legacy_screening": {"fit_score": %d}}' % (90 if i < 5 else 5), cid))
    chosen = website.select_crawl_candidates(intel_conn, limit=10, seed="fixed")
    reasons = [c["reason"] for c in chosen]
    assert reasons.count("exploration") == 1  # 10% of capacity
    threshold = [c for c in chosen if c["reason"] == "threshold"]
    assert len(threshold) == 5  # only the promising ones clear the bar
    assert all(c["priority"] >= 0.5 for c in threshold)
    explored = next(c for c in chosen if c["reason"] == "exploration")
    assert explored["priority"] < 0.5
    assert set(explored["components"]) == {"relevance", "freshness", "data_gap", "founder_gap",
                                           "investor_interest", "mandate_matches"}


def test_backup_covers_every_intel_table_and_skips_local_mode(intel_conn, monkeypatch):
    import backup_database

    defined = set(backup_database.intel_tables())
    actual = {r["name"] for r in intel_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert defined == actual  # the backup list is derived from the DDL and cannot drift
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert backup_database._intel_target() is None  # local SQLite: the file is the backup unit
