"""Investment mandates: versioned criteria evaluated against universal intel.

A mandate is a workspace's investment strategy expressed as data:

- ``hard_constraints`` decide eligibility. Each resolves to pass / fail /
  unknown. Any fail → ``ineligible``; otherwise any unknown →
  ``needs_more_information``; otherwise ``eligible``. Unknown is never a
  silent pass or fail (``unknown_policy`` can override per constraint).
- ``soft_preferences`` produce Thesis Fit (0–100): earned / possible weight,
  with coverage reported exactly like the other scores.
- ``composite`` sets this mandate's ranking weights over Company Quality,
  Company Temperature, Founder Quality, Founder Temperature and Thesis Fit.

Changing firms means choosing a different workspace and mandate. The same
company is evaluated against any number of mandates from the same stored
intelligence: no re-crawl, no re-enrichment, no duplicate entity.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timezone
from typing import Any

from .entities import audit
from .scoring import aggregate_team
from .util import content_hash, dumps, loads, new_id, utc_now

OPS = ("eq", "neq", "in", "not_in", "any_of", "all_of", "none_of", "gte", "lte", "gt", "lt", "between",
       "exists", "contains_text", "is_true", "is_false")
FIELDS: dict[str, str] = {
    "company.sectors": "list", "company.sector": "text", "company.subsector": "text",
    "company.business_model": "text", "company.customer_types": "list", "company.technology": "list",
    "company.hq_country": "text", "company.funding_stage": "text", "company.total_raised_usd": "number",
    "company.product_maturity": "text", "company.founded_year": "number", "company.age_years": "number",
    "company.description": "text", "company.has_institutional_funding": "bool", "company.funding_events": "number",
    "company.quality_score": "number", "company.temperature_score": "number",
    "company.legacy_screening_fit": "number", "company.data_confidence": "number",
    "team.founder_count": "number", "team.has_technical_founder": "bool", "team.has_prior_founder": "bool",
    "team.has_research_founder": "bool", "team.founder_countries": "list", "team.max_founder_quality": "number",
    "team.max_founder_temperature": "number",
}
COMPOSITE_COMPONENTS = ("company_quality", "company_temperature", "founder_quality", "founder_temperature", "thesis_fit")
DEFAULT_COMPOSITE = {
    "weights": {"company_quality": 20, "company_temperature": 15, "founder_quality": 20, "founder_temperature": 15,
                "thesis_fit": 30},
    "team_aggregation": "top_plus_depth",
    "confidence_adjustment": "none",
    "rank_ineligible": False,
}

TEMPLATES: dict[str, dict[str, Any]] = {
    "early_stage_enterprise_ai": {
        "name": "Early-stage enterprise AI",
        "description": "Illustrative template: pre-seed/seed, US-based, enterprise AI and adjacent infrastructure.",
        "hard_constraints": [
            {"id": "us_hq", "label": "Headquartered in the US", "field": "company.hq_country", "op": "in", "value": ["US"]},
            {"id": "early_stage", "label": "Pre-seed or seed", "field": "company.funding_stage", "op": "in",
             "value": ["pre_seed", "seed", "bootstrapped"], "unknown_policy": "needs_info"},
            {"id": "not_consumer", "label": "Not a consumer business", "field": "company.customer_types", "op": "none_of",
             "value": ["consumers"], "unknown_policy": "pass"},
        ],
        "soft_preferences": [
            {"id": "focus_sectors", "label": "Enterprise AI, AI infra, security, physical AI", "field": "company.sectors",
             "op": "any_of", "value": ["enterprise_ai", "ai_infrastructure", "cybersecurity", "physical_ai",
                                       "data_infrastructure", "semiconductors_hardware", "quantum"], "weight": 35},
            {"id": "enterprise_buyers", "label": "Sells to enterprises", "field": "company.customer_types", "op": "any_of",
             "value": ["enterprise"], "weight": 20},
            {"id": "technical_founders", "label": "Technical founder", "field": "team.has_technical_founder",
             "op": "is_true", "weight": 25},
            {"id": "first_institutional", "label": "No institutional round yet", "field": "company.has_institutional_funding",
             "op": "is_false", "weight": 20},
        ],
        "composite": copy.deepcopy(DEFAULT_COMPOSITE),
    },
    "generalist_seed": {
        "name": "Generalist seed",
        "description": "Illustrative template: broad technology exposure, North America and Europe.",
        "hard_constraints": [
            {"id": "geo", "label": "North America or Europe", "field": "company.hq_country", "op": "in",
             "value": ["US", "CA", "GB", "DE", "FR", "NL", "SE", "IE", "ES", "IT", "CH"]},
            {"id": "max_raised", "label": "Raised under $10M", "field": "company.total_raised_usd", "op": "lte",
             "value": 10000000, "unknown_policy": "pass"},
        ],
        "soft_preferences": [
            {"id": "b2b", "label": "B2B model", "field": "company.business_model", "op": "in",
             "value": ["b2b_saas", "api_usage", "marketplace"], "weight": 25},
            {"id": "launched", "label": "Launched product", "field": "company.product_maturity", "op": "in",
             "value": ["launched", "commercial_traction"], "weight": 25},
            {"id": "repeat_founder", "label": "Repeat founder", "field": "team.has_prior_founder", "op": "is_true", "weight": 30},
            {"id": "young_company", "label": "Under 3 years old", "field": "company.age_years", "op": "lte", "value": 3, "weight": 20},
        ],
        "composite": {**copy.deepcopy(DEFAULT_COMPOSITE),
                      "weights": {"company_quality": 25, "company_temperature": 20, "founder_quality": 25,
                                  "founder_temperature": 10, "thesis_fit": 20}},
    },
    "deep_tech": {
        "name": "Deep tech",
        "description": "Illustrative template: scientific/technical differentiation and research commercialisation.",
        "hard_constraints": [
            {"id": "deep_sectors", "label": "Deep-tech sector", "field": "company.sectors", "op": "any_of",
             "value": ["physical_ai", "semiconductors_hardware", "quantum", "biotech", "climate", "ai_infrastructure",
                       "defense_govtech", "industrial"]},
        ],
        "soft_preferences": [
            {"id": "research_founder", "label": "Research-backed founder", "field": "team.has_research_founder",
             "op": "is_true", "weight": 35},
            {"id": "technical_founder", "label": "Technical founder", "field": "team.has_technical_founder",
             "op": "is_true", "weight": 25},
            {"id": "ip_language", "label": "IP / proprietary technology", "field": "company.description",
             "op": "contains_text", "value": ["patent", "proprietary", "novel", "breakthrough", "research"], "weight": 20},
            {"id": "pre_commercial_ok", "label": "Product in development", "field": "company.product_maturity", "op": "in",
             "value": ["pre_launch", "beta", "launched"], "weight": 20},
        ],
        "composite": {**copy.deepcopy(DEFAULT_COMPOSITE),
                      "weights": {"company_quality": 25, "company_temperature": 5, "founder_quality": 30,
                                  "founder_temperature": 10, "thesis_fit": 30},
                      "team_aggregation": "technical_emphasis"},
    },
}


# ------------------------------------------------------------- definitions

def validate_definition(definition: dict[str, Any]) -> dict[str, Any]:
    definition = copy.deepcopy(definition)
    if not str(definition.get("name", "")).strip():
        raise ValueError("Mandate name required")
    definition.setdefault("description", "")
    definition.setdefault("entity_type", "company")
    for section in ("hard_constraints", "soft_preferences"):
        items = definition.setdefault(section, [])
        if not isinstance(items, list):
            raise ValueError(f"{section} must be a list")
        seen = set()
        for item in items:
            cid = item.get("id") or re.sub(r"[^a-z0-9]+", "_", str(item.get("label", "")).lower()).strip("_")
            if not cid or cid in seen:
                raise ValueError(f"{section}: ids must be unique and non-empty")
            item["id"] = cid
            seen.add(cid)
            if item.get("field") not in FIELDS:
                raise ValueError(f"{section}.{cid}: unknown field {item.get('field')!r}")
            if item.get("op") not in OPS:
                raise ValueError(f"{section}.{cid}: unknown op {item.get('op')!r}")
            if section == "soft_preferences":
                if float(item.get("weight", -1)) < 0:
                    raise ValueError(f"soft_preferences.{cid}: weight must be >= 0")
            elif item.get("unknown_policy", "needs_info") not in {"needs_info", "pass", "fail"}:
                raise ValueError(f"hard_constraints.{cid}: unknown_policy must be needs_info, pass or fail")
    composite = {**copy.deepcopy(DEFAULT_COMPOSITE), **(definition.get("composite") or {})}
    weights = composite.get("weights") or {}
    if set(weights) - set(COMPOSITE_COMPONENTS):
        raise ValueError(f"composite.weights: unknown components {sorted(set(weights) - set(COMPOSITE_COMPONENTS))}")
    if any(float(v) < 0 for v in weights.values()) or sum(float(v) for v in weights.values()) <= 0:
        raise ValueError("composite.weights must be non-negative and not all zero")
    definition["composite"] = composite
    return definition


def create_mandate(conn, workspace_id: str, definition: dict[str, Any], *, actor: str, note: str = "") -> dict[str, Any]:
    definition = validate_definition(definition)
    mandate_id = new_id("man")
    now = utc_now()
    conn.execute(
        "INSERT INTO mandates(mandate_id,workspace_id,name,description,active,current_version,created_at,updated_at) "
        "VALUES (?,?,?,?,1,1,?,?)",
        (mandate_id, workspace_id, definition["name"], definition["description"], now, now),
    )
    _insert_version(conn, mandate_id, 1, definition, actor=actor, note=note or "created")
    audit(conn, "mandate_created", entity_type="mandate", entity_id=mandate_id, actor=actor, workspace_id=workspace_id,
          after={"name": definition["name"]})
    mandate = get_mandate(conn, workspace_id, mandate_id)
    enqueue_refresh(conn, mandate)
    return mandate


def create_from_template(conn, workspace_id: str, template: str, *, actor: str) -> dict[str, Any]:
    if template not in TEMPLATES:
        raise ValueError(f"Unknown template {template}")
    return create_mandate(conn, workspace_id, copy.deepcopy(TEMPLATES[template]), actor=actor, note=f"from template {template}")


def _insert_version(conn, mandate_id: str, version: int, definition: dict[str, Any], *, actor: str, note: str) -> str:
    version_id = f"{mandate_id}:v{version}"
    conn.execute(
        "INSERT INTO mandate_versions(mandate_version_id,mandate_id,version,definition_json,note,created_by,created_at) "
        "VALUES (?,?,?,?,?,?,?)", (version_id, mandate_id, version, dumps(definition), note, actor, utc_now()),
    )
    return version_id


def _own(conn, workspace_id: str, mandate_id: str):
    row = conn.execute("SELECT * FROM mandates WHERE mandate_id=? AND workspace_id=?", (mandate_id, workspace_id)).fetchone()
    if not row:
        # Same answer whether it does not exist or belongs to another
        # workspace: never confirm another firm's mandate ids.
        raise LookupError("Mandate not found")
    return dict(row)


def get_mandate(conn, workspace_id: str, mandate_id: str) -> dict[str, Any]:
    mandate = _own(conn, workspace_id, mandate_id)
    version = conn.execute("SELECT * FROM mandate_versions WHERE mandate_id=? AND version=?",
                           (mandate_id, mandate["current_version"])).fetchone()
    mandate["definition"] = loads(version["definition_json"], {})
    mandate["mandate_version_id"] = version["mandate_version_id"]
    return mandate


def list_mandates(conn, workspace_id: str, *, include_archived: bool = False) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM mandates WHERE workspace_id=? " + ("" if include_archived else "AND archived=0 ") +
        "ORDER BY active DESC, updated_at DESC", (workspace_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        counts = conn.execute(
            "SELECT eligibility, count(*) AS n FROM mandate_evaluations WHERE mandate_id=? AND mandate_version_id=? "
            "AND is_latest=1 GROUP BY eligibility",
            (row["mandate_id"], f"{row['mandate_id']}:v{row['current_version']}")).fetchall()
        item["eligibility_counts"] = {c["eligibility"]: int(c["n"]) for c in counts}
        result.append(item)
    return result


def update_mandate(conn, workspace_id: str, mandate_id: str, definition: dict[str, Any], *, actor: str,
                   note: str = "") -> dict[str, Any]:
    mandate = _own(conn, workspace_id, mandate_id)
    definition = validate_definition(definition)
    version = int(mandate["current_version"]) + 1
    _insert_version(conn, mandate_id, version, definition, actor=actor, note=note or "edited")
    conn.execute("UPDATE mandates SET current_version=?, name=?, description=?, updated_at=? WHERE mandate_id=?",
                 (version, definition["name"], definition["description"], utc_now(), mandate_id))
    audit(conn, "mandate_versioned", entity_type="mandate", entity_id=mandate_id, actor=actor, workspace_id=workspace_id,
          after={"version": version, "note": note})
    current = get_mandate(conn, workspace_id, mandate_id)
    if current["active"] and not current["archived"]:
        enqueue_refresh(conn, current)
    return current


def duplicate_mandate(conn, workspace_id: str, mandate_id: str, *, actor: str, name: str = "") -> dict[str, Any]:
    source = get_mandate(conn, workspace_id, mandate_id)
    definition = copy.deepcopy(source["definition"])
    definition["name"] = name or f"{definition['name']} (copy)"
    return create_mandate(conn, workspace_id, definition, actor=actor, note=f"duplicated from {mandate_id}")


def set_active(conn, workspace_id: str, mandate_id: str, active: bool, *, actor: str) -> None:
    previous = _own(conn, workspace_id, mandate_id)
    conn.execute("UPDATE mandates SET active=?, updated_at=? WHERE mandate_id=?", (int(active), utc_now(), mandate_id))
    audit(conn, "mandate_activated" if active else "mandate_deactivated", entity_type="mandate", entity_id=mandate_id,
          actor=actor, workspace_id=workspace_id)
    if active and not previous["active"]:
        enqueue_refresh(conn, get_mandate(conn, workspace_id, mandate_id))


def enqueue_refresh(conn, mandate: dict, *, after: str = "") -> str:
    from . import jobs

    version_id = mandate["mandate_version_id"]
    return jobs.enqueue(
        conn, "mandate_evaluation", "evaluate_mandate",
        {"workspace_id": mandate["workspace_id"], "mandate_id": mandate["mandate_id"],
         "mandate_version_id": version_id, "after": after},
        coalesce_key=f"mandate_refresh:{version_id}:{after}", priority=180,
    )


def versions(conn, workspace_id: str, mandate_id: str) -> list[dict[str, Any]]:
    _own(conn, workspace_id, mandate_id)
    return [{**dict(r), "definition": loads(r["definition_json"], {})} for r in conn.execute(
        "SELECT * FROM mandate_versions WHERE mandate_id=? ORDER BY version DESC", (mandate_id,)).fetchall()]


def export_mandate(conn, workspace_id: str, mandate_id: str) -> dict[str, Any]:
    mandate = get_mandate(conn, workspace_id, mandate_id)
    return {"format": "intel-mandate/v1", "definition": mandate["definition"],
            "exported_version": mandate["current_version"]}


def import_mandate(conn, workspace_id: str, payload: dict[str, Any], *, actor: str) -> dict[str, Any]:
    if payload.get("format") != "intel-mandate/v1" or not isinstance(payload.get("definition"), dict):
        raise ValueError("Expected an intel-mandate/v1 export")
    return create_mandate(conn, workspace_id, payload["definition"], actor=actor, note="imported")


# ------------------------------------------------------------------- facts

def company_facts(conn, company_id: str, *, team_aggregation: str = "top_plus_depth") -> dict[str, Any]:
    company = conn.execute("SELECT * FROM companies WHERE company_id=?", (company_id,)).fetchone()
    if not company:
        raise LookupError("Company not found")
    company = dict(company)
    facts = loads(company["facts_json"], {})
    founded_year = int(company["founded_on"][:4]) if str(company["founded_on"])[:4].isdigit() else None
    funding = [dict(r) for r in conn.execute("SELECT * FROM funding_events WHERE company_id=?", (company_id,))]
    team = [dict(r) for r in conn.execute(
        "SELECT cp.person_id, cp.relationship_type, cp.title, p.quality_score, p.quality_state, p.temperature_score, "
        "p.location, p.country FROM company_people cp JOIN people p ON p.person_id=cp.person_id WHERE cp.company_id=? "
        "AND p.status='active' AND cp.relationship_type IN ('founder','co_founder','ceo','cto')", (company_id,))]
    person_ids = [m["person_id"] for m in team]
    signal_types: dict[str, set[str]] = {}
    for pid in person_ids:
        signal_types[pid] = {r["signal_type"] for r in conn.execute(
            "SELECT signal_type FROM signals WHERE entity_type='person' AND entity_id=? AND active=1", (pid,))}
    from .signals import US_LOCATION

    countries = []
    for member in team:
        if member["country"]:
            countries.append(member["country"])
        elif member["location"] and US_LOCATION.search(member["location"]):
            countries.append("US")
    has_team = bool(team)
    any_signal = lambda types: (any(signal_types[p] & types for p in person_ids) if has_team else None)  # noqa: E731
    technical = None
    if has_team:
        technical = any(m["relationship_type"] == "cto" or re.search(r"cto|technolog|engineer|scien|research", m["title"] or "", re.I)
                        for m in team) or bool(any_signal({"technical_depth", "advanced_technical_degree"}))
    quality = [m["quality_score"] for m in team if m["quality_score"] is not None]
    temps = [m["temperature_score"] for m in team if m["temperature_score"] is not None]
    raised = company["total_raised_usd"]
    licensed = facts.get("crunchbase_funding") or {}
    if raised is None:
        raised = licensed.get("total_raised_usd")
    if raised is None and funding:
        # SEC offering notices and licensed rounds can describe the same
        # financing with different dates/amounts. Use one history for totals.
        history = [f for f in funding if f["source"] == "crunchbase"] or funding
        amounts = [int(f["amount_usd"]) for f in history if f["amount_usd"] is not None]
        raised = sum(amounts) if amounts else None
    return {
        "company.sectors": loads(company["sectors_json"], []) or None,
        "company.sector": company["sector"] or None,
        "company.subsector": company["subsector"] or None,
        "company.business_model": company["business_model"] or None,
        "company.customer_types": loads(company["customer_types_json"], []) or None,
        "company.technology": loads(company["technology_json"], []) or None,
        "company.hq_country": company["hq_country"] or None,
        "company.funding_stage": company["funding_stage"] or licensed.get("funding_stage") or None,
        "company.total_raised_usd": raised,
        "company.product_maturity": company["product_maturity"] or None,
        "company.founded_year": founded_year,
        "company.age_years": (datetime.now(timezone.utc).year - founded_year) if founded_year else None,
        "company.description": " ".join([company["description"], facts.get("homepage_excerpt", "")]).strip() or None,
        "company.has_institutional_funding": (any(bool(f["institutional"]) for f in funding) or None) if funding else None,
        "company.funding_events": len(funding),
        "company.quality_score": company["quality_score"],
        "company.temperature_score": company["temperature_score"],
        "company.legacy_screening_fit": (facts.get("legacy_screening") or {}).get("fit_score"),
        "company.data_confidence": company["data_confidence"],
        "team.founder_count": len([m for m in team if m["relationship_type"] in {"founder", "co_founder"}]) if has_team else None,
        "team.has_technical_founder": technical,
        "team.has_prior_founder": any_signal({"prior_founding_experience", "successful_startup_outcome"}),
        "team.has_research_founder": any_signal({"research_experience", "patents_or_publications", "advanced_technical_degree"}),
        "team.founder_countries": sorted(set(countries)) or None,
        "team.max_founder_quality": max(quality) if quality else None,
        "team.max_founder_temperature": max(temps) if temps else None,
        "_team": team,
        "_team_quality": aggregate_team(team, team_aggregation),
        "_team_temperature": max(temps) if temps else None,
    }


def _test(op: str, actual: Any, expected: Any) -> bool | None:
    """True/False, or None when the fact is unknown."""
    if op == "exists":
        return actual is not None and actual != []
    if actual is None or actual == [] or actual == "":
        return None
    if op in {"is_true", "is_false"}:
        return bool(actual) is (op == "is_true")
    if op == "eq":
        return str(actual).lower() == str(expected).lower()
    if op == "neq":
        return str(actual).lower() != str(expected).lower()
    if op in {"in", "not_in"}:
        hit = str(actual).lower() in {str(v).lower() for v in (expected or [])}
        return hit if op == "in" else not hit
    actual_set = {str(v).lower() for v in (actual if isinstance(actual, list) else [actual])}
    expected_set = {str(v).lower() for v in (expected or [])} if isinstance(expected, list) else {str(expected).lower()}
    if op == "any_of":
        return bool(actual_set & expected_set)
    if op == "all_of":
        return expected_set <= actual_set
    if op == "none_of":
        return not (actual_set & expected_set)
    if op == "contains_text":
        text = str(actual).lower()
        terms = expected if isinstance(expected, list) else [expected]
        return any(str(term).lower() in text for term in terms)
    try:
        number = float(actual)
    except (TypeError, ValueError):
        return None
    if op == "gte":
        return number >= float(expected)
    if op == "lte":
        return number <= float(expected)
    if op == "gt":
        return number > float(expected)
    if op == "lt":
        return number < float(expected)
    if op == "between":
        low, high = expected
        return float(low) <= number <= float(high)
    return None


# -------------------------------------------------------------- evaluation

def evaluate_company(conn, definition: dict[str, Any], company_id: str) -> dict[str, Any]:
    composite_cfg = definition.get("composite") or DEFAULT_COMPOSITE
    facts = company_facts(conn, company_id, team_aggregation=composite_cfg.get("team_aggregation", "top_plus_depth"))
    passed, failed, unknown = [], [], []
    for item in definition.get("hard_constraints", []):
        outcome = _test(item["op"], facts.get(item["field"]), item.get("value"))
        record = {"id": item["id"], "label": item.get("label", item["id"]), "field": item["field"],
                  "actual": facts.get(item["field"]), "expected": item.get("value"), "op": item["op"]}
        if outcome is None:
            policy = item.get("unknown_policy", "needs_info")
            if policy == "pass":
                passed.append({**record, "note": "unknown, treated as pass by policy"})
            elif policy == "fail":
                failed.append({**record, "note": "unknown, treated as fail by policy"})
            else:
                unknown.append(record)
        elif outcome:
            passed.append(record)
        else:
            failed.append(record)
    eligibility = "ineligible" if failed else "needs_more_information" if unknown else "eligible"

    matches, mismatches, soft_unknown = [], [], []
    possible = evaluable = earned = 0.0
    for item in definition.get("soft_preferences", []):
        weight = float(item.get("weight", 0))
        possible += weight
        outcome = _test(item["op"], facts.get(item["field"]), item.get("value"))
        record = {"id": item["id"], "label": item.get("label", item["id"]), "field": item["field"], "weight": weight,
                  "actual": facts.get(item["field"]), "expected": item.get("value"), "op": item["op"]}
        if outcome is None:
            soft_unknown.append(record)
        elif outcome:
            evaluable += weight
            earned += weight
            matches.append(record)
        else:
            evaluable += weight
            mismatches.append(record)
    if possible:
        thesis_fit = round(100.0 * earned / possible, 2)
        fit_evidence = round(100.0 * earned / evaluable, 2) if evaluable else None
        fit_coverage = round(evaluable / possible, 4)
    else:
        thesis_fit = {"eligible": 100.0, "needs_more_information": 50.0, "ineligible": 0.0}[eligibility]
        fit_evidence, fit_coverage = thesis_fit, 1.0

    composite, components, adjustments = composite_score(conn, company_id, facts, thesis_fit, composite_cfg)
    if eligibility == "ineligible" and not composite_cfg.get("rank_ineligible", False):
        adjustments.append("ineligible under hard constraints: excluded from composite ranking")
        composite = None
    explanation = _explain(eligibility, passed, failed, unknown, matches, mismatches, soft_unknown, thesis_fit, fit_coverage)
    evidence = {k: v for k, v in facts.items() if not k.startswith("_") and v is not None}
    return {
        "company_id": company_id, "eligibility": eligibility, "thesis_fit": thesis_fit,
        "thesis_fit_evidence_score": fit_evidence, "fit_coverage": fit_coverage,
        "passed_requirements": passed, "failed_requirements": failed, "unknown_requirements": unknown,
        "preference_matches": matches, "preference_mismatches": mismatches, "preference_unknown": soft_unknown,
        "composite": composite, "components": components, "adjustments": adjustments,
        "confidence": facts.get("company.data_confidence"), "explanation": explanation, "evidence": evidence,
    }


def composite_score(conn, company_id: str, facts: dict[str, Any], thesis_fit: float | None,
                    cfg: dict[str, Any]) -> tuple[float | None, dict[str, Any], list[str]]:
    weights = {k: float(v) for k, v in (cfg.get("weights") or DEFAULT_COMPOSITE["weights"]).items() if float(v) > 0}
    adjustments: list[str] = []
    company_quality = facts.get("company.quality_score")
    if weights.get("founder_quality") and company_quality is not None:
        # Avoid double counting: company quality's founding-team criterion is
        # founder quality again. Remove it when founder quality is weighted.
        run = conn.execute(
            "SELECT r.run_id, r.possible_points, r.raw_points FROM score_runs r JOIN scoring_configs c ON c.config_id=r.config_id "
            "WHERE r.entity_type='company' AND r.entity_id=? AND r.score_kind='company_quality' AND c.is_default=1 "
            "ORDER BY r.calculated_at DESC LIMIT 1", (company_id,)).fetchone()
        if run:
            team = conn.execute("SELECT weight, earned FROM score_contributions WHERE run_id=? AND criterion='founding_team'",
                                (run["run_id"],)).fetchone()
            if team and float(run["possible_points"]) - float(team["weight"]) > 0:
                company_quality = round(100.0 * (float(run["raw_points"]) - float(team["earned"])) /
                                        (float(run["possible_points"]) - float(team["weight"])), 2)
                adjustments.append("company quality excludes its founding-team criterion (counted under founder quality)")
    components = {
        "company_quality": company_quality,
        "company_temperature": facts.get("company.temperature_score"),
        "founder_quality": facts.get("_team_quality"),
        "founder_temperature": facts.get("_team_temperature"),
        "thesis_fit": thesis_fit,
    }
    present = {k: w for k, w in weights.items() if components.get(k) is not None}
    missing = sorted(set(weights) - set(present))
    if missing:
        adjustments.append(f"missing components excluded and weights renormalised: {', '.join(missing)}")
    if not present:
        return None, components, adjustments
    total = sum(present.values())
    value = sum(float(components[k]) * w for k, w in present.items()) / total
    if cfg.get("confidence_adjustment") == "shrink" and facts.get("company.data_confidence") is not None:
        factor = 0.5 + 0.5 * float(facts["company.data_confidence"]) / 100.0
        value *= factor
        adjustments.append(f"shrunk by data confidence (×{factor:.2f})")
    return round(value, 2), components, adjustments


def _explain(eligibility, passed, failed, unknown, matches, mismatches, soft_unknown, fit, coverage) -> str:
    parts = [f"{eligibility.replace('_', ' ').capitalize()}."]
    if failed:
        parts.append("Fails: " + "; ".join(f["label"] for f in failed) + ".")
    if unknown:
        parts.append("Unknown: " + "; ".join(f["label"] for f in unknown) + ".")
    parts.append(f"Thesis fit {fit:.0f}/100 at {coverage:.0%} coverage")
    if matches:
        parts.append("— matches " + ", ".join(m["label"] for m in matches))
    if mismatches:
        parts.append("; misses " + ", ".join(m["label"] for m in mismatches))
    if soft_unknown:
        parts.append("; unknown " + ", ".join(m["label"] for m in soft_unknown))
    return " ".join(parts).strip() + "."


def _short(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= 160 else value[:157] + "…"
    if isinstance(value, list):
        return [_short(v) for v in value[:20]]
    return value


def compact_result(result: dict[str, Any]) -> dict[str, Any]:
    """What a stored evaluation needs to explain itself, without copying the
    company's page text into every historical row."""
    compact = dict(result)
    compact["evidence"] = {k: _short(v) for k, v in result.get("evidence", {}).items() if k != "company.description"}
    for key in ("passed_requirements", "failed_requirements", "unknown_requirements", "preference_matches",
                "preference_mismatches", "preference_unknown"):
        compact[key] = [{**item, "actual": _short(item.get("actual"))} for item in result.get(key, [])]
    return compact


def evaluate_and_store(conn, workspace_id: str, mandate_id: str, company_ids: list[str] | None = None, *,
                       limit: int = 5000, expected_version: str = "") -> dict[str, Any]:
    from .db import is_postgres

    if is_postgres(conn):
        # Serialize changes to "latest" during an edit or overlapping
        # incremental and backfill runs.
        conn.execute("SELECT mandate_id FROM mandates WHERE workspace_id=? AND mandate_id=? FOR UPDATE",
                     (workspace_id, mandate_id)).fetchone()
    mandate = get_mandate(conn, workspace_id, mandate_id)
    if expected_version and (mandate["mandate_version_id"] != expected_version
                             or not mandate["active"] or mandate["archived"]):
        return {"mandate_id": mandate_id, "evaluated": 0, "status": "superseded"}
    definition = mandate["definition"]
    if company_ids is None:
        company_ids = [r["company_id"] for r in conn.execute(
            "SELECT company_id FROM companies WHERE status='active' ORDER BY company_id LIMIT ?", (int(limit),))]
    counts: dict[str, int] = {}
    for company_id in company_ids:
        result = evaluate_company(conn, definition, company_id)
        inputs_hash = content_hash({"version": mandate["mandate_version_id"], "evidence": result["evidence"],
                                    "composite": result["composite"]})
        latest = conn.execute(
            "SELECT evaluation_id, inputs_hash FROM mandate_evaluations WHERE mandate_id=? AND entity_type='company' "
            "AND entity_id=? AND is_latest=1", (mandate_id, company_id)).fetchone()
        counts[result["eligibility"]] = counts.get(result["eligibility"], 0) + 1
        if latest and latest["inputs_hash"] == inputs_hash:
            continue
        conn.execute("UPDATE mandate_evaluations SET is_latest=0 WHERE mandate_id=? AND entity_type='company' AND entity_id=?",
                     (mandate_id, company_id))
        conn.execute(
            "INSERT INTO mandate_evaluations(evaluation_id,workspace_id,mandate_id,mandate_version_id,entity_type,entity_id,"
            "eligibility,thesis_fit,fit_coverage,composite,result_json,inputs_hash,is_latest,evaluated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (new_id("mev"), workspace_id, mandate_id, mandate["mandate_version_id"], "company", company_id,
             result["eligibility"], result["thesis_fit"], result["fit_coverage"], result["composite"],
             dumps(compact_result(result)), inputs_hash, utc_now()),
        )
    return {"mandate_id": mandate_id, "version": mandate["current_version"], "evaluated": len(company_ids), "counts": counts}


def evaluate_company_all_mandates(conn, company_id: str) -> int:
    """Re-evaluate one company against every active mandate in every workspace.

    Each workspace's results stay in that workspace; this only saves a
    worker from iterating workspaces itself.
    """
    rows = conn.execute("SELECT mandate_id, workspace_id FROM mandates WHERE active=1 AND archived=0 "
                        "ORDER BY mandate_id").fetchall()
    for row in rows:
        evaluate_and_store(conn, row["workspace_id"], row["mandate_id"], [company_id])
    return len(rows)


def latest_evaluation(conn, workspace_id: str, mandate_id: str, company_id: str) -> dict[str, Any] | None:
    _own(conn, workspace_id, mandate_id)
    row = conn.execute(
        "SELECT * FROM mandate_evaluations WHERE mandate_id=? AND entity_type='company' AND entity_id=? AND is_latest=1",
        (mandate_id, company_id)).fetchone()
    if not row:
        return None
    return {**dict(row), "result": loads(row["result_json"], {})}


def preview(conn, workspace_id: str, definition: dict[str, Any], *, limit: int = 50, sample: int = 500) -> dict[str, Any]:
    """Rank companies under an unsaved definition, without persisting."""
    definition = validate_definition(definition)
    ids = [r["company_id"] for r in conn.execute(
        "SELECT company_id FROM companies WHERE status='active' ORDER BY COALESCE(quality_score,0) DESC LIMIT ?",
        (int(sample),))]
    results = [evaluate_company(conn, definition, cid) for cid in ids]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["eligibility"]] = counts.get(r["eligibility"], 0) + 1
    ranked = sorted((r for r in results if r["composite"] is not None), key=lambda r: -r["composite"])[:limit]
    names = {r["company_id"]: (r["name"], r["primary_domain"]) for r in conn.execute(
        f"SELECT company_id,name,primary_domain FROM companies WHERE company_id IN ({','.join('?' for _ in ranked) or "''"})",
        tuple(r["company_id"] for r in ranked)).fetchall()} if ranked else {}
    return {
        "counts": counts, "sampled": len(ids),
        "ranking": [{"company_id": r["company_id"], "name": names.get(r["company_id"], ("", ""))[0],
                     "domain": names.get(r["company_id"], ("", ""))[1], "composite": r["composite"],
                     "thesis_fit": r["thesis_fit"], "eligibility": r["eligibility"]} for r in ranked],
    }


def compare(conn, workspace_id: str, mandate_a: str, mandate_b: str, *, limit: int = 25) -> dict[str, Any]:
    a = get_mandate(conn, workspace_id, mandate_a)
    b = get_mandate(conn, workspace_id, mandate_b)
    pa = preview(conn, workspace_id, a["definition"], limit=limit)
    pb = preview(conn, workspace_id, b["definition"], limit=limit)
    ids_a = [r["company_id"] for r in pa["ranking"]]
    ids_b = [r["company_id"] for r in pb["ranking"]]

    def criteria_ids(d, section):
        return {c["id"]: c for c in d.get(section, [])}

    diff = {}
    for section in ("hard_constraints", "soft_preferences"):
        ca, cb = criteria_ids(a["definition"], section), criteria_ids(b["definition"], section)
        diff[section] = {
            "only_in_a": sorted(set(ca) - set(cb)), "only_in_b": sorted(set(cb) - set(ca)),
            "changed": sorted(k for k in set(ca) & set(cb) if ca[k] != cb[k]),
        }
    diff["composite"] = {"a": a["definition"].get("composite", {}).get("weights"),
                         "b": b["definition"].get("composite", {}).get("weights")}
    return {"a": {"mandate_id": mandate_a, "name": a["name"], **pa}, "b": {"mandate_id": mandate_b, "name": b["name"], **pb},
            "overlap": len(set(ids_a) & set(ids_b)), "definition_diff": diff}
