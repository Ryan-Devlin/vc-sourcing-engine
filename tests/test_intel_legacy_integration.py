"""Legacy bridges and the full discovery-to-training-label workflow.

The existing pipelines are exercised through their real entry points
(``continuous_pipeline.register_domain_event``,
``classification_store.upsert_classifications``) against isolated temporary
databases; the intel layer only ever reads them.
"""

from __future__ import annotations

import copy
import hashlib

import pandas as pd
import pytest

import classification_store
import common
import continuous_pipeline
from intel import (discovery, enrichment, entities, evaluations, jobs, mandates, pipeline, scoring, signals, website,
                   workspaces)
from intel_synthetic import MARA_URL, TOBIAS_URL, FakeFetcher, days_ago, profiles


@pytest.fixture
def legacy_stores(tmp_path, monkeypatch, intel_conn):
    """Point the legacy pipeline, classification and zone stores at temp files."""
    from zone_universe import database as zone_database

    queue = tmp_path / "pipeline_queue.sqlite3"
    classifications = tmp_path / "classifications.sqlite3"
    zone = tmp_path / "zone.sqlite3"
    monkeypatch.setattr(continuous_pipeline, "QUEUE_DB", queue)
    monkeypatch.setattr(common, "QUEUE_DB", queue)
    monkeypatch.setattr(classification_store, "CLASSIFICATION_DB", classifications)
    monkeypatch.setattr(zone_database, "DATABASE", zone)
    zone_database.connect(zone).close()  # create its schema
    return {"queue": queue, "classifications": classifications, "zone": zone, "intel": intel_conn}


def _hash(path) -> str:
    """Hash of every table's contents (not the raw file: WAL checkpoints by
    unrelated connections legitimately rewrite file bytes)."""
    import gc
    import sqlite3

    gc.collect()
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        digest = hashlib.sha256()
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        for table in tables:
            digest.update(table.encode())
            for row in sorted(conn.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr):
                digest.update(repr(row).encode())
        return digest.hexdigest()
    finally:
        conn.close()


def _certstream(domain: str) -> dict:
    conn = continuous_pipeline.connect_db()
    try:
        return continuous_pipeline.register_domain_event(conn, domain, {".ai", ".com", ".app"})
    finally:
        conn.close()


def _screen(path, **record) -> None:
    base = {
        "domain": "vexlor.ai", "page_title": "Vexlor | Autonomous security agents",
        "meta_description": "Vexlor builds proprietary AI agents for enterprise security operations teams.",
        "homepage_excerpt": ("Trusted by Fortune 500 security teams. Patented detection models run inside your SOC. "
                             "Book a demo. San Francisco.") * 3,
        "routing_bucket": "review", "routing_reason": "substantive_site_scored_for_human_review",
        "glasswing_rating": 82, "word_count": 240, "crawl_status": "success", "final_url": "https://vexlor.ai/",
        "content_source": "network_fetch", "screened_at": days_ago(1),
    }
    base.update(record)
    classification_store.upsert_classifications(pd.DataFrame([base]), path=path)


def _register_rdap(zone_path, domain: str, registered: str) -> None:
    from zone_universe import database as zone_database

    with zone_database.connect(zone_path) as conn:
        conn.execute(
            "INSERT INTO domain_registration(domain,tld,registration_at,lookup_status,checked_at) VALUES (?,?,?,?,?)",
            (domain, domain.rsplit(".", 1)[-1], registered, "ok", days_ago(1)))


# ---------------------------------------------------------------- bridges

def test_screening_bridge_copies_retained_companies_with_dates(legacy_stores):
    conn = legacy_stores["intel"]
    _certstream("vexlor.ai")
    _screen(legacy_stores["classifications"])
    _screen(legacy_stores["classifications"], domain="parked-synthetic.ai", routing_bucket="reject",
            routing_reason="parked_or_for_sale", glasswing_rating=1)
    _screen(legacy_stores["classifications"], domain="thin-synthetic.ai", word_count=3, glasswing_rating=4,
            homepage_excerpt="hi", meta_description="")
    _register_rdap(legacy_stores["zone"], "vexlor.ai", days_ago(40))
    before = {name: _hash(path) for name, path in legacy_stores.items() if name != "intel"}

    result = discovery.run_provider(conn, "legacy_screening", limit=100)
    assert result["status"] == "succeeded"
    companies = [dict(r) for r in conn.execute("SELECT * FROM companies")]
    assert [c["primary_domain"] for c in companies] == ["vexlor.ai"]  # parked and thin sites excluded
    company = entities.get_company(conn, companies[0]["company_id"])
    assert company["name"] == "Vexlor"
    assert company["facts"]["legacy_screening"]["fit_score"] == 82  # opinion carried, labelled as legacy
    domain = conn.execute("SELECT * FROM domains WHERE domain='vexlor.ai'").fetchone()
    assert domain["first_ct_observed_at"] and domain["registered_at"] == days_ago(40) and domain["first_live_at"]
    providers = {r["provider"] for r in conn.execute("SELECT provider FROM discovery_observations")}
    assert providers == {"legacy_screening", "certstream", "rdap"}

    # Idempotent and resumable: the watermark has advanced, a rerun adds nothing.
    again = discovery.run_provider(conn, "legacy_screening", limit=100)
    assert again["observed"] == 0
    # The bridge never writes to a legacy store.
    after = {name: _hash(path) for name, path in legacy_stores.items() if name != "intel"}
    assert before == after


def test_form_d_bridge_creates_company_by_cik_with_funding(legacy_stores):
    import form_d

    conn = legacy_stores["intel"]
    with classification_store.connect_store(legacy_stores["classifications"]) as store:
        form_d._schema(store)
        store.execute(
            "INSERT INTO form_d_filings(accession,cik,company_name,filing_date,filing_url,industry,issuer_year,"
            "offering_amount,amount_sold,domain,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("0001-26-000001", "9990001", "Vexlor Inc", days_ago(15), "https://www.sec.gov/synthetic", "Technology",
             "2025", 3_000_000, 1_500_000, "vexlor.ai", days_ago(14), days_ago(14)))
        store.commit()
    discovery.run_provider(conn, "sec_form_d")
    company_id = entities.resolve_company(conn, identifiers={"cik": "9990001"})
    assert company_id and company_id == entities.resolve_company(conn, domain="vexlor.ai")
    funding = conn.execute("SELECT * FROM funding_events WHERE company_id=?", (company_id,)).fetchone()
    assert funding["amount_usd"] == 1_500_000 and funding["source"] == "sec_form_d"
    assert entities.get_company(conn, company_id)["founded_on"] == "2025"


def test_form_d_only_imports_startup_notices_and_attaches_late_domains(legacy_stores):
    import form_d
    from intel import queries

    conn = legacy_stores["intel"]
    with classification_store.connect_store(legacy_stores["classifications"]) as store:
        form_d._schema(store)
        for acc, cik, name, raw in (
            ("startup", "9990001", "Orchard Robotics Synthetic Inc", "{}"),
            ("fund", "9990002", "Corporate Issuer Synthetic Inc", '{"pooled_fund":true}'),
            ("spv", "9990003", "Synthetic Syndicate SPV LLC", "{}"),
        ):
            store.execute(
                "INSERT INTO form_d_filings(accession,cik,company_name,filing_date,filing_url,industry,entity_type,"
                "issuer_year,offering_amount,created_at,updated_at,raw_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (acc, cik, name, "2026-06-01", "https://www.sec.gov/synthetic", "Technology", "Corporation",
                 "2025", 2_000_000, "2026-06-01", "2026-06-01", raw),
            )
        store.commit()
    result = discovery.run_provider(conn, "sec_form_d")
    assert result["created"] == 1 and result["watermark"].endswith("|startup")
    cid = entities.resolve_company(conn, identifiers={"cik": "9990001"})
    assert cid and not entities.resolve_company(conn, domain="sec.gov")
    detail = queries.company_detail(conn, cid)
    assert detail["primary_domain"] == ""
    assert detail["funding"][0]["amount_usd"] is None
    assert detail["funding"][0]["offering_amount_usd"] == 2_000_000
    assert mandates.company_facts(conn, cid)["company.total_raised_usd"] is None
    with classification_store.connect_store(legacy_stores["classifications"]) as store:
        store.execute("UPDATE form_d_filings SET domain=?,updated_at=? WHERE accession='startup'",
                      ("synthetic-orchard.ai", "2026-06-02"))
        store.commit()
    discovery.run_provider(conn, "sec_form_d")
    detail = queries.company_detail(conn, cid)
    assert detail["primary_domain"] == "synthetic-orchard.ai" and len(detail["funding"]) == 1


def test_unavailable_providers_report_why_and_do_nothing(intel_conn):
    status = {p["provider"]: p for p in discovery.provider_status(intel_conn)}
    assert not status["crunchbase"]["available"] and "CRUNCHBASE_API_KEY" in status["crunchbase"]["unavailable_reason"]
    assert discovery.run_provider(intel_conn, "crunchbase")["status"] == "unavailable"


# ------------------------------------------------------------ full workflow

def test_full_workflow_from_certstream_to_versioned_training_label(legacy_stores, monkeypatch):
    conn = legacy_stores["intel"]
    mock = enrichment.MockEnrichmentProvider(profiles())
    enrichment.set_provider_override(mock)
    website.set_fetcher_override(FakeFetcher())

    # 1. A domain enters through the existing CertStream pipeline.
    registered = _certstream("vexlor.ai")
    assert registered["is_new_domain"]
    # 2. The website is screened by the existing pipeline.
    _screen(legacy_stores["classifications"])
    # 3. A promising company is identified (bridged in, above the crawl threshold).
    discovery.run_provider(conn, "legacy_screening")
    company_id = entities.resolve_company(conn, domain="vexlor.ai")
    priority = website.crawl_priority(conn, entities.get_company(conn, company_id))
    assert priority["priority"] >= 0.5 and not priority["blocked_reason"]
    conn.commit()

    # 4. The deep crawler (scheduled by the job system) finds two founder profiles.
    jobs.enqueue(conn, "deep_crawl", "schedule_deep_crawls", {"limit": 5}, idempotency_key="sched")
    conn.commit()
    jobs.run_pending(conn, queues=["deep_crawl"], max_jobs=10)
    crawl = conn.execute("SELECT * FROM website_crawls WHERE company_id=?", (company_id,)).fetchone()
    assert crawl["status"] == "succeeded" and crawl["reason"] == "threshold" and crawl["linkedin_found"] >= 2

    # 5. Canonical founder entities exist, keyed by canonical LinkedIn URL.
    founders = {m["full_name"]: m for m in entities.team_for_company(conn, company_id)
                if m["relationship_type"] in {"founder", "co_founder"}}
    assert set(founders) == {"Tobias Wrenfield", "Mara Quintel"}
    assert {f["linkedin_url"] for f in founders.values()} == {TOBIAS_URL, MARA_URL}

    # 6. Enrichment jobs were queued for the founders (not for the advisor).
    queued = conn.execute("SELECT payload_json FROM jobs WHERE job_type='enrich_person'").fetchall()
    assert len(queued) == 2

    # 7. Mock provider results populate normalised founder intelligence.
    jobs.run_pending(conn, max_jobs=100)
    tobias = founders["Tobias Wrenfield"]["person_id"]
    mara = founders["Mara Quintel"]["person_id"]
    assert conn.execute("SELECT count(*) AS n FROM employment_history WHERE person_id=?", (tobias,)).fetchone()["n"] == 2
    assert enrichment.enrichment_state(conn, mara)[0]["state"] == "successfully_enriched"

    # 8. Founder signals are generated.
    tobias_signals = {s["signal_type"] for s in signals.list_signals(conn, "person", tobias)}
    assert {"founded_company", "became_founder", "left_employer", "launched_company_domain"} <= tobias_signals
    mara_signals = {s["signal_type"] for s in signals.list_signals(conn, "person", mara)}
    assert {"research_experience", "advanced_technical_degree"} <= mara_signals

    # 9. Founder and company scores are calculated, with explanations.
    person = conn.execute("SELECT * FROM people WHERE person_id=?", (tobias,)).fetchone()
    company = conn.execute("SELECT * FROM companies WHERE company_id=?", (company_id,)).fetchone()
    assert person["quality_score"] > 0 and person["temperature_score"] > 0
    assert company["quality_score"] is not None and company["team_score"] is not None
    runs = scoring.latest_runs(conn, "person", tobias)
    assert {"founder_quality", "founder_temperature", "data_confidence"} <= set(runs)

    # 10–11. Two mandates, different results, no re-crawl and no re-enrichment.
    alpha = workspaces.create_workspace(conn, slug="alpha", name="Alpha", firm_name="Alpha Ventures (synthetic)")
    investor = workspaces.add_member(conn, alpha["workspace_id"], handle="iris", role="analyst", actor="t")
    workspaces.update_workspace_settings(conn, alpha["workspace_id"], {"blind_review": True}, actor="t")
    enterprise = mandates.create_from_template(conn, alpha["workspace_id"], "early_stage_enterprise_ai", actor="t")
    deep = mandates.create_from_template(conn, alpha["workspace_id"], "deep_tech", actor="t")
    calls_before, crawls_before = len(mock.calls), conn.execute("SELECT count(*) AS n FROM website_crawls").fetchone()["n"]
    for m in (enterprise, deep):
        mandates.evaluate_and_store(conn, alpha["workspace_id"], m["mandate_id"], [company_id])
    e1 = mandates.latest_evaluation(conn, alpha["workspace_id"], enterprise["mandate_id"], company_id)
    e2 = mandates.latest_evaluation(conn, alpha["workspace_id"], deep["mandate_id"], company_id)
    assert (e1["eligibility"], e1["thesis_fit"]) != (e2["eligibility"], e2["thesis_fit"])
    assert e1["result"]["explanation"] and e2["result"]["explanation"]
    assert len(mock.calls) == calls_before
    assert conn.execute("SELECT count(*) AS n FROM website_crawls").fetchone()["n"] == crawls_before

    # 12. An investor submits a blind evaluation; scores are absent beforehand.
    blind = evaluations.review_payload(conn, alpha["workspace_id"], investor["member_id"], "company", company_id)
    assert not blind["revealed"] and "scores" not in blind and "mandate_evaluations" not in blind
    evaluations.submit_evaluation(
        conn, workspace_id=alpha["workspace_id"], member_id=investor["member_id"], entity_type="company",
        entity_id=company_id, ratings={"overall": 4, "technical_defensibility": 4}, verdict="worth_outreach",
        confidence=4, mandate_id=enterprise["mandate_id"], notes="Synthetic evaluation")

    # 13. Scores and explanations become visible.
    revealed = evaluations.review_payload(conn, alpha["workspace_id"], investor["member_id"], "company", company_id)
    assert revealed["revealed"] and revealed["scores"]["company_quality"]["contributions"]
    assert {m["name"] for m in revealed["mandate_evaluations"]} == {"Early-stage enterprise AI", "Deep tech"}

    # 14. Stored as versioned training data.
    label = evaluations.training_export(conn, alpha["workspace_id"])[0]
    assert label["blind"] and label["first_verdict"] == "worth_outreach"
    assert label["mandate_version_id"] == f"{enterprise['mandate_id']}:v1"
    assert label["score_snapshot_at_first_rating"]["company_quality"]["config_id"] == "company_quality:standard:v1"
    assert {o["label_type"] for o in label["outcomes"]} == {"investor_interest"}

    # 15. A later founder snapshot produces a new career signal.
    old_temperature = scoring.latest_runs(conn, "person", mara)["founder_temperature"]
    updated = copy.deepcopy(profiles())
    updated[MARA_URL]["publications"].append({"title": "Agentic SOC triage at scale", "year": days_ago(0)[:4]})
    updated[MARA_URL]["headline"] = "Co-founder & CTO at Vexlor"
    enrichment.set_provider_override(enrichment.MockEnrichmentProvider(updated))
    enrichment.request_enrichment(conn, mara, reason="test_refresh", force=True)
    conn.commit()
    jobs.run_pending(conn, max_jobs=100)
    new_events = {r["event_type"] for r in conn.execute(
        "SELECT event_type FROM career_events WHERE person_id=? AND from_snapshot_id<>''", (mara,))}
    assert "published_work" in new_events
    assert "published_technical_work" in {s["signal_type"] for s in signals.list_signals(conn, "person", mara)}

    # 16. Relevant scores were recalculated; historical scores remain.
    history = scoring.score_history(conn, "person", mara, score_kind="founder_temperature")
    assert len(history) >= 2 and history[-1]["run_id"] == old_temperature["run_id"]
    assert history[0]["score"] > old_temperature["score"]
    assert scoring.reproduce_run(conn, old_temperature["run_id"])["matches"]
    # The investor's label still points at the scores they saw, not the new ones.
    assert evaluations.training_export(conn, alpha["workspace_id"])[0]["score_snapshot_at_first_rating"] == \
        label["score_snapshot_at_first_rating"]
