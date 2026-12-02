"""Opt-in Postgres parity for the intel store.

Skipped unless TEST_DATABASE_URL points at a reachable Postgres (CI provides
one). Uses a throwaway schema (INTEL_DB_SCHEMA) and drops only that schema.
"""

from __future__ import annotations

import os
import uuid

import pytest

from intel_synthetic import FakeFetcher, MARA_URL, profiles


def _live_postgres_url() -> str | None:
    url = os.getenv("TEST_DATABASE_URL", "").strip()
    if not url:
        return None
    try:
        import psycopg

        with psycopg.connect(url, connect_timeout=5):
            pass
    except Exception:
        return None
    return url


pytestmark = pytest.mark.skipif(_live_postgres_url() is None,
                                reason="set TEST_DATABASE_URL to a reachable Postgres to run this")


@pytest.fixture
def pg_intel(monkeypatch):
    from intel import db, enrichment, website

    url = _live_postgres_url()
    schema = f"intel_test_{uuid.uuid4().hex[:10]}"
    for name in ("DATABASE_URL", "PIPELINE_DATABASE_URL", "CLASSIFICATION_DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("INTEL_DATABASE_URL", url)
    monkeypatch.setenv("INTEL_DB_SCHEMA", schema)
    db.close_pools()
    db.reset_migration_cache()
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()
        enrichment.set_provider_override(None)
        website.set_fetcher_override(None)
        db.close_pools()
        db.reset_migration_cache()
        import psycopg

        with psycopg.connect(url, autocommit=True) as raw:
            raw.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def test_postgres_schema_is_isolated_and_migrations_idempotent(pg_intel):
    from intel import db

    schema = db.schema_name()
    tables = {r["tablename"] for r in pg_intel.execute("SELECT tablename FROM pg_tables WHERE schemaname=?", (schema,))}
    assert {"companies", "people", "signals", "score_runs", "mandates", "jobs"} <= tables
    assert db.migrate(pg_intel) == []
    # Nothing was created in public.
    leaked = pg_intel.execute(
        "SELECT count(*) AS n FROM pg_tables WHERE schemaname='public' AND tablename IN ('score_runs','mandate_versions')"
    ).fetchone()["n"]
    assert leaked == 0


def test_postgres_end_to_end_crawl_enrich_score_mandate(pg_intel):
    from intel import enrichment, entities, jobs, mandates, queries, scoring, website, workspaces

    enrichment.set_provider_override(enrichment.MockEnrichmentProvider(profiles()))
    website.set_fetcher_override(FakeFetcher())
    company_id = entities.upsert_company(pg_intel, domain="vexlor.ai")[0]
    pg_intel.commit()
    jobs.enqueue(pg_intel, "deep_crawl", "deep_crawl", {"company_id": company_id, "reason": "manual"})
    pg_intel.commit()
    results = jobs.run_pending(pg_intel, max_jobs=50)
    assert all(r["status"] in {"succeeded", "deferred"} for r in results), results
    mara = entities.resolve_person(pg_intel, identifiers={"linkedin": MARA_URL})[0]
    assert enrichment.enrichment_state(pg_intel, mara)[0]["state"] == "successfully_enriched"
    run = scoring.latest_runs(pg_intel, "person", mara)["founder_quality"]
    assert scoring.reproduce_run(pg_intel, run["run_id"])["matches"]
    ws = workspaces.ensure_default_workspace(pg_intel)
    mandate = mandates.create_from_template(pg_intel, ws["workspace_id"], "early_stage_enterprise_ai", actor="t")
    mandates.evaluate_and_store(pg_intel, ws["workspace_id"], mandate["mandate_id"], [company_id])
    evaluation = mandates.latest_evaluation(pg_intel, ws["workspace_id"], mandate["mandate_id"], company_id)
    assert evaluation["eligibility"] in {"eligible", "needs_more_information", "ineligible"}
    rank_options = {"workspace_id": ws["workspace_id"], "mandate_id": mandate["mandate_id"], "sort": "thesis_fit"}
    assert queries.rank_companies(pg_intel, **rank_options)["rows"][0]["thesis_fit"] == evaluation["thesis_fit"]
    assert len(queries.rank_people(pg_intel, **rank_options)["rows"]) > 0
    pg_intel.commit()


def test_postgres_job_claim_skips_locked_rows(pg_intel):
    from intel import db, jobs

    for i in range(3):
        jobs.enqueue(pg_intel, "deep_crawl", "deep_crawl", {"i": i})
    pg_intel.commit()
    other = db.connect()
    try:
        first = jobs.claim(pg_intel, queues=["deep_crawl"], worker_id="w1")
        second = jobs.claim(other, queues=["deep_crawl"], worker_id="w2")
        assert first and second and first["job_id"] != second["job_id"]
    finally:
        other.close()


def test_postgres_weekly_deal_flow_publishes_ranked_startup(pg_intel, monkeypatch):
    from datetime import date, datetime, timezone

    from intel import entities, weekly

    monkeypatch.setattr(entities, "utc_now", lambda: "2026-11-25T13:00:00Z")
    person = entities.upsert_person(pg_intel, full_name="Founder Synthetic")[0]
    company = entities.upsert_company(pg_intel, domain="weekly-synthetic.ai")[0]
    entities.link_person_company(pg_intel, person_id=person, company_id=company, relationship_type="co_founder")
    pg_intel.execute("UPDATE people SET quality_score=90, quality_state='scored' WHERE person_id=?", (person,))
    pg_intel.execute("UPDATE companies SET quality_score=70, quality_state='scored' WHERE company_id=?", (company,))
    release = date(2026, 11, 30)
    now = datetime(2026, 11, 30, 5, tzinfo=timezone.utc)
    assert weekly.publish(pg_intel, release, now=now)["startups"] == 1
    assert weekly.publish(pg_intel, release, now=now)["status"] == "already_published"
    [row] = weekly.read_release(pg_intel)["rows"]
    assert row["person_id"] == person and row["company_id"] == company and row["score"] == 80


def test_postgres_apify_dispatch_claims_one_batch(pg_intel, monkeypatch):
    from intel import enrichment, entities, jobs
    from intel_synthetic import TOBIAS_URL

    provider = enrichment.ApifyLinkedInProvider()
    provider.enabled_flag = True
    provider.actor_id = enrichment.HARVEST_PROFILE_ACTOR
    provider.token = "synthetic-token"
    calls = []

    def submit(requests):
        calls.append([r.linkedin_url for r in requests])
        return [enrichment.EnrichmentResult(r.person_id, "pending", external_run_id="synthetic-run") for r in requests]

    monkeypatch.setattr(provider, "submit", submit)
    enrichment.set_provider_override(provider)
    for url, name in ((MARA_URL, "Mara Quintel"), (TOBIAS_URL, "Tobias Wrenfield")):
        pid = entities.upsert_person(pg_intel, full_name=name, identifiers={"linkedin": url})[0]
        enrichment.request_enrichment(pg_intel, pid, reason="manual:test")
    results = jobs.run_pending(pg_intel, queues=["founder_enrichment"])
    assert len(results) == 1 and results[0]["result"]["profiles"] == 2
    assert calls == [[MARA_URL, TOBIAS_URL]]
    assert enrichment.usage_window(pg_intel, "apify", "")["units"] == 2
