"""Operational and score-evaluation analytics.

The sourcing funnel is a *cohort* funnel: it takes the companies first
observed in a window and follows that same set forward through each stage,
so a stage's count is always a subset of the stage before it and conversion
rates compare like with like. Every stage is a query over real tables.

Score evaluation never treats "not rated" as a negative label: rates are
computed over evaluated entities only, and coverage (how many were rated) is
reported beside every rate.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from .util import as_bool, loads

POSITIVE_VERDICTS = ("strong_opportunity", "worth_outreach")


def _since(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _count(conn, sql: str, params: tuple = ()) -> int:
    return int(conn.execute(sql, params).fetchone()["n"])


def overview(conn, workspace_id: str) -> dict[str, Any]:
    week = _since(7)
    return {
        "discovery": {
            "observations": _count(conn, "SELECT count(*) AS n FROM discovery_observations"),
            "observations_7d": _count(conn, "SELECT count(*) AS n FROM discovery_observations WHERE created_at>=?", (week,)),
            "domains": _count(conn, "SELECT count(*) AS n FROM domains"),
            "companies": _count(conn, "SELECT count(*) AS n FROM companies WHERE status='active'"),
            "companies_7d": _count(conn, "SELECT count(*) AS n FROM companies WHERE status='active' AND created_at>=?", (week,)),
            "people": _count(conn, "SELECT count(*) AS n FROM people WHERE status='active'"),
            "duplicate_observations": _count(conn, "SELECT COALESCE(SUM(duplicates),0) AS n FROM provider_runs"),
            "by_source": [dict(r) for r in conn.execute(
                "SELECT provider, count(*) AS observations, count(DISTINCT entity_id) AS companies FROM discovery_observations "
                "GROUP BY provider ORDER BY observations DESC")],
        },
        "enrichment": {
            "companies_crawled": _count(conn, "SELECT count(DISTINCT company_id) AS n FROM website_crawls WHERE status IN ('succeeded','needs_browser_render')"),
            "crawls_failed": _count(conn, "SELECT count(*) AS n FROM website_crawls WHERE status='failed'"),
            "founders_identified": _count(conn, "SELECT count(DISTINCT person_id) AS n FROM company_people WHERE relationship_type IN ('founder','co_founder')"),
            "linkedin_profiles": _count(conn, "SELECT count(*) AS n FROM person_identifiers WHERE scheme='linkedin'"),
            "states": {r["state"]: int(r["n"]) for r in conn.execute(
                "SELECT state, count(*) AS n FROM person_enrichment GROUP BY state")},
            "avg_person_completeness": float(conn.execute(
                "SELECT COALESCE(AVG(data_completeness),0) AS v FROM people WHERE status='active'").fetchone()["v"]),
            "avg_company_completeness": float(conn.execute(
                "SELECT COALESCE(AVG(data_completeness),0) AS v FROM companies WHERE status='active'").fetchone()["v"]),
        },
        "providers": provider_usage(conn),
        "investment": investment_metrics(conn, workspace_id),
    }


def provider_usage(conn, days: int = 30) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT provider, operation, SUM(units) AS units, SUM(cost_usd) AS cost_usd, count(*) AS calls FROM provider_usage "
        "WHERE occurred_at>=? GROUP BY provider, operation ORDER BY cost_usd DESC", (_since(days),))] + [
        {"provider": "llm:" + r["model"], "operation": r["task"], "units": int(r["calls"]), "cost_usd": float(r["cost"] or 0),
         "calls": int(r["calls"])}
        for r in conn.execute("SELECT model, task, count(*) AS calls, SUM(cost_usd) AS cost FROM llm_calls WHERE created_at>=? "
                              "GROUP BY model, task", (_since(days),))
    ]


def investment_metrics(conn, workspace_id: str) -> dict[str, Any]:
    mandates = [dict(r) for r in conn.execute(
        "SELECT m.mandate_id, m.name, m.active, "
        "SUM(CASE WHEN me.eligibility='eligible' THEN 1 ELSE 0 END) AS eligible, "
        "SUM(CASE WHEN me.eligibility='needs_more_information' THEN 1 ELSE 0 END) AS needs_info, "
        "SUM(CASE WHEN me.eligibility='ineligible' THEN 1 ELSE 0 END) AS ineligible "
        "FROM mandates m LEFT JOIN mandate_evaluations me ON me.mandate_id=m.mandate_id AND me.is_latest=1 "
        "WHERE m.workspace_id=? AND m.archived=0 GROUP BY m.mandate_id, m.name, m.active", (workspace_id,))]
    verdicts = {r["verdict"]: int(r["n"]) for r in conn.execute(
        "SELECT verdict, count(*) AS n FROM investor_evaluations WHERE workspace_id=? GROUP BY verdict", (workspace_id,))}
    outreach = {r["status"]: int(r["n"]) for r in conn.execute(
        "SELECT status, count(*) AS n FROM outreach_records WHERE workspace_id=? GROUP BY status", (workspace_id,))}
    return {
        "mandates": mandates,
        "high_quality_founders": _count(conn, "SELECT count(*) AS n FROM people WHERE status='active' AND quality_score>=60 AND quality_state<>'insufficient_data'"),
        "high_temperature_founders": _count(conn, "SELECT count(*) AS n FROM people WHERE status='active' AND temperature_score>=50"),
        "high_quality_companies": _count(conn, "SELECT count(*) AS n FROM companies WHERE status='active' AND quality_score>=60 AND quality_state<>'insufficient_data'"),
        "awaiting_review": _count(conn,
            "SELECT count(DISTINCT me.entity_id) AS n FROM mandate_evaluations me JOIN mandates m ON m.mandate_id=me.mandate_id "
            "WHERE me.workspace_id=? AND me.is_latest=1 AND m.active=1 AND me.eligibility='eligible' AND NOT EXISTS (SELECT 1 FROM "
            "investor_evaluations e WHERE e.workspace_id=me.workspace_id AND e.entity_type='company' AND e.entity_id=me.entity_id)",
            (workspace_id,)),
        "verdicts": verdicts,
        "outreach": outreach,
    }


def funnel(conn, workspace_id: str, *, cohort_days: int = 90) -> dict[str, Any]:
    since = _since(cohort_days)
    cohort = "SELECT company_id FROM companies WHERE status='active' AND first_observed_at>=?"
    stages = [
        ("Discovered companies", f"SELECT count(*) AS n FROM ({cohort}) k", (since,)),
        ("Valid websites", f"SELECT count(*) AS n FROM ({cohort}) k JOIN companies c ON c.company_id=k.company_id "
                           "JOIN domains d ON d.domain=c.primary_domain WHERE d.first_live_at<>''", (since,)),
        ("Screened", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN discovery_observations o ON "
                     "o.entity_type='company' AND o.entity_id=k.company_id AND o.event_type='screened'", (since,)),
        ("Deep crawled", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN website_crawls w ON "
                         "w.company_id=k.company_id AND w.status<>'failed'", (since,)),
        ("Founders identified", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN company_people cp ON "
                                "cp.company_id=k.company_id AND cp.relationship_type IN ('founder','co_founder')", (since,)),
        ("Founders enriched", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN company_people cp ON "
                              "cp.company_id=k.company_id JOIN person_enrichment pe ON pe.person_id=cp.person_id AND pe.state "
                              "IN ('successfully_enriched','partially_enriched')", (since,)),
        ("Scored", f"SELECT count(*) AS n FROM ({cohort}) k JOIN companies c ON c.company_id=k.company_id "
                   "WHERE c.quality_score IS NOT NULL", (since,)),
        ("Mandate-qualified", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN mandate_evaluations me ON "
                              "me.entity_id=k.company_id AND me.is_latest=1 AND me.workspace_id=? AND me.eligibility='eligible'",
         (since, workspace_id)),
        ("Investor evaluated", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN investor_evaluations e ON "
                               "e.entity_type='company' AND e.entity_id=k.company_id AND e.workspace_id=?", (since, workspace_id)),
        ("Outreach sent", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN outreach_records o ON "
                          "o.company_id=k.company_id AND o.workspace_id=? AND o.sent_confirmed_at<>''", (since, workspace_id)),
        ("Meetings", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN outcome_labels l ON l.entity_type='company' "
                     "AND l.entity_id=k.company_id AND l.workspace_id=? AND l.label_type='meeting_booked'", (since, workspace_id)),
        ("Diligence", f"SELECT count(DISTINCT k.company_id) AS n FROM ({cohort}) k JOIN outcome_labels l ON l.entity_type='company' "
                      "AND l.entity_id=k.company_id AND l.workspace_id=? AND l.label_type='diligence_initiated'", (since, workspace_id)),
    ]
    rows = []
    previous = None
    top = None
    for label, sql, params in stages:
        count = _count(conn, sql, params)
        top = count if top is None else top
        rows.append({"stage": label, "count": count,
                     "from_previous": round(count / previous, 4) if previous else None,
                     "from_top": round(count / top, 4) if top else None})
        previous = count
    return {"cohort": f"companies first observed in the last {cohort_days} days", "since": since, "stages": rows}


def score_calibration(conn, workspace_id: str, *, entity_type: str = "company", score_kind: str = "quality") -> dict[str, Any]:
    """Positive-verdict rate by score band, over evaluated entities only.

    Uses the score the investor could see at first rating (from the
    evaluation's snapshot), so later recalculation does not leak into the
    analysis.
    """
    kind_key = {"person": {"quality": "founder_quality", "temperature": "founder_temperature"},
                "company": {"quality": "company_quality", "temperature": "company_temperature"}}[entity_type][score_kind]
    bands: dict[str, dict[str, int]] = {}
    rated = 0
    for row in conn.execute(
        "SELECT e.evaluation_id, e.verdict, r.payload_json FROM investor_evaluations e JOIN evaluation_revisions r ON "
        "r.evaluation_id=e.evaluation_id AND r.revision=1 WHERE e.workspace_id=? AND e.entity_type=?",
        (workspace_id, entity_type)):
        payload = loads(row["payload_json"], {})
        score = ((payload.get("score_snapshot") or {}).get(kind_key) or {}).get("score")
        if score is None:
            continue
        rated += 1
        band = f"{int(min(float(score), 99.999) // 20) * 20}-{int(min(float(score), 99.999) // 20) * 20 + 19}"
        bucket = bands.setdefault(band, {"evaluated": 0, "positive": 0})
        bucket["evaluated"] += 1
        bucket["positive"] += int(payload.get("verdict") in POSITIVE_VERDICTS)
    return {"score_kind": kind_key, "evaluated": rated,
            "bands": [{"band": b, **v, "positive_rate": round(v["positive"] / v["evaluated"], 4)} for b, v in sorted(bands.items())]}


def signal_usefulness(conn, workspace_id: str, *, entity_type: str = "company") -> list[dict[str, Any]]:
    """For each signal type: positive-verdict rate among evaluated entities
    with vs. without the signal. Descriptive only — not causal, and small
    samples are flagged."""
    evaluated = {r["entity_id"]: r["verdict"] in POSITIVE_VERDICTS for r in conn.execute(
        "SELECT entity_id, verdict FROM investor_evaluations WHERE workspace_id=? AND entity_type=?", (workspace_id, entity_type))}
    if not evaluated:
        return []
    signal_map: dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT signal_type, entity_id FROM signals WHERE entity_type=? AND active=1", (entity_type,)):
        if row["entity_id"] in evaluated:
            signal_map.setdefault(row["signal_type"], set()).add(row["entity_id"])
    result = []
    for signal_type, with_ids in sorted(signal_map.items()):
        without = [e for e in evaluated if e not in with_ids]
        with_rate = sum(evaluated[e] for e in with_ids) / len(with_ids)
        without_rate = (sum(evaluated[e] for e in without) / len(without)) if without else None
        result.append({"signal_type": signal_type, "with_signal": len(with_ids), "with_positive_rate": round(with_rate, 4),
                       "without_signal": len(without), "without_positive_rate": round(without_rate, 4) if without_rate is not None else None,
                       "lift": round(with_rate - without_rate, 4) if without_rate is not None else None,
                       "small_sample": len(with_ids) < 20 or len(without) < 20})
    return result


def investor_agreement(conn, workspace_id: str) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT entity_type, entity_id, member_id, verdict FROM investor_evaluations WHERE workspace_id=?", (workspace_id,)).fetchall()
    by_entity: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        by_entity.setdefault((row["entity_type"], row["entity_id"]), []).append(row["verdict"] in POSITIVE_VERDICTS)
    pairs = agree = 0
    for verdicts in by_entity.values():
        for i in range(len(verdicts)):
            for j in range(i + 1, len(verdicts)):
                pairs += 1
                agree += int(verdicts[i] == verdicts[j])
    return {"entities_with_multiple_reviews": sum(1 for v in by_entity.values() if len(v) > 1), "pairs": pairs,
            "agreement_rate": round(agree / pairs, 4) if pairs else None}


def source_quality(conn, workspace_id: str, *, cohort_days: int = 90) -> list[dict[str, Any]]:
    rows = conn.execute(
        "WITH cohort AS ("
        "SELECT c.company_id, "
        "CASE WHEN EXISTS (SELECT 1 FROM mandate_evaluations me JOIN mandates m ON m.mandate_id=me.mandate_id "
        "JOIN mandate_versions v ON v.mandate_id=m.mandate_id AND v.version=m.current_version "
        "WHERE me.entity_type='company' AND me.entity_id=c.company_id AND me.workspace_id=? AND m.workspace_id=me.workspace_id "
        "AND m.active=1 AND m.archived=0 AND me.is_latest=1 AND me.mandate_version_id=v.mandate_version_id "
        "AND me.eligibility='eligible') THEN 1 ELSE 0 END AS eligible, "
        "CASE WHEN EXISTS (SELECT 1 FROM investor_evaluations e WHERE e.entity_type='company' AND e.entity_id=c.company_id "
        "AND e.workspace_id=?) THEN 1 ELSE 0 END AS evaluated, "
        "CASE WHEN EXISTS (SELECT 1 FROM investor_evaluations e WHERE e.entity_type='company' AND e.entity_id=c.company_id "
        "AND e.workspace_id=? AND e.verdict IN ('strong_opportunity','worth_outreach')) THEN 1 ELSE 0 END AS positive "
        "FROM companies c WHERE c.status='active' AND COALESCE(NULLIF(c.first_observed_at,''),c.created_at)>=?"
        "), source_companies AS ("
        "SELECT DISTINCT o.provider, k.company_id, k.eligible, k.evaluated, k.positive "
        "FROM cohort k JOIN discovery_observations o ON o.entity_type='company' AND o.entity_id=k.company_id "
        "WHERE o.event_type IN ('discovered','screened','roster_listing','public_product_demo','manual_addition','imported') "
        "OR (o.provider='sec_form_d' AND o.event_type='funding_disclosed')) "
        "SELECT provider, COUNT(*) AS companies, SUM(eligible) AS eligible, SUM(evaluated) AS evaluated, "
        "SUM(positive) AS positive, SUM(eligible * positive) AS shortlisted "
        "FROM source_companies GROUP BY provider ORDER BY shortlisted DESC, eligible DESC, companies DESC, provider",
        (workspace_id, workspace_id, workspace_id, _since(cohort_days)),
    ).fetchall()
    return [{**dict(row), "match_rate": round(row["eligible"] / row["companies"], 4),
             "positive_rate_of_evaluated": round(row["positive"] / row["evaluated"], 4) if row["evaluated"] else None}
            for row in rows]


def _legacy_claude_usage(since: str) -> tuple[int | None, int | None]:
    from .providers.legacy import _pipeline_read_connection

    conn = None
    try:
        conn = _pipeline_read_connection()
        if conn is not None:
            row = conn.execute(
                "SELECT COUNT(*) AS calls, COUNT(NULLIF(domain,'')) - COUNT(DISTINCT NULLIF(domain,'')) AS repeats "
                "FROM claude_calls WHERE called_at>=?", (since,),
            ).fetchone()
            return int(row["calls"]), int(row["repeats"])
    except Exception:
        # Older/standalone installations may have no readable legacy store.
        pass
    finally:
        if conn is not None:
            conn.close()
    return None, None


def spend_report(conn, *, days: int = 30) -> dict[str, Any]:
    """Installation-wide usage. A missing charge is represented by an unpriced unit."""
    from continuous_pipeline import claude_limits

    from . import enrichment, llm
    from .providers.crunchbase import CrunchbaseProvider, daily_company_limit

    since = _since(days)
    provider = enrichment.active_provider()
    apify = provider if isinstance(provider, enrichment.ApifyLinkedInProvider) else enrichment.ApifyLinkedInProvider()
    crunchbase = CrunchbaseProvider()
    crunchbase_state = conn.execute("SELECT enabled FROM provider_state WHERE provider='crunchbase'").fetchone()
    tracked = {
        "apify": {"provider": "apify", "unit": "profiles", "calls": 0, "units": 0,
                  "reported_usd": None, "estimated_usd": None, "unpriced_units": 0,
                  "daily_limit": apify.daily_limit, "monthly_limit_usd": apify.monthly_budget,
                  "configured": provider.name == "apify" and apify.status().enabled},
        "crunchbase": {"provider": "crunchbase", "unit": "requests", "calls": 0, "units": 0,
                       "reported_usd": None, "estimated_usd": None, "unpriced_units": 0,
                       "daily_limit": daily_company_limit() * 2,
                       "configured": crunchbase.available()[0] and (not crunchbase_state or bool(crunchbase_state["enabled"]))},
    }
    seen = {name: set() for name in tracked}
    tagged = dict.fromkeys(tracked, 0)
    repeats = dict.fromkeys(tracked, 0)
    for row in conn.execute(
        "SELECT provider, operation, units, cost_usd, detail_json FROM provider_usage "
        "WHERE provider IN ('apify','crunchbase') AND occurred_at>=?", (since,),
    ):
        name = row["provider"]
        usage = tracked[name]
        usage["calls"] += 1
        usage["units"] += row["units"]
        detail = loads(row["detail_json"], {})
        state = detail.get("cost_state")
        if state in ("estimated", "reported"):
            column = f"{state}_usd"
            usage[column] = (usage[column] or 0.0) + row["cost_usd"]
        else:
            usage["unpriced_units"] += row["units"]
        for target in set(detail.get("targets") or []):
            key = (row["operation"], target)
            repeats[name] += int(key in seen[name])
            tagged[name] += 1
            seen[name].add(key)

    for name, usage in tracked.items():
        usage["repeat_units"] = repeats[name] if tagged[name] else None
        usage["tracked_units"] = tagged[name]

    legacy_calls, legacy_repeats = _legacy_claude_usage(since)
    claude_hourly, claude_daily = claude_limits()
    legacy = {"provider": "legacy_claude", "unit": "reviews", "calls": legacy_calls, "units": legacy_calls,
              "reported_usd": None, "estimated_usd": None, "unpriced_units": legacy_calls,
              "repeat_units": legacy_repeats, "tracked_units": legacy_calls, "daily_limit": claude_daily,
              "hourly_limit": claude_hourly, "configured": bool(os.getenv("ANTHROPIC_API_KEY", "").strip())}

    priced_models = tuple(llm.PRICES_PER_MTOK)
    placeholders = ",".join("?" for _ in priced_models)
    model_price = f"(cost_usd > 0 OR (model IN ({placeholders}) AND input_tokens + output_tokens > 0))"
    row = conn.execute(
        "SELECT COUNT(*) AS calls, COUNT(DISTINCT input_hash) AS targets, "
        f"SUM(CASE WHEN {model_price} THEN 1 ELSE 0 END) AS priced, "
        f"SUM(CASE WHEN {model_price} THEN cost_usd ELSE NULL END) AS estimated "
        "FROM llm_calls WHERE provider='anthropic' AND created_at>=?", (*priced_models, *priced_models, since),
    ).fetchone()
    intel_llm = {"provider": "intel_claude", "unit": "requests", "calls": row["calls"], "units": row["calls"],
                 "reported_usd": None, "estimated_usd": row["estimated"],
                 "unpriced_units": row["calls"] - (row["priced"] or 0), "repeat_units": row["calls"] - row["targets"],
                 "tracked_units": row["calls"], "daily_limit": llm.daily_call_limit(),
                 "configured": legacy["configured"] and as_bool(os.getenv("INTEL_LLM_ENABLED", "false"))}
    # Apify is an optional paid add-on. Show it only once it is set up or has usage on record.
    apify_rows = [tracked["apify"]] if tracked["apify"]["configured"] or tracked["apify"]["calls"] else []
    return {"days": days, "rows": [*apify_rows, legacy, intel_llm, tracked["crunchbase"]]}


def enrichment_cost_per_qualified(conn, workspace_id: str, days: int = 90) -> dict[str, Any]:
    cost = float(conn.execute("SELECT COALESCE(SUM(cost_usd),0) AS c FROM provider_usage WHERE occurred_at>=?",
                              (_since(days),)).fetchone()["c"])
    cost += float(conn.execute("SELECT COALESCE(SUM(cost_usd),0) AS c FROM llm_calls WHERE created_at>=?",
                               (_since(days),)).fetchone()["c"])
    qualified = _count(conn, "SELECT count(DISTINCT entity_id) AS n FROM investor_evaluations WHERE workspace_id=? AND "
                       "verdict IN ('strong_opportunity','worth_outreach') AND created_at>=?", (workspace_id, _since(days)))
    return {"days": days, "cost_usd": round(cost, 4), "qualified_opportunities": qualified,
            "cost_per_qualified_usd": round(cost / qualified, 4) if qualified else None}
