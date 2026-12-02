"""Enrichment providers, state machine, snapshots, career events; job queue."""

from __future__ import annotations

import io
import json

import pytest

from intel import curation, discovery, enrichment, entities, jobs, pipeline, queries, signals, website, workspaces
from intel.enrichment import ApifyLinkedInProvider, EnrichmentRequest, MockEnrichmentProvider
from intel_synthetic import FakeFetcher, MARA_URL, TOBIAS_URL, days_ago, profiles


def _person(conn, url=TOBIAS_URL, name="Tobias Wrenfield"):
    return entities.upsert_person(conn, full_name=name, identifiers={"linkedin": url})[0]


# --------------------------------------------------------------- providers

def test_scheduled_refresh_is_provider_scoped_capped_and_prioritizes_tracked_founders(intel_conn, monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "synthetic")
    monkeypatch.setenv("APIFY_LINKEDIN_ACTOR_ID", "synthetic/actor")
    monkeypatch.setenv("APIFY_ENRICHMENT_ENABLED", "true")
    monkeypatch.setenv("APIFY_MONTHLY_BUDGET_USD", "50")
    monkeypatch.setenv("APIFY_SCHEDULED_REFRESH_LIMIT", "1")
    tracked = _person(intel_conn)
    other = _person(intel_conn, MARA_URL, "Mara Quintel")
    mock_only = _person(intel_conn, "https://www.linkedin.com/in/mock-only-synthetic", "Synthetic Mock")
    for pid, provider, due in (
        (tracked, "apify", "2000-01-02"),
        (other, "apify", "2000-01-01"),
        (mock_only, "mock", "1999-01-01"),
    ):
        enrichment._set_state(intel_conn, pid, provider, "successfully_enriched", next_refresh_at=due)
    ws = workspaces.create_workspace(intel_conn, slug="test", name="Test")["workspace_id"]
    collection = curation.create_collection(intel_conn, ws, name="Tracked founders", actor="test")
    curation.add_item(intel_conn, ws, collection["collection_id"], entity_type="person", entity_id=tracked, actor="test")

    result = pipeline.handle_refresh_enrichment(intel_conn, {"limit": 100}, {})
    assert result["refresh_requested"] == 1
    [queued] = jobs.list_jobs(intel_conn, queue="founder_enrichment")
    assert queued["payload"]["person_id"] == tracked
    assert enrichment.enrichment_state(intel_conn, mock_only)[0]["provider"] == "mock"
    monkeypatch.setenv("APIFY_MONTHLY_BUDGET_USD", "0")
    assert pipeline.handle_refresh_enrichment(intel_conn, {"limit": 100}, {})["refresh_requested"] == 0
    assert len(jobs.list_jobs(intel_conn, queue="founder_enrichment")) == 1


def test_queued_enrichment_does_not_switch_providers_when_configuration_changes(intel_conn, monkeypatch):
    pid = _person(intel_conn)
    enrichment.set_provider_override(MockEnrichmentProvider(profiles()))
    enrichment.request_enrichment(intel_conn, pid, reason="manual:test")
    monkeypatch.setenv("APIFY_API_TOKEN", "synthetic")
    monkeypatch.setenv("APIFY_LINKEDIN_ACTOR_ID", "synthetic/actor")
    monkeypatch.setenv("APIFY_ENRICHMENT_ENABLED", "true")
    enrichment.set_provider_override(ApifyLinkedInProvider())
    [result] = jobs.run_pending(intel_conn, queues=["founder_enrichment"], max_jobs=1)
    assert result["status"] == "deferred"
    assert result["reason"] == "Requested enrichment provider is inactive"
    assert [row["provider"] for row in enrichment.enrichment_state(intel_conn, pid)] == ["mock"]


def test_watched_researcher_gets_one_baseline_and_later_stealth_alert(intel_conn, monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "synthetic")
    monkeypatch.setenv("APIFY_LINKEDIN_ACTOR_ID", enrichment.HARVEST_PROFILE_ACTOR)
    monkeypatch.setenv("APIFY_ENRICHMENT_ENABLED", "true")
    monkeypatch.setenv("APIFY_MAPPING_VALIDATED", "true")
    monkeypatch.setenv("APIFY_SCHEDULED_REFRESH_LIMIT", "2")
    monkeypatch.setenv("APIFY_MONTHLY_BUDGET_USD", "50")
    pid = _person(intel_conn)
    discovery.ingest_observations(intel_conn, [
        discovery.Observation(provider="academic_lab_people", external_id="test-profile",
                              original_url="https://robotics.synthetic.edu/lab", create_company=False,
                              event_type="academic_lab_member", subject_type="person",
                              people=[discovery.PersonRef(full_name="Tobias Wrenfield",
                                                         identifiers={"linkedin": TOBIAS_URL})]),
    ])
    assert pipeline.handle_refresh_enrichment(intel_conn, {}, {})["watch_baselines"] == 0
    ws = workspaces.create_workspace(intel_conn, slug="lab", name="Lab")["workspace_id"]
    other_ws = workspaces.create_workspace(intel_conn, slug="other", name="Other")["workspace_id"]
    for label in ("Research", "Prospects"):
        collection = curation.create_collection(intel_conn, ws, name=label, actor="test")
        curation.add_item(intel_conn, ws, collection["collection_id"], entity_type="person", entity_id=pid, actor="test")
    assert pipeline.handle_refresh_enrichment(intel_conn, {}, {})["watch_baselines"] == 1
    assert pipeline.handle_refresh_enrichment(intel_conn, {}, {})["watch_baselines"] == 0
    assert len(jobs.list_jobs(intel_conn, queue="founder_enrichment")) == 1
    company_url = "https://www.linkedin.com/company/synthetic-startup"
    company = entities.upsert_company(intel_conn, domain="stealth-startup-synthetic.ai",
                                      identifiers={"linkedin_company": company_url})[0]
    first = {"linkedin_url": TOBIAS_URL, "headline": "Researcher",
             "education": [{"institution": "Synthetic University", "degree": "PhD"}],
             "positions": [{"organization": "Synthetic Robotics Lab", "title": "Researcher", "is_current": True}]}
    enrichment.apply_profile(intel_conn, pid, "apify", first, validated=True)
    assert queries.watched_founder_alerts(intel_conn, ws, since=days_ago(90)) == []
    no_founder = {**first, "headline": "Founder in Residence", "positions": [
        {"organization": "Synthetic Ventures", "title": "Founder in Residence", "is_current": True},
    ]}
    enrichment.apply_profile(intel_conn, pid, "apify", no_founder, validated=True)
    assert queries.watched_founder_alerts(intel_conn, ws, since=days_ago(90)) == []
    changed = enrichment._harvest_profile({
        "linkedinUrl": TOBIAS_URL, "headline": "Building in stealth",
        "experience": [{"companyName": "Stealth Startup", "companyLinkedinUrl": company_url,
                        "position": "Co-founder", "endDate": {"text": "Present"}}],
    })
    enrichment.apply_profile(intel_conn, pid, "apify", changed, validated=True)
    pipeline.detect_and_score(intel_conn, "person", pid)
    enrichment.apply_profile(intel_conn, pid, "apify", changed, validated=True)
    [alert] = queries.watched_founder_alerts(intel_conn, ws, since=days_ago(90))
    assert alert["event_type"] == "entered_stealth" and alert["person_id"] == pid
    assert queries.watched_founder_alerts(intel_conn, other_ws, since=days_ago(90)) == []
    [linked] = entities.team_for_company(intel_conn, company)
    assert linked["person_id"] == pid and linked["relationship_type"] == "co_founder"
    assert queries.person_detail(intel_conn, pid)["education"][0]["institution"] == "Synthetic University"
    assert intel_conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 1


def test_domain_crawl_queues_only_credible_builder_profiles_when_apify_is_validated(intel_conn, monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "synthetic")
    monkeypatch.setenv("APIFY_LINKEDIN_ACTOR_ID", enrichment.HARVEST_PROFILE_ACTOR)
    monkeypatch.setenv("APIFY_ENRICHMENT_ENABLED", "true")
    monkeypatch.delenv("APIFY_AUTO_ENRICH_FOUNDERS", raising=False)
    company_id, _ = entities.upsert_company(intel_conn, domain="vexlor.ai")
    website.set_fetcher_override(FakeFetcher())
    jobs.enqueue(intel_conn, "deep_crawl", "deep_crawl", {"company_id": company_id, "reason": "manual"})
    [result] = jobs.run_pending(intel_conn, queues=["deep_crawl"], max_jobs=1)
    assert result["result"]["enrichment_queued"] == 0
    monkeypatch.setenv("APIFY_MAPPING_VALIDATED", "true")
    jobs.enqueue(intel_conn, "deep_crawl", "deep_crawl", {"company_id": company_id, "reason": "manual"})
    [result] = jobs.run_pending(intel_conn, queues=["deep_crawl"], max_jobs=1)
    assert result["result"]["enrichment_queued"] == 2
    requests = jobs.list_jobs(intel_conn, queue="founder_enrichment")
    assert {entities.get_person(intel_conn, j["payload"]["person_id"])["linkedin_url"] for j in requests} == {
        MARA_URL, TOBIAS_URL,
    }


def test_disabled_provider_is_default_and_app_works_without_credentials(intel_conn):
    pid = _person(intel_conn)
    assert enrichment.active_provider().name == "disabled"
    result = enrichment.request_enrichment(intel_conn, pid, reason="manual:test")
    assert result["state"] == "provider_disabled"
    assert enrichment.enrichment_state(intel_conn, pid)[0]["state"] == "provider_disabled"
    assert intel_conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0


def test_apify_requires_flag_token_and_actor(monkeypatch):
    monkeypatch.setenv("APIFY_API_TOKEN", "x")
    assert not ApifyLinkedInProvider().status().enabled  # flag off
    monkeypatch.setenv("APIFY_ENRICHMENT_ENABLED", "true")
    status = ApifyLinkedInProvider().status()
    assert not status.enabled and "APIFY_LINKEDIN_ACTOR_ID" in status.reason
    monkeypatch.setenv("APIFY_LINKEDIN_ACTOR_ID", "someone/some-actor")
    status = ApifyLinkedInProvider().status()
    assert status.enabled and status.reason == "output mapping not yet validated"


class _FakeHTTP:
    """Minimal stand-in for urllib's opener for the Apify adapter."""

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        self.bodies = []

    def __call__(self, request, timeout=30):
        self.requests.append((request.get_method(), request.full_url, request.headers))
        if request.data:
            self.bodies.append(json.loads(request.data))
        for fragment, body in self.routes.items():
            if fragment in request.full_url:
                return _Resp(body)
        raise AssertionError(f"unexpected URL {request.full_url}")


class _Resp(io.BytesIO):
    def __init__(self, body):
        super().__init__(json.dumps(body).encode())

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _apify(monkeypatch, *, validated: bool):
    monkeypatch.setenv("APIFY_ENRICHMENT_ENABLED", "true")
    monkeypatch.setenv("APIFY_API_TOKEN", "test-token")
    monkeypatch.setenv("APIFY_LINKEDIN_ACTOR_ID", "acme/linkedin-profile")
    monkeypatch.setenv("APIFY_MAPPING_VALIDATED", "true" if validated else "false")
    item = {"fullName": "Tobias Wrenfield", "headline": "Founder", "linkedinUrl": TOBIAS_URL,
            "experiences": [{"companyName": "Vexlor", "title": "Founder", "startDate": days_ago(30)}],
            "educations": [{"schoolName": "Stanford University", "degree": "MS"}]}
    http = _FakeHTTP({
        "/acts/acme~linkedin-profile/runs": {"data": {"id": "run123"}},
        "/actor-runs/run123": {"data": {"status": "SUCCEEDED", "defaultDatasetId": "ds1", "usageTotalUsd": 0.02}},
        "/datasets/ds1/items": [item],
    })
    return ApifyLinkedInProvider(opener=http), http


def test_apify_unvalidated_mapping_stores_snapshot_but_requires_review(intel_conn, monkeypatch):
    provider, http = _apify(monkeypatch, validated=False)
    pid = _person(intel_conn)
    enrichment.request_enrichment(intel_conn, pid, provider=provider)
    first = enrichment.run_enrichment(intel_conn, pid, provider=provider)
    assert first["state"] == "running"  # submitted, awaiting the actor run
    second = enrichment.run_enrichment(intel_conn, pid, provider=provider)
    assert second["state"] == "manual_review_required"
    assert intel_conn.execute("SELECT count(*) AS n FROM person_snapshots").fetchone()["n"] == 1
    assert intel_conn.execute("SELECT count(*) AS n FROM employment_history").fetchone()["n"] == 0  # not applied
    # Token sent as a header, never in the URL.
    assert all("test-token" not in url for _, url, _ in http.requests)
    assert all(headers.get("Authorization") == "Bearer test-token" for _, _, headers in http.requests)
    usage = intel_conn.execute("SELECT SUM(units) AS u FROM provider_usage WHERE provider='apify'").fetchone()["u"]
    assert usage == 1


def test_apify_validated_mapping_applies_profile(intel_conn, monkeypatch):
    provider, _ = _apify(monkeypatch, validated=True)
    pid = _person(intel_conn)
    enrichment.request_enrichment(intel_conn, pid, provider=provider)
    enrichment.run_enrichment(intel_conn, pid, provider=provider)
    result = enrichment.run_enrichment(intel_conn, pid, provider=provider)
    assert result["state"] in {"successfully_enriched", "partially_enriched"}
    assert {e["event_type"] for e in result["events"]} >= {"founded_company", "became_founder"}
    row = enrichment.enrichment_state(intel_conn, pid)[0]
    assert row["actual_cost_usd"] == pytest.approx(0.02)


def test_apify_worker_batches_harvest_profiles_and_reconciles_cost(intel_conn, monkeypatch):
    from intel import queries

    monkeypatch.setenv("APIFY_ENRICHMENT_ENABLED", "true")
    monkeypatch.setenv("APIFY_API_TOKEN", "synthetic-token")
    monkeypatch.setenv("APIFY_LINKEDIN_ACTOR_ID", enrichment.HARVEST_PROFILE_ACTOR)
    monkeypatch.setenv("APIFY_MAPPING_VALIDATED", "true")
    monkeypatch.setenv("APIFY_MONTHLY_BUDGET_USD", "0.025")
    item = {
        "linkedinUrl": TOBIAS_URL, "headline": "Robotics founder", "about": "Builds robots",
        "location": {"parsed": {"text": "Boston, MA"}},
        "experience": [{"companyName": "Vexlor", "position": "Founder", "startDate": {"year": 2024, "month": "Mar"}}],
        "currentPosition": [{"companyName": "Vexlor", "position": "Founder"}],
        "education": [{"schoolName": "Synthetic University", "endDate": {"year": 2021}}],
    }
    http = _FakeHTTP({
        "/acts/harvestapi~linkedin-profile-scraper/runs": {"data": {"id": "batch-synthetic"}},
        "/actor-runs/batch-synthetic": {"data": {"status": "SUCCEEDED", "defaultDatasetId": "batch-items", "usageTotalUsd": 0.018}},
        "/datasets/batch-items/items": [
            {"linkedinUrl": "https://www.linkedin.com/in/wrong-synthetic", "originalQuery": {"query": MARA_URL}},
            item,
        ],
    })
    provider = ApifyLinkedInProvider(opener=http)
    enrichment.set_provider_override(provider)
    tobias = _person(intel_conn)
    mara = _person(intel_conn, MARA_URL, "Mara Quintel")
    # Mara's request is automatic: her startup's own site links her profile.
    company = entities.upsert_company(intel_conn, domain="quintel-synthetic.ai")[0]
    entities.link_person_company(intel_conn, person_id=mara, company_id=company, relationship_type="founder")
    intel_conn.execute(
        "INSERT INTO person_extractions(extraction_id,crawl_id,company_id,person_id,full_name,role,linkedin_url,"
        "linkedin_association,extracted_at) VALUES ('px_mara','crawl_1',?,?,'Mara Quintel','founder',?,'structural',"
        "'2026-11-30T00:00:00Z')", (company, mara, MARA_URL))
    enrichment.request_enrichment(intel_conn, mara)
    enrichment.request_enrichment(intel_conn, tobias, reason="manual:test")
    submitted = jobs.run_pending(intel_conn, queues=["founder_enrichment"], max_jobs=4)
    assert len(submitted) == 1 and submitted[0]["result"]["profiles"] == 2
    assert "maxTotalChargeUsd=0.02" in http.requests[0][1]
    assert http.bodies == [{"queries": [TOBIAS_URL, MARA_URL],
                            "profileScraperMode": enrichment.HARVEST_PROFILE_INPUT["profileScraperMode"]}]
    assert enrichment.usage_window(intel_conn, "apify", "") == {"units": 2, "cost_usd": 0.02}
    intel_conn.execute("UPDATE jobs SET run_after=? WHERE job_type='poll_apify_batch'", (days_ago(1),))
    [finished] = jobs.run_pending(intel_conn, queues=["founder_enrichment"])
    assert finished["result"]["person_ids"] == [tobias]
    assert len(http.requests) == 3
    assert enrichment.usage_window(intel_conn, "apify", "") == {"units": 2, "cost_usd": 0.018}
    assert not enrichment.budget_check(intel_conn, provider, 1)[0]
    assert enrichment.enrichment_state(intel_conn, mara)[0]["state"] == "manual_review_required"
    profile = queries.person_detail(intel_conn, tobias)
    assert profile["headline"] == "Robotics founder" and profile["biography"] == "Builds robots"
    assert [(job["title"], job["start_date"]) for job in profile["employment"]] == [("Founder", "2024-03")]
    assert profile["education"][0]["end_year"] == "2021"


def test_validate_a_previously_staged_identical_profile(intel_conn):
    person_id = _person(intel_conn)
    profile = profiles()[TOBIAS_URL]
    staged = enrichment.apply_profile(intel_conn, person_id, "apify", profile, validated=False)
    result = enrichment.apply_profile(intel_conn, person_id, "apify", profile, validated=True)
    assert result["snapshot_id"] == staged["snapshot_id"]
    assert result["state"] in enrichment.TERMINAL_OK
    assert intel_conn.execute("SELECT count(*) AS n FROM employment_history").fetchone()["n"] > 0


def test_apify_daily_budget_blocks_further_runs(intel_conn, monkeypatch):
    provider, _ = _apify(monkeypatch, validated=True)
    provider.daily_limit = 1
    enrichment.record_usage(intel_conn, "apify", "profile_lookup", units=1)
    pid = _person(intel_conn)
    enrichment.request_enrichment(intel_conn, pid, provider=provider)
    result = enrichment.run_enrichment(intel_conn, pid, provider=provider)
    assert result["state"] == "queued" and "daily profile limit" in result["reason"]


def test_person_without_linkedin_needs_manual_review(intel_conn):
    enrichment.set_provider_override(MockEnrichmentProvider(profiles()))
    pid = entities.upsert_person(intel_conn, full_name="Ines Halvorsen")[0]
    assert enrichment.request_enrichment(intel_conn, pid, reason="manual:test")["state"] == "manual_review_required"


def test_mock_not_found_never_invents_a_profile(intel_conn):
    provider = MockEnrichmentProvider({})
    pid = _person(intel_conn)
    enrichment.request_enrichment(intel_conn, pid, provider=provider)
    assert enrichment.run_enrichment(intel_conn, pid, provider=provider)["state"] == "manual_review_required"
    assert intel_conn.execute("SELECT count(*) AS n FROM person_snapshots").fetchone()["n"] == 0


def test_mock_enrichment_populates_normalized_history(intel_conn):
    provider = MockEnrichmentProvider(profiles())
    pid = _person(intel_conn, MARA_URL, "Mara Quintel")
    enrichment.request_enrichment(intel_conn, pid, provider=provider)
    result = enrichment.run_enrichment(intel_conn, pid, provider=provider)
    assert result["state"] == "successfully_enriched"
    person = entities.get_person(intel_conn, pid)
    assert person["headline"] == "CTO" and person["location"] == "Boston, MA"
    assert intel_conn.execute("SELECT count(*) AS n FROM employment_history WHERE person_id=?", (pid,)).fetchone()["n"] == 2
    assert intel_conn.execute("SELECT degree FROM education_history WHERE person_id=?", (pid,)).fetchone()["degree"] == "PhD"
    assert intel_conn.execute("SELECT provenance FROM person_snapshots").fetchone()["provenance"] == "synthetic"


def test_fresh_profiles_are_not_re_enriched(intel_conn):
    provider = MockEnrichmentProvider(profiles())
    pid = _person(intel_conn)
    enrichment.request_enrichment(intel_conn, pid, provider=provider, reason="manual:test")
    enrichment.run_enrichment(intel_conn, pid, provider=provider)
    again = enrichment.request_enrichment(intel_conn, pid, provider=provider, reason="manual:test")
    assert again["reason"] == "fresh"
    forced = enrichment.request_enrichment(intel_conn, pid, provider=provider, force=True, reason="manual:test")
    assert forced["state"] == "queued"


def test_unchanged_snapshot_is_deduplicated(intel_conn):
    provider = MockEnrichmentProvider(profiles())
    pid = _person(intel_conn)
    enrichment.run_enrichment(intel_conn, pid, provider=provider)
    second = enrichment.run_enrichment(intel_conn, pid, provider=provider)
    assert second["state"] == "unchanged"
    assert intel_conn.execute("SELECT count(*) AS n FROM person_snapshots").fetchone()["n"] == 1
    assert enrichment.enrichment_state(intel_conn, pid)[0]["enrichment_count"] == 2


def test_snapshot_diff_detects_career_changes_with_event_and_detection_dates(intel_conn):
    pid = _person(intel_conn)
    before = {"full_name": "Tobias Wrenfield", "headline": "Staff Engineer at Google",
              "positions": [{"organization": "Google", "title": "Staff Engineer", "start_date": "2015-01", "is_current": True}]}
    after = {"full_name": "Tobias Wrenfield", "headline": "Building something new | Stealth",
             "positions": [{"organization": "Google", "title": "Staff Engineer", "start_date": "2015-01",
                            "end_date": days_ago(20), "is_current": False},
                           {"organization": "Stealth Startup", "title": "Co-founder", "start_date": days_ago(10),
                            "is_current": True}]}
    enrichment.apply_profile(intel_conn, pid, "mock", before, provenance="synthetic", observed_at=days_ago(200))
    result = enrichment.apply_profile(intel_conn, pid, "mock", after, provenance="synthetic")
    events = {e["event_type"]: e for e in result["events"]}
    assert {"left_employer", "founded_company", "became_founder", "entered_stealth", "headline_changed"} <= set(events)
    assert events["left_employer"]["event_at"] == days_ago(20)  # when it happened
    stored = intel_conn.execute("SELECT event_at, detected_at FROM career_events WHERE event_type='left_employer'").fetchone()
    assert stored["event_at"] != stored["detected_at"][:10]  # distinct from when we noticed
    # History is preserved: both snapshots remain, the old job is no longer current.
    assert intel_conn.execute("SELECT count(*) AS n FROM person_snapshots").fetchone()["n"] == 2
    google = intel_conn.execute("SELECT is_current, end_date FROM employment_history WHERE organization='Google'").fetchone()
    assert google["is_current"] == 0 and google["end_date"] == days_ago(20)
    # Re-applying the same diff does not duplicate events.
    assert enrichment.detect_career_events(intel_conn, pid, before, enrichment.normalize_profile(after)) == []


def test_retries_then_failed(intel_conn):
    class Flaky:
        name = "flaky"
        def status(self):
            return enrichment.ProviderStatus("flaky", True)
        def estimate_cost(self, n):
            return 0.0
        def submit(self, requests):
            return [enrichment.EnrichmentResult(r.person_id, "error", error="timeout") for r in requests]
        def poll(self, *a):
            return []
    pid = _person(intel_conn)
    states = [enrichment.run_enrichment(intel_conn, pid, provider=Flaky())["state"] for _ in range(3)]
    assert states == ["queued", "queued", "failed"]
    row = enrichment.enrichment_state(intel_conn, pid)[0]
    assert row["retry_count"] == 3 and row["failure_reason"] == "timeout"


def test_profile_normalization_drops_non_professional_fields():
    profile = enrichment.normalize_profile({"full_name": "X Y", "email": "x@example.com", "phone": "555",
                                            "date_of_birth": "1990-01-01", "positions": [{"title": "no org"}]})
    assert "email" not in profile and "phone" not in profile and "date_of_birth" not in profile
    assert profile["positions"] == []


# -------------------------------------------------------------------- jobs

def test_job_enqueue_is_idempotent(intel_conn):
    a = jobs.enqueue(intel_conn, "deep_crawl", "deep_crawl", {"company_id": "c"}, idempotency_key="k1")
    b = jobs.enqueue(intel_conn, "deep_crawl", "deep_crawl", {"company_id": "c"}, idempotency_key="k1")
    assert a == b
    with pytest.raises(ValueError):
        jobs.enqueue(intel_conn, "nope", "x")


def test_job_retry_backoff_then_dead_letter(intel_conn, monkeypatch):
    calls = []

    @jobs.register("always_fails_test")
    def _fail(conn, payload, job):
        calls.append(job["attempts"])
        raise RuntimeError("boom")

    job_id = jobs.enqueue(intel_conn, "signal_detection", "always_fails_test", max_attempts=3)
    intel_conn.commit()
    for _ in range(3):
        intel_conn.execute("UPDATE jobs SET run_after='' WHERE job_id=?", (job_id,))  # skip the backoff wait
        jobs.run_pending(intel_conn, max_jobs=1)
    row = intel_conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    assert row["status"] == "dead" and "boom" in row["last_error"] and calls == [1, 2, 3]
    assert jobs.retry_dead(intel_conn, job_id)


def test_backoff_grows_exponentially():
    delays = [jobs.backoff_seconds(n, base=10, cap=10_000) for n in (1, 2, 3, 4)]
    assert all(0.75 <= d / (10 * 2 ** i) <= 1.25 for i, d in enumerate(delays))  # within the jitter band
    assert jobs.backoff_seconds(30, base=10, cap=100) <= 125


def test_deferred_job_does_not_spend_an_attempt(intel_conn):
    @jobs.register("polls_test")
    def _poll(conn, payload, job):
        return {"retry_after_seconds": 30, "reason": "external run pending"}

    job_id = jobs.enqueue(intel_conn, "founder_enrichment", "polls_test", max_attempts=1)
    intel_conn.commit()
    result = jobs.run_pending(intel_conn, max_jobs=1)[0]
    assert result["status"] == "deferred"
    row = intel_conn.execute("SELECT status, attempts FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    assert row["status"] == "queued" and row["attempts"] == 0


def test_expired_lease_is_recovered_and_cancel_works(intel_conn):
    job_id = jobs.enqueue(intel_conn, "deep_crawl", "deep_crawl", {"company_id": "x"})
    intel_conn.commit()
    claimed = jobs.claim(intel_conn, queues=["deep_crawl"], worker_id="w1", lease_seconds=-1)
    assert claimed["job_id"] == job_id
    assert jobs.recover_expired_leases(intel_conn) == 1
    assert jobs.cancel(intel_conn, job_id)
    assert jobs.claim(intel_conn, queues=["deep_crawl"]) is None


def test_missing_handler_goes_straight_to_dead_letter(intel_conn):
    job_id = jobs.enqueue(intel_conn, "deep_crawl", "no_such_handler")
    intel_conn.commit()
    assert jobs.run_pending(intel_conn, max_jobs=1)[0]["status"] == "dead"


def test_coalesce_key_merges_waiting_jobs_but_not_finished_ones(intel_conn):
    """Re-detection after a change must run even if a detection ran moments ago."""
    first = jobs.enqueue(intel_conn, "signal_detection", "detect_and_score", {"x": 1}, coalesce_key="detect:p1")
    assert jobs.enqueue(intel_conn, "signal_detection", "detect_and_score", {"x": 1}, coalesce_key="detect:p1") == first
    intel_conn.execute("UPDATE jobs SET status='succeeded' WHERE job_id=?", (first,))
    later = jobs.enqueue(intel_conn, "signal_detection", "detect_and_score", {"x": 1}, coalesce_key="detect:p1")
    assert later != first
