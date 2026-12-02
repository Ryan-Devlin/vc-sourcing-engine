"""Job handlers and the scheduler tick that chain the layers together.

    discovery ─► deep_crawl ─► enrich_person ─► detect_and_score ─► mandate evaluation
                      └──────────────────────────────►┘

Each handler does one layer's work and enqueues the next step with an
idempotency key, so a retried job never double-enqueues downstream work.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from typing import Any

from . import (discovery, enrichment, entities, jobs, maintenance, mandates, rdap, retention, scoring, settings, signals,
               website, weekly)
from .util import as_bool, eastern_today


def _hour_key() -> str:
    # Hour keys stay UTC: an Eastern clock repeats an hour each November.
    return datetime.now(timezone.utc).strftime("%Y%m%d%H")


# ----------------------------------------------------------------- handlers

@jobs.register("run_provider")
def handle_run_provider(conn, payload: dict, job: dict) -> dict:
    result = discovery.run_provider(conn, payload["provider"], limit=int(payload.get("limit", 500)))
    conn.commit()
    # New/updated companies are picked up by the dirty sweep, which is cheap
    # and avoids threading entity ids through the provider interface.
    if result.get("created"):
        jobs.enqueue(conn, "score_calculation", "sweep_dirty", {"limit": 500},
                     coalesce_key="sweep_dirty", priority=150)
    return result


@jobs.register("deep_crawl")
def handle_deep_crawl(conn, payload: dict, job: dict) -> dict:
    result = website.deep_crawl_company(conn, payload["company_id"], reason=payload.get("reason", "threshold"),
                                        priority=float(payload.get("priority", 0)), release_before_fetch=True)
    if result["status"] == "failed":
        disqualified = retention.check_website(conn, payload["company_id"])
        return {**result, "disqualified": disqualified} if disqualified else result
    if result["status"] == "skipped":
        return result
    config = settings.get(conn, "enrichment")
    roles = set(config["auto_enqueue_roles"])
    provider = enrichment.active_provider()
    auto_enrich = config["auto_enqueue_founders"] and (
        not isinstance(provider, enrichment.ApifyLinkedInProvider)
        or (provider.validated and as_bool(os.getenv("APIFY_AUTO_ENRICH_FOUNDERS", "true")))
    )
    queued = 0
    for person_id in result.get("person_ids", []):
        rel = conn.execute("SELECT relationship_type FROM company_people WHERE company_id=? AND person_id=?",
                           (payload["company_id"], person_id)).fetchone()
        if auto_enrich and rel and rel["relationship_type"] in roles:
            state = enrichment.request_enrichment(conn, person_id, provider=provider,
                                                  reason=f"deep_crawl:{result.get('crawl_id')}")
            queued += int(state.get("state") == "queued")
        enqueue_detect(conn, "person", person_id)
    enqueue_detect(conn, "company", payload["company_id"])
    return {**result, "enrichment_queued": queued}


@jobs.register("enrich_person")
def handle_enrich_person(conn, payload: dict, job: dict) -> dict:
    provider = enrichment.active_provider()
    requested = payload.get("provider")
    if requested and requested != provider.name:
        return {"state": "queued", "retry_after_seconds": 3600, "reason": "Requested enrichment provider is inactive"}
    if isinstance(provider, enrichment.ApifyLinkedInProvider):
        result = enrichment.start_apify_batch(conn, provider, payload["person_id"], job["job_id"])
    else:
        result = enrichment.run_enrichment(conn, payload["person_id"], provider=provider, job_id=job["job_id"])
    if result.get("retry_after_seconds"):
        return result
    if result.get("state") in enrichment.TERMINAL_OK or result.get("state") == "unchanged":
        enqueue_detect(conn, "person", payload["person_id"])
    return result


@jobs.register("poll_apify_batch")
def handle_poll_apify_batch(conn, payload: dict, job: dict) -> dict:
    provider = enrichment.active_provider()
    if not isinstance(provider, enrichment.ApifyLinkedInProvider):
        return {"state": "running", "retry_after_seconds": 3600, "reason": "Apify disabled"}
    result = enrichment.finish_apify_batch(conn, provider, payload, job["job_id"])
    for person_id in result.get("person_ids", []):
        enqueue_detect(conn, "person", person_id)
    return result


@jobs.register("detect_and_score")
def handle_detect_and_score(conn, payload: dict, job: dict) -> dict:
    return detect_and_score(conn, payload["entity_type"], payload["entity_id"], trigger=payload.get("trigger", "incremental"))


@jobs.register("score_batch")
def handle_score_batch(conn, payload: dict, job: dict) -> dict:
    done = 0
    for entity_id in payload.get("ids", []):
        detect_and_score(conn, payload["entity_type"], entity_id, trigger=f"bulk:{payload.get('reason', '')}",
                         cascade=False)
        done += 1
    return {"scored": done}


@jobs.register("evaluate_mandate")
def handle_evaluate_mandate(conn, payload: dict, job: dict) -> dict:
    workspace_id, mandate_id = payload["workspace_id"], payload["mandate_id"]
    if payload.get("company_ids") is not None:
        return mandates.evaluate_and_store(conn, workspace_id, mandate_id, payload["company_ids"])
    mandate = mandates.get_mandate(conn, workspace_id, mandate_id)
    version_id = payload.get("mandate_version_id") or mandate["mandate_version_id"]
    batch_size = 100
    company_ids = [r["company_id"] for r in conn.execute(
        "SELECT company_id FROM companies WHERE status='active' AND company_id>? ORDER BY company_id LIMIT ?",
        (payload.get("after", ""), batch_size + 1),
    )]
    result = mandates.evaluate_and_store(conn, workspace_id, mandate_id, company_ids[:batch_size],
                                         expected_version=version_id)
    if result.get("status") != "superseded" and len(company_ids) > batch_size:
        mandates.enqueue_refresh(conn, mandate, after=company_ids[batch_size - 1])
    return result


@jobs.register("schedule_deep_crawls")
def handle_schedule_deep_crawls(conn, payload: dict, job: dict) -> dict:
    candidates = website.select_crawl_candidates(conn, limit=int(payload.get("limit", 25)))
    for item in candidates:
        # The website_crawls row is written by the crawl itself when it runs.
        jobs.enqueue(conn, "deep_crawl", "deep_crawl",
                     {"company_id": item["company_id"], "reason": item["reason"], "priority": item["priority"]},
                     idempotency_key=f"crawl:{item['company_id']}:{eastern_today()}",
                     priority=50 if item["reason"] == "threshold" else 120)
    return {"queued": len(candidates), "exploration": sum(1 for c in candidates if c["reason"] == "exploration")}


@jobs.register("refresh_enrichment")
def handle_refresh_enrichment(conn, payload: dict, job: dict) -> dict:
    stale = enrichment.mark_stale(conn)
    provider = enrichment.active_provider()
    limit = enrichment.scheduled_refresh_limit(provider, int(payload.get("limit", 100)))
    if not limit or not provider.status().enabled:
        return {"stale_marked": stale, "refresh_requested": 0}
    ok, reason = enrichment.budget_check(conn, provider, 1, include_concurrency=False)
    if not ok:
        return {"stale_marked": stale, "refresh_requested": 0, "reason": reason}
    baselines = []
    if isinstance(provider, enrichment.ApifyLinkedInProvider) and provider.validated:
        baselines = enrichment.watched_research_baselines(conn, provider=provider.name, limit=min(2, limit))
    due = enrichment.due_for_refresh(conn, provider=provider.name, limit=limit - len(baselines))
    requested = 0
    for person_id in [*baselines, *due]:
        result = enrichment.request_enrichment(conn, person_id, reason="scheduled_refresh", force=True, provider=provider)
        requested += int(bool(result.get("job_id")))
    return {"stale_marked": stale, "refresh_requested": requested, "watch_baselines": len(baselines)}


@jobs.register("sweep_dirty")
def handle_sweep_dirty(conn, payload: dict, job: dict) -> dict:
    return sweep_dirty(conn, limit=int(payload.get("limit", 500)))


@jobs.register("freshness_rescore")
def handle_freshness_rescore(conn, payload: dict, job: dict) -> dict:
    """Temperature decays with time even when nothing new is observed."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(payload.get("older_than_days", 7)))).isoformat()
    done = 0
    for table, pk, etype in (("people", "person_id", "person"), ("companies", "company_id", "company")):
        for row in conn.execute(
            f"SELECT {pk} AS id FROM {table} WHERE status='active' AND temperature_score>0 AND scored_at<>'' AND scored_at<? LIMIT ?",
            (cutoff, int(payload.get("limit", 500)))).fetchall():
            scoring.score_entity(conn, etype, row["id"], trigger="freshness")
            done += 1
    return {"rescored": done}


@jobs.register("rdap_lookup")
def handle_rdap_lookup(conn, payload: dict, job: dict) -> dict:
    result = rdap.run_batch(conn, limit=int(payload.get("limit", 40)))
    # Registration dates feed company temperature; rescore what changed.
    if result.get("registered") or result.get("from_zone_cache"):
        jobs.enqueue(conn, "score_calculation", "sweep_dirty", {"limit": 500}, coalesce_key="sweep_dirty")
    return result


@jobs.register("maintenance")
def handle_maintenance(conn, payload: dict, job: dict) -> dict:
    return {"pruned": maintenance.prune(conn), "retention": retention.prune(conn)}


@jobs.register("publish_weekly_deal_flow")
def handle_publish_weekly_deal_flow(conn, payload: dict, job: dict) -> dict:
    return weekly.publish(conn, date.fromisoformat(payload["release_date"]))


# --------------------------------------------------------------- operations

def enqueue_detect(conn, entity_type: str, entity_id: str, *, trigger: str = "incremental") -> str:
    # Coalesced, not idempotent: a change that arrives after the previous
    # detection started must still be detected.
    return jobs.enqueue(conn, "signal_detection", "detect_and_score",
                        {"entity_type": entity_type, "entity_id": entity_id, "trigger": trigger},
                        coalesce_key=f"detect:{entity_type}:{entity_id}")


def detect_and_score(conn, entity_type: str, entity_id: str, *, trigger: str = "incremental",
                     cascade: bool = True) -> dict[str, Any]:
    table, key = ("people", "person_id") if entity_type == "person" else ("companies", "company_id")
    row = conn.execute(f"SELECT status FROM {table} WHERE {key}=?", (entity_id,)).fetchone()
    if not row or row["status"] != "active":
        # Deleted, merged or disqualified since the job was queued: nothing to score.
        return {"skipped": "not_active"}
    if entity_type == "person":
        detected = signals.detect_person_signals(conn, entity_id)
    else:
        detected = signals.detect_company_signals(conn, entity_id)
    scores = scoring.score_entity(conn, entity_type, entity_id, trigger=trigger)
    evaluated = 0
    if entity_type == "company":
        evaluated = mandates.evaluate_company_all_mandates(conn, entity_id)
    elif cascade:
        # A founder's new score changes their companies' team strength.
        for link in conn.execute("SELECT company_id FROM company_people WHERE person_id=?", (entity_id,)).fetchall():
            signals.detect_company_signals(conn, link["company_id"])
            scoring.score_entity(conn, "company", link["company_id"], trigger=f"team_change:{entity_id}")
            evaluated += mandates.evaluate_company_all_mandates(conn, link["company_id"])
    return {"signals": detected, "scores": {k: (v.get("score") if isinstance(v, dict) else v) for k, v in scores.items()},
            "mandate_evaluations": evaluated}


def sweep_dirty(conn, *, limit: int = 500) -> dict[str, Any]:
    """Score entities that changed since they were last scored."""
    done = 0
    # A company can use founder evidence from the same provider batch.
    for table, pk, etype in (("people", "person_id", "person"), ("companies", "company_id", "company")):
        rows = conn.execute(
            f"SELECT {pk} AS id FROM {table} WHERE status='active' AND (scored_at='' OR updated_at>scored_at) "
            f"ORDER BY updated_at LIMIT ?", (int(limit),)).fetchall()
        for row in rows:
            detect_and_score(conn, etype, row["id"], trigger="sweep", cascade=False)
            done += 1
    return {"scored": done}


def tick(conn) -> dict[str, Any]:
    """Enqueue periodic work. Idempotency keys make repeated ticks harmless."""
    hour = _hour_key()
    day = eastern_today()
    queued = []
    disabled = {r["provider"] for r in conn.execute("SELECT provider FROM provider_state WHERE enabled=0")}
    current_hour = int(datetime.now(timezone.utc).timestamp() // 3600)
    for name in discovery.provider_names():
        if name in disabled:
            continue
        provider = discovery.get_provider(name)
        ok, _ = provider.available()
        if ok:
            interval = getattr(provider, "interval_hours", None)
            window = f"{interval}h:{current_hour // interval}" if interval else hour
            queued.append(jobs.enqueue(conn, "domain_discovery", "run_provider",
                                       {"provider": name, "limit": getattr(provider, "batch_limit", 500)},
                                       idempotency_key=f"provider:{name}:{window}"))
    queued.append(jobs.enqueue(conn, "deep_crawl", "schedule_deep_crawls", {"limit": 25},
                               idempotency_key=f"schedule_crawls:{hour}"))
    queued.append(jobs.enqueue(conn, "founder_enrichment", "refresh_enrichment", {"limit": 100},
                               idempotency_key=f"refresh_enrichment:{day}"))
    queued.append(jobs.enqueue(conn, "score_calculation", "sweep_dirty", {"limit": 500},
                               idempotency_key=f"sweep:{hour}"))
    queued.append(jobs.enqueue(conn, "score_calculation", "freshness_rescore", {"older_than_days": 7},
                               idempotency_key=f"freshness:{day}"))
    queued.append(jobs.enqueue(conn, "domain_verification", "rdap_lookup", {"limit": 40},
                               idempotency_key=f"rdap:{hour}"))
    queued.append(jobs.enqueue(conn, "maintenance", "maintenance", {}, idempotency_key=f"maintenance:{day}",
                               priority=300))
    release = weekly.due_release(conn)
    if release is not None:
        published_on = release.isoformat()
        # Coalesce rather than "once ever": a release whose job died must be
        # retried on a later tick, or every following week would stall behind
        # it. Publishing is itself idempotent per release date.
        queued.append(jobs.enqueue(conn, "score_calculation", "publish_weekly_deal_flow", {"release_date": published_on},
                                   coalesce_key=f"weekly_deal_flow:{published_on}", priority=140))
    conn.commit()
    return {"enqueued": len(queued)}


def add_and_process_company(conn, domain: str, *, actor: str, crawl: bool = True) -> dict[str, Any]:
    """Convenience for manual adds: ingest, then enqueue a crawl."""
    from .providers.manual import add_company

    result = add_company(conn, domain=domain, actor=actor)
    company_id = result.get("company_id") or entities.resolve_company(conn, domain=domain)
    if crawl and company_id:
        jobs.enqueue(conn, "deep_crawl", "deep_crawl", {"company_id": company_id, "reason": "manual"},
                     idempotency_key=f"crawl:{company_id}:{eastern_today()}", priority=10)
    return {**result, "company_id": company_id}
