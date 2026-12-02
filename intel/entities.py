"""Canonical companies and people, their relationships, and entity resolution.

Resolution rules (deliberately conservative):

Companies resolve by, in order: an external identifier (``cik``,
``crunchbase``, ``linkedin_company``, ...), then a registrable domain (and the
domain it redirects to). A company name alone never resolves to an existing
company.

People resolve by, in order: a strong identifier (canonical LinkedIn URL,
ORCID, OpenAlex, GitHub, provider id), then *normalised name plus an existing
relationship to the same company*. A shared name alone never merges people.
"""

from __future__ import annotations

from typing import Any, Iterable

from . import weekly
from .normalize import classify_linkedin, normalize_domain, normalize_person_name
from .util import dumps, loads, new_id, stable_id, utc_now

RELATIONSHIP_RANK = {
    "founder": 100, "co_founder": 95, "ceo": 80, "cto": 78, "executive": 60,
    "board_member": 40, "employee": 30, "advisor": 25, "investor": 20, "unknown": 0,
}
RELATIONSHIP_TYPES = tuple(RELATIONSHIP_RANK)
FOUNDER_TYPES = {"founder", "co_founder"}
LEADERSHIP_TYPES = FOUNDER_TYPES | {"ceo", "cto", "executive"}

DOMAIN_DATE_FIELDS = {
    # event_type -> (column, aggregation)
    "domain_registered": ("registered_at", "min"),
    "certificate_issued": ("first_cert_issued_at", "min"),
    "ct_observed": ("first_ct_observed_at", "min"),
    "zone_first_seen": ("first_zone_seen_at", "min"),
    "website_live": ("first_live_at", "min"),
    "website_substantive": ("first_substantive_at", "min"),
    "platform_discovered": ("first_platform_seen_at", "min"),
    "website_meaningful_update": ("last_meaningful_update_at", "max"),
}

COMPANY_FIELDS = (
    "name", "description", "sector", "subsector", "business_model", "hq_city",
    "hq_region", "hq_country", "founded_on", "funding_stage", "product_maturity",
)
COMPANY_JSON_LIST_FIELDS = ("sectors_json", "customer_types_json", "technology_json", "aliases_json")
PERSON_FIELDS = ("headline", "biography", "location", "country")


# --------------------------------------------------------------------- audit

def audit(conn, action: str, *, entity_type: str = "", entity_id: str = "",
          before: Any = None, after: Any = None, actor: str = "system",
          workspace_id: str = "") -> None:
    conn.execute(
        "INSERT INTO audit_log(audit_id,workspace_id,actor,action,entity_type,entity_id,"
        "before_json,after_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (new_id("aud"), workspace_id, actor, action, entity_type, entity_id,
         dumps(before or {}), dumps(after or {}), utc_now()),
    )


# ------------------------------------------------------------------- domains

def _follow_redirect(conn, domain: str, depth: int = 0) -> str:
    row = conn.execute("SELECT redirects_to FROM domains WHERE domain=?", (domain,)).fetchone()
    target = (row["redirects_to"] if row else "") or ""
    if target and target != domain and depth < 3:
        return _follow_redirect(conn, target, depth + 1)
    return domain


def ensure_domain(conn, domain: str, *, company_id: str = "", is_primary: bool = False) -> str:
    domain = normalize_domain(domain)
    if not domain:
        return ""
    now = utc_now()
    conn.execute(
        "INSERT INTO domains(domain,company_id,is_primary,created_at,updated_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(domain) DO NOTHING",
        (domain, company_id, int(is_primary), now, now),
    )
    if company_id:
        conn.execute(
            "UPDATE domains SET company_id=?, is_primary=CASE WHEN ?=1 THEN 1 ELSE is_primary END, updated_at=? "
            "WHERE domain=? AND (company_id='' OR company_id=?)",
            (company_id, int(is_primary), now, domain, company_id),
        )
    return domain


def record_domain_event(conn, domain: str, event_type: str, event_at: str, *,
                        source_provider: str, observation_id: str = "",
                        evidence: dict | None = None) -> bool:
    """Record one dated domain event and roll it up into the domain's dates.

    Every event is kept (``domain_events``) so the evidence behind each date
    survives; the ``domains`` columns are only the earliest (or latest, for
    updates) roll-up.
    """
    domain = ensure_domain(conn, domain)
    if not domain or event_type not in DOMAIN_DATE_FIELDS:
        return False
    event_at = str(event_at or "")
    column, aggregation = DOMAIN_DATE_FIELDS[event_type]
    # One row per (domain, event, source): re-sightings only move its date
    # (earlier for first-seen events, later for "last update"), so a domain
    # re-crawled daily does not accumulate a row per crawl.
    keep = "<" if aggregation == "min" else ">"
    cursor = conn.execute(
        "INSERT INTO domain_events(event_id,domain,event_type,event_at,observed_at,source_provider,"
        "observation_id,evidence_json) VALUES (?,?,?,?,?,?,?,?) "
        "ON CONFLICT(domain,event_type,source_provider) DO UPDATE SET event_at=excluded.event_at, "
        "observed_at=excluded.observed_at, observation_id=excluded.observation_id, evidence_json=excluded.evidence_json "
        f"WHERE domain_events.event_at='' OR (excluded.event_at<>'' AND excluded.event_at {keep} domain_events.event_at)",
        (stable_id("dev", domain, event_type, source_provider), domain, event_type, event_at, utc_now(),
         source_provider, observation_id, dumps(evidence or {})),
    )
    if event_at:
        comparison = keep
        conn.execute(
            f"UPDATE domains SET {column}=?, updated_at=? WHERE domain=? AND "
            f"({column}='' OR ? {comparison} {column})",
            (event_at, utc_now(), domain, event_at),
        )
    return cursor.rowcount == 1


def domain_timeline(conn, domain: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM domains WHERE domain=?", (normalize_domain(domain),)).fetchone()
    events = conn.execute(
        "SELECT event_type,event_at,observed_at,source_provider,evidence_json FROM domain_events "
        "WHERE domain=? ORDER BY event_at", (normalize_domain(domain),)
    ).fetchall()
    return {
        "domain": dict(row) if row else None,
        "events": [{**dict(e), "evidence": loads(e["evidence_json"], {})} for e in events],
    }


# ----------------------------------------------------------------- companies

def resolve_company(conn, *, domain: str = "", identifiers: dict[str, str] | None = None) -> str:
    for scheme, value in (identifiers or {}).items():
        if not value:
            continue
        row = conn.execute(
            "SELECT company_id FROM company_identifiers WHERE scheme=? AND value=?",
            (scheme, str(value).strip().lower()),
        ).fetchone()
        if row:
            return _canonical_company(conn, row["company_id"])
    domain = normalize_domain(domain)
    if domain:
        target = _follow_redirect(conn, domain)
        for candidate in dict.fromkeys([target, domain]):
            row = conn.execute(
                "SELECT company_id FROM domains WHERE domain=? AND company_id<>''", (candidate,)
            ).fetchone()
            if row:
                return _canonical_company(conn, row["company_id"])
    return ""


def _canonical_company(conn, company_id: str, depth: int = 0) -> str:
    row = conn.execute("SELECT status,merged_into FROM companies WHERE company_id=?", (company_id,)).fetchone()
    if row and row["status"] == "merged" and row["merged_into"] and depth < 5:
        return _canonical_company(conn, row["merged_into"], depth + 1)
    return company_id


def upsert_company(conn, *, domain: str = "", name: str = "", identifiers: dict[str, str] | None = None,
                   fields: dict[str, Any] | None = None, provenance: str = "independent",
                   observed_at: str = "", overwrite: bool = False, actor: str = "system") -> tuple[str, bool]:
    """Find or create a company. Returns ``(company_id, created)``.

    Existing non-empty fields are only replaced when ``overwrite`` is set
    (manual edits, authoritative providers). Otherwise new information fills
    gaps and never erases what an earlier source established.
    """
    fields = dict(fields or {})
    domain = normalize_domain(domain)
    company_id = resolve_company(conn, domain=domain, identifiers=identifiers)
    now = utc_now()
    created = False
    if not company_id:
        if not domain and not identifiers and not name:
            raise ValueError("A company needs a domain, an identifier, or a name")
        company_id = stable_id("co", "domain", domain) if domain else new_id("co")
        conn.execute(
            "INSERT INTO companies(company_id,name,primary_domain,provenance,first_observed_at,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(company_id) DO NOTHING",
            (company_id, name or domain, domain, provenance, observed_at or now, now, now),
        )
        created = True
        if not actor.startswith("provider:"):
            # Automated creation is already recorded by its observation;
            # auditing it again would be one redundant row per company.
            audit(conn, "company_created", entity_type="company", entity_id=company_id,
                  after={"domain": domain, "name": name, "provenance": provenance}, actor=actor)
    if domain:
        ensure_domain(conn, domain, company_id=company_id, is_primary=created)
        if not created:
            # A CIK-only issuer can acquire its first verified domain later.
            # Promote it only if the domain is attached to this same entity.
            promoted = conn.execute(
                "UPDATE companies SET primary_domain=?,updated_at=? WHERE company_id=? AND primary_domain='' "
                "AND EXISTS (SELECT 1 FROM domains WHERE domain=? AND company_id=?)",
                (domain, now, company_id, domain, company_id),
            ).rowcount
            if promoted:
                ensure_domain(conn, domain, company_id=company_id, is_primary=True)
    for scheme, value in (identifiers or {}).items():
        if value:
            conn.execute(
                "INSERT INTO company_identifiers(scheme,value,company_id,source,created_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(scheme,value) DO NOTHING",
                (scheme, str(value).strip().lower(), company_id, provenance, now),
            )
    if name:
        fields.setdefault("name", name)
    if observed_at:
        conn.execute(
            "UPDATE companies SET first_observed_at=? WHERE company_id=? AND (first_observed_at='' OR first_observed_at>?)",
            (observed_at, company_id, observed_at),
        )
    update_company_fields(conn, company_id, fields, overwrite=overwrite)
    return company_id, created


def update_company_fields(conn, company_id: str, fields: dict[str, Any], *, overwrite: bool = False) -> None:
    if not fields:
        return
    current = conn.execute("SELECT * FROM companies WHERE company_id=?", (company_id,)).fetchone()
    if not current:
        return
    current = dict(current)
    sets: list[str] = []
    params: list[Any] = []
    for key in COMPANY_FIELDS:
        if key not in fields or fields[key] in (None, ""):
            continue
        value = str(fields[key])[:4000]
        if overwrite or not current.get(key) or (key == "name" and current.get(key) == current.get("primary_domain")):
            if current.get(key) != value:
                sets.append(f"{key}=?")
                params.append(value)
    for key in COMPANY_JSON_LIST_FIELDS:
        plain = key[:-5]
        if plain not in fields:
            continue
        incoming = [str(v) for v in (fields[plain] or []) if str(v).strip()]
        existing = loads(current.get(key), [])
        merged = incoming if overwrite else list(dict.fromkeys([*existing, *incoming]))
        if merged != existing:
            sets.append(f"{key}=?")
            params.append(dumps(merged))
    if "total_raised_usd" in fields and fields["total_raised_usd"] is not None:
        if overwrite or current.get("total_raised_usd") is None:
            sets.append("total_raised_usd=?")
            params.append(int(fields["total_raised_usd"]))
    if "facts" in fields and isinstance(fields["facts"], dict):
        facts = loads(current.get("facts_json"), {})
        facts.update({k: v for k, v in fields["facts"].items() if v not in (None, "")})
        sets.append("facts_json=?")
        params.append(dumps(facts))
    if not sets:
        return
    sets.append("updated_at=?")
    params.append(utc_now())
    params.append(company_id)
    conn.execute(f"UPDATE companies SET {', '.join(sets)} WHERE company_id=?", params)
    refresh_company_completeness(conn, company_id)


def refresh_company_completeness(conn, company_id: str) -> float:
    row = conn.execute("SELECT * FROM companies WHERE company_id=?", (company_id,)).fetchone()
    if not row:
        return 0.0
    row = dict(row)
    checks = [
        bool(row["name"] and row["name"] != row["primary_domain"]),
        bool(row["description"]),
        bool(row["sector"] or loads(row["sectors_json"], [])),
        bool(row["business_model"]),
        bool(row["hq_country"]),
        bool(row["founded_on"]),
        bool(row["funding_stage"]),
        bool(loads(row["customer_types_json"], [])),
        bool(row["product_maturity"]),
    ]
    team = conn.execute(
        "SELECT count(*) AS n FROM company_people WHERE company_id=?", (company_id,)
    ).fetchone()["n"]
    checks.append(int(team) > 0)
    completeness = round(sum(checks) / len(checks), 3)
    conn.execute("UPDATE companies SET data_completeness=? WHERE company_id=?", (completeness, company_id))
    return completeness


def total_raised_from_rounds(funding: list[dict[str, Any]]) -> int | None:
    """Total of the recorded rounds, counting one history only.

    SEC offering notices and licensed rounds can describe the same financing
    with different dates and amounts, so licensed rounds win when present.
    """
    history = [f for f in funding if f.get("source") == "crunchbase"] or funding
    amounts = [int(f["amount_usd"]) for f in history if f.get("amount_usd") is not None]
    return sum(amounts) if amounts else None


def get_company(conn, company_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM companies WHERE company_id=?", (company_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    for key in COMPANY_JSON_LIST_FIELDS:
        data[key[:-5]] = loads(data.pop(key), [])
    data["facts"] = loads(data.pop("facts_json"), {})
    return data


# -------------------------------------------------------------------- people

STRONG_PERSON_SCHEMES = ("linkedin", "orcid", "openalex", "github", "provider", "legacy_founder_candidate", "email_hash")


def canonical_identifier(scheme: str, value: str) -> str:
    value = str(value or "").strip()
    if not value:
        return ""
    if scheme == "linkedin":
        link = classify_linkedin(value)
        return link.canonical_url if link.is_person else ""
    if scheme == "orcid":
        digits = value.rsplit("/", 1)[-1].upper()
        return digits
    if scheme == "openalex":
        return value.rsplit("/", 1)[-1].upper()
    if scheme == "github":
        return value.rsplit("/", 1)[-1].lower().lstrip("@")
    return value.lower()


def _canonical_person(conn, person_id: str, depth: int = 0) -> str:
    row = conn.execute("SELECT status,merged_into FROM people WHERE person_id=?", (person_id,)).fetchone()
    if row and row["status"] == "merged" and row["merged_into"] and depth < 5:
        return _canonical_person(conn, row["merged_into"], depth + 1)
    return person_id


def resolve_person(conn, *, identifiers: dict[str, str] | None = None, full_name: str = "",
                   company_id: str = "") -> tuple[str, str]:
    """Return ``(person_id, method)``; ``("", "")`` when no safe match exists."""
    for scheme, value in (identifiers or {}).items():
        canonical = canonical_identifier(scheme, value)
        if not canonical:
            continue
        row = conn.execute(
            "SELECT person_id FROM person_identifiers WHERE scheme=? AND value=?", (scheme, canonical)
        ).fetchone()
        if row:
            return _canonical_person(conn, row["person_id"]), f"identifier:{scheme}"
    key = normalize_person_name(full_name)
    if key and company_id and len(key.split()) >= 2:
        matches = conn.execute(
            "SELECT p.person_id FROM people p JOIN company_people cp ON cp.person_id=p.person_id "
            "WHERE p.normalized_name=? AND cp.company_id=? AND p.status='active'",
            (key, company_id),
        ).fetchall()
        if len(matches) == 1:
            return matches[0]["person_id"], "name+company"
    return "", ""


def upsert_person(conn, *, full_name: str, identifiers: dict[str, str] | None = None,
                  fields: dict[str, Any] | None = None, company_id: str = "",
                  provenance: str = "independent", observed_at: str = "",
                  overwrite: bool = False, actor: str = "system") -> tuple[str, bool]:
    full_name = " ".join(str(full_name or "").split())
    if not full_name:
        raise ValueError("A person needs a name")
    person_id, _method = resolve_person(conn, identifiers=identifiers, full_name=full_name, company_id=company_id)
    now = utc_now()
    created = False
    if not person_id:
        person_id = new_id("pe")
        conn.execute(
            "INSERT INTO people(person_id,full_name,normalized_name,provenance,first_observed_at,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (person_id, full_name, normalize_person_name(full_name), provenance, observed_at or now, now, now),
        )
        created = True
        if not actor.startswith("provider:") and actor != "website_crawler":
            audit(conn, "person_created", entity_type="person", entity_id=person_id,
                  after={"full_name": full_name, "provenance": provenance}, actor=actor)
    for scheme, value in (identifiers or {}).items():
        canonical = canonical_identifier(scheme, value)
        if not canonical:
            continue
        conn.execute(
            "INSERT INTO person_identifiers(scheme,value,person_id,verified,source,created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(scheme,value) DO NOTHING",
            (scheme, canonical, person_id, 0, provenance, now),
        )
        if scheme == "linkedin":
            conn.execute(
                "UPDATE people SET linkedin_url=? WHERE person_id=? AND linkedin_url=''", (canonical, person_id)
            )
    fields = dict(fields or {})
    current = dict(conn.execute("SELECT * FROM people WHERE person_id=?", (person_id,)).fetchone())
    sets: list[str] = []
    params: list[Any] = []
    for key in PERSON_FIELDS:
        value = fields.get(key)
        if value in (None, ""):
            continue
        if overwrite or not current.get(key):
            sets.append(f"{key}=?")
            params.append(str(value)[:4000])
    if full_name and full_name != current["full_name"]:
        aliases = loads(current["aliases_json"], [])
        if full_name not in aliases:
            aliases.append(full_name)
            sets.append("aliases_json=?")
            params.append(dumps(aliases[:20]))
    if sets:
        sets.append("updated_at=?")
        params.append(now)
        params.append(person_id)
        conn.execute(f"UPDATE people SET {', '.join(sets)} WHERE person_id=?", params)
    refresh_person_completeness(conn, person_id)
    return person_id, created


def refresh_person_completeness(conn, person_id: str) -> float:
    person = conn.execute("SELECT * FROM people WHERE person_id=?", (person_id,)).fetchone()
    if not person:
        return 0.0
    counts = {
        table: int(conn.execute(f"SELECT count(*) AS n FROM {table} WHERE person_id=?", (person_id,)).fetchone()["n"])
        for table in ("employment_history", "education_history", "person_snapshots")
    }
    checks = [
        bool(person["headline"]), bool(person["location"]), bool(person["linkedin_url"]),
        counts["employment_history"] > 0, counts["education_history"] > 0,
        counts["person_snapshots"] > 0,
    ]
    completeness = round(sum(checks) / len(checks), 3)
    conn.execute("UPDATE people SET data_completeness=? WHERE person_id=?", (completeness, person_id))
    return completeness


def link_person_company(conn, *, company_id: str, person_id: str, relationship_type: str = "unknown",
                        title: str = "", evidence: Iterable[dict] | None = None, source_url: str = "",
                        confidence: float = 0.5, verification: str = "extracted",
                        is_current: bool = True, start_date: str = "", end_date: str = "") -> str:
    """Create or strengthen a company↔person relationship.

    A weaker classification never downgrades a stronger one already on file
    (a team page listing someone as "Team" does not undo "Co-founder" from
    their own bio), but new evidence is always appended.
    """
    relationship_type = relationship_type if relationship_type in RELATIONSHIP_RANK else "unknown"
    now = utc_now()
    existing = conn.execute(
        "SELECT * FROM company_people WHERE company_id=? AND person_id=?", (company_id, person_id)
    ).fetchone()
    new_evidence = [dict(item) for item in (evidence or [])]
    if not existing:
        rel_id = stable_id("rel", company_id, person_id)
        conn.execute(
            "INSERT INTO company_people(rel_id,company_id,person_id,relationship_type,title,is_current,start_date,"
            "end_date,evidence_json,source_url,confidence,verification,last_verified_at,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rel_id, company_id, person_id, relationship_type, title[:300], int(is_current), start_date, end_date,
             dumps(new_evidence[:20]), source_url, float(confidence), verification, now, now, now),
        )
        if is_current and relationship_type in FOUNDER_TYPES:
            weekly.record_pair(conn, rel_id, now)
        refresh_company_completeness(conn, company_id)
        return rel_id
    existing = dict(existing)
    keep_type = existing["relationship_type"]
    keep_title = existing["title"]
    keep_conf = float(existing["confidence"])
    if RELATIONSHIP_RANK[relationship_type] > RELATIONSHIP_RANK.get(keep_type, 0) or (
        relationship_type == keep_type and confidence > keep_conf
    ):
        keep_type, keep_title, keep_conf = relationship_type, title or keep_title, max(confidence, keep_conf)
    merged_evidence = loads(existing["evidence_json"], [])
    for item in new_evidence:
        if item not in merged_evidence:
            merged_evidence.append(item)
    conn.execute(
        "UPDATE company_people SET relationship_type=?,title=?,confidence=?,evidence_json=?,"
        "verification=CASE WHEN ?='verified' THEN 'verified' ELSE verification END,"
        "is_current=?,end_date=CASE WHEN ?<>'' THEN ? ELSE end_date END,last_verified_at=?,updated_at=? "
        "WHERE rel_id=?",
        (keep_type, keep_title[:300], keep_conf, dumps(merged_evidence[-20:]), verification, int(is_current),
         end_date, end_date, now, now, existing["rel_id"]),
    )
    if is_current and keep_type in FOUNDER_TYPES and (
        existing["relationship_type"] not in FOUNDER_TYPES or not existing["is_current"]
    ):
        weekly.record_pair(conn, existing["rel_id"], now)
    return existing["rel_id"]


def add_employment(conn, person_id: str, *, organization: str, title: str = "", start_date: str = "",
                   end_date: str = "", is_current: bool = False, description: str = "", source: str = "",
                   snapshot_id: str = "", verification: str = "self_reported") -> str:
    organization = " ".join(str(organization or "").split())
    if not organization:
        return ""
    employment_id = stable_id("emp", person_id, organization.lower(), title.lower(), start_date)
    now = utc_now()
    conn.execute(
        "INSERT INTO employment_history(employment_id,person_id,organization,title,start_date,end_date,is_current,"
        "description,source,snapshot_id,verification,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(employment_id) DO UPDATE SET end_date=excluded.end_date, is_current=excluded.is_current, "
        "snapshot_id=excluded.snapshot_id, updated_at=excluded.updated_at",
        (employment_id, person_id, organization, title[:300], start_date, end_date, int(is_current),
         description[:2000], source, snapshot_id, verification, now, now),
    )
    refresh_person_completeness(conn, person_id)
    return employment_id


def add_education(conn, person_id: str, *, institution: str, degree: str = "", field_of_study: str = "",
                  start_year: str = "", end_year: str = "", source: str = "", snapshot_id: str = "",
                  verification: str = "self_reported") -> str:
    institution = " ".join(str(institution or "").split())
    if not institution:
        return ""
    education_id = stable_id("edu", person_id, institution.lower(), degree.lower(), field_of_study.lower())
    now = utc_now()
    conn.execute(
        "INSERT INTO education_history(education_id,person_id,institution,degree,field_of_study,start_year,end_year,"
        "source,snapshot_id,verification,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(education_id) DO UPDATE SET end_year=excluded.end_year, snapshot_id=excluded.snapshot_id, "
        "updated_at=excluded.updated_at",
        (education_id, person_id, institution, degree[:200], field_of_study[:200], str(start_year or ""),
         str(end_year or ""), source, snapshot_id, verification, now, now),
    )
    refresh_person_completeness(conn, person_id)
    return education_id


def get_person(conn, person_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM people WHERE person_id=?", (person_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["aliases"] = loads(data.pop("aliases_json"), [])
    data["identifiers"] = [dict(r) for r in conn.execute(
        "SELECT scheme,value,verified,source FROM person_identifiers WHERE person_id=?", (person_id,)
    ).fetchall()]
    return data


def add_publication(conn, person_id: str, *, title: str, venue: str = "", year: str = "",
                    doi: str = "", url: str = "", source: str = "") -> str:
    doi = doi.strip().lower()
    existing = conn.execute(
        "SELECT publication_id,doi FROM publications WHERE person_id=? AND "
        "((doi<>'' AND doi=?) OR (LOWER(title)=? AND (doi='' OR ?=''))) LIMIT 1",
        (person_id, doi, title.lower(), doi),
    ).fetchone()
    if existing:
        if doi and not existing["doi"]:
            conn.execute("UPDATE publications SET doi=?, url=? WHERE publication_id=?",
                         (doi, url, existing["publication_id"]))
        return existing["publication_id"]
    publication_id = stable_id("pub", person_id, doi or title.lower())
    conn.execute(
        "INSERT INTO publications(publication_id,person_id,title,venue,year,doi,url,source,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(publication_id) DO NOTHING",
        (publication_id, person_id, title, venue, year, doi, url, source, utc_now()),
    )
    return publication_id


def team_for_company(conn, company_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT cp.*, p.full_name, p.headline, p.linkedin_url, p.quality_score, p.quality_state, "
        "p.temperature_score, p.temperature_state, p.data_completeness AS person_completeness "
        "FROM company_people cp JOIN people p ON p.person_id=cp.person_id "
        "WHERE cp.company_id=? AND p.status='active' ORDER BY cp.confidence DESC",
        (company_id,),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["evidence"] = loads(item.pop("evidence_json"), [])
        result.append(item)
    result.sort(key=lambda r: (-RELATIONSHIP_RANK.get(r["relationship_type"], 0), -float(r["confidence"])))
    return result


def companies_for_person(conn, person_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT cp.*, c.name AS company_name, c.primary_domain, c.quality_score AS company_quality, "
        "c.temperature_score AS company_temperature FROM company_people cp "
        "JOIN companies c ON c.company_id=cp.company_id WHERE cp.person_id=? AND c.status='active'",
        (person_id,),
    ).fetchall()
    return [{**dict(r), "evidence": loads(r["evidence_json"], [])} for r in rows]


# ------------------------------------------------------------- merge / split

_COMPANY_REFERENCES = (
    ("domains", "company_id"), ("company_identifiers", "company_id"), ("funding_events", "company_id"),
    ("company_snapshots", "company_id"), ("website_crawls", "company_id"), ("website_snapshots", "company_id"),
    ("person_extractions", "company_id"), ("employment_history", "organization_company_id"),
)
_PERSON_REFERENCES = (
    ("person_identifiers", "person_id"), ("employment_history", "person_id"), ("education_history", "person_id"),
    ("publications", "person_id"), ("achievements", "person_id"), ("person_snapshots", "person_id"),
    ("career_events", "person_id"), ("person_extractions", "person_id"),
)


def _key_columns(table: str) -> tuple[str, ...]:
    return {
        "domains": ("domain",), "company_identifiers": ("scheme", "value"),
        "person_identifiers": ("scheme", "value"), "company_people": ("rel_id",),
        "signals": ("signal_id",), "discovery_observations": ("observation_id",),
        "person_enrichment": ("person_id", "provider"),
    }.get(table, ())


def _move_rows(conn, table: str, column: str, source: str, target: str) -> list[dict]:
    """Repoint rows from ``source`` to ``target``; return what moved, for undo."""
    key_cols = _key_columns(table)
    rows = conn.execute(f"SELECT * FROM {table} WHERE {column}=?", (source,)).fetchall()
    moved: list[dict] = []
    if not rows:
        return moved
    pk = key_cols or tuple(next(iter(rows)).keys())[:1]
    for row in rows:
        key = {col: row[col] for col in pk}
        where = " AND ".join(f"{col}=?" for col in pk)
        conn.execute(f"UPDATE {table} SET {column}=? WHERE {where} AND {column}=?",
                     (target, *key.values(), source))
        moved.append({"table": table, "column": column, "key": key})
    return moved


def merge_companies(conn, survivor_id: str, merged_id: str, *, actor: str, reason: str = "") -> str:
    if survivor_id == merged_id:
        raise ValueError("Cannot merge a company into itself")
    for cid in (survivor_id, merged_id):
        row = conn.execute("SELECT status FROM companies WHERE company_id=?", (cid,)).fetchone()
        if not row or row["status"] != "active":
            raise ValueError(f"Company {cid} is not active")
    moved: list[dict] = []
    for table, column in _COMPANY_REFERENCES:
        moved += _move_rows(conn, table, column, merged_id, survivor_id)
    # Relationships: unique per (company, person). Move only non-conflicting.
    for row in conn.execute("SELECT rel_id, person_id FROM company_people WHERE company_id=?", (merged_id,)).fetchall():
        clash = conn.execute("SELECT 1 FROM company_people WHERE company_id=? AND person_id=?",
                             (survivor_id, row["person_id"])).fetchone()
        if clash:
            continue
        conn.execute("UPDATE company_people SET company_id=? WHERE rel_id=?", (survivor_id, row["rel_id"]))
        moved.append({"table": "company_people", "column": "company_id", "key": {"rel_id": row["rel_id"]}})
    for table in ("signals", "discovery_observations"):
        for row in conn.execute(
            f"SELECT * FROM {table} WHERE entity_type='company' AND entity_id=?", (merged_id,)
        ).fetchall():
            key = {col: row[col] for col in _key_columns(table)}
            if table == "signals":
                clash = conn.execute(
                    "SELECT 1 FROM signals WHERE entity_type='company' AND entity_id=? AND signal_type=? AND correlation_key=?",
                    (survivor_id, row["signal_type"], row["correlation_key"]),
                ).fetchone()
                if clash:
                    continue
            where = " AND ".join(f"{c}=?" for c in key)
            conn.execute(f"UPDATE {table} SET entity_id=? WHERE {where}", (survivor_id, *key.values()))
            moved.append({"table": table, "column": "entity_id", "key": key})
    before = get_company(conn, merged_id)
    conn.execute("UPDATE companies SET status='merged', merged_into=?, updated_at=? WHERE company_id=?",
                 (survivor_id, utc_now(), merged_id))
    aliases = loads(conn.execute("SELECT aliases_json FROM companies WHERE company_id=?", (survivor_id,)).fetchone()["aliases_json"], [])
    if before and before["name"] and before["name"] not in aliases:
        aliases.append(before["name"])
        conn.execute("UPDATE companies SET aliases_json=? WHERE company_id=?", (dumps(aliases), survivor_id))
    merge_id = new_id("mrg")
    conn.execute(
        "INSERT INTO entity_merges(merge_id,entity_type,survivor_id,merged_id,moved_json,actor,reason,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (merge_id, "company", survivor_id, merged_id, dumps(moved), actor, reason, utc_now()),
    )
    audit(conn, "company_merged", entity_type="company", entity_id=survivor_id,
          before={"merged_id": merged_id}, after={"merge_id": merge_id, "moved": len(moved)}, actor=actor)
    return merge_id


def merge_people(conn, survivor_id: str, merged_id: str, *, actor: str, reason: str = "") -> str:
    if survivor_id == merged_id:
        raise ValueError("Cannot merge a person into themselves")
    for pid in (survivor_id, merged_id):
        row = conn.execute("SELECT status FROM people WHERE person_id=?", (pid,)).fetchone()
        if not row or row["status"] != "active":
            raise ValueError(f"Person {pid} is not active")
    moved: list[dict] = []
    for table, column in _PERSON_REFERENCES:
        moved += _move_rows(conn, table, column, merged_id, survivor_id)
    for row in conn.execute("SELECT rel_id, company_id FROM company_people WHERE person_id=?", (merged_id,)).fetchall():
        clash = conn.execute("SELECT 1 FROM company_people WHERE company_id=? AND person_id=?",
                             (row["company_id"], survivor_id)).fetchone()
        if clash:
            continue
        conn.execute("UPDATE company_people SET person_id=? WHERE rel_id=?", (survivor_id, row["rel_id"]))
        moved.append({"table": "company_people", "column": "person_id", "key": {"rel_id": row["rel_id"]}})
    for row in conn.execute(
        "SELECT * FROM signals WHERE entity_type='person' AND entity_id=?", (merged_id,)
    ).fetchall():
        clash = conn.execute(
            "SELECT 1 FROM signals WHERE entity_type='person' AND entity_id=? AND signal_type=? AND correlation_key=?",
            (survivor_id, row["signal_type"], row["correlation_key"]),
        ).fetchone()
        if clash:
            continue
        conn.execute("UPDATE signals SET entity_id=? WHERE signal_id=?", (survivor_id, row["signal_id"]))
        moved.append({"table": "signals", "column": "entity_id", "key": {"signal_id": row["signal_id"]}})
    conn.execute("UPDATE people SET status='merged', merged_into=?, updated_at=? WHERE person_id=?",
                 (survivor_id, utc_now(), merged_id))
    merge_id = new_id("mrg")
    conn.execute(
        "INSERT INTO entity_merges(merge_id,entity_type,survivor_id,merged_id,moved_json,actor,reason,created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (merge_id, "person", survivor_id, merged_id, dumps(moved), actor, reason, utc_now()),
    )
    audit(conn, "person_merged", entity_type="person", entity_id=survivor_id,
          before={"merged_id": merged_id}, after={"merge_id": merge_id, "moved": len(moved)}, actor=actor)
    return merge_id


def revert_merge(conn, merge_id: str, *, actor: str) -> dict[str, Any]:
    merge = conn.execute("SELECT * FROM entity_merges WHERE merge_id=?", (merge_id,)).fetchone()
    if not merge:
        raise ValueError("Merge not found")
    if merge["reverted_at"]:
        raise ValueError("Merge already reverted")
    restored = 0
    for item in loads(merge["moved_json"], []):
        key = item["key"]
        where = " AND ".join(f"{c}=?" for c in key)
        cursor = conn.execute(
            f"UPDATE {item['table']} SET {item['column']}=? WHERE {where}",
            (merge["merged_id"], *key.values()),
        )
        restored += max(0, cursor.rowcount or 0)
    table, pk = ("companies", "company_id") if merge["entity_type"] == "company" else ("people", "person_id")
    conn.execute(f"UPDATE {table} SET status='active', merged_into='', updated_at=? WHERE {pk}=?",
                 (utc_now(), merge["merged_id"]))
    conn.execute("UPDATE entity_merges SET reverted_at=? WHERE merge_id=?", (utc_now(), merge_id))
    audit(conn, f"{merge['entity_type']}_merge_reverted", entity_type=merge["entity_type"],
          entity_id=merge["survivor_id"], after={"merge_id": merge_id, "restored": restored}, actor=actor)
    return {"merge_id": merge_id, "restored": restored}


def split_person(conn, person_id: str, *, new_name: str, identifiers: list[tuple[str, str]] | None = None,
                 company_ids: list[str] | None = None, actor: str) -> str:
    """Move identifiers and company relationships wrongly attached to a person
    onto a new person. Used when two real people were conflated."""
    source = conn.execute("SELECT * FROM people WHERE person_id=?", (person_id,)).fetchone()
    if not source:
        raise ValueError("Person not found")
    now = utc_now()
    new_person = new_id("pe")
    conn.execute(
        "INSERT INTO people(person_id,full_name,normalized_name,provenance,first_observed_at,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (new_person, new_name, normalize_person_name(new_name), source["provenance"], now, now, now),
    )
    for scheme, value in identifiers or []:
        conn.execute("UPDATE person_identifiers SET person_id=? WHERE scheme=? AND value=? AND person_id=?",
                     (new_person, scheme, canonical_identifier(scheme, value), person_id))
        if scheme == "linkedin":
            conn.execute("UPDATE people SET linkedin_url='' WHERE person_id=? AND linkedin_url=?",
                         (person_id, canonical_identifier(scheme, value)))
            conn.execute("UPDATE people SET linkedin_url=? WHERE person_id=?",
                         (canonical_identifier(scheme, value), new_person))
    for company_id in company_ids or []:
        conn.execute("UPDATE company_people SET person_id=? WHERE person_id=? AND company_id=?",
                     (new_person, person_id, company_id))
    audit(conn, "person_split", entity_type="person", entity_id=person_id,
          after={"new_person_id": new_person, "identifiers": identifiers or [], "companies": company_ids or []},
          actor=actor)
    return new_person
