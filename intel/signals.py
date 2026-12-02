"""Signal registry and detectors.

A signal is an observed, evidence-backed fact or event about an entity.
Signals are *universal*: whether a school counts as "elite" or an employer as
"notable" is an opinion, so those judgements are made by the scoring config's
own lists at scoring time (``scoring.py``), never baked into a signal.

Deduplication: ``(entity, signal_type, correlation_key)`` is unique. Seeing
the same event again (another source, another crawl) adds a
``signal_evidence`` row instead of a second signal. The correlation key names
the underlying event (``org:acme``), so the scorer can also stop *different*
signal types derived from one event from double-counting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .normalize import normalize_person_name
from .util import age_days, dumps, loads, new_id, parse_time, stable_id, utc_now

RULE_VERSION = "intel-signals-v1"


@dataclass(frozen=True)
class SignalDefinition:
    signal_type: str
    category: str  # founder_quality | founder_temperature | company_quality | company_temperature | observation
    entity_type: str  # person | company
    label: str
    description: str
    scoring: bool = True
    enduring: bool = True
    detector: str = "automatic"  # automatic | manual | llm | provider


def _d(*args, **kwargs) -> SignalDefinition:
    return SignalDefinition(*args, **kwargs)


REGISTRY: dict[str, SignalDefinition] = {s.signal_type: s for s in [
    # Founder quality — enduring facts about the person.
    _d("advanced_technical_degree", "founder_quality", "person", "Advanced technical education",
       "MS/PhD (or equivalent) in a technical field."),
    _d("technical_depth", "founder_quality", "person", "Technical depth",
       "Engineering, research or scientist roles, or a technical degree."),
    _d("research_experience", "founder_quality", "person", "Research experience",
       "Research roles, research affiliations or a doctorate."),
    _d("prior_founding_experience", "founder_quality", "person", "Prior founding experience",
       "A past (ended) founder or co-founder role."),
    _d("successful_startup_outcome", "founder_quality", "person", "Previous successful startup outcome",
       "Acquisition/IPO of a company they founded. Requires explicit evidence.", detector="manual"),
    _d("patents_or_publications", "founder_quality", "person", "Relevant patents and publications",
       "Publications or patents on record."),
    _d("recognized_achievement", "founder_quality", "person", "Recognised professional achievement",
       "Honours and awards on record."),
    _d("olympiad_medal", "founder_quality", "person", "Olympiad medal",
       "International/national science olympiad medal on record."),
    _d("leadership_experience", "founder_quality", "person", "Leadership experience",
       "Director, VP, head-of or C-level roles."),
    _d("industry_experience_years", "founder_quality", "person", "Professional experience",
       "Years of dated professional experience (strength scales to 10 years)."),
    _d("domain_expertise", "founder_quality", "person", "Domain expertise",
       "Depth in the company's domain. Requires analyst or LLM assessment.", detector="manual"),
    _d("based_in_us", "observation", "person", "Based in the United States",
       "Location fact. Geography belongs in mandate fit; legacy configs may still score it.", scoring=False),
    _d("has_research_identifier", "observation", "person", "Has ORCID/OpenAlex identifier",
       "Useful for resolution; possessing an identifier is not evidence of quality.", scoring=False),

    # Founder temperature — dated events.
    _d("became_founder", "founder_temperature", "person", "Became a founder",
       "Started describing themselves as a founder.", enduring=False),
    _d("founded_company", "founder_temperature", "person", "Founded a company",
       "A new founder position with a start date.", enduring=False),
    _d("entered_stealth", "founder_temperature", "person", "Went stealth",
       "New role at a stealth company.", enduring=False),
    _d("left_employer", "founder_temperature", "person", "Left an employer",
       "A previously current position ended.", enduring=False),
    _d("notable_career_move", "founder_temperature", "person", "Notable career move",
       "Became CEO/CTO, or left a prior employer (list filters apply at scoring).", enduring=False),
    _d("career_transition", "founder_temperature", "person", "Relevant career transition",
       "New research affiliation or change of field.", enduring=False),
    _d("launched_company_domain", "founder_temperature", "person", "New company domain went live",
       "A company this person founded registered/launched its domain recently.", enduring=False),
    _d("formed_founding_team", "founder_temperature", "person", "Formed a founding team",
       "Their company now lists two or more founders.", enduring=False),
    _d("published_technical_work", "founder_temperature", "person", "Published technical work",
       "A new publication.", enduring=False),

    # Company quality.
    _d("technical_differentiation", "company_quality", "company", "Technical differentiation",
       "Proprietary/novel technology language, research or docs pages."),
    _d("market_relevance", "company_quality", "company", "Market relevance",
       "Clear sector and customer definition."),
    _d("product_clarity", "company_quality", "company", "Product clarity",
       "Concrete description, business model and maturity."),
    _d("product_development_evidence", "company_quality", "company", "Evidence of product development",
       "Docs, API, pricing or product pages; beta/launched maturity."),
    _d("customer_validation", "company_quality", "company", "Customer or commercial validation",
       "Named customers, case studies, 'trusted by'."),
    _d("defensibility", "company_quality", "company", "Potential defensibility",
       "Patents, proprietary data or research depth."),
    _d("research_commercialization", "company_quality", "company", "Research commercialisation",
       "Research-backed founders plus a research page."),
    _d("business_model_clarity", "company_quality", "company", "Business-model clarity",
       "Identifiable business model."),
    _d("execution_evidence", "company_quality", "company", "Evidence of execution",
       "Substantive site, hiring, multiple product pages, funding."),

    # Company temperature.
    _d("new_domain_registered", "company_temperature", "company", "Newly registered domain",
       "Registration date (RDAP).", enduring=False),
    _d("first_live_website", "company_temperature", "company", "First live website",
       "First time the site was seen live.", enduring=False),
    _d("recent_product_launch", "company_temperature", "company", "Recent product launch",
       "Maturity moved to launched/beta.", enduring=False),
    _d("team_disclosed", "company_temperature", "company", "Newly disclosed founding team",
       "Founders first identified on the site.", enduring=False),
    _d("recent_incorporation", "company_temperature", "company", "Recent incorporation",
       "Founded/incorporated this year or last.", enduring=False),
    _d("recent_funding", "company_temperature", "company", "Recent funding disclosure",
       "Funding event (e.g. Form D).", enduring=False),
    _d("hiring_activity", "company_temperature", "company", "Recent hiring activity",
       "Careers page present at last crawl.", enduring=False),
    _d("website_expansion", "company_temperature", "company", "Recent website expansion",
       "Meaningful homepage change.", enduring=False),
    _d("customer_announcement", "company_temperature", "company", "Recent customer announcements",
       "Commercial traction first observed.", enduring=False),
    _d("technical_release", "company_temperature", "company", "Recent technical release",
       "Docs/research page first observed.", enduring=False),
    _d("accelerator_participation", "company_temperature", "company", "Recent accelerator participation",
       "From accelerator providers when configured.", enduring=False, detector="provider"),
    _d("out_of_stealth", "company_temperature", "company", "Transition out of stealth",
       "Pre-launch site became launched/beta.", enduring=False),
]}


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def definition(signal_type: str) -> SignalDefinition | None:
    return REGISTRY.get(signal_type)


def registry_as_dicts() -> list[dict[str, Any]]:
    return [s.__dict__.copy() for s in REGISTRY.values()]


# ------------------------------------------------------------------- writing

def upsert_signal(conn, *, entity_type: str, entity_id: str, signal_type: str, correlation_key: str = "",
                  value: dict | None = None, strength: float = 1.0, confidence: float = 0.7, source: str = "",
                  event_at: str = "", verification: str = "extracted", explanation: str = "",
                  evidence: list[dict] | None = None, expires_at: str = "") -> tuple[str, bool]:
    spec = REGISTRY.get(signal_type)
    if spec is None:
        raise ValueError(f"Unknown signal type {signal_type}")
    now = utc_now()
    correlation_key = correlation_key or "default"
    signal_id = stable_id("sig", entity_type, entity_id, signal_type, correlation_key)
    cursor = conn.execute(
        "INSERT INTO signals(signal_id,entity_type,entity_id,signal_type,category,value_json,strength,source,event_at,"
        "detected_at,confidence,verification,active,expires_at,rule_version,correlation_key,scoring,explanation) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?) "
        "ON CONFLICT(entity_type,entity_id,signal_type,correlation_key) DO NOTHING",
        (signal_id, entity_type, entity_id, signal_type, spec.category, dumps(value or {}), float(strength), source,
         event_at or "", now, float(confidence), verification, expires_at, RULE_VERSION, correlation_key,
         int(spec.scoring), explanation[:500]),
    )
    created = cursor.rowcount == 1
    if not created:
        # Same event seen again: keep the strongest reading, never weaker,
        # and the earliest known event date. The value, wording and source
        # follow any reading at least as strong, so "1 founder" becomes
        # "3 founders" as the team is found, and always matches the strength
        # kept. (Every SET expression reads the row as it was before the update.)
        conn.execute(
            "UPDATE signals SET value_json=CASE WHEN ?>=strength THEN ? ELSE value_json END, "
            "explanation=CASE WHEN ?>=strength THEN ? ELSE explanation END, "
            "source=CASE WHEN ?>=strength AND ?<>'' THEN ? ELSE source END, "
            "strength=CASE WHEN ?>strength THEN ? ELSE strength END, "
            "confidence=CASE WHEN ?>confidence THEN ? ELSE confidence END, active=1, "
            "event_at=CASE WHEN event_at='' OR (?<>'' AND ?<event_at) THEN ? ELSE event_at END "
            "WHERE signal_id=?",
            (strength, dumps(value or {}), strength, explanation[:500], strength, source, source,
             strength, strength, confidence, confidence, event_at, event_at, event_at, signal_id),
        )
    for item in evidence or []:
        conn.execute(
            "INSERT INTO signal_evidence(evidence_id,signal_id,source_type,source_id,source_url,excerpt,observed_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(signal_id,source_type,source_id) DO NOTHING",
            (new_id("sev"), signal_id, item.get("source_type", "derived"), str(item.get("source_id", ""))[:200],
             item.get("source_url", ""), str(item.get("excerpt", ""))[:600], now),
        )
    return signal_id, created


def deactivate_missing(conn, entity_type: str, entity_id: str, signal_types: set[str], keep_ids: set[str]) -> int:
    """Enduring signals no longer supported by current facts become inactive
    (never deleted — history and old score runs still reference them)."""
    if not signal_types:
        return 0
    placeholders = ",".join("?" for _ in signal_types)
    rows = conn.execute(
        f"SELECT signal_id FROM signals WHERE entity_type=? AND entity_id=? AND active=1 AND signal_type IN ({placeholders})",
        (entity_type, entity_id, *sorted(signal_types)),
    ).fetchall()
    stale = [r["signal_id"] for r in rows if r["signal_id"] not in keep_ids]
    for signal_id in stale:
        conn.execute("UPDATE signals SET active=0 WHERE signal_id=?", (signal_id,))
    return len(stale)


def list_signals(conn, entity_type: str, entity_id: str, *, include_inactive: bool = False) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM signals WHERE entity_type=? AND entity_id=? " + ("" if include_inactive else "AND active=1 ")
        + "ORDER BY CASE WHEN event_at='' THEN detected_at ELSE event_at END DESC",
        (entity_type, entity_id),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["value"] = loads(item.pop("value_json"), {})
        spec = REGISTRY.get(item["signal_type"])
        item["label"] = spec.label if spec else item["signal_type"]
        item["evidence"] = [dict(e) for e in conn.execute(
            "SELECT source_type,source_id,source_url,excerpt,observed_at FROM signal_evidence WHERE signal_id=? "
            "ORDER BY observed_at", (item["signal_id"],)).fetchall()]
        result.append(item)
    return result


# ------------------------------------------------------------- person rules

TECH_FIELD = re.compile(r"comput|engineer|physics|math|statistic|electrical|mechanical|robot|machine learning|"
                        r"artificial intelligence|\bai\b|data science|chemistry|bioengineer|aerospace|materials|"
                        r"operations research|\bcs\b|\beecs\b", re.I)
ADVANCED_DEGREE = re.compile(r"\bph\.?\s?d\b|doctor|\bd\.?phil\b|\bm\.?s\.?c?\b|\bmaster|\bmeng\b|\bm\.?eng\b", re.I)
DOCTORATE = re.compile(r"\bph\.?\s?d\b|doctor|\bd\.?phil\b", re.I)
TECH_TITLE = re.compile(r"engineer|scientist|researcher|developer|architect|\bcto\b|chief technology|machine learning|"
                        r"\bml\b|research|programmer|technical (?:lead|staff)|member of technical staff", re.I)
RESEARCH_TITLE = re.compile(r"research|scientist|postdoc|professor|fellow|\blab\b|phd (?:student|candidate)", re.I)
LEADERSHIP_TITLE = re.compile(r"\bchief\b|\bc[etofp]o\b|\bvp\b|vice president|\bhead of\b|\bdirector\b|\bpresident\b|"
                              r"general manager|\bgm\b|\bfounder\b|\bco-?founder\b|\bpartner\b", re.I)
FOUNDER_TITLE = re.compile(r"\bco[\s\-]?founder\b|\bfounder\b", re.I)
OLYMPIAD = re.compile(r"olympiad|\bimo\b|\bioi\b|\bipho\b|\bicho\b|putnam", re.I)
US_LOCATION = re.compile(r"united states|\busa\b|\bu\.s\.|, (?:al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|ky|la|me|md|ma|mi|"
                         r"mn|ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|wa|wv|wi|wy)\b|"
                         r"san francisco|new york|boston|seattle|austin|bay area|los angeles|chicago", re.I)


def _org_key(name: str) -> str:
    return "org:" + re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:80]


def detect_person_signals(conn, person_id: str) -> dict[str, Any]:
    person = conn.execute("SELECT * FROM people WHERE person_id=?", (person_id,)).fetchone()
    if not person:
        raise ValueError("Person not found")
    education = [dict(r) for r in conn.execute("SELECT * FROM education_history WHERE person_id=?", (person_id,))]
    employment = [dict(r) for r in conn.execute("SELECT * FROM employment_history WHERE person_id=?", (person_id,))]
    publications = [dict(r) for r in conn.execute("SELECT * FROM publications WHERE person_id=?", (person_id,))]
    achievements = [dict(r) for r in conn.execute("SELECT * FROM achievements WHERE person_id=?", (person_id,))]
    identifiers = [dict(r) for r in conn.execute("SELECT * FROM person_identifiers WHERE person_id=?", (person_id,))]
    created: list[str] = []
    kept: set[str] = set()

    def emit(signal_type: str, key: str = "", **kwargs) -> None:
        signal_id, new = upsert_signal(conn, entity_type="person", entity_id=person_id, signal_type=signal_type,
                                       correlation_key=key, **kwargs)
        kept.add(signal_id)
        if new:
            created.append(signal_type)

    # --- enduring quality facts
    for edu in education:
        degree_field = f"{edu['degree']} {edu['field_of_study']}"
        if ADVANCED_DEGREE.search(edu["degree"]) and TECH_FIELD.search(degree_field):
            emit("advanced_technical_degree", _org_key(edu["institution"]),
                 value={"institution": edu["institution"], "degree": edu["degree"], "field": edu["field_of_study"]},
                 strength=1.0 if DOCTORATE.search(edu["degree"]) else 0.7, confidence=0.8,
                 verification=edu["verification"], source=edu["source"],
                 explanation=f"{edu['degree']} {edu['field_of_study']} at {edu['institution']}",
                 evidence=[{"source_type": "education", "source_id": edu["education_id"]}])
    tech_roles = [e for e in employment if TECH_TITLE.search(e["title"])]
    tech_degrees = [e for e in education if TECH_FIELD.search(f"{e['degree']} {e['field_of_study']}")]
    if tech_roles or tech_degrees:
        strength = min(1.0, 0.4 + 0.2 * len(tech_roles) + 0.2 * len(tech_degrees))
        emit("technical_depth", value={"roles": [e["title"] for e in tech_roles][:5],
                                       "degrees": [e["field_of_study"] or e["degree"] for e in tech_degrees][:3]},
             strength=strength, confidence=0.75, explanation="Technical roles/degrees on record",
             evidence=[{"source_type": "employment", "source_id": e["employment_id"]} for e in tech_roles[:5]])
    research_roles = [e for e in employment if RESEARCH_TITLE.search(e["title"]) or RESEARCH_TITLE.search(e["organization"])]
    doctorate = [e for e in education if DOCTORATE.search(e["degree"])]
    if research_roles or doctorate or publications:
        strength = min(1.0, 0.3 * len(research_roles) + 0.4 * len(doctorate) + 0.05 * len(publications))
        emit("research_experience", value={"roles": [r["title"] for r in research_roles][:5],
                                           "doctorates": [d["institution"] for d in doctorate],
                                           "publications": len(publications)},
             strength=max(0.3, strength), confidence=0.75, explanation="Research roles, doctorate or publications")
    else:
        lab = conn.execute(
            "SELECT observation_id, provider, original_url FROM discovery_observations "
            "WHERE entity_type='person' AND entity_id=? AND event_type='academic_lab_member' AND status='processed' "
            "ORDER BY created_at DESC LIMIT 1", (person_id,),
        ).fetchone()
        if lab:
            emit("research_experience", value={"lab_roster": True}, strength=0.3, confidence=0.8,
                 source=lab["provider"], verification="extracted", explanation="Named on a university research lab roster",
                 evidence=[{"observation_id": lab["observation_id"], "source_url": lab["original_url"]}])
    for job in employment:
        if FOUNDER_TITLE.search(job["title"]) and not job["is_current"] and job["end_date"]:
            emit("prior_founding_experience", _org_key(job["organization"]),
                 value={"organization": job["organization"], "title": job["title"], "end_date": job["end_date"]},
                 confidence=0.8, verification=job["verification"], source=job["source"],
                 explanation=f"Founder of {job['organization']} (ended {job['end_date']})",
                 evidence=[{"source_type": "employment", "source_id": job["employment_id"]}])
    leaders = [e for e in employment if LEADERSHIP_TITLE.search(e["title"])]
    if leaders:
        emit("leadership_experience", value={"roles": [f"{e['title']} @ {e['organization']}" for e in leaders][:5]},
             strength=min(1.0, 0.5 + 0.15 * len(leaders)), confidence=0.75, explanation="Leadership roles on record")
    years = _experience_years(employment)
    if years is not None and years > 0:
        emit("industry_experience_years", value={"years": round(years, 1)}, strength=min(1.0, years / 10.0),
             confidence=0.7, explanation=f"{years:.1f} years of dated experience")
    patents = [a for a in achievements if a["kind"] == "patent"]
    if publications or patents:
        emit("patents_or_publications", value={"publications": len(publications), "patents": len(patents)},
             strength=min(1.0, 0.25 + 0.1 * len(publications) + 0.25 * len(patents)), confidence=0.8,
             explanation=", ".join(_count(n, noun) for n, noun in ((len(publications), "publication"),
                                                                    (len(patents), "patent")) if n))
    for honor in achievements:
        if OLYMPIAD.search(honor["title"]):
            emit("olympiad_medal", content_hash_key(honor["title"]), value={"title": honor["title"], "year": honor["year"]},
                 confidence=0.85 if honor["verification"] == "verified" else 0.7, verification=honor["verification"],
                 explanation=honor["title"], evidence=[{"source_type": "achievement", "source_id": honor["achievement_id"]}])
        elif honor["kind"] in {"honor", "award"}:
            emit("recognized_achievement", content_hash_key(honor["title"]), value={"title": honor["title"]},
                 strength=0.6, confidence=0.7, explanation=honor["title"])
    if person["location"] and US_LOCATION.search(person["location"]):
        emit("based_in_us", value={"location": person["location"]}, confidence=0.8, explanation=person["location"])
    if any(i["scheme"] in {"orcid", "openalex"} for i in identifiers):
        emit("has_research_identifier", value={"schemes": sorted({i["scheme"] for i in identifiers})}, confidence=0.9)

    roster = conn.execute(
        "SELECT observation_id, provider, event_at, discovered_at, original_url FROM discovery_observations "
        "WHERE entity_type='person' AND entity_id=? AND event_type='declared_stealth' "
        "ORDER BY COALESCE(NULLIF(event_at,''),discovered_at) DESC LIMIT 1", (person_id,),
    ).fetchone()
    if roster:
        emit("entered_stealth", "declared_stealth", source=roster["provider"], confidence=0.75,
             verification="extracted", event_at=roster["event_at"] or roster["discovered_at"],
             explanation="Published roster identifies this person as a founder building in stealth",
             value={"event_date_known": bool(roster["event_at"])},
             evidence=[{"observation_id": roster["observation_id"], "source_url": roster["original_url"]}])

    # --- dated events from career history
    events = [dict(r) for r in conn.execute(
        "SELECT * FROM career_events WHERE person_id=? ORDER BY detected_at", (person_id,))]
    for event in events:
        detail = loads(event["detail_json"], {})
        org = detail.get("organization", "")
        key = _org_key(org) if org else f"event:{event['event_id']}"
        when = event["event_at"] or event["detected_at"]
        verification = "self_reported"
        base = {"value": {**detail, "career_event_id": event["event_id"], "event_date_known": bool(event["event_at"])},
                "event_at": when, "verification": verification, "source": "career_event",
                "evidence": [{"source_type": "career_event", "source_id": event["event_id"]}]}
        etype = event["event_type"]
        if etype in {"founded_company"}:
            emit("founded_company", key, confidence=0.8, explanation=f"Founded {org}", **base)
        elif etype == "became_founder":
            emit("became_founder", key, confidence=0.75, explanation=f"Became founder ({org or 'headline'})", **base)
        elif etype == "entered_stealth":
            emit("entered_stealth", key, confidence=0.7, explanation=f"Stealth role ({org or 'headline'})", **base)
        elif etype == "left_employer":
            emit("left_employer", key, confidence=0.75 if event["event_at"] else 0.6, explanation=f"Left {org}", **base)
            emit("notable_career_move", f"left|{key}", confidence=0.7, explanation=f"Left {org}", **base)
        elif etype == "became_ceo_or_cto":
            emit("notable_career_move", f"role|{key}", confidence=0.75, explanation=f"{detail.get('title')} at {org}", **base)
        elif etype == "new_research_affiliation":
            emit("career_transition", key, confidence=0.65, explanation=f"Research affiliation: {org}", **base)
        elif etype == "published_work":
            emit("published_technical_work", f"pub:{event['event_id']}", confidence=0.7,
                 explanation=detail.get("title", ""), **base)

    # --- company-linked founder events
    links = conn.execute(
        "SELECT cp.company_id, cp.relationship_type, cp.created_at, c.name, c.primary_domain FROM company_people cp "
        "JOIN companies c ON c.company_id=cp.company_id WHERE cp.person_id=? AND cp.relationship_type IN "
        "('founder','co_founder') AND c.status='active'", (person_id,),
    ).fetchall()
    for link in links:
        domain = conn.execute("SELECT * FROM domains WHERE domain=?", (link["primary_domain"],)).fetchone()
        if domain:
            launch = _earliest(domain["registered_at"], domain["first_live_at"], domain["first_ct_observed_at"])
            if launch:
                emit("launched_company_domain", f"domain:{link['primary_domain']}",
                     value={"company_id": link["company_id"], "domain": link["primary_domain"],
                            "registered_at": domain["registered_at"], "first_live_at": domain["first_live_at"],
                            "first_ct_observed_at": domain["first_ct_observed_at"]},
                     event_at=launch, confidence=0.85, source="domain_events",
                     explanation=f"{link['primary_domain']} first registered/live {launch[:10]}")
        founders = conn.execute(
            "SELECT count(*) AS n, MAX(created_at) AS latest FROM company_people WHERE company_id=? AND "
            "relationship_type IN ('founder','co_founder')", (link["company_id"],)).fetchone()
        if int(founders["n"]) >= 2:
            emit("formed_founding_team", f"team:{link['company_id']}",
                 value={"company_id": link["company_id"], "founders": int(founders["n"])},
                 event_at=founders["latest"], confidence=0.7, source="team_records",
                 explanation=f"{founders['n']} founders listed at {link['name']}")
    deactivated = deactivate_missing(
        conn, "person", person_id,
        {s for s, spec in REGISTRY.items() if spec.entity_type == "person" and spec.enduring and spec.detector == "automatic"},
        kept,
    )
    return {"person_id": person_id, "created": created, "active": len(kept), "deactivated": deactivated}


def content_hash_key(text: str) -> str:
    from .util import content_hash
    return "h:" + content_hash(str(text).lower())[:12]


def _earliest(*values: str) -> str:
    dated = [v for v in values if v and parse_time(v)]
    return min(dated, key=lambda v: parse_time(v)) if dated else ""


def _experience_years(employment: list[dict[str, Any]]) -> float | None:
    spans = []
    now = datetime.now(timezone.utc)
    for job in employment:
        start = parse_time(job["start_date"])
        if not start:
            continue
        end = parse_time(job["end_date"]) or (now if job["is_current"] else None)
        if end and end > start:
            spans.append((start, end))
    if not spans:
        return None
    spans.sort()
    total = 0.0
    current_start, current_end = spans[0]
    for start, end in spans[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
        else:
            total += (current_end - current_start).days
            current_start, current_end = start, end
    total += (current_end - current_start).days
    return total / 365.25


# ------------------------------------------------------------ company rules

TECH_DIFF = re.compile(r"proprietary|patent(?:ed|s)?|novel|state[- ]of[- ]the[- ]art|breakthrough|first[- ]of[- ]its[- ]kind|"
                       r"our research|peer[- ]reviewed|built from the ground up|custom (?:models?|silicon|hardware)", re.I)
DEFENSIBLE = re.compile(r"patent|proprietary data|data moat|network effect|exclusive|regulatory approval|fda|"
                        r"certified|soc ?2|iso 27001|fedramp", re.I)


def detect_company_signals(conn, company_id: str) -> dict[str, Any]:
    company = conn.execute("SELECT * FROM companies WHERE company_id=?", (company_id,)).fetchone()
    if not company:
        raise ValueError("Company not found")
    company = dict(company)
    facts = loads(company["facts_json"], {})
    sectors = loads(company["sectors_json"], [])
    customers = loads(company["customer_types_json"], [])
    snapshots = [dict(r) for r in conn.execute(
        "SELECT page_kind, url, text_excerpt, fetched_at FROM website_snapshots WHERE company_id=? ORDER BY fetched_at",
        (company_id,))]
    page_kinds = set(facts.get("website_page_kinds") or []) | {s["page_kind"] for s in snapshots}
    text = " ".join([company["description"], facts.get("homepage_excerpt", ""), *(s["text_excerpt"] for s in snapshots)])
    domain = conn.execute("SELECT * FROM domains WHERE domain=?", (company["primary_domain"],)).fetchone()
    team = [dict(r) for r in conn.execute(
        "SELECT cp.*, p.person_id AS pid FROM company_people cp JOIN people p ON p.person_id=cp.person_id "
        "WHERE cp.company_id=? AND p.status='active'", (company_id,))]
    funding = [dict(r) for r in conn.execute(
        "SELECT * FROM funding_events WHERE company_id=? ORDER BY announced_on DESC", (company_id,))]
    created: list[str] = []
    kept: set[str] = set()

    def emit(signal_type: str, key: str = "", **kwargs) -> None:
        signal_id, new = upsert_signal(conn, entity_type="company", entity_id=company_id, signal_type=signal_type,
                                       correlation_key=key, **kwargs)
        kept.add(signal_id)
        if new:
            created.append(signal_type)

    diff_hits = TECH_DIFF.findall(text)
    if diff_hits or "research" in page_kinds:
        emit("technical_differentiation", value={"phrases": sorted(set(h.lower() for h in diff_hits))[:6],
                                                 "research_page": "research" in page_kinds},
             strength=min(1.0, 0.3 + 0.15 * len(set(diff_hits)) + (0.2 if "research" in page_kinds else 0)),
             confidence=0.55, explanation="Technical differentiation language on site")
    if sectors and customers:
        emit("market_relevance", value={"sectors": sectors, "customers": customers},
             strength=0.7 if len(customers) <= 2 else 0.5, confidence=0.55,
             explanation=f"Sells to {', '.join(customers)} in {', '.join(sectors[:2])}")
    if company["description"] and company["business_model"] and company["product_maturity"]:
        emit("product_clarity", value={"business_model": company["business_model"], "maturity": company["product_maturity"]},
             strength=0.8, confidence=0.6, explanation="Description, business model and maturity all identified")
    if company["product_maturity"] in {"beta", "launched", "commercial_traction"} or page_kinds & {"research"}:
        strength = {"beta": 0.6, "launched": 0.8, "commercial_traction": 1.0}.get(company["product_maturity"], 0.5)
        emit("product_development_evidence", value={"maturity": company["product_maturity"], "pages": sorted(page_kinds)},
             strength=strength, confidence=0.6, explanation=f"Product maturity: {company['product_maturity'] or 'unknown'}")
    if company["product_maturity"] == "commercial_traction":
        emit("customer_validation", value={"evidence": facts.get("classification_evidence", {}).get("product_maturity", "")},
             strength=0.7, confidence=0.6, explanation="Customers/case studies referenced")
        emit("customer_announcement", event_at=_first_seen_kind(snapshots, None) or company["last_enriched_at"] or company["created_at"],
             confidence=0.5, explanation="Commercial traction first observed")
    defensible = DEFENSIBLE.findall(text)
    founder_research = conn.execute(
        "SELECT count(*) AS n FROM signals s JOIN company_people cp ON cp.person_id=s.entity_id WHERE s.entity_type='person' "
        "AND s.signal_type IN ('research_experience','patents_or_publications') AND s.active=1 AND cp.company_id=? "
        "AND cp.relationship_type IN ('founder','co_founder','cto','ceo')", (company_id,)).fetchone()["n"]
    if defensible:
        emit("defensibility", value={"phrases": sorted(set(d.lower() for d in defensible))[:6]},
             strength=min(1.0, 0.4 + 0.15 * len(set(defensible))), confidence=0.5, explanation="Defensibility language")
    if int(founder_research) and ("research" in page_kinds or diff_hits):
        emit("research_commercialization", value={"research_founders": int(founder_research)}, strength=0.8,
             confidence=0.6, explanation="Research-backed founders and research/technical content")
    if company["business_model"]:
        emit("business_model_clarity", value={"business_model": company["business_model"]}, strength=0.8, confidence=0.6,
             explanation=company["business_model"].replace("_", " "))
    execution = sum([int(facts.get("word_count", 0) or 0) >= 300 or len(text.split()) >= 300, "careers" in page_kinds,
                     len(page_kinds) >= 4, bool(funding)])
    if execution:
        emit("execution_evidence", value={"indicators": execution}, strength=min(1.0, execution / 3.0), confidence=0.55,
             explanation=_count(execution, "execution indicator"))

    # --- temperature events
    if domain:
        if domain["registered_at"]:
            emit("new_domain_registered", f"domain:{company['primary_domain']}", event_at=domain["registered_at"],
                 value={"registered_at": domain["registered_at"]}, confidence=0.95, source="rdap",
                 verification="verified", explanation=f"Registered {domain['registered_at'][:10]}")
        live = domain["first_live_at"] or domain["first_substantive_at"]
        if live:
            emit("first_live_website", f"domain:{company['primary_domain']}", event_at=live,
                 value={"first_live_at": domain["first_live_at"], "first_substantive_at": domain["first_substantive_at"]},
                 confidence=0.8, source="website", explanation=f"First seen live {live[:10]}")
        if domain["last_meaningful_update_at"]:
            emit("website_expansion", f"update:{domain['last_meaningful_update_at'][:10]}",
                 event_at=domain["last_meaningful_update_at"], confidence=0.6, explanation="Homepage changed materially")
    founders = [t for t in team if t["relationship_type"] in {"founder", "co_founder"}]
    if founders:
        first = min(t["created_at"] for t in founders)
        emit("team_disclosed", event_at=first, value={"founders": len(founders)}, confidence=0.7,
             explanation=f"{_count(len(founders), 'founder')} on record")
    if company["founded_on"] and company["founded_on"][:4].isdigit():
        year = int(company["founded_on"][:4])
        if year >= datetime.now(timezone.utc).year - 1:
            emit("recent_incorporation", f"year:{year}", event_at=f"{year}-01-01", value={"founded_on": company["founded_on"]},
                 confidence=0.7, explanation=f"Founded {year}")
    for event in funding[:3]:
        if event["announced_on"]:
            sec_notice = event["source"] == "sec_form_d"
            label = "SEC Form D offering notice" if sec_notice else event["round_type"]
            amount = event["amount_usd"]
            amount_note = f" · ${amount:,} reported sold" if sec_notice and amount else ""
            emit("recent_funding", f"funding:{event['funding_id']}", event_at=event["announced_on"],
                 value={"round_type": event["round_type"], "amount_usd": event["amount_usd"], "source": event["source"]},
                 source=event["source"], confidence=(0.9 if amount else 0.55) if sec_notice else 0.7,
                 verification="verified" if sec_notice else "extracted",
                 explanation=f"{label}{amount_note} on {event['announced_on'][:10]}")
    if "careers" in page_kinds:
        emit("hiring_activity", f"careers:{_first_seen_kind(snapshots, 'careers')[:7]}",
             event_at=_first_seen_kind(snapshots, "careers") or company["last_enriched_at"], confidence=0.6,
             explanation="Careers page present")
    if page_kinds & {"research"}:
        emit("technical_release", event_at=_first_seen_kind(snapshots, "research"), confidence=0.45,
             explanation="Research/technical page first observed")
    demo = conn.execute(
        "SELECT observation_id, provider, event_at, original_url FROM discovery_observations "
        "WHERE entity_type='company' AND entity_id=? AND event_type='public_product_demo' AND event_at<>'' "
        "ORDER BY event_at DESC LIMIT 1", (company_id,),
    ).fetchone()
    if demo:
        emit("recent_product_launch", "public_product_demo", event_at=demo["event_at"], source=demo["provider"],
             confidence=0.5, verification="self_reported", explanation="Product or project demo shared on Show HN",
             evidence=[{"observation_id": demo["observation_id"], "source_url": demo["original_url"]}])
    if company["product_maturity"] in {"launched", "beta", "commercial_traction"}:
        stealth_before = conn.execute(
            "SELECT count(*) AS n FROM website_snapshots WHERE company_id=? AND (text_excerpt LIKE ? OR text_excerpt LIKE ?)",
            (company_id, "%coming soon%", "%waitlist%")).fetchone()["n"]
        if int(stealth_before):
            emit("out_of_stealth", event_at=company["last_enriched_at"] or company["updated_at"], confidence=0.6,
                 explanation="Pre-launch page later showed a launched product")
            emit("recent_product_launch", event_at=company["last_enriched_at"] or company["updated_at"], confidence=0.6,
                 explanation="Launched after a pre-launch page")
    deactivated = deactivate_missing(
        conn, "company", company_id,
        {s for s, spec in REGISTRY.items() if spec.entity_type == "company" and spec.enduring and spec.detector == "automatic"},
        kept,
    )
    return {"company_id": company_id, "created": created, "active": len(kept), "deactivated": deactivated}


def _first_seen_kind(snapshots: list[dict], kind: str | None) -> str:
    dates = [s["fetched_at"] for s in snapshots if kind is None or s["page_kind"] == kind]
    return min(dates) if dates else ""


def add_manual_signal(conn, *, entity_type: str, entity_id: str, signal_type: str, explanation: str, actor: str,
                      event_at: str = "", strength: float = 1.0, confidence: float = 0.9, source_url: str = "") -> str:
    """Analyst-asserted signal (e.g. a verified exit). Recorded as verified,
    with the analyst as its evidence source."""
    spec = REGISTRY.get(signal_type)
    if not spec or spec.entity_type != entity_type:
        raise ValueError("Signal type does not apply to this entity type")
    signal_id, _ = upsert_signal(
        conn, entity_type=entity_type, entity_id=entity_id, signal_type=signal_type,
        correlation_key=f"manual:{normalize_person_name(explanation)[:40]}", value={"asserted_by": actor},
        strength=strength, confidence=confidence, source="manual", event_at=event_at, verification="verified",
        explanation=explanation, evidence=[{"source_type": "manual", "source_id": actor, "source_url": source_url,
                                            "excerpt": explanation}],
    )
    return signal_id
