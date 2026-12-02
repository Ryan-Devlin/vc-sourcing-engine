"""Keep reviewed startups, delete the rest, and spend credits only with a reason."""

from datetime import datetime, timedelta, timezone

from intel import discovery, enrichment, entities, evaluations, pipeline, retention, workspaces
from intel.discovery import Observation, PersonRef

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=120)).isoformat().replace("+00:00", "Z")
LINKEDIN = "https://www.linkedin.com/in/avery-synthetic"


def _startup(conn, key, *, created_at=OLD, linkedin=""):
    company = entities.upsert_company(conn, domain=f"keep-{key}-synthetic.ai", name=f"Startup {key}")[0]
    person = entities.upsert_person(conn, full_name=f"Founder {key}",
                                    identifiers={"linkedin": linkedin} if linkedin else None)[0]
    entities.link_person_company(conn, person_id=person, company_id=company, relationship_type="founder")
    conn.execute("UPDATE companies SET created_at=? WHERE company_id=?", (created_at, company))
    return company, person


def _member(conn):
    ws = workspaces.ensure_default_workspace(conn)
    member = workspaces.add_member(conn, ws["workspace_id"], handle="reviewer", passcode="long-enough-1", actor="t")
    return ws["workspace_id"], member["member_id"]


def _exists(conn, table, column, value):
    return conn.execute(f"SELECT 1 FROM {table} WHERE {column}=?", (value,)).fetchone() is not None


def test_unreviewed_startups_are_deleted_and_not_recreated(intel_conn):
    conn = intel_conn
    company, person = _startup(conn, "stale")
    fresh, _ = _startup(conn, "fresh", created_at=NOW.isoformat())
    pipeline.detect_and_score(conn, "company", company)
    result = retention.prune(conn, now=NOW)
    assert (result["companies"], result["people"], result["unreviewed"]) == (1, 1, 0 + 1)
    assert not _exists(conn, "companies", "company_id", company)
    assert not _exists(conn, "people", "person_id", person)
    for table in ("signals", "score_runs"):
        assert not _exists(conn, table, "entity_id", company)
    assert _exists(conn, "companies", "company_id", fresh)
    assert retention.domain_pruned(conn, "keep-stale-synthetic.ai")

    # An automatic source finding it again does not bring it back...
    seen = Observation(provider="ct_log", domain="keep-stale-synthetic.ai", external_id="again")
    assert discovery.ingest_observation(conn, seen)["skipped"] == "pruned_domain"
    assert not _exists(conn, "domains", "domain", "keep-stale-synthetic.ai")
    # ...a person adding it does.
    manual = Observation(provider="manual", provenance="manual", domain="keep-stale-synthetic.ai", external_id="m1")
    assert discovery.ingest_observation(conn, manual)["company_created"]
    assert not retention.domain_pruned(conn, "keep-stale-synthetic.ai")


def test_a_review_or_note_keeps_the_startup_and_its_founders(intel_conn):
    conn = intel_conn
    workspace, member = _member(conn)
    noted, noted_founder = _startup(conn, "noted")
    evaluated, evaluated_founder = _startup(conn, "evaluated")
    evaluations.add_comment(conn, workspace_id=workspace, member_id=member, entity_type="company", entity_id=noted,
                            body="Strong technical team; revisit after the seed.")
    evaluations.submit_evaluation(conn, workspace_id=workspace, member_id=member, entity_type="person",
                                  entity_id=evaluated_founder, ratings={}, verdict="not_thesis_fitting", notes="Not a fit yet.")
    assert retention.prune(conn, now=NOW)["companies"] == 0
    for table, column, value in (("companies", "company_id", noted), ("people", "person_id", noted_founder),
                                 ("companies", "company_id", evaluated), ("people", "person_id", evaluated_founder)):
        assert _exists(conn, table, column, value)


def test_a_founder_linked_to_a_surviving_startup_is_not_deleted(intel_conn):
    conn = intel_conn
    old, person = _startup(conn, "old")
    fresh = entities.upsert_company(conn, domain="keep-new-synthetic.ai")[0]
    entities.link_person_company(conn, person_id=person, company_id=fresh, relationship_type="founder")
    assert retention.prune(conn, now=NOW)["people"] == 0
    assert _exists(conn, "people", "person_id", person)
    assert not _exists(conn, "companies", "company_id", old)


def _failed_crawl(conn, company, n, error="dns_error"):
    conn.execute("INSERT INTO website_crawls(crawl_id,company_id,domain,status,error,created_at) VALUES (?,?,?,?,?,?)",
                 (f"crawl_{company}_{n}", company, "x", "failed", error, f"2026-11-0{n}T00:00:00Z"))


def test_a_website_that_never_loads_is_taken_off_the_lists_then_deleted(intel_conn):
    conn = intel_conn
    workspace, member = _member(conn)
    dead, _ = _startup(conn, "dead", created_at=NOW.isoformat())
    blocked, _ = _startup(conn, "blocked", created_at=NOW.isoformat())
    reviewed, _ = _startup(conn, "reviewed", created_at=NOW.isoformat())
    evaluations.add_comment(conn, workspace_id=workspace, member_id=member, entity_type="company", entity_id=reviewed,
                            body="Met the founder.")
    for company in (dead, reviewed):
        _failed_crawl(conn, company, 1)
        assert retention.check_website(conn, company) == ""
        _failed_crawl(conn, company, 2)
    _failed_crawl(conn, blocked, 1, "robots_disallowed")
    _failed_crawl(conn, blocked, 2, "robots_disallowed")
    assert retention.check_website(conn, dead) == "website_unreachable"
    assert retention.check_website(conn, blocked) == ""
    assert retention.check_website(conn, reviewed) == ""  # a person's review wins
    status = {r["company_id"]: r["status"] for r in conn.execute("SELECT company_id, status FROM companies")}
    assert (status[dead], status[blocked], status[reviewed]) == ("disqualified", "active", "active")
    assert pipeline.detect_and_score(conn, "company", dead) == {"skipped": "not_active"}
    assert retention.prune(conn, now=NOW)["companies"] == 0
    assert retention.prune(conn, now=NOW + timedelta(days=15))["disqualified"] == 1
    assert not _exists(conn, "companies", "company_id", dead)


def _found_on_site(conn, company, person, linkedin, association="structural"):
    conn.execute(
        "INSERT INTO person_extractions(extraction_id,crawl_id,company_id,person_id,full_name,role,linkedin_url,"
        "linkedin_association,extracted_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (f"px_{person}", "crawl_1", company, person, "Founder", "founder", linkedin, association, "2026-11-30T00:00:00Z"))


def test_paid_lookups_need_a_linkedin_link_from_the_startups_own_site(intel_conn):
    conn = intel_conn
    provider = enrichment.MockEnrichmentProvider()
    on_site, on_site_founder = _startup(conn, "site", linkedin=LINKEDIN)
    _, imported_founder = _startup(conn, "import", linkedin="https://www.linkedin.com/in/imported-synthetic")
    near, near_founder = _startup(conn, "near", linkedin="https://www.linkedin.com/in/near-synthetic")
    _found_on_site(conn, on_site, on_site_founder, LINKEDIN)
    _found_on_site(conn, near, near_founder, "https://www.linkedin.com/in/near-synthetic", association="nearby_text")
    assert enrichment.automatic_basis(conn, on_site_founder) == "linkedin_on_company_site:keep-site-synthetic.ai"
    assert enrichment.automatic_basis(conn, imported_founder) == ""
    assert enrichment.automatic_basis(conn, near_founder) == ""
    auto = enrichment.request_enrichment(conn, imported_founder, reason="deep_crawl:c1", provider=provider)
    assert auto["state"] == "not_requested"
    assert not _exists(conn, "person_enrichment", "person_id", imported_founder)
    assert enrichment.request_enrichment(conn, on_site_founder, reason="deep_crawl:c1", provider=provider)["state"] == "queued"
    # Pressing Enrich is always a reason.
    assert enrichment.request_enrichment(conn, imported_founder, reason="manual:m1", provider=provider)["state"] == "queued"


def test_scheduled_refreshes_only_rebuy_tracked_founders(intel_conn):
    conn = intel_conn
    workspace, member = _member(conn)
    _, tracked = _startup(conn, "tracked", linkedin="https://www.linkedin.com/in/tracked-synthetic")
    _, untracked = _startup(conn, "untracked", linkedin="https://www.linkedin.com/in/untracked-synthetic")
    evaluations.submit_evaluation(conn, workspace_id=workspace, member_id=member, entity_type="person",
                                  entity_id=tracked, ratings={}, verdict="worth_outreach", notes="Reach out after launch.")
    for person in (tracked, untracked):
        conn.execute("INSERT INTO person_enrichment(person_id,provider,state,next_refresh_at,last_enriched_at,updated_at) "
                     "VALUES (?,?,?,?,?,?)", (person, "mock", "successfully_enriched", "2026-01-01T00:00:00Z",
                                               "2025-06-01T00:00:00Z", "2025-06-01T00:00:00Z"))
    assert enrichment.due_for_refresh(conn, provider="mock") == [tracked]
    assert enrichment.automatic_basis(conn, untracked, scheduled=True) == ""


def test_the_screener_bridge_imports_only_what_it_judged_worth_a_look(monkeypatch):
    from intel.providers.legacy import LegacyScreeningProvider

    row = {"routing_bucket": "reject", "routing_reason": "consumer_b2c_product", "availability_status": "live",
           "word_count": 400, "fit_score": 30}
    monkeypatch.delenv("INTEL_BRIDGE_BUCKETS", raising=False)
    assert not LegacyScreeningProvider._retained(row, 40, 25)
    assert LegacyScreeningProvider._retained({**row, "routing_bucket": "review"}, 40, 25)
    monkeypatch.setenv("INTEL_BRIDGE_BUCKETS", "priority,review,reject")
    assert LegacyScreeningProvider._retained(row, 40, 25)
