"""Push-style discovery: manual additions, founder submissions, CSV imports.

These run through the same ``ingest_observation`` path as every automated
provider, so a manually added company is deduplicated against one CertStream
already found.
"""

from __future__ import annotations

import csv
import io
from typing import Any

from ..discovery import Observation, PersonRef, ingest_observation, ingest_observations
from ..normalize import classify_linkedin, normalize_domain
from ..util import content_hash, utc_now

COMPANY_COLUMNS = {
    "domain": ("domain", "website", "url", "company_website", "company domain"),
    "name": ("name", "company", "company_name", "company name"),
    "description": ("description", "summary", "about"),
    "hq_country": ("country", "hq_country", "headquarters country"),
    "funding_stage": ("stage", "funding_stage"),
}
PERSON_COLUMNS = {
    "full_name": ("full_name", "name", "person", "founder", "founder name"),
    "linkedin": ("linkedin", "linkedin_url", "linkedin url", "profile"),
    "title": ("title", "role", "position"),
    "company_domain": ("company_domain", "company website", "domain", "website"),
}


def _pick(row: dict[str, str], names: tuple[str, ...]) -> str:
    lowered = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
    for name in names:
        if lowered.get(name):
            return lowered[name]
    return ""


def add_company(conn, *, domain: str = "", name: str = "", fields: dict[str, Any] | None = None,
                actor: str, workspace_id: str = "", source: str = "manual") -> dict[str, Any]:
    domain = normalize_domain(domain)
    if not domain and not name:
        raise ValueError("Provide a domain or a company name")
    obs = Observation(
        provider=source, external_id=f"{domain or name.lower()}:{content_hash([name, fields or {}])[:12]}",
        domain=domain, original_url=f"https://{domain}" if domain else "", event_type="manual_addition",
        event_at=utc_now(), confidence=0.8, company_name=name, company_fields=dict(fields or {}),
        domain_events=[("platform_discovered", utc_now())] if domain else [],
        metadata={"actor": actor, "workspace_id": workspace_id},
        provenance="manual",
    )
    return ingest_observation(conn, obs)


def add_person(conn, *, full_name: str, linkedin_url: str = "", company_domain: str = "", title: str = "",
               relationship_type: str = "", actor: str, source: str = "manual") -> dict[str, Any]:
    from ..website import classify_role

    identifiers = {}
    if linkedin_url:
        link = classify_linkedin(linkedin_url)
        if not link.is_person:
            raise ValueError(f"Not a personal LinkedIn profile URL ({link.kind})")
        identifiers["linkedin"] = link.canonical_url
    role, confidence = (relationship_type, 0.9) if relationship_type else classify_role(title)
    domain = normalize_domain(company_domain)
    obs = Observation(
        provider=source, external_id=f"{full_name.lower()}:{identifiers.get('linkedin', '')}:{domain}",
        domain=domain, event_type="manual_addition", event_at=utc_now(), confidence=0.8,
        create_company=bool(domain), provenance="manual",
        people=[PersonRef(full_name=full_name, identifiers=identifiers, relationship_type=role if domain else "",
                          title=title, confidence=confidence, evidence=f"Added manually by {actor}")],
        metadata={"actor": actor},
    )
    return ingest_observation(conn, obs)


def import_csv(conn, content: bytes, *, kind: str, actor: str) -> dict[str, Any]:
    """Import companies or people from CSV. Unknown columns are kept as payload."""
    text = content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    observations: list[Observation] = []
    rejected: list[dict[str, Any]] = []
    for index, row in enumerate(reader, start=2):
        if kind == "companies":
            domain = normalize_domain(_pick(row, COMPANY_COLUMNS["domain"]))
            name = _pick(row, COMPANY_COLUMNS["name"])
            if not domain and not name:
                rejected.append({"line": index, "reason": "no domain or name"})
                continue
            fields = {key: _pick(row, cols) for key, cols in COMPANY_COLUMNS.items() if key not in {"domain", "name"}}
            observations.append(Observation(
                provider="csv_import", external_id=f"{domain or name.lower()}:{content_hash(row)[:12]}",
                domain=domain, event_type="imported", event_at=utc_now(), confidence=0.7,
                company_name=name, company_fields={k: v for k, v in fields.items() if v},
                domain_events=[("platform_discovered", utc_now())] if domain else [],
                payload=dict(row), metadata={"actor": actor, "line": index}, provenance="manual",
            ))
        elif kind == "people":
            from ..website import classify_role

            full_name = _pick(row, PERSON_COLUMNS["full_name"])
            if not full_name:
                rejected.append({"line": index, "reason": "no name"})
                continue
            linkedin = _pick(row, PERSON_COLUMNS["linkedin"])
            link = classify_linkedin(linkedin) if linkedin else None
            identifiers = {"linkedin": link.canonical_url} if link and link.is_person else {}
            title = _pick(row, PERSON_COLUMNS["title"])
            role, confidence = classify_role(title)
            domain = normalize_domain(_pick(row, PERSON_COLUMNS["company_domain"]))
            observations.append(Observation(
                provider="csv_import", external_id=f"person:{content_hash(row)[:16]}", domain=domain,
                event_type="imported", event_at=utc_now(), confidence=0.7, create_company=bool(domain),
                people=[PersonRef(full_name=full_name, identifiers=identifiers,
                                  relationship_type=role if domain else "", title=title, confidence=confidence)],
                payload=dict(row), metadata={"actor": actor, "line": index}, provenance="manual",
            ))
        else:
            raise ValueError("kind must be 'companies' or 'people'")
    totals = ingest_observations(conn, observations)
    return {**totals, "rejected": rejected}
