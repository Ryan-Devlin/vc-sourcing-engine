"""Deterministic, explainable, versioned scoring.

Score kinds: ``founder_quality``, ``founder_temperature``, ``company_quality``,
``company_temperature``, ``data_confidence``. Thesis fit and the composite
belong to mandates (``mandates.py``).

Each config is immutable JSON (``scoring_configs``). A run evaluates every
criterion and assigns one status:

- ``confirmed_positive`` — matched evidence; earns weight × strength ×
  confidence × freshness.
- ``confirmed_negative`` — the required data is present and nothing matched.
- ``unknown`` / ``not_enriched`` — required data is missing. Earns nothing,
  **and is not counted as evidence against the entity**.
- ``conflicting`` — contradictory evidence; treated like unknown.
- ``correlated`` — the matching evidence is the same underlying event already
  credited to a heavier criterion (``correlation_policy: exclusive``).
- ``excluded`` — e.g. expired event, non-scoring observation.

Reported numbers::

    possible  = Σ weight
    evaluable = Σ weight of confirmed_positive + confirmed_negative
    earned    = Σ earned
    score (conservative) = floor + (100 − floor) × earned / possible
    evidence_score       = floor + (100 − floor) × earned / evaluable
    coverage             = evaluable / possible

The conservative score is the headline. It cannot be inflated by knowing
little (unknowns earn nothing), and the coverage/state fields make it explicit
that a low number with low coverage means "not yet known", not "weak".

Runs are append-only. Each stores its config id, engine version, the full
input context and a hash of it, so ``reproduce_run`` can recompute any
historical score exactly.
"""

from __future__ import annotations

import copy
import os
import re
from datetime import datetime, timezone
from typing import Any

from . import ENGINE_VERSION, market_fit
from .signals import REGISTRY
from .util import age_days, clamp, content_hash, dumps, freshness, loads, new_id, parse_time, utc_now

SCORE_KINDS = ("founder_quality", "founder_temperature", "company_quality", "company_temperature", "data_confidence")
ENTITY_FOR_KIND = {
    "founder_quality": "person", "founder_temperature": "person", "company_quality": "company",
    "company_temperature": "company", "data_confidence": "*",
}
STATUS_EVALUABLE = {"confirmed_positive", "confirmed_negative"}
# Homepage words needed before website criteria count as evaluable.
SUBSTANTIVE_HOMEPAGE_WORDS = 150
TERMINAL_ENRICHED = {"successfully_enriched", "partially_enriched", "stale"}

DEFAULT_ELITE_INSTITUTIONS = [
    "MIT|Massachusetts Institute of Technology", "Stanford", "UC Berkeley|University of California, Berkeley|Berkeley",
    "Carnegie Mellon|CMU", "Harvard", "Princeton", "Caltech|California Institute of Technology", "Cornell",
    "University of Oxford|Oxford", "University of Cambridge|Cambridge University", "ETH Zurich|ETH Zürich",
    "University of Toronto", "University of Waterloo", "Georgia Tech|Georgia Institute of Technology",
    "University of Washington", "University of Illinois Urbana-Champaign|UIUC", "Columbia University",
    "Yale", "University of Michigan", "IIT|Indian Institute of Technology", "Tsinghua", "EPFL",
]
DEFAULT_NOTABLE_EMPLOYERS = [
    "OpenAI", "Anthropic", "Google DeepMind|DeepMind", "Google", "Meta|Facebook", "Microsoft", "Apple", "Amazon|AWS",
    "NVIDIA", "Palantir", "Anduril", "Databricks", "Snowflake", "Scale AI", "Stripe", "SpaceX", "Tesla",
    "CrowdStrike", "Palo Alto Networks", "Wiz", "Datadog", "Cloudflare", "MongoDB", "Confluent", "HashiCorp",
    "Microsoft Research", "Meta FAIR|FAIR", "Google Research", "Jane Street", "Two Sigma", "Citadel",
]


# ------------------------------------------------------------- builtin configs

def _legacy_founder_quality() -> dict[str, Any]:
    return {
        "score_kind": "founder_quality", "name": "legacy-290", "version": 1,
        "description": ("Historical founder-quality baseline supplied by the investment team (290 points). "
                        "Reproduced as specified; it has not been validated against outcomes and its exact "
                        "historical implementation was not available in this repository."),
        "normalization": {"floor": 0, "min_coverage": 0.34, "full_coverage": 0.67},
        "correlation_policy": "allow",
        "lists": {"elite_institutions": DEFAULT_ELITE_INSTITUTIONS, "notable_employers": DEFAULT_NOTABLE_EMPLOYERS},
        "criteria": [
            {"id": "elite_education", "label": "Elite education", "weight": 60, "type": "list_match",
             "facts": "education", "field": "institution", "list": "elite_institutions", "requires": ["education"]},
            {"id": "notable_employer", "label": "Notable prior employer", "weight": 60, "type": "list_match",
             "facts": "employment", "field": "organization", "list": "notable_employers", "requires": ["employment"]},
            {"id": "us_based", "label": "Based in the United States", "weight": 10, "type": "signal",
             "signal_types": ["based_in_us"], "allow_non_scoring": True, "requires": ["location"]},
            {"id": "olympiad", "label": "Olympiad medal", "weight": 100, "type": "signal",
             "signal_types": ["olympiad_medal"], "requires": ["achievements"]},
            {"id": "research", "label": "Research identity and strength", "weight": 60, "type": "signal",
             "signal_types": ["research_experience", "patents_or_publications"], "requires": ["research"]},
        ],
    }


def _legacy_founder_temperature() -> dict[str, Any]:
    return {
        "score_kind": "founder_temperature", "name": "legacy-585", "version": 1,
        "description": ("Historical founder-temperature baseline (585 points). The decay is a PROPOSED "
                        "APPROXIMATION: 0.5^(age/180d) gives ~79% at 2 months and ~40% at 8 months, matching the "
                        "observed multipliers; the true historical method was not verified."),
        "normalization": {"floor": 0, "min_coverage": 0.0, "full_coverage": 0.34},
        "correlation_policy": "allow",
        "default_half_life_days": 180,
        "lists": {"notable_employers": DEFAULT_NOTABLE_EMPLOYERS},
        "criteria": [
            {"id": "new_domain_live", "label": "New domain went live", "weight": 150, "type": "signal",
             "signal_types": ["launched_company_domain"], "requires": ["company_link"]},
            {"id": "founded_company", "label": "Founded a company", "weight": 150, "type": "signal",
             "signal_types": ["founded_company"], "requires": ["career"]},
            {"id": "notable_career_move", "label": "Notable career move", "weight": 150, "type": "signal",
             "signal_types": ["notable_career_move"], "requires": ["career"]},
            {"id": "became_founder", "label": "Became a founder", "weight": 100, "type": "signal",
             "signal_types": ["became_founder"], "requires": ["career"]},
            {"id": "went_stealth", "label": "Went stealth", "weight": 35, "type": "signal",
             "signal_types": ["entered_stealth"], "requires": ["career"]},
        ],
    }


def _standard_founder_quality() -> dict[str, Any]:
    return {
        "score_kind": "founder_quality", "name": "standard", "version": 1,
        "description": ("Normalised founder quality. Location moved to mandate geography. Prestige lists are "
                        "one input among several and are fully editable. Weights are initial defaults, not "
                        "validated predictive weights."),
        "normalization": {"floor": 0, "min_coverage": 0.34, "full_coverage": 0.67},
        "correlation_policy": "exclusive",
        "lists": {"elite_institutions": DEFAULT_ELITE_INSTITUTIONS, "notable_employers": DEFAULT_NOTABLE_EMPLOYERS},
        "criteria": [
            {"id": "prior_founding", "label": "Prior founding experience", "weight": 50, "type": "signal",
             "signal_types": ["prior_founding_experience", "successful_startup_outcome"], "requires": ["employment"]},
            {"id": "technical_depth", "label": "Technical depth", "weight": 45, "type": "signal",
             "signal_types": ["technical_depth", "advanced_technical_degree"], "requires": ["employment", "education"]},
            {"id": "notable_employer", "label": "Notable prior employer", "weight": 40, "type": "list_match",
             "facts": "employment", "field": "organization", "list": "notable_employers", "requires": ["employment"]},
            {"id": "elite_education", "label": "Selective institution", "weight": 30, "type": "list_match",
             "facts": "education", "field": "institution", "list": "elite_institutions", "requires": ["education"]},
            {"id": "research", "label": "Research strength", "weight": 40, "type": "signal",
             "signal_types": ["research_experience", "patents_or_publications"], "requires": ["research"]},
            {"id": "leadership", "label": "Leadership experience", "weight": 30, "type": "signal",
             "signal_types": ["leadership_experience"], "requires": ["employment"]},
            {"id": "experience", "label": "Professional experience", "weight": 20, "type": "signal",
             "signal_types": ["industry_experience_years"], "requires": ["employment"]},
            {"id": "achievements", "label": "Recognised achievements (incl. olympiads)", "weight": 30, "type": "signal",
             "signal_types": ["olympiad_medal", "recognized_achievement"], "requires": ["achievements"]},
        ],
    }


def _standard_founder_temperature() -> dict[str, Any]:
    return {
        "score_kind": "founder_temperature", "name": "standard", "version": 1,
        "description": "Recency and intensity of entrepreneurial activity, per-signal half-lives, no double counting.",
        "normalization": {"floor": 0, "min_coverage": 0.0, "full_coverage": 0.34},
        "correlation_policy": "exclusive",
        "default_half_life_days": 180,
        "lists": {"notable_employers": DEFAULT_NOTABLE_EMPLOYERS},
        "criteria": [
            {"id": "founding_event", "label": "Founded a company / became a founder", "weight": 150, "type": "signal",
             "signal_types": ["founded_company", "became_founder"], "half_life_days": 180, "requires": ["career"]},
            {"id": "new_domain_live", "label": "New company domain went live", "weight": 150, "type": "signal",
             "signal_types": ["launched_company_domain"], "half_life_days": 120, "requires": ["company_link"]},
            {"id": "notable_career_move", "label": "Notable career move", "weight": 120, "type": "signal",
             "signal_types": ["notable_career_move"], "half_life_days": 180, "requires": ["career"]},
            {"id": "left_employer", "label": "Recently left an employer", "weight": 60, "type": "signal",
             "signal_types": ["left_employer"], "half_life_days": 120, "requires": ["career"]},
            {"id": "founding_team", "label": "Formed a founding team", "weight": 50, "type": "signal",
             "signal_types": ["formed_founding_team"], "half_life_days": 120, "requires": ["company_link"]},
            {"id": "stealth", "label": "Went stealth", "weight": 35, "type": "signal",
             "signal_types": ["entered_stealth"], "half_life_days": 90, "requires": ["career"]},
            {"id": "career_transition", "label": "Relevant career transition", "weight": 30, "type": "signal",
             "signal_types": ["career_transition"], "half_life_days": 180, "requires": ["career"]},
            {"id": "technical_work", "label": "Published technical work", "weight": 20, "type": "signal",
             "signal_types": ["published_technical_work"], "half_life_days": 365, "requires": ["research"]},
        ],
    }


def _standard_company_quality_v1() -> dict[str, Any]:
    return {
        "score_kind": "company_quality", "name": "standard", "version": 1,
        "description": "Initial company-quality defaults. Not validated predictive weights.",
        "normalization": {"floor": 0, "min_coverage": 0.34, "full_coverage": 0.67},
        "correlation_policy": "exclusive",
        "include_team": True,
        "criteria": [
            {"id": "technical_differentiation", "label": "Technical differentiation", "weight": 20, "type": "signal",
             "signal_types": ["technical_differentiation", "research_commercialization"], "requires": ["website"]},
            {"id": "market_opportunity", "label": "Market opportunity", "weight": 15, "type": "signal",
             "signal_types": ["market_relevance"], "requires": ["website"]},
            {"id": "product_development", "label": "Product development evidence", "weight": 15, "type": "signal",
             "signal_types": ["product_development_evidence", "product_clarity"], "requires": ["website"]},
            {"id": "founding_team", "label": "Founding-team capabilities", "weight": 15, "type": "team_score",
             "score_kind": "founder_quality", "aggregation": "top_plus_depth", "requires": ["team"]},
            {"id": "defensibility", "label": "Defensibility", "weight": 10, "type": "signal",
             "signal_types": ["defensibility"], "requires": ["website"]},
            {"id": "commercial_validation", "label": "Commercial validation", "weight": 10, "type": "signal",
             "signal_types": ["customer_validation"], "requires": ["website"]},
            {"id": "execution", "label": "Evidence of execution", "weight": 10, "type": "signal",
             "signal_types": ["execution_evidence"], "requires": ["website"]},
            {"id": "business_model", "label": "Business-model clarity", "weight": 5, "type": "signal",
             "signal_types": ["business_model_clarity"], "requires": ["website"]},
        ],
    }


def _standard_company_quality() -> dict[str, Any]:
    """v2 adds founder-market fit: about 9% of the total (10 of 110 points)."""
    definition = _standard_company_quality_v1()
    definition["version"] = 2
    definition["description"] = ("Initial company-quality defaults plus founder-market fit (10 of 110 points). "
                                 "Not validated predictive weights.")
    definition["criteria"].append(
        {"id": "founder_market_fit", "label": "Founder-market fit", "weight": 10, "type": "market_fit",
         "requires": ["team", "founder_background", "company_focus"]})
    return definition


def _standard_company_temperature() -> dict[str, Any]:
    return {
        "score_kind": "company_temperature", "name": "standard", "version": 1,
        "description": "Recency of company formation and activity. Initial defaults.",
        "normalization": {"floor": 0, "min_coverage": 0.0, "full_coverage": 0.34},
        "correlation_policy": "exclusive",
        "default_half_life_days": 120,
        "criteria": [
            {"id": "domain_launch", "label": "Recent website or domain launch", "weight": 20, "type": "signal",
             "signal_types": ["new_domain_registered", "first_live_website"], "half_life_days": 120,
             "requires": ["website"]},
            {"id": "formation", "label": "Recent company formation", "weight": 20, "type": "signal",
             "signal_types": ["recent_incorporation"], "half_life_days": 240, "requires": ["incorporation"]},
            {"id": "product_launch", "label": "Recent product launch", "weight": 15, "type": "signal",
             "signal_types": ["recent_product_launch", "out_of_stealth"], "half_life_days": 90, "requires": ["website"]},
            {"id": "funding", "label": "Recent funding activity", "weight": 15, "type": "signal",
             "signal_types": ["recent_funding"], "half_life_days": 180, "requires": ["funding"]},
            {"id": "team_formation", "label": "Recent founder or team formation", "weight": 15, "type": "signal",
             "signal_types": ["team_disclosed"], "half_life_days": 120, "requires": ["team"]},
            {"id": "hiring", "label": "Recent hiring activity", "weight": 5, "type": "signal",
             "signal_types": ["hiring_activity"], "half_life_days": 60, "requires": ["website"]},
            {"id": "technical_release", "label": "Recent technical releases", "weight": 5, "type": "signal",
             "signal_types": ["technical_release"], "half_life_days": 90, "requires": ["website"]},
            {"id": "commercial", "label": "Recent commercial activity", "weight": 5, "type": "signal",
             "signal_types": ["customer_announcement", "website_expansion"], "half_life_days": 90,
             "requires": ["website"]},
        ],
    }


BUILTIN_CONFIGS = [
    (_standard_founder_quality, True), (_legacy_founder_quality, False),
    (_standard_founder_temperature, True), (_legacy_founder_temperature, False),
    (_standard_company_quality, True), (_standard_company_quality_v1, False), (_standard_company_temperature, True),
]


def config_id_for(definition: dict[str, Any]) -> str:
    return f"{definition['score_kind']}:{definition['name']}:v{definition['version']}"


def ensure_default_configs(conn) -> None:
    for factory, is_default in BUILTIN_CONFIGS:
        definition = factory()
        config_id = config_id_for(definition)
        installed = conn.execute(
            "INSERT INTO scoring_configs(config_id,score_kind,name,version,definition_json,is_default,note,created_by,"
            "created_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(config_id) DO NOTHING",
            (config_id, definition["score_kind"], definition["name"], definition["version"], dumps(definition),
             0, "builtin", "system", utc_now()),
        ).rowcount == 1
        if is_default:
            current = conn.execute(
                "SELECT config_id, name, version, created_by FROM scoring_configs WHERE score_kind=? AND is_default=1",
                (definition["score_kind"],)).fetchone()
            # A newly installed builtin version takes over from the older
            # builtin default of the same name, once. Choosing another
            # default afterwards (including the old version) is respected.
            superseded = bool(installed and current and current["created_by"] == "system"
                              and current["name"] == definition["name"]
                              and int(current["version"]) < int(definition["version"]))
            if superseded:
                conn.execute("UPDATE scoring_configs SET is_default=0 WHERE config_id=?", (current["config_id"],))
            if not current or superseded:
                conn.execute("UPDATE scoring_configs SET is_default=1 WHERE config_id=?", (config_id,))


def get_config(conn, config_id: str) -> dict[str, Any]:
    ensure_default_configs(conn)
    row = conn.execute("SELECT * FROM scoring_configs WHERE config_id=?", (config_id,)).fetchone()
    if not row:
        raise KeyError(f"Unknown scoring config {config_id}")
    return {**dict(row), "definition": loads(row["definition_json"], {})}


def default_config(conn, score_kind: str) -> dict[str, Any]:
    ensure_default_configs(conn)
    row = conn.execute("SELECT config_id FROM scoring_configs WHERE score_kind=? AND is_default=1",
                       (score_kind,)).fetchone()
    return get_config(conn, row["config_id"])


def list_configs(conn) -> list[dict[str, Any]]:
    ensure_default_configs(conn)
    return [{**dict(r), "definition": loads(r["definition_json"], {})} for r in conn.execute(
        "SELECT * FROM scoring_configs ORDER BY score_kind, name, version").fetchall()]


def validate_definition(definition: dict[str, Any]) -> None:
    if definition.get("score_kind") not in SCORE_KINDS or definition["score_kind"] == "data_confidence":
        raise ValueError("score_kind must be one of the scored kinds")
    criteria = definition.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("criteria must be a non-empty list")
    seen = set()
    for criterion in criteria:
        cid = criterion.get("id")
        if not cid or cid in seen:
            raise ValueError(f"criterion ids must be unique and non-empty ({cid!r})")
        seen.add(cid)
        if float(criterion.get("weight", -1)) < 0:
            raise ValueError(f"criterion {cid}: weight must be >= 0")
        ctype = criterion.get("type")
        if ctype == "signal":
            for st in criterion.get("signal_types") or []:
                if st not in REGISTRY:
                    raise ValueError(f"criterion {cid}: unknown signal type {st}")
            if not criterion.get("signal_types"):
                raise ValueError(f"criterion {cid}: signal_types required")
        elif ctype == "list_match":
            if criterion.get("list") not in (definition.get("lists") or {}):
                raise ValueError(f"criterion {cid}: list {criterion.get('list')!r} not defined in lists")
            if criterion.get("facts") not in {"education", "employment"}:
                raise ValueError(f"criterion {cid}: facts must be education or employment")
        elif ctype == "team_score":
            if criterion.get("aggregation", "top_plus_depth") not in TEAM_AGGREGATIONS:
                raise ValueError(f"criterion {cid}: unknown aggregation")
        elif ctype == "market_fit":
            pass  # reads the founder-vs-company overlap captured in the context
        else:
            raise ValueError(f"criterion {cid}: unknown type {ctype!r}")
        hl = criterion.get("half_life_days")
        if hl is not None and float(hl) <= 0:
            raise ValueError(f"criterion {cid}: half_life_days must be > 0")
    floor = float((definition.get("normalization") or {}).get("floor", 0))
    if not 0 <= floor < 100:
        raise ValueError("normalization.floor must be in [0, 100)")


def create_config_version(conn, definition: dict[str, Any], *, actor: str, note: str = "",
                          make_default: bool = False, workspace_id: str = "") -> dict[str, Any]:
    """Save an edited config as a new immutable version."""
    definition = copy.deepcopy(definition)
    validate_definition(definition)
    # Seed the built-ins first, or on a fresh store an edited config would be
    # numbered v1 and take over the built-in's identity.
    ensure_default_configs(conn)
    latest = conn.execute(
        "SELECT MAX(version) AS v FROM scoring_configs WHERE score_kind=? AND name=?",
        (definition["score_kind"], definition["name"]),
    ).fetchone()["v"]
    definition["version"] = int(latest or 0) + 1
    config_id = config_id_for(definition)
    conn.execute(
        "INSERT INTO scoring_configs(config_id,score_kind,name,version,definition_json,is_default,workspace_id,note,"
        "created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (config_id, definition["score_kind"], definition["name"], definition["version"], dumps(definition), 0,
         workspace_id, note, actor, utc_now()),
    )
    if make_default:
        set_default_config(conn, config_id, actor=actor)
    return get_config(conn, config_id)


def set_default_config(conn, config_id: str, *, actor: str) -> None:
    config = get_config(conn, config_id)
    conn.execute("UPDATE scoring_configs SET is_default=0 WHERE score_kind=?", (config["score_kind"],))
    conn.execute("UPDATE scoring_configs SET is_default=1 WHERE config_id=?", (config_id,))
    from .entities import audit
    audit(conn, "scoring_default_changed", entity_type="scoring_config", entity_id=config_id, actor=actor)


# --------------------------------------------------------------- list matching

def _list_patterns(entries: list[str]) -> list[tuple[str, re.Pattern]]:
    patterns = []
    for entry in entries:
        aliases = [a.strip() for a in str(entry).split("|") if a.strip()]
        if not aliases:
            continue
        joined = "|".join(re.escape(a.lower()) for a in sorted(aliases, key=len, reverse=True))
        patterns.append((aliases[0], re.compile(rf"(?<![a-z0-9])(?:{joined})(?![a-z0-9])")))
    return patterns


def match_list(value: str, entries: list[str]) -> str:
    text = str(value or "").lower()
    for canonical, pattern in _list_patterns(entries):
        if pattern.search(text):
            return canonical
    return ""


# ------------------------------------------------------------- input context

def build_context(conn, entity_type: str, entity_id: str, *, score_kind: str) -> dict[str, Any]:
    """Everything a run reads, captured so it can be stored and replayed."""
    signals = [dict(r) for r in conn.execute(
        "SELECT signal_id,signal_type,category,value_json,strength,confidence,event_at,detected_at,verification,"
        "correlation_key,scoring,source,explanation FROM signals WHERE entity_type=? AND entity_id=? AND active=1 "
        "ORDER BY signal_id", (entity_type, entity_id)).fetchall()]
    for s in signals:
        s["value"] = loads(s.pop("value_json"), {})
    context: dict[str, Any] = {"entity_type": entity_type, "entity_id": entity_id, "signals": signals}
    if entity_type == "person":
        education = [dict(r) for r in conn.execute(
            "SELECT education_id,institution,degree,field_of_study,end_year,verification,source FROM education_history "
            "WHERE person_id=? ORDER BY education_id", (entity_id,))]
        employment = [dict(r) for r in conn.execute(
            "SELECT employment_id,organization,title,start_date,end_date,is_current,verification,source "
            "FROM employment_history WHERE person_id=? ORDER BY employment_id", (entity_id,))]
        person = conn.execute("SELECT location FROM people WHERE person_id=?", (entity_id,)).fetchone()
        enriched = conn.execute(
            "SELECT count(*) AS n FROM person_enrichment WHERE person_id=? AND state IN "
            "('successfully_enriched','partially_enriched','stale')", (entity_id,)).fetchone()["n"]
        ever_requested = conn.execute(
            "SELECT count(*) AS n FROM person_enrichment WHERE person_id=?", (entity_id,)).fetchone()["n"]
        achievements = conn.execute("SELECT count(*) AS n FROM achievements WHERE person_id=?", (entity_id,)).fetchone()["n"]
        research_ids = conn.execute(
            "SELECT count(*) AS n FROM person_identifiers WHERE person_id=? AND scheme IN ('orcid','openalex')",
            (entity_id,)).fetchone()["n"]
        founder_links = conn.execute(
            "SELECT count(*) AS n FROM company_people WHERE person_id=? AND relationship_type IN ('founder','co_founder')",
            (entity_id,)).fetchone()["n"]
        enriched = int(enriched) > 0
        context["facts"] = {"education": education, "employment": employment}
        context["availability"] = {
            "education": bool(education) or enriched,
            "employment": bool(employment) or enriched,
            "research": (enriched or bool(education) or bool(employment) or int(research_ids) > 0
                         or any(s["signal_type"] == "research_experience" for s in signals)),
            "achievements": int(achievements) > 0,
            "location": bool(person and person["location"]),
            "career": enriched or bool(employment),
            "company_link": int(founder_links) > 0,
        }
        context["enriched"] = enriched
        context["enrichment_requested"] = int(ever_requested) > 0
    else:
        company = conn.execute("SELECT * FROM companies WHERE company_id=?", (entity_id,)).fetchone()
        company = dict(company) if company else {}
        facts = loads(company.get("facts_json"), {})
        domain = conn.execute("SELECT * FROM domains WHERE domain=?", (company.get("primary_domain", ""),)).fetchone()
        crawled = conn.execute("SELECT count(*) AS n FROM website_snapshots WHERE company_id=?", (entity_id,)).fetchone()["n"]
        founders = conn.execute(
            "SELECT count(*) AS n FROM company_people WHERE company_id=? AND relationship_type IN ('founder','co_founder','ceo','cto')",
            (entity_id,)).fetchone()["n"]
        funding = conn.execute("SELECT count(*) AS n FROM funding_events WHERE company_id=?", (entity_id,)).fetchone()["n"]
        context["facts"] = {}
        context["availability"] = {
            # Website criteria can only be judged against real site text: a
            # crawl, or a substantive homepage (the legacy screen's 150-word
            # bar). A one-line description is not enough to call "no evidence
            # of differentiation" a confirmed negative.
            "website": int(crawled) > 0 or int(facts.get("word_count", 0) or 0) >= SUBSTANTIVE_HOMEPAGE_WORDS,
            "registration": bool(domain and domain["registered_at"]),
            "team": int(founders) > 0,
            "funding": int(funding) > 0,
            "incorporation": bool(company.get("founded_on")),
        }
        context["enriched"] = int(crawled) > 0
        context["enrichment_requested"] = True
        if score_kind == "company_quality":
            team = [dict(r) for r in conn.execute(
                "SELECT cp.person_id, cp.relationship_type, cp.title, p.full_name, p.quality_score, p.quality_state "
                "FROM company_people cp JOIN people p ON p.person_id=cp.person_id WHERE cp.company_id=? "
                "AND p.status='active' AND cp.relationship_type IN ('founder','co_founder','ceo','cto') "
                "ORDER BY cp.person_id", (entity_id,))]
            context["team"] = team
            if company:
                fit = market_fit.build(conn, company, team)
                context["market_fit"] = fit
                context["availability"]["founder_background"] = bool(fit["members"])
                context["availability"]["company_focus"] = bool(fit["company_areas"])
    return context


# ------------------------------------------------------------------- engine

TEAM_AGGREGATIONS = ("max", "mean", "weighted", "technical_emphasis", "top_plus_depth")


def aggregate_team(members: list[dict[str, Any]], method: str = "top_plus_depth") -> float | None:
    """Combine founder-quality scores of a team. ``None`` if nobody is scored."""
    scored = [m for m in members if m.get("quality_score") is not None and m.get("quality_state") != "not_scored"]
    if not scored:
        return None
    values = [float(m["quality_score"]) for m in scored]
    if method == "max":
        return max(values)
    if method == "mean":
        return sum(values) / len(values)
    if method in {"weighted", "technical_emphasis"}:
        total = weight_sum = 0.0
        for m in scored:
            weight = 1.5 if m["relationship_type"] in {"founder", "co_founder"} else 1.0
            if method == "technical_emphasis" and (m["relationship_type"] == "cto" or re.search(r"cto|technolog|engineer|scien", str(m.get("title", "")), re.I)):
                weight *= 1.5
            total += weight * float(m["quality_score"])
            weight_sum += weight
        return total / weight_sum
    top = max(values)
    rest = sorted(values, reverse=True)[1:]
    return 0.7 * top + 0.3 * (sum(rest) / len(rest)) if rest else top


def _event_group(signal: dict[str, Any]) -> str:
    key = str(signal.get("correlation_key") or "")
    return key.split("|")[-1] if key and key != "default" else f"sig:{signal['signal_id']}"


def evaluate(definition: dict[str, Any], context: dict[str, Any], *, as_of: datetime | None = None) -> dict[str, Any]:
    """Pure function: config + captured context -> score and contributions."""
    as_of = as_of or datetime.now(timezone.utc)
    norm = definition.get("normalization") or {}
    floor = float(norm.get("floor", 0))
    lists = definition.get("lists") or {}
    policy = definition.get("correlation_policy", "exclusive")
    default_hl = definition.get("default_half_life_days")
    availability = context.get("availability", {})
    signals = context.get("signals", [])
    criteria = sorted(definition["criteria"], key=lambda c: -float(c.get("weight", 0)))
    used_groups: dict[str, str] = {}
    contributions: list[dict[str, Any]] = []
    for criterion in criteria:
        weight = float(criterion.get("weight", 0))
        base = {"criterion": criterion["id"], "label": criterion.get("label", criterion["id"]), "weight": weight,
                "strength": 0.0, "confidence": 0.0, "freshness": 1.0, "earned": 0.0, "signal_id": "",
                "source": "", "evidence": []}
        requires = criterion.get("requires") or []
        missing = [r for r in requires if not availability.get(r, False)]
        ctype = criterion.get("type")
        if ctype == "team_score" and definition.get("include_team", True) is False:
            contributions.append({**base, "status": "excluded", "reason": "team contribution disabled in this config"})
            continue
        candidates: list[dict[str, Any]] = []
        if ctype == "signal":
            types = set(criterion.get("signal_types") or [])
            value_filter = criterion.get("value_in_list") or {}
            for signal in signals:
                if signal["signal_type"] not in types:
                    continue
                spec = REGISTRY.get(signal["signal_type"])
                if spec and not spec.scoring and not criterion.get("allow_non_scoring"):
                    continue
                if value_filter:
                    hit = match_list(signal["value"].get(value_filter.get("field", ""), ""),
                                     lists.get(value_filter.get("list", ""), []))
                    if not hit:
                        continue
                hl = criterion.get("half_life_days", default_hl if not (spec and spec.enduring) else None)
                age = age_days(signal["event_at"], as_of) if hl else None
                fresh = freshness(age, float(hl)) if hl else 1.0
                max_age = criterion.get("max_age_days")
                expired = bool(max_age and age is not None and age > float(max_age))
                conflict = bool(signal["value"].get("conflict")) or signal.get("verification") == "conflicting"
                earned = 0.0 if (expired or conflict) else weight * float(signal["strength"]) * float(signal["confidence"]) * fresh
                candidates.append({
                    "signal": signal, "earned": earned, "fresh": fresh, "expired": expired, "conflict": conflict,
                    "group": _event_group(signal), "age": age,
                })
        elif ctype == "list_match":
            facts = context.get("facts", {}).get(criterion["facts"], [])
            entries = lists.get(criterion["list"], [])
            for fact in facts:
                hit = match_list(fact.get(criterion["field"], ""), entries)
                if hit:
                    confidence = 0.9 if fact.get("verification") == "verified" else 0.75
                    candidates.append({
                        "signal": {"signal_id": "", "strength": 1.0, "confidence": confidence,
                                   "source": fact.get("source", ""), "verification": fact.get("verification", ""),
                                   "explanation": f"{hit}: {fact.get(criterion['field'])}",
                                   "value": {"match": hit, "fact": fact}},
                        "earned": weight * confidence, "fresh": 1.0, "expired": False, "conflict": False,
                        "group": f"fact:{criterion['id']}", "age": None,
                    })
        elif ctype == "team_score":
            team = context.get("team", [])
            value = aggregate_team(team, criterion.get("aggregation", "top_plus_depth"))
            if value is not None:
                candidates.append({
                    "signal": {"signal_id": "", "strength": round(value / 100.0, 4), "confidence": 1.0,
                               "source": "founder_quality", "explanation": f"Team founder-quality {value:.1f} "
                               f"({criterion.get('aggregation', 'top_plus_depth')})",
                               "value": {"members": [{k: m.get(k) for k in ("person_id", "relationship_type", "quality_score")} for m in team]}},
                    "earned": weight * value / 100.0, "fresh": 1.0, "expired": False, "conflict": False,
                    "group": "team", "age": None,
                })
                missing = []
        elif ctype == "market_fit":
            fit_input = context.get("market_fit") or {}
            fit = market_fit.best_fit(fit_input)
            if fit and not missing:
                member = fit["member"]
                candidates.append({
                    "signal": {"signal_id": "", "strength": fit["strength"], "confidence": fit["confidence"],
                               "source": "founder_market_fit",
                               "explanation": market_fit.explain(fit, fit_input["company_areas"]),
                               "value": {"person_id": member["person_id"], "shared_areas": fit["shared"],
                                         "founder": {a: member["areas"][a] for a in fit["shared"]},
                                         "company": {a: fit_input["company_areas"][a] for a in fit["shared"]}}},
                    "earned": weight * fit["strength"] * fit["confidence"], "fresh": 1.0, "expired": False,
                    "conflict": False, "group": "fact:founder_market_fit", "age": None,
                })
        candidates.sort(key=lambda c: -c["earned"])
        chosen = None
        correlated_with = ""
        for cand in candidates:
            if cand["expired"] or cand["conflict"]:
                continue
            if policy == "exclusive" and cand["group"] in used_groups and not cand["group"].startswith(("sig:", "fact:")):
                correlated_with = used_groups[cand["group"]]
                continue
            chosen = cand
            break
        if chosen and chosen["earned"] > 0:
            sig = chosen["signal"]
            if policy == "exclusive":
                used_groups.setdefault(chosen["group"], criterion["id"])
            contributions.append({
                **base, "status": "confirmed_positive", "signal_id": sig.get("signal_id", ""),
                "strength": float(sig["strength"]), "confidence": float(sig["confidence"]),
                "freshness": round(chosen["fresh"], 4), "earned": round(chosen["earned"], 4),
                "source": sig.get("source", ""),
                "reason": sig.get("explanation", "") + (f" · {chosen['age']:.0f} days old" if chosen["age"] is not None else ""),
                "evidence": [{"signal_id": sig.get("signal_id", ""), "value": sig.get("value", {}),
                              "verification": sig.get("verification", "")}],
            })
            continue
        if correlated_with:
            contributions.append({**base, "status": "correlated",
                                  "reason": f"same underlying event already counted under '{correlated_with}'"})
        elif any(c["conflict"] for c in candidates):
            contributions.append({**base, "status": "conflicting", "reason": "contradictory evidence on record"})
        elif candidates and all(c["expired"] for c in candidates):
            contributions.append({**base, "status": "excluded", "reason": "matching events are older than max_age_days"})
        elif missing:
            status = "not_enriched" if (context.get("entity_type") == "person" and not context.get("enriched")) else "unknown"
            contributions.append({**base, "status": status, "reason": f"missing data: {', '.join(missing)}"})
        elif candidates:
            # Matched but decayed to zero contribution.
            best = candidates[0]
            contributions.append({**base, "status": "confirmed_positive", "earned": 0.0,
                                  "freshness": round(best["fresh"], 4), "reason": "matched, fully decayed"})
        else:
            contributions.append({**base, "status": "confirmed_negative", "reason": "data present, no matching evidence"})

    possible = sum(float(c.get("weight", 0)) for c in definition["criteria"]
                   if not (c.get("type") == "team_score" and definition.get("include_team", True) is False))
    evaluable = sum(c["weight"] for c in contributions if c["status"] in STATUS_EVALUABLE)
    earned = sum(c["earned"] for c in contributions)
    span = 100.0 - floor
    # Nothing evaluable at all means "no evidence yet", which is not a zero.
    conservative = floor + span * (earned / possible) if possible and evaluable else None
    evidence_score = floor + span * (earned / evaluable) if evaluable else None
    coverage = evaluable / possible if possible else 0.0
    positives = [c for c in contributions if c["status"] == "confirmed_positive" and c["earned"] > 0]
    confidence = (sum(c["confidence"] * c["weight"] for c in positives) / sum(c["weight"] for c in positives)) if positives else 0.0
    min_cov, full_cov = float(norm.get("min_coverage", 0.34)), float(norm.get("full_coverage", 0.67))
    state = "insufficient_data" if coverage < min_cov else "provisional" if coverage < full_cov else "scored"
    if possible == 0 or evaluable == 0:
        state = "insufficient_data"
    return {
        "score": round(clamp(conservative), 2) if conservative is not None else None,
        "evidence_score": round(clamp(evidence_score), 2) if evidence_score is not None else None,
        "raw_points": round(earned, 4), "possible_points": possible, "evaluable_points": evaluable,
        "coverage": round(coverage, 4), "confidence": round(confidence, 4), "state": state,
        "contributions": contributions,
        "input_signal_ids": sorted({c["signal_id"] for c in contributions if c.get("signal_id")}),
    }


# --------------------------------------------------------------- persistence

# A re-run whose inputs are unchanged (only time has passed, so freshness
# moved) is recorded only when the score moves this many points or changes
# band/state. Each checkpoint is one small row; it shares its inputs and
# recomputes its contributions on demand.
FRESHNESS_STEP = max(1.0, float(os.getenv("INTEL_SCORE_FRESHNESS_STEP", "5")))


def _band(score: float | None) -> str:
    if score is None:
        return "none"
    return "high" if score >= 65 else "mid" if score >= 40 else "low"


def _store_inputs(conn, context: dict[str, Any]) -> str:
    """Content-addressed inputs: identical contexts are stored once."""
    inputs_hash = content_hash(context)
    conn.execute(
        "INSERT INTO score_inputs(inputs_hash,inputs_json,created_at) VALUES (?,?,?) ON CONFLICT(inputs_hash) DO NOTHING",
        (inputs_hash, dumps(context), utc_now()),
    )
    return inputs_hash


def _compact_evidence(contribution: dict[str, Any]) -> list[dict[str, Any]]:
    """A signal-backed contribution points at its signal row (which holds the
    value); only list matches, which have no signal, keep a small excerpt."""
    if contribution.get("signal_id"):
        return []
    compact = []
    for item in contribution.get("evidence") or []:
        value = item.get("value") or {}
        if "shared_areas" in value:
            # Founder-market fit: which founder, which areas. The phrases are in the reason.
            compact.append({"person_id": value.get("person_id", ""), "shared_areas": value["shared_areas"]})
            continue
        fact = value.get("fact") or {}
        compact.append({"match": value.get("match", ""),
                        "fact": {k: fact[k] for k in ("institution", "organization", "title", "degree") if fact.get(k)}})
    return compact


def _persist_run(conn, entity_type: str, entity_id: str, config: dict[str, Any], result: dict[str, Any],
                 context: dict[str, Any], *, trigger: str, as_of: str, force: bool = False) -> tuple[str, bool]:
    inputs_hash = content_hash(context)
    latest = conn.execute(
        "SELECT run_id, inputs_hash, score, state FROM score_runs WHERE entity_type=? AND entity_id=? AND config_id=? "
        "ORDER BY calculated_at DESC LIMIT 1", (entity_type, entity_id, config["config_id"]),
    ).fetchone()
    same_inputs = bool(latest) and latest["inputs_hash"] == inputs_hash
    if same_inputs and not force:
        prior, current = latest["score"], result["score"]
        unchanged = (latest["state"] == result["state"] and _band(prior) == _band(current)
                     and (prior is None) == (current is None)
                     and (prior is None or abs(float(prior) - float(current)) < FRESHNESS_STEP))
        if unchanged:
            return latest["run_id"], False
    _store_inputs(conn, context)
    with_contributions = not same_inputs or force
    run_id = new_id("run")
    conn.execute(
        "INSERT INTO score_runs(run_id,entity_type,entity_id,score_kind,config_id,engine_version,score,conservative_score,"
        "evidence_score,raw_points,possible_points,coverage,confidence,state,input_signal_ids_json,inputs_hash,"
        "has_contributions,trigger,calculated_at,as_of) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, entity_type, entity_id, config["score_kind"], config["config_id"], ENGINE_VERSION, result["score"],
         result["score"], result["evidence_score"], result["raw_points"], result["possible_points"], result["coverage"],
         result["confidence"], result["state"], dumps(result["input_signal_ids"]), inputs_hash,
         int(with_contributions), trigger if with_contributions else f"{trigger}:freshness", utc_now(), as_of),
    )
    if with_contributions:
        for position, c in enumerate(result["contributions"]):
            conn.execute(
                "INSERT INTO score_contributions(run_id,position,criterion,label,signal_id,weight,strength,confidence,"
                "freshness,earned,status,reason,source,evidence_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, position, c["criterion"], c["label"], c.get("signal_id", ""), c["weight"], c["strength"],
                 c["confidence"], c["freshness"], c["earned"], c["status"], c.get("reason", "")[:300], c.get("source", ""),
                 dumps(_compact_evidence(c))),
            )
    return run_id, True


def score_with_config(conn, entity_type: str, entity_id: str, config_id: str, *, trigger: str = "manual",
                      as_of: datetime | None = None, force: bool = False) -> dict[str, Any]:
    config = get_config(conn, config_id)
    as_of = as_of or datetime.now(timezone.utc)
    context = build_context(conn, entity_type, entity_id, score_kind=config["score_kind"])
    result = evaluate(config["definition"], context, as_of=as_of)
    run_id, created = _persist_run(conn, entity_type, entity_id, config, result, context, trigger=trigger,
                                   as_of=as_of.isoformat(), force=force)
    return {"run_id": run_id, "created": created, "config_id": config_id, **{k: v for k, v in result.items() if k != "contributions"},
            "contributions": result["contributions"]}


def score_entity(conn, entity_type: str, entity_id: str, *, trigger: str = "incremental",
                 as_of: datetime | None = None) -> dict[str, Any]:
    """Score one entity with every default config for its type; update caches."""
    kinds = ("founder_quality", "founder_temperature") if entity_type == "person" else ("company_quality", "company_temperature")
    table, pk = ("people", "person_id") if entity_type == "person" else ("companies", "company_id")
    results: dict[str, Any] = {}
    for kind in kinds:
        config = default_config(conn, kind)
        results[kind] = score_with_config(conn, entity_type, entity_id, config["config_id"], trigger=trigger, as_of=as_of)
    quality, temperature = results[kinds[0]], results[kinds[1]]
    confidence = data_confidence(conn, entity_type, entity_id, [quality, temperature])
    results["data_confidence"] = confidence
    extra = ""
    params: list[Any] = [quality["score"], quality["state"], temperature["score"], temperature["state"],
                         confidence["score"], utc_now()]
    if entity_type == "company":
        team_row = next((c for c in quality["contributions"] if c["criterion"] == "founding_team"), None)
        extra = ", team_score=?"
        params.append(round(team_row["strength"] * 100, 2) if team_row and team_row["status"] == "confirmed_positive" else None)
    conn.execute(
        f"UPDATE {table} SET quality_score=?, quality_state=?, temperature_score=?, temperature_state=?, "
        f"data_confidence=?, scored_at=?{extra} WHERE {pk}=?", (*params, entity_id),
    )
    return results


def data_confidence(conn, entity_type: str, entity_id: str, runs: list[dict[str, Any]]) -> dict[str, Any]:
    table, pk = ("people", "person_id") if entity_type == "person" else ("companies", "company_id")
    row = conn.execute(f"SELECT data_completeness FROM {table} WHERE {pk}=?", (entity_id,)).fetchone()
    completeness = float(row["data_completeness"]) if row else 0.0
    coverage = sum(float(r["coverage"]) for r in runs) / max(len(runs), 1)
    verif = conn.execute(
        "SELECT verification, count(*) AS n FROM signals WHERE entity_type=? AND entity_id=? AND active=1 GROUP BY verification",
        (entity_type, entity_id)).fetchall()
    weights = {"verified": 1.0, "extracted": 0.75, "self_reported": 0.6, "inferred": 0.4, "conflicting": 0.0}
    total = sum(int(v["n"]) for v in verif)
    verification = (sum(weights.get(v["verification"], 0.5) * int(v["n"]) for v in verif) / total) if total else 0.0
    score = round(100 * (0.35 * completeness + 0.35 * coverage + 0.30 * verification), 2)
    components = {"data_completeness": completeness, "score_coverage": round(coverage, 4),
                  "verification_quality": round(verification, 4)}
    # Persisted as a run so it has history like every other score.
    context = {"entity_type": entity_type, "entity_id": entity_id, "components": components}
    inputs_hash = content_hash(context)
    latest = conn.execute(
        "SELECT run_id, inputs_hash FROM score_runs WHERE entity_type=? AND entity_id=? AND score_kind='data_confidence' "
        "ORDER BY calculated_at DESC LIMIT 1", (entity_type, entity_id)).fetchone()
    if not latest or latest["inputs_hash"] != inputs_hash:
        _store_inputs(conn, context)
        conn.execute(
            "INSERT INTO score_runs(run_id,entity_type,entity_id,score_kind,config_id,engine_version,score,conservative_score,"
            "raw_points,possible_points,coverage,confidence,state,inputs_hash,has_contributions,trigger,calculated_at,as_of) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (new_id("run"), entity_type, entity_id, "data_confidence", "data_confidence:builtin:v1", ENGINE_VERSION, score,
             score, score, 100, 1.0, 1.0, "scored", inputs_hash, 0, "incremental", utc_now(), utc_now()),
        )
    return {"score": score, "components": components}


def _load_inputs(conn, inputs_hash: str) -> dict[str, Any]:
    row = conn.execute("SELECT inputs_json FROM score_inputs WHERE inputs_hash=?", (inputs_hash,)).fetchone()
    return loads(row["inputs_json"], {}) if row else {}


def reproduce_run(conn, run_id: str) -> dict[str, Any]:
    """Recompute a stored run from its own stored config and inputs."""
    run = conn.execute("SELECT * FROM score_runs WHERE run_id=?", (run_id,)).fetchone()
    if not run:
        raise KeyError("Run not found")
    config = get_config(conn, run["config_id"])
    context = _load_inputs(conn, run["inputs_hash"])
    as_of = parse_time(run["as_of"])
    result = evaluate(config["definition"], context, as_of=as_of)
    return {"run_id": run_id, "stored_score": run["score"], "reproduced_score": result["score"],
            "matches": (run["score"] is None and result["score"] is None)
            or (run["score"] is not None and result["score"] is not None and abs(float(run["score"]) - float(result["score"])) < 1e-6),
            "engine_version_then": run["engine_version"], "engine_version_now": ENGINE_VERSION}


def run_detail(conn, run_id: str) -> dict[str, Any]:
    run = conn.execute("SELECT * FROM score_runs WHERE run_id=?", (run_id,)).fetchone()
    if not run:
        raise KeyError("Run not found")
    data = dict(run)
    data["input_signal_ids"] = loads(data.pop("input_signal_ids_json"), [])
    if run["has_contributions"] or run["score_kind"] == "data_confidence":
        data["contributions"] = [
            {**dict(c), "evidence": loads(c["evidence_json"], [])}
            for c in conn.execute("SELECT * FROM score_contributions WHERE run_id=? ORDER BY position", (run_id,)).fetchall()
        ]
        for c in data["contributions"]:
            c.pop("evidence_json", None)
        if run["score_kind"] == "data_confidence":
            data["components"] = _load_inputs(conn, run["inputs_hash"]).get("components", {})
    else:
        # Freshness checkpoint: contributions are recomputed exactly from the
        # stored config and inputs at the run's own as-of time.
        config = get_config(conn, run["config_id"])
        result = evaluate(config["definition"], _load_inputs(conn, run["inputs_hash"]), as_of=parse_time(run["as_of"]))
        data["contributions"] = [{**c, "evidence": _compact_evidence(c)} for c in result["contributions"]]
        data["contributions_recomputed"] = True
    return data


def latest_runs(conn, entity_type: str, entity_id: str) -> dict[str, Any]:
    result = {}
    for kind in SCORE_KINDS:
        row = conn.execute(
            "SELECT r.run_id FROM score_runs r JOIN scoring_configs c ON c.config_id=r.config_id "
            "WHERE r.entity_type=? AND r.entity_id=? AND r.score_kind=? AND c.is_default=1 "
            "ORDER BY r.calculated_at DESC LIMIT 1", (entity_type, entity_id, kind)).fetchone()
        if not row and kind == "data_confidence":
            row = conn.execute(
                "SELECT run_id FROM score_runs WHERE entity_type=? AND entity_id=? AND score_kind='data_confidence' "
                "ORDER BY calculated_at DESC LIMIT 1", (entity_type, entity_id)).fetchone()
        if row:
            result[kind] = run_detail(conn, row["run_id"])
    return result


def score_history(conn, entity_type: str, entity_id: str, *, score_kind: str = "", limit: int = 200) -> list[dict[str, Any]]:
    clause = "AND score_kind=?" if score_kind else ""
    params = (entity_type, entity_id, score_kind, int(limit)) if score_kind else (entity_type, entity_id, int(limit))
    return [dict(r) for r in conn.execute(
        f"SELECT run_id,score_kind,config_id,engine_version,score,evidence_score,coverage,confidence,state,trigger,"
        f"calculated_at FROM score_runs WHERE entity_type=? AND entity_id=? {clause} ORDER BY calculated_at DESC LIMIT ?",
        params).fetchall()]


def enqueue_bulk_recompute(conn, *, entity_type: str, reason: str, config_id: str = "", batch: int = 200) -> int:
    """Asynchronous recomputation after a config change: one job per batch."""
    from . import jobs

    table, pk = ("people", "person_id") if entity_type == "person" else ("companies", "company_id")
    ids = [r[pk] for r in conn.execute(f"SELECT {pk} FROM {table} WHERE status='active' ORDER BY {pk}").fetchall()]
    count = 0
    stamp = utc_now()
    for start in range(0, len(ids), batch):
        jobs.enqueue(conn, "score_calculation", "score_batch",
                     {"entity_type": entity_type, "ids": ids[start:start + batch], "config_id": config_id, "reason": reason},
                     idempotency_key=f"bulk:{entity_type}:{config_id}:{reason}:{stamp}:{start}", priority=200)
        count += 1
    return count
