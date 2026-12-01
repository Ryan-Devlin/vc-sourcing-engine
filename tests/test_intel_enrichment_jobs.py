"""Enrichment providers, state machine, snapshots, career events; job queue."""

from __future__ import annotations

import io
import json

import pytest

from intel import enrichment, entities, jobs, signals
from intel.enrichment import ApifyLinkedInProvider, EnrichmentRequest, MockEnrichmentProvider
from intel_synthetic import MARA_URL, TOBIAS_URL, days_ago, profiles


def _person(conn, url=TOBIAS_URL, name="Tobias Wrenfield"):
    return entities.upsert_person(conn, full_name=name, identifiers={"linkedin": url})[0]


# --------------------------------------------------------------- providers

def test_disabled_provider_is_default_and_app_works_without_credentials(intel_conn):
    pid = _person(intel_conn)
    assert enrichment.active_provider().name == "disabled"
    result = enrichment.request_enrichment(intel_conn, pid)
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

    def __call__(self, request, timeout=30):
        self.requests.append((request.get_method(), request.full_url, request.headers))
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
    assert enrichment.request_enrichment(intel_conn, pid)["state"] == "manual_review_required"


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
    enrichment.request_enrichment(intel_conn, pid, provider=provider)
    enrichment.run_enrichment(intel_conn, pid, provider=provider)
    again = enrichment.request_enrichment(intel_conn, pid, provider=provider)
    assert again["reason"] == "fresh"
    forced = enrichment.request_enrichment(intel_conn, pid, provider=provider, force=True)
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
