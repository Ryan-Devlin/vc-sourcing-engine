"""Discovery providers and idempotent observation ingestion.

Every source — CertStream, CZDS, RDAP, Form D, a CSV upload, a manual add —
emits ``Observation`` objects. ``ingest_observations`` is the only code path
that turns an observation into entities, so a company seen by five sources is
one company with five observations.

Idempotency: each observation has a ``dedupe_key`` (provider + external id).
Re-ingesting the same observation is a no-op counted as a duplicate.
"""

from __future__ import annotations

import os
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from . import entities, retention
from .normalize import normalize_domain, normalize_url
from .util import age_days, dumps, eastern_today, new_id, stable_id, utc_now


@dataclass
class PersonRef:
    full_name: str
    identifiers: dict[str, str] = field(default_factory=dict)
    fields: dict[str, Any] = field(default_factory=dict)
    relationship_type: str = ""
    title: str = ""
    confidence: float = 0.5
    evidence: str = ""
    employment: list[dict[str, Any]] = field(default_factory=list)
    education: list[dict[str, Any]] = field(default_factory=list)
    publications: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Observation:
    provider: str
    external_id: str = ""
    domain: str = ""
    original_url: str = ""
    event_type: str = "discovered"
    event_at: str = ""
    discovered_at: str = ""
    confidence: float = 0.5
    payload: dict[str, Any] = field(default_factory=dict)
    raw_ref: str = ""
    provenance: str = "independent"
    company_name: str = ""
    company_fields: dict[str, Any] = field(default_factory=dict)
    company_identifiers: dict[str, str] = field(default_factory=dict)
    create_company: bool = True
    domain_events: list[tuple[str, str]] = field(default_factory=list)
    people: list[PersonRef] = field(default_factory=list)
    funding: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    subject_type: str = ""
    infer_domain: bool = True

    def normalized_domain(self) -> str:
        if not self.domain and (self.subject_type == "person" or not self.infer_domain):
            return ""
        return normalize_domain(self.domain or self.original_url)

    def dedupe_key(self) -> str:
        if self.external_id:
            return f"{self.provider}:{self.external_id}"
        return f"{self.provider}:{self.normalized_domain()}:{self.event_type}:{self.event_at}"


class DiscoveryProvider(Protocol):
    """A source of observations. Pull providers implement ``fetch``."""

    name: str
    description: str
    required_env: tuple[str, ...]

    def available(self) -> tuple[bool, str]: ...

    def fetch(self, watermark: str, limit: int) -> tuple[list[Observation], str]: ...


def env_ready(names: tuple[str, ...]) -> tuple[bool, str]:
    missing = [name for name in names if not os.getenv(name, "").strip()]
    if missing:
        return False, f"missing credentials/config: {', '.join(missing)}"
    return True, ""


# -------------------------------------------------------------- ingestion

PAYLOAD_LIMIT = 2000


def _compact_payload(payload: dict[str, Any]) -> str:
    """Keep the provider payload small and structured: scalar fields only,
    long strings trimmed. Bulk content (page text, raw API documents) is
    never stored on an observation; the entity tables hold what matters."""
    compact = {}
    for key, value in (payload or {}).items():
        if value in (None, "", [], {}):
            continue
        if isinstance(value, str):
            compact[key] = value[:300]
        elif isinstance(value, (int, float, bool)):
            compact[key] = value
    keys = list(compact)
    text = dumps(compact)
    while len(text) > PAYLOAD_LIMIT and keys:
        compact.pop(keys.pop())  # drop whole fields; never cut JSON mid-string
        text = dumps(compact)
    return text

def ingest_observation(conn, obs: Observation) -> dict[str, Any]:
    """Persist one observation and apply it to entities. Idempotent."""
    now = utc_now()
    domain = obs.normalized_domain()
    key = obs.dedupe_key()
    observation_id = stable_id("obs", key)
    if domain and retention.domain_pruned(conn, domain):
        if obs.provenance == "manual" or obs.funding:
            # A person adding it, or a new funding filing, is a reason to look again.
            retention.forget_pruned_domain(conn, domain)
        else:
            # Deleted by retention: not re-created, re-crawled or re-enriched.
            return {"observation_id": observation_id, "duplicate": False, "skipped": "pruned_domain"}
    cursor = conn.execute(
        "INSERT INTO discovery_observations(observation_id,provider,external_id,dedupe_key,original_url,domain,"
        "discovered_at,event_at,event_type,raw_ref,payload_json,confidence,status,metadata_json,provenance,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING",
        (observation_id, obs.provider, obs.external_id, key, normalize_url(obs.original_url) if obs.original_url else "",
         domain, obs.discovered_at or now, obs.event_at, obs.event_type, obs.raw_ref, _compact_payload(obs.payload),
         float(obs.confidence), "new", dumps(obs.metadata), obs.provenance, now),
    )
    if cursor.rowcount == 0:
        return {"observation_id": observation_id, "duplicate": True}

    company_id = ""
    company_created = False
    people_linked = 0
    person_ids = []
    # Human input is attributed to the human (and audited); automated input
    # to its provider (recorded by this observation, not the audit log).
    actor = str(obs.metadata.get("actor") or "") if obs.provenance == "manual" else ""
    actor = actor or f"provider:{obs.provider}"
    try:
        # Name-only companies are created only for deliberate human input:
        # an automated name with no domain or identifier could never be
        # deduplicated later.
        name_only_ok = bool(obs.company_name) and obs.provenance == "manual"
        if obs.create_company and (domain or obs.company_identifiers or name_only_ok):
            company_id, company_created = entities.upsert_company(
                conn, domain=domain, name=obs.company_name, identifiers=obs.company_identifiers,
                fields=obs.company_fields, provenance=obs.provenance,
                observed_at=obs.discovered_at or now, actor=actor,
            )
            if obs.provenance == "manual" and not company_created:
                retention.reinstate(conn, company_id, actor=actor)
        elif domain:
            company_id = entities.resolve_company(conn, domain=domain)
            if company_id:
                if obs.company_fields:
                    entities.update_company_fields(conn, company_id, obs.company_fields)
                for scheme, value in obs.company_identifiers.items():
                    if value:
                        conn.execute(
                            "INSERT INTO company_identifiers(scheme,value,company_id,source,created_at) VALUES (?,?,?,?,?) "
                            "ON CONFLICT(scheme,value) DO NOTHING",
                            (scheme, str(value).strip().lower(), company_id, obs.provenance, now),
                        )
        for event_type, event_at in obs.domain_events:
            if domain:
                entities.record_domain_event(
                    conn, domain, event_type, event_at, source_provider=obs.provider,
                    observation_id=observation_id, evidence={"dedupe_key": key},
                )
        for ref in obs.people:
            person_id, _ = entities.upsert_person(
                conn, full_name=ref.full_name, identifiers=ref.identifiers, fields=ref.fields,
                company_id=company_id, provenance=obs.provenance, observed_at=obs.discovered_at or now,
                actor=actor,
            )
            for job in ref.employment:
                entities.add_employment(conn, person_id, source=obs.provider, **job)
            for school in ref.education:
                entities.add_education(conn, person_id, source=obs.provider, **school)
            for publication in ref.publications:
                entities.add_publication(conn, person_id, source=obs.provider, **publication)
            if company_id and ref.relationship_type:
                entities.link_person_company(
                    conn, company_id=company_id, person_id=person_id, relationship_type=ref.relationship_type,
                    title=ref.title, confidence=ref.confidence, source_url=obs.original_url,
                    evidence=[{"observation_id": observation_id, "provider": obs.provider, "excerpt": ref.evidence[:300]}],
                    verification="self_reported" if obs.provider.startswith("manual") else "extracted",
                )
            people_linked += 1
            person_ids.append(person_id)
            if ref.publications:
                conn.execute("UPDATE people SET updated_at=? WHERE person_id=?", (now, person_id))
                conn.execute(
                    "UPDATE companies SET updated_at=? WHERE company_id IN "
                    "(SELECT company_id FROM company_people WHERE person_id=?)", (now, person_id),
                )
        if company_id and obs.funding:
            f = obs.funding
            if f.get("external_id"):
                funding_id = stable_id("fund", company_id, obs.provider, f["external_id"])
                conflict = ("DO UPDATE SET round_type=excluded.round_type,amount_usd=excluded.amount_usd,"
                            "announced_on=excluded.announced_on,investors_json=excluded.investors_json,"
                            "source_url=excluded.source_url,observation_id=excluded.observation_id")
            else:
                funding_id = stable_id("fund", company_id, str(f.get("announced_on", ""))[:10],
                                       f.get("amount_usd") or f.get("round_type", ""))
                conflict = "DO NOTHING"
            conn.execute(
                "INSERT INTO funding_events(funding_id,company_id,round_type,amount_usd,announced_on,investors_json,"
                "institutional,source,source_url,observation_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                f"ON CONFLICT(funding_id) {conflict}",
                (funding_id,
                 company_id, f.get("round_type", ""), f.get("amount_usd"), f.get("announced_on", ""),
                 dumps(f.get("investors", [])), int(bool(f.get("institutional"))), obs.provider,
                 f.get("source_url", obs.original_url), observation_id, now),
            )
            conn.execute("UPDATE companies SET updated_at=? WHERE company_id=?", (now, company_id))
        if len(person_ids) == 1 and (obs.subject_type == "person" or not company_id):
            entity_type, entity_id = "person", person_ids[0]
            conn.execute("UPDATE people SET updated_at=? WHERE person_id=?", (now, entity_id))
        else:
            entity_type, entity_id = ("company", company_id) if company_id else ("", "")
        if company_id and obs.event_type == "public_product_demo":
            conn.execute("UPDATE companies SET updated_at=? WHERE company_id=?", (now, company_id))
        conn.execute(
            "UPDATE discovery_observations SET status='processed', entity_type=?, entity_id=?, processed_at=? "
            "WHERE observation_id=?",
            (entity_type, entity_id, utc_now(), observation_id),
        )
    except Exception as exc:
        conn.execute(
            "UPDATE discovery_observations SET status='error', error=? WHERE observation_id=?",
            (f"{type(exc).__name__}: {exc}"[:500], observation_id),
        )
        return {"observation_id": observation_id, "duplicate": False, "error": str(exc)}
    return {
        "observation_id": observation_id, "duplicate": False, "company_id": company_id,
        "company_created": company_created, "people": people_linked,
    }


def ingest_observations(conn, observations: list[Observation]) -> dict[str, int]:
    totals = {"observed": 0, "created": 0, "duplicates": 0, "errors": 0, "companies_created": 0}
    for obs in observations:
        totals["observed"] += 1
        result = ingest_observation(conn, obs)
        if result.get("duplicate"):
            totals["duplicates"] += 1
        elif result.get("skipped"):
            totals["skipped"] = totals.get("skipped", 0) + 1
        elif result.get("error"):
            totals["errors"] += 1
        else:
            totals["created"] += 1
            totals["companies_created"] += int(bool(result.get("company_created")))
    return totals


# ----------------------------------------------------------- provider runs

_REGISTRY: dict[str, Callable[[], DiscoveryProvider]] = {}


def register_provider(name: str, factory: Callable[[], DiscoveryProvider]) -> None:
    _REGISTRY[name] = factory


def provider_names() -> list[str]:
    _load_builtin_providers()
    return sorted(_REGISTRY)


def get_provider(name: str) -> DiscoveryProvider:
    _load_builtin_providers()
    if name not in _REGISTRY:
        raise KeyError(f"Unknown discovery provider: {name}")
    return _REGISTRY[name]()


def _load_builtin_providers() -> None:
    from .providers import crunchbase, external, legacy, public  # noqa: F401 (registers on first import)


def provider_status(conn) -> list[dict[str, Any]]:
    result = []
    for name in provider_names():
        provider = get_provider(name)
        ok, reason = provider.available()
        state = conn.execute("SELECT * FROM provider_state WHERE provider=?", (name,)).fetchone()
        last = conn.execute(
            "SELECT * FROM provider_runs WHERE provider=? ORDER BY started_at DESC LIMIT 1", (name,)
        ).fetchone()
        result.append({
            "provider": name,
            "description": getattr(provider, "description", ""),
            "available": ok,
            "unavailable_reason": reason,
            "enabled": bool(state["enabled"]) if state else True,
            "watermark": state["watermark"] if state else "",
            "last_run": dict(last) if last else None,
            "interval_hours": getattr(provider, "interval_hours", 1),
        })
    return result


def run_provider(conn, name: str, *, limit: int = 500) -> dict[str, Any]:
    """Pull one batch from a provider, ingest it, and advance its watermark.

    The watermark only moves after the batch commits, so a crash mid-batch
    re-reads the same rows next time and idempotent ingestion absorbs them.
    """
    provider = get_provider(name)
    ok, reason = provider.available()
    if not ok:
        return {"provider": name, "status": "unavailable", "reason": reason}
    if hasattr(provider, "bind"):
        # Providers that filter against what the intel store already knows
        # (e.g. CZDS, which would otherwise emit millions of rows).
        provider.bind(conn)
    state = conn.execute("SELECT * FROM provider_state WHERE provider=?", (name,)).fetchone()
    if state and not state["enabled"]:
        return {"provider": name, "status": "disabled"}
    interval = getattr(provider, "interval_hours", None)
    daily_budget = getattr(provider, "daily_budget", False)
    if interval and not daily_budget:
        last = conn.execute("SELECT started_at FROM provider_runs WHERE provider=? ORDER BY started_at DESC LIMIT 1",
                            (name,)).fetchone()
        age = age_days(last["started_at"]) if last else None
        if age is not None and age * 24 < interval / 2:
            return {"provider": name, "status": "cooldown"}
    watermark = state["watermark"] if state else ""
    started = utc_now()
    run_id = stable_id("prun", name, eastern_today()) if daily_budget else new_id("prun")
    reserved = conn.execute(
        "INSERT INTO provider_runs(run_id,provider,status,watermark_before,started_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(run_id) DO NOTHING", (run_id, name, "running", watermark, started),
    ).rowcount
    conn.commit()
    if not reserved:
        return {"provider": name, "status": "cooldown"}
    try:
        observations, new_watermark = provider.fetch(watermark, limit)
        totals = ingest_observations(conn, observations)
        conn.execute(
            "INSERT INTO provider_state(provider,watermark,enabled,updated_at) VALUES (?,?,1,?) "
            "ON CONFLICT(provider) DO UPDATE SET watermark=excluded.watermark, updated_at=excluded.updated_at",
            (name, new_watermark, utc_now()),
        )
        conn.execute(
            "UPDATE provider_runs SET status='succeeded', watermark_after=?, observed=?, created=?, duplicates=?, "
            "errors=?, finished_at=?, detail_json=? WHERE run_id=?",
            (new_watermark, totals["observed"], totals["created"], totals["duplicates"], totals["errors"],
             utc_now(), dumps(totals), run_id),
        )
        conn.commit()
        return {"provider": name, "status": "succeeded", "run_id": run_id, "watermark": new_watermark, **totals}
    except Exception as exc:
        conn.rollback()
        conn.execute(
            "UPDATE provider_runs SET status='failed', finished_at=?, detail_json=? WHERE run_id=?",
            (utc_now(), dumps({"error": str(exc)[:500], "trace": traceback.format_exc()[-1500:]}), run_id),
        )
        conn.commit()
        raise


def set_provider_enabled(conn, name: str, enabled: bool) -> None:
    get_provider(name)
    conn.execute(
        "INSERT INTO provider_state(provider,watermark,enabled,updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(provider) DO UPDATE SET enabled=excluded.enabled, updated_at=excluded.updated_at",
        (name, "", int(enabled), utc_now()),
    )
