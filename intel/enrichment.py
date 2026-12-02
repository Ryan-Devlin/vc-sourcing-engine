"""Person enrichment: provider abstraction, state machine, snapshots, diffs.

Providers
---------
- ``disabled`` — the default. Requests are recorded as ``provider_disabled``.
- ``mock`` — deterministic fixtures for tests and demos. Its output is
  stamped ``provenance='synthetic'`` and can never be mistaken for real data.
- ``apify`` — a LinkedIn-profile actor on Apify. Active only when
  ``APIFY_ENRICHMENT_ENABLED=true`` *and* ``APIFY_API_TOKEN`` and
  ``APIFY_LINKEDIN_ACTOR_ID`` are set. The actor's input and output schemas
  are not assumed: both are configured (``APIFY_LINKEDIN_INPUT_TEMPLATE``,
  ``APIFY_LINKEDIN_OUTPUT_MAPPING``) and, until
  ``APIFY_MAPPING_VALIDATED=true``, every result is stored but routed to
  ``manual_review_required`` instead of being trusted.

Snapshots are append-only and deduplicated by content hash. A new snapshot is
diffed against the previous one to produce dated ``career_events``; the
event's own date (when it happened) is kept separate from ``detected_at``
(when we noticed).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from . import entities, settings
from .normalize import classify_linkedin
from .util import (age_days, as_bool, content_hash, dumps, eastern_day_start, eastern_month_start, loads, new_id,
                   parse_time, stable_id, utc_now)

STATES = (
    "not_requested", "queued", "running", "partially_enriched", "successfully_enriched",
    "stale", "failed", "provider_disabled", "manual_review_required",
)
TERMINAL_OK = {"partially_enriched", "successfully_enriched"}


# ------------------------------------------------------------------ contracts

@dataclass
class EnrichmentRequest:
    person_id: str
    full_name: str
    linkedin_url: str = ""
    company_hint: str = ""


@dataclass
class EnrichmentResult:
    person_id: str
    status: str  # ok | pending | not_found | error
    profile: dict[str, Any] | None = None
    raw: Any = None
    cost_usd: float = 0.0
    external_run_id: str = ""
    error: str = ""
    validated: bool = True
    cost_reported: bool = True


@dataclass
class ProviderStatus:
    name: str
    enabled: bool
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)


class PersonEnrichmentProvider(Protocol):
    name: str

    def status(self) -> ProviderStatus: ...

    def estimate_cost(self, count: int) -> float: ...

    def submit(self, requests: list[EnrichmentRequest]) -> list[EnrichmentResult]: ...

    def poll(self, external_run_id: str, requests: list[EnrichmentRequest]) -> list[EnrichmentResult] | None: ...


def empty_profile() -> dict[str, Any]:
    return {
        "full_name": "", "headline": "", "summary": "", "location": "", "country": "", "linkedin_url": "",
        "positions": [], "education": [], "publications": [], "patents": [], "honors": [],
        "research_ids": {}, "skills": [],
    }


def normalize_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Coerce a provider profile into the canonical shape; drop unknown keys.

    Only professional fields are kept. Anything resembling contact details or
    sensitive personal attributes is discarded here, by construction.
    """
    base = empty_profile()
    for key in ("full_name", "headline", "summary", "location", "country", "linkedin_url"):
        base[key] = " ".join(str(profile.get(key) or "").split())[:2000]
    if base["linkedin_url"]:
        link = classify_linkedin(base["linkedin_url"])
        base["linkedin_url"] = link.canonical_url if link.is_person else ""
    for item in profile.get("positions") or []:
        if not isinstance(item, dict) or not str(item.get("organization") or "").strip():
            continue
        end = str(item.get("end_date") or "")
        position = {
            "organization": " ".join(str(item["organization"]).split())[:200],
            "title": " ".join(str(item.get("title") or "").split())[:200],
            "start_date": str(item.get("start_date") or "")[:10],
            "end_date": end[:10],
            "is_current": bool(item.get("is_current", not end)),
            "description": str(item.get("description") or "")[:1000],
        }
        company = classify_linkedin(item.get("organization_linkedin_url") or "")
        if company.kind == "company":
            position["organization_linkedin_url"] = company.canonical_url
        base["positions"].append(position)
    for item in profile.get("education") or []:
        if not isinstance(item, dict) or not str(item.get("institution") or "").strip():
            continue
        base["education"].append({
            "institution": " ".join(str(item["institution"]).split())[:200],
            "degree": str(item.get("degree") or "")[:120],
            "field_of_study": str(item.get("field_of_study") or "")[:120],
            "start_year": str(item.get("start_year") or "")[:4],
            "end_year": str(item.get("end_year") or "")[:4],
        })
    for key, fields_ in (("publications", ("title", "venue", "year", "url", "doi")),
                         ("patents", ("title", "year", "url", "number")),
                         ("honors", ("title", "issuer", "year", "kind"))):
        for item in profile.get(key) or []:
            if isinstance(item, dict) and item.get("title"):
                base[key].append({f: str(item.get(f) or "")[:300] for f in fields_})
    ids = profile.get("research_ids") or {}
    base["research_ids"] = {k: str(v) for k, v in ids.items() if k in {"orcid", "openalex", "scholar", "semantic_scholar"} and v}
    base["skills"] = [str(s)[:60] for s in (profile.get("skills") or [])][:50]
    return base


def profile_completeness(profile: dict[str, Any]) -> float:
    checks = [
        bool(profile.get("headline")), bool(profile.get("location")), bool(profile.get("positions")),
        bool(profile.get("education")), any(p.get("start_date") for p in profile.get("positions", [])),
        bool(profile.get("summary")),
    ]
    return round(sum(checks) / len(checks), 3)


# ------------------------------------------------------------------ providers

class DisabledProvider:
    name = "disabled"

    def status(self) -> ProviderStatus:
        return ProviderStatus(self.name, False, "No enrichment provider configured (INTEL_ENRICHMENT_PROVIDER).")

    def estimate_cost(self, count: int) -> float:
        return 0.0

    def submit(self, requests):
        return [EnrichmentResult(r.person_id, "error", error="provider_disabled") for r in requests]

    def poll(self, external_run_id, requests):
        return []


class MockEnrichmentProvider:
    """Deterministic synthetic provider. Fixtures are keyed by LinkedIn URL.

    With no fixture for a request it returns ``not_found`` — it never invents
    a profile for a real-looking URL.
    """

    name = "mock"

    def __init__(self, fixtures: dict[str, dict[str, Any]] | None = None, *, cost_per_profile: float = 0.0,
                 async_mode: bool = False):
        self.fixtures = {classify_linkedin(k).canonical_url or k: v for k, v in (fixtures or {}).items()}
        self.cost_per_profile = cost_per_profile
        self.async_mode = async_mode
        self.calls: list[list[str]] = []

    def status(self) -> ProviderStatus:
        return ProviderStatus(self.name, True, "synthetic fixtures only", {"fixtures": len(self.fixtures)})

    def estimate_cost(self, count: int) -> float:
        return round(count * self.cost_per_profile, 4)

    def _result(self, request: EnrichmentRequest) -> EnrichmentResult:
        key = classify_linkedin(request.linkedin_url).canonical_url
        fixture = self.fixtures.get(key)
        if fixture is None:
            return EnrichmentResult(request.person_id, "not_found", error="no fixture")
        return EnrichmentResult(request.person_id, "ok", profile=normalize_profile({**fixture, "linkedin_url": key}),
                                raw={"synthetic": True, **fixture}, cost_usd=self.cost_per_profile)

    def submit(self, requests):
        self.calls.append([r.linkedin_url for r in requests])
        if self.async_mode:
            return [EnrichmentResult(r.person_id, "pending", external_run_id=f"mockrun_{r.person_id}") for r in requests]
        return [self._result(r) for r in requests]

    def poll(self, external_run_id, requests):
        return [self._result(r) for r in requests]


def _dig(item: Any, path: str) -> Any:
    current = item
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


DEFAULT_APIFY_MAPPING = {
    # canonical field -> actor output path. A *starting point* only: the
    # chosen actor must be inspected and this mapping validated before
    # APIFY_MAPPING_VALIDATED=true.
    "full_name": "fullName", "headline": "headline", "summary": "about", "location": "addressWithCountry",
    "linkedin_url": "linkedinUrl",
    "positions": {"path": "experiences", "fields": {"organization": "companyName", "title": "title",
                                                    "start_date": "startDate", "end_date": "endDate",
                                                    "description": "description"}},
    "education": {"path": "educations", "fields": {"institution": "schoolName", "degree": "degree",
                                                   "field_of_study": "fieldOfStudy", "start_year": "startYear",
                                                   "end_year": "endYear"}},
}

HARVEST_PROFILE_ACTOR = "harvestapi/linkedin-profile-scraper"
HARVEST_PROFILE_INPUT = {"queries": "{urls}", "profileScraperMode": "Profile details no email ($4 per 1k)"}


def _profile_date(value: Any) -> str:
    if not isinstance(value, dict):
        value = str(value or "").strip()
        return value if re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value) else ""
    year, month = value.get("year"), value.get("month")
    if not isinstance(year, int) or not 1900 <= year <= 2100:
        return ""
    months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
    if isinstance(month, str):
        month = months.index(month[:3].lower()) + 1 if month[:3].lower() in months else 0
    return f"{year:04d}-{month:02d}" if isinstance(month, int) and 1 <= month <= 12 else str(year)


def _harvest_profile(item: dict[str, Any]) -> dict[str, Any]:
    profile = map_actor_item(item, {
        "full_name": "name", "headline": "headline", "summary": "about",
        "linkedin_url": "linkedinUrl",
        "publications": {"path": "publications", "fields": {"title": "title", "url": "link"}},
        "honors": {"path": "honorsAndAwards", "fields": {"title": "title", "issuer": "issuedBy"}},
    })
    profile["location"] = _dig(item, "location.parsed.text") or _dig(item, "location.linkedinText") or ""
    positions = {}
    for field_name in ("experience", "currentPosition"):
        for role in item.get(field_name) or []:
            if not isinstance(role, dict) or not role.get("companyName"):
                continue
            start, end = _profile_date(role.get("startDate")), _profile_date(role.get("endDate"))
            key = (str(role["companyName"]).strip().casefold(), str(role.get("position") or "").strip().casefold())
            if field_name == "currentPosition" and any(p["is_current"] for k, p in positions.items() if k[:2] == key):
                continue
            positions[(*key, start)] = {
                "organization": role["companyName"], "title": role.get("position"),
                "organization_linkedin_url": role.get("companyLinkedinUrl"),
                "start_date": start, "end_date": end,
                "is_current": field_name == "currentPosition" or not end,
                "description": role.get("description"),
            }
    profile["positions"] = list(positions.values())
    profile["education"] = [{
        "institution": school.get("schoolName"), "degree": school.get("degree"),
        "field_of_study": school.get("fieldOfStudy"), "start_year": _profile_date(school.get("startDate")),
        "end_year": _profile_date(school.get("endDate")),
    } for school in item.get("education") or [] if isinstance(school, dict)]
    return normalize_profile(profile)


def map_actor_item(item: dict[str, Any], mapping: dict[str, Any]) -> dict[str, Any]:
    profile: dict[str, Any] = {}
    for target, spec in mapping.items():
        if isinstance(spec, str):
            profile[target] = _dig(item, spec)
        elif isinstance(spec, dict):
            values = _dig(item, spec.get("path", ""))
            profile[target] = [
                {field_: _dig(entry, source) for field_, source in spec.get("fields", {}).items()}
                for entry in (values if isinstance(values, list) else []) if isinstance(entry, dict)
            ]
    return normalize_profile(profile)


class ApifyLinkedInProvider:
    """Apify actor adapter. Actor-specific shapes live in configuration."""

    name = "apify"
    API = "https://api.apify.com/v2"

    def __init__(self, *, opener=None):
        self.token = os.getenv("APIFY_API_TOKEN", "").strip()
        self.actor_id = os.getenv("APIFY_LINKEDIN_ACTOR_ID", "").strip()
        self.harvest = self.actor_id.replace("~", "/") == HARVEST_PROFILE_ACTOR
        self.enabled_flag = as_bool(os.getenv("APIFY_ENRICHMENT_ENABLED", "false"))
        self.validated = as_bool(os.getenv("APIFY_MAPPING_VALIDATED", "false"))
        self.max_concurrent = int(os.getenv("APIFY_MAX_CONCURRENT_RUNS", "1") or 1)
        self.batch_size = max(1, min(100, int(os.getenv("APIFY_PROFILE_BATCH_SIZE", "10") or 10)))
        self.daily_limit = int(os.getenv("APIFY_DAILY_PROFILE_LIMIT", "100") or 100)
        budget = os.getenv("APIFY_MONTHLY_BUDGET_USD", "").strip()
        self.monthly_budget = max(0.0, float(budget or "50"))
        self.cost_per_profile = float(os.getenv("APIFY_ESTIMATED_COST_PER_PROFILE_USD", "0.01") or 0.01)
        self.input_template = loads(os.getenv("APIFY_LINKEDIN_INPUT_TEMPLATE", ""), None) or (
            HARVEST_PROFILE_INPUT if self.harvest else {"profileUrls": "{urls}"}
        )
        self.mapping = loads(os.getenv("APIFY_LINKEDIN_OUTPUT_MAPPING", ""), None)
        self._opener = opener or urllib.request.urlopen

    def status(self) -> ProviderStatus:
        missing = [n for n, v in (("APIFY_API_TOKEN", self.token), ("APIFY_LINKEDIN_ACTOR_ID", self.actor_id)) if not v]
        if not self.enabled_flag:
            return ProviderStatus(self.name, False, "APIFY_ENRICHMENT_ENABLED is not true")
        if missing:
            return ProviderStatus(self.name, False, f"missing {', '.join(missing)}")
        return ProviderStatus(self.name, True, "" if self.validated else "output mapping not yet validated",
                              {"validated_mapping": self.validated, "daily_limit": self.daily_limit,
                               "monthly_budget_usd": self.monthly_budget, "max_concurrent_runs": self.max_concurrent})

    def estimate_cost(self, count: int) -> float:
        return round(count * self.cost_per_profile, 4)

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"{self.API}{path}", data=data, method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                     "Accept": "application/json"},
        )
        with self._opener(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8") or "null")

    def _render_input(self, urls: list[str]) -> Any:
        def render(value):
            if value == "{urls}":
                return urls
            if isinstance(value, dict):
                return {k: render(v) for k, v in value.items()}
            if isinstance(value, list):
                return [render(v) for v in value]
            return value
        return render(self.input_template)

    def submit(self, requests):
        status = self.status()
        if not status.enabled:
            return [EnrichmentResult(r.person_id, "error", error=status.reason) for r in requests]
        urls = list(dict.fromkeys(classify_linkedin(r.linkedin_url).canonical_url for r in requests))
        path = f"/acts/{self.actor_id.replace('/', '~')}/runs?maxTotalChargeUsd={self.estimate_cost(len(urls)):g}"
        try:
            run = self._call("POST", path, self._render_input(urls))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return [EnrichmentResult(r.person_id, "error", error=f"apify submit failed: {exc}"[:300]) for r in requests]
        run_id = str((run or {}).get("data", {}).get("id", ""))
        if not run_id:
            return [EnrichmentResult(r.person_id, "error", error="Apify returned no run ID") for r in requests]
        return [EnrichmentResult(r.person_id, "pending", external_run_id=run_id) for r in requests]

    def poll(self, external_run_id, requests):
        try:
            run = (self._call("GET", f"/actor-runs/{external_run_id}") or {}).get("data", {})
        except (urllib.error.URLError, OSError, ValueError):
            return None  # Retry this run. Starting another could charge twice.
        state = str(run.get("status", ""))
        if state not in {"SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"}:
            return None
        finished_age = age_days(run.get("finishedAt"))
        if finished_age is not None and finished_age * 86400 < 10:
            return None  # Apify can report preliminary billing immediately after completion.
        cost_reported = run.get("usageTotalUsd") is not None
        cost = float(run.get("usageTotalUsd") or 0.0)
        share = cost / max(len(requests), 1)
        if state != "SUCCEEDED":
            return [EnrichmentResult(r.person_id, "error", error=f"apify run {state}",
                                     cost_usd=share, cost_reported=cost_reported) for r in requests]
        try:
            items = self._call("GET", f"/datasets/{run.get('defaultDatasetId')}/items?clean=true") or []
        except (urllib.error.URLError, OSError, ValueError):
            return None
        by_url: dict[str, tuple[dict, dict]] = {}
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or item.get("error"):
                continue
            mapped = (_harvest_profile(item) if self.harvest and not self.mapping
                      else map_actor_item(item, self.mapping or DEFAULT_APIFY_MAPPING))
            url = mapped["linkedin_url"]
            if not url and self.harvest and isinstance(item.get("publicIdentifier"), str):
                url = classify_linkedin(f"https://www.linkedin.com/in/{item['publicIdentifier']}").canonical_url
            if url:
                by_url[url] = ({**mapped, "linkedin_url": url}, item)
        results = []
        for request in requests:
            key = classify_linkedin(request.linkedin_url).canonical_url
            if key in by_url:
                profile, raw = by_url[key]
                results.append(EnrichmentResult(request.person_id, "ok", profile=profile, raw=raw, cost_usd=share,
                                                cost_reported=cost_reported, external_run_id=external_run_id,
                                                validated=self.validated))
            else:
                results.append(EnrichmentResult(request.person_id, "not_found", cost_usd=share,
                                                cost_reported=cost_reported, external_run_id=external_run_id))
        return results


_OVERRIDE: dict[str, PersonEnrichmentProvider] = {}


def set_provider_override(provider: PersonEnrichmentProvider | None) -> None:
    """Test/demo hook: force a specific provider instance."""
    _OVERRIDE.clear()
    if provider is not None:
        _OVERRIDE["provider"] = provider


def active_provider() -> PersonEnrichmentProvider:
    if "provider" in _OVERRIDE:
        return _OVERRIDE["provider"]
    choice = os.getenv("INTEL_ENRICHMENT_PROVIDER", "").strip().lower()
    if choice == "apify" or (not choice and as_bool(os.getenv("APIFY_ENRICHMENT_ENABLED", "false"))):
        return ApifyLinkedInProvider()
    if choice == "mock":
        return MockEnrichmentProvider()
    return DisabledProvider()


# ------------------------------------------------------------------- budgets

def usage_window(conn, provider: str, since: str) -> dict[str, float]:
    row = conn.execute(
        "SELECT COALESCE(SUM(units),0) AS units, COALESCE(SUM(cost_usd),0) AS cost FROM provider_usage "
        "WHERE provider=? AND occurred_at>=?", (provider, since),
    ).fetchone()
    return {"units": float(row["units"]), "cost_usd": float(row["cost"])}


def budget_check(conn, provider: PersonEnrichmentProvider, count: int, *, include_concurrency: bool = True) -> tuple[bool, str]:
    day_start = eastern_day_start()
    month_start = eastern_month_start()
    daily_limit = getattr(provider, "daily_limit", None)
    if daily_limit is not None:
        used = usage_window(conn, provider.name, day_start)["units"]
        if used + count > daily_limit:
            return False, f"daily profile limit reached ({int(used)}/{daily_limit})"
    monthly = getattr(provider, "monthly_budget", None)
    if monthly is not None:
        spent = usage_window(conn, provider.name, month_start)["cost_usd"]
        if monthly == 0 or spent + provider.estimate_cost(count) > monthly:
            return False, f"monthly budget reached (${spent:.2f}/${monthly:.2f})"
    max_runs = getattr(provider, "max_concurrent", None)
    if include_concurrency and max_runs is not None:
        running = conn.execute(
            "SELECT count(DISTINCT external_run_id) AS n FROM person_enrichment WHERE provider=? AND state='running' "
            "AND external_run_id<>''", (provider.name,),
        ).fetchone()["n"]
        if int(running) >= max_runs:
            return False, f"concurrent run limit reached ({running}/{max_runs})"
    return True, ""


def record_usage(conn, provider: str, operation: str, *, units: int = 1, cost_usd: float = 0.0,
                 job_id: str = "", detail: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO provider_usage(usage_id,provider,operation,units,cost_usd,occurred_at,job_id,detail_json) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (new_id("use"), provider, operation, int(units), float(cost_usd), utc_now(), job_id, dumps(detail or {})),
    )


def _reserve_apify_run(conn, provider, run_id: str, urls: set[str], job_id: str) -> None:
    estimated = provider.estimate_cost(len(urls))
    conn.execute(
        "INSERT INTO provider_usage(usage_id,provider,operation,units,cost_usd,occurred_at,job_id,detail_json) "
        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(usage_id) DO NOTHING",
        (stable_id("apify", run_id), "apify", "profile_lookup", len(urls), estimated,
         utc_now(), job_id, dumps({"run_id": run_id, "cost_state": "estimated",
                                  "targets": sorted(content_hash(url)[:24] for url in urls)})),
    )


def _reconcile_apify_run(conn, run_id: str, results: list[EnrichmentResult], job_id: str) -> None:
    if not results or not all(result.cost_reported for result in results):
        return
    # Existing in-flight single-profile runs may predate the reservation.
    # A zero-unit upsert adds their missing cost without counting them twice.
    usage_id = stable_id("apify", run_id)
    existing = conn.execute("SELECT detail_json FROM provider_usage WHERE usage_id=?", (usage_id,)).fetchone()
    detail = loads(existing["detail_json"], {}) if existing else {}
    detail.update(run_id=run_id, cost_state="reported")
    conn.execute(
        "INSERT INTO provider_usage(usage_id,provider,operation,units,cost_usd,occurred_at,job_id,detail_json) "
        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(usage_id) DO UPDATE SET "
        "cost_usd=excluded.cost_usd, detail_json=excluded.detail_json",
        (usage_id, "apify", "profile_lookup", 0, sum(r.cost_usd for r in results), utc_now(), job_id, dumps(detail)),
    )


# --------------------------------------------------------------- state machine

def _set_state(conn, person_id: str, provider: str, state: str, **fields: Any) -> None:
    now = utc_now()
    conn.execute(
        "INSERT INTO person_enrichment(person_id,provider,state,updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(person_id,provider) DO UPDATE SET state=excluded.state, updated_at=excluded.updated_at",
        (person_id, provider, state, now),
    )
    if fields:
        sets = ", ".join(f"{key}=?" for key in fields)
        conn.execute(f"UPDATE person_enrichment SET {sets} WHERE person_id=? AND provider=?",
                     (*fields.values(), person_id, provider))


def enrichment_state(conn, person_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM person_enrichment WHERE person_id=? ORDER BY updated_at DESC", (person_id,)
    ).fetchall()]


_INVESTOR_INTEREST = (
    "EXISTS (SELECT 1 FROM collection_items ci WHERE ci.entity_type='person' AND ci.entity_id=p.person_id) "
    "OR EXISTS (SELECT 1 FROM investor_evaluations e WHERE e.entity_type='person' AND e.entity_id=p.person_id "
    "AND e.verdict IN ('strong_opportunity','worth_outreach','monitor','needs_research')) "
    "OR EXISTS (SELECT 1 FROM outreach_records o WHERE o.person_id=p.person_id)"
)


def refresh_interval_days(conn, person_id: str) -> int:
    config = settings.get(conn, "enrichment")
    interest = conn.execute(
        f"SELECT CASE WHEN {_INVESTOR_INTEREST} THEN 1 ELSE 0 END AS tracked FROM people p WHERE p.person_id=?",
        (person_id,),
    ).fetchone()
    if interest and interest["tracked"]:
        return int(config["refresh_days_high_interest"])
    recent = conn.execute(
        "SELECT count(*) AS n FROM career_events WHERE person_id=? AND detected_at>=?",
        (person_id, (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()),
    ).fetchone()["n"]
    if int(recent) > 0:
        return int(config["refresh_days_recent_activity"])
    return int(config["refresh_days_default"])


def automatic_basis(conn, person_id: str, *, scheduled: bool = False) -> str:
    """Why a paid lookup may run for this person without anyone asking, or "".

    Credits are spent automatically in two cases only:

    - the founder's LinkedIn profile is linked from their own startup's
      website, on the founder's own entry (a structural or JSON-LD link), so
      the URL is real and is theirs; and
    - a scheduled refresh of someone the team is tracking (saved, contacted,
      or reviewed as worth pursuing).

    A profile URL from anywhere else (an import, a talent-monitor guess, a
    name match) waits for a person to press Enrich.
    """
    person = conn.execute("SELECT linkedin_url, status FROM people WHERE person_id=?", (person_id,)).fetchone()
    if not person or person["status"] != "active" or not person["linkedin_url"]:
        return ""
    if scheduled:
        tracked = conn.execute(f"SELECT 1 FROM people p WHERE p.person_id=? AND ({_INVESTOR_INTEREST})",
                               (person_id,)).fetchone()
        return "tracked_by_investor" if tracked else ""
    roles = list(settings.get(conn, "enrichment")["auto_enqueue_roles"]) or ["founder"]
    rows = conn.execute(
        "SELECT x.linkedin_url, c.primary_domain FROM person_extractions x JOIN companies c ON c.company_id=x.company_id "
        "WHERE x.person_id=? AND c.status='active' AND x.linkedin_association IN ('structural','jsonld') "
        f"AND x.role IN ({','.join('?' * len(roles))})", (person_id, *roles)).fetchall()
    own = classify_linkedin(person["linkedin_url"]).canonical_url
    for row in rows:
        if own and classify_linkedin(row["linkedin_url"]).canonical_url == own:
            return f"linkedin_on_company_site:{row['primary_domain']}"
    return ""


def request_enrichment(conn, person_id: str, *, reason: str = "", force: bool = False,
                       provider: PersonEnrichmentProvider | None = None) -> dict[str, Any]:
    """Queue enrichment unless the profile is fresh or the provider is off."""
    from . import jobs

    provider = provider or active_provider()
    person = entities.get_person(conn, person_id)
    if not person:
        raise ValueError("Person not found")
    if not reason.startswith("manual:") and not automatic_basis(conn, person_id, scheduled=reason == "scheduled_refresh"):
        # No reason to spend: nothing is queued and nothing is written.
        return {"person_id": person_id, "state": "not_requested", "reason": "no_automatic_basis"}
    status = provider.status()
    if not status.enabled:
        _set_state(conn, person_id, provider.name, "provider_disabled", failure_reason=status.reason[:300])
        return {"person_id": person_id, "state": "provider_disabled", "reason": status.reason}
    if not person.get("linkedin_url"):
        _set_state(conn, person_id, provider.name, "manual_review_required",
                   failure_reason="no LinkedIn profile URL to enrich from")
        return {"person_id": person_id, "state": "manual_review_required", "reason": "no_linkedin_url"}
    existing = conn.execute("SELECT * FROM person_enrichment WHERE person_id=? AND provider=?",
                            (person_id, provider.name)).fetchone()
    if existing and (existing["state"] == "running" or (existing["state"] == "queued" and not force)):
        return {"person_id": person_id, "state": existing["state"], "reason": "already_in_progress"}
    if existing and not force:
        if existing["state"] in TERMINAL_OK and existing["next_refresh_at"] and existing["next_refresh_at"] > utc_now():
            return {"person_id": person_id, "state": existing["state"], "reason": "fresh",
                    "next_refresh_at": existing["next_refresh_at"]}
    _set_state(conn, person_id, provider.name, "queued", requested_at=utc_now(),
               estimated_cost_usd=provider.estimate_cost(1))
    job_id = jobs.enqueue(conn, "founder_enrichment", "enrich_person",
                          {"person_id": person_id, "provider": provider.name, "reason": reason},
                          coalesce_key=f"enrich:{person_id}:{provider.name}",
                          priority=20 if reason.startswith("manual:") else 100)
    return {"person_id": person_id, "state": "queued", "job_id": job_id}


def run_enrichment(conn, person_id: str, *, provider: PersonEnrichmentProvider | None = None,
                   job_id: str = "") -> dict[str, Any]:
    """Execute (or poll) enrichment for one person. Returns the new state."""
    provider = provider or active_provider()
    config = settings.get(conn, "enrichment")
    person = entities.get_person(conn, person_id)
    if not person:
        raise ValueError("Person not found")
    status = provider.status()
    if not status.enabled:
        _set_state(conn, person_id, provider.name, "provider_disabled", failure_reason=status.reason[:300])
        return {"state": "provider_disabled"}
    request = EnrichmentRequest(person_id, person["full_name"], person.get("linkedin_url", ""))
    row = conn.execute("SELECT * FROM person_enrichment WHERE person_id=? AND provider=?",
                       (person_id, provider.name)).fetchone()
    if row and row["state"] == "running" and row["external_run_id"]:
        results = provider.poll(row["external_run_id"], [request])
        if results is None:
            return {"state": "running", "retry_after_seconds": 60}
        if isinstance(provider, ApifyLinkedInProvider):
            _reconcile_apify_run(conn, row["external_run_id"], results, job_id)
    else:
        ok, why = budget_check(conn, provider, 1)
        if not ok:
            _set_state(conn, person_id, provider.name, "queued", failure_reason=why)
            return {"state": "queued", "retry_after_seconds": 3600, "reason": why}
        _set_state(conn, person_id, provider.name, "running")
        results = provider.submit([request])
        if isinstance(provider, ApifyLinkedInProvider) and results and results[0].status == "pending":
            _reserve_apify_run(conn, provider, results[0].external_run_id, {request.linkedin_url}, job_id)
        elif not isinstance(provider, ApifyLinkedInProvider):
            record_usage(conn, provider.name, "profile_lookup", units=1,
                         cost_usd=sum(r.cost_usd for r in results), job_id=job_id, detail={"person_id": person_id})
    result = results[0] if results else EnrichmentResult(person_id, "error", error="empty provider response")
    return _apply_enrichment_result(conn, provider.name, result, row, config)


def start_apify_batch(conn, provider: ApifyLinkedInProvider, person_id: str, job_id: str) -> dict:
    """Use one paid actor run for ready profile jobs and enqueue one poller."""
    from . import db, jobs

    if db.is_postgres(conn):
        locked = conn.execute("SELECT pg_try_advisory_xact_lock(hashtext(?)) AS locked",
                              (f"{db.schema_name()}:apify_batch",)).fetchone()["locked"]
        if not locked:
            return {"state": "queued", "retry_after_seconds": 5}
    else:
        conn.execute("BEGIN IMMEDIATE")
    row = conn.execute("SELECT * FROM person_enrichment WHERE person_id=? AND provider='apify'", (person_id,)).fetchone()
    if row and row["state"] in {"queued", "running"} and not provider.status().enabled:
        return {"state": row["state"], "retry_after_seconds": 3600, "reason": provider.status().reason}
    if not row or row["state"] != "queued":
        # Existing single-profile jobs can still be in flight during rollout.
        if row and row["state"] == "running" and row["external_run_id"]:
            return run_enrichment(conn, person_id, provider=provider, job_id=job_id)
        return {"state": row["state"] if row else "not_requested"}

    person = entities.get_person(conn, person_id)
    canonical = classify_linkedin(person["linkedin_url"]).canonical_url if person and person["status"] == "active" else ""
    if not canonical:
        _set_state(conn, person_id, provider.name, "manual_review_required", failure_reason="no active LinkedIn profile")
        return {"state": "manual_review_required"}
    requests = [EnrichmentRequest(person_id, person["full_name"], canonical)]
    peers = []
    urls = {canonical}
    if provider.batch_size > 1:
        lock = " FOR UPDATE OF j SKIP LOCKED" if db.is_postgres(conn) else ""
        candidates = conn.execute(
            "SELECT j.job_id, p.person_id, p.full_name, p.linkedin_url FROM jobs j "
            "JOIN person_enrichment e ON j.coalesce_key='enrich:' || e.person_id || ':apify' "
            "JOIN people p ON p.person_id=e.person_id WHERE j.job_type='enrich_person' "
            "AND j.status='queued' AND j.run_after<=? AND e.provider='apify' AND e.state='queued' "
            f"AND p.status='active' AND p.person_id<>? ORDER BY j.priority, j.run_after LIMIT ?{lock}",
            (utc_now(), person_id, provider.batch_size - 1),
        ).fetchall()
        selected = {person_id}
        for candidate in candidates:
            url = classify_linkedin(candidate["linkedin_url"]).canonical_url
            if url and candidate["person_id"] not in selected:
                requests.append(EnrichmentRequest(candidate["person_id"], candidate["full_name"], url))
                peers.append(candidate["job_id"])
                urls.add(url)
                selected.add(candidate["person_id"])
    while requests:
        ok, reason = budget_check(conn, provider, len(urls))
        if ok:
            break
        if len(requests) == 1 or not reason.startswith(("daily profile limit", "monthly budget")):
            return {"state": "queued", "reason": reason,
                    "retry_after_seconds": 30 if reason.startswith("concurrent") else 3600}
        requests.pop()
        peers.pop()
        urls = {request.linkedin_url for request in requests}

    results = provider.submit(requests)
    result = results[0]
    if result.status != "pending":
        # Keep peer jobs queued. One failing submission should not consume
        # every person's retries at once.
        return _apply_enrichment_result(conn, provider.name, result, row, settings.get(conn, "enrichment"))
    run_id = result.external_run_id
    _reserve_apify_run(conn, provider, run_id, urls, job_id)
    for request in requests:
        _set_state(conn, request.person_id, provider.name, "running", external_run_id=run_id)
    for peer in peers:
        jobs.complete(conn, peer, {"state": "running", "external_run_id": run_id})
    jobs.enqueue(conn, "founder_enrichment", "poll_apify_batch", {
        "run_id": run_id, "actor_id": provider.actor_id,
        "profiles": {request.person_id: request.linkedin_url for request in requests},
    }, idempotency_key=f"poll_apify:{run_id}", delay_seconds=30, priority=15)
    return {"state": "running", "external_run_id": run_id, "profiles": len(urls)}


def finish_apify_batch(conn, provider: ApifyLinkedInProvider, payload: dict, job_id: str) -> dict:
    from . import jobs

    if not provider.status().enabled or provider.actor_id != payload["actor_id"]:
        return {"state": "running", "retry_after_seconds": 3600, "reason": "original Apify actor unavailable"}
    requests = [EnrichmentRequest(pid, "", url) for pid, url in payload["profiles"].items()]
    run_id = payload["run_id"]
    results = provider.poll(run_id, requests)
    if results is None:
        return {"state": "running", "retry_after_seconds": 60}
    _reconcile_apify_run(conn, run_id, results, job_id)
    config = settings.get(conn, "enrichment")
    urls = payload["profiles"]
    applied = []
    for result in results:
        row = conn.execute("SELECT * FROM person_enrichment WHERE person_id=? AND provider='apify'",
                           (result.person_id,)).fetchone()
        if not row or row["state"] != "running" or row["external_run_id"] != run_id:
            continue
        person = entities.get_person(conn, result.person_id)
        if not person or person["status"] != "active" or person["linkedin_url"] != urls[result.person_id]:
            _set_state(conn, result.person_id, provider.name, "manual_review_required",
                       failure_reason="LinkedIn profile changed during enrichment", external_run_id="")
            continue
        outcome = _apply_enrichment_result(conn, provider.name, result, row, config)
        if outcome["state"] in TERMINAL_OK or outcome["state"] == "unchanged":
            applied.append(result.person_id)
        if outcome.get("retry_after_seconds"):
            jobs.enqueue(conn, "founder_enrichment", "enrich_person",
                         {"person_id": result.person_id, "provider": provider.name},
                         coalesce_key=f"enrich:{result.person_id}:apify",
                         delay_seconds=outcome["retry_after_seconds"])
    return {"state": "finished", "person_ids": applied}


def _apply_enrichment_result(conn, provider_name: str, result: EnrichmentResult, row, config: dict) -> dict:
    person_id = result.person_id
    if result.status == "pending":
        _set_state(conn, person_id, provider_name, "running", external_run_id=result.external_run_id)
        return {"state": "running", "retry_after_seconds": 30}
    retries = int(row["retry_count"]) if row else 0
    if result.status == "error":
        retries += 1
        state = "failed" if retries >= int(config["max_retries"]) else "queued"
        _set_state(conn, person_id, provider_name, state, retry_count=retries, failure_reason=result.error[:300],
                   actual_cost_usd=(float(row["actual_cost_usd"]) if row else 0.0) + result.cost_usd,
                   external_run_id="")
        return {"state": state, "error": result.error, "retry_after_seconds": 600 * retries if state == "queued" else 0}
    if result.status == "not_found":
        _set_state(conn, person_id, provider_name, "manual_review_required", external_run_id="",
                   actual_cost_usd=(float(row["actual_cost_usd"]) if row else 0.0) + result.cost_usd,
                   failure_reason="provider returned no profile for this URL")
        return {"state": "manual_review_required"}
    return apply_profile(conn, person_id, provider_name, result.profile or {}, raw=result.raw,
                         cost_usd=result.cost_usd, validated=result.validated,
                         provenance="synthetic" if provider_name == "mock" else f"licensed:{provider_name}")


def apply_profile(conn, person_id: str, provider_name: str, profile: dict[str, Any], *, raw: Any = None,
                  cost_usd: float = 0.0, validated: bool = True, provenance: str = "independent",
                  observed_at: str = "") -> dict[str, Any]:
    """Store a snapshot, update normalised history, diff, and set state."""
    profile = normalize_profile(profile)
    digest = content_hash(profile)
    now = observed_at or utc_now()
    row = conn.execute("SELECT * FROM person_enrichment WHERE person_id=? AND provider=?",
                       (person_id, provider_name)).fetchone()
    last_hash = row["last_content_hash"] if row else ""
    previous = conn.execute(
        "SELECT * FROM person_snapshots WHERE person_id=? AND provider=? "
        "ORDER BY CASE WHEN content_hash=? THEN 0 ELSE 1 END, observed_at DESC LIMIT 1",
        (person_id, provider_name, last_hash),
    ).fetchone()
    # Older runs stored unvalidated snapshots with the same provenance as
    # applied ones. The recorded failure reason also handles those rows.
    previous_unvalidated = previous and (
        previous["provenance"].startswith("unvalidated:")
        or (row and row["failure_reason"].startswith("provider output mapping not validated"))
    )
    count = (int(row["enrichment_count"]) if row else 0) + 1
    first = (row["first_enriched_at"] if row and row["first_enriched_at"] else now)
    interval = refresh_interval_days(conn, person_id)
    next_refresh = (datetime.now(timezone.utc) + timedelta(days=interval)).isoformat().replace("+00:00", "Z")
    completeness = profile_completeness(profile)
    actual = (float(row["actual_cost_usd"]) if row else 0.0) + float(cost_usd)

    if previous and previous["content_hash"] == digest and not previous_unvalidated and validated:
        _set_state(conn, person_id, provider_name,
                   "successfully_enriched" if completeness >= 0.5 else "partially_enriched",
                   last_enriched_at=now, enrichment_count=count, next_refresh_at=next_refresh,
                   actual_cost_usd=actual, failure_reason="", retry_count=0, external_run_id="", last_content_hash=digest)
        return {"state": "unchanged", "snapshot_id": previous["snapshot_id"], "events": []}

    snapshot_id = new_id("psnap")
    conn.execute(
        "INSERT INTO person_snapshots(snapshot_id,person_id,provider,observed_at,content_hash,normalized_json,raw_ref,"
        "provenance,created_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(person_id,provider,content_hash) DO NOTHING",
        (snapshot_id, person_id, provider_name, now, digest, dumps(profile), "",
         provenance if validated else f"unvalidated:{provenance}", utc_now()),
    )
    snapshot = conn.execute(
        "SELECT snapshot_id,provenance FROM person_snapshots WHERE person_id=? AND provider=? AND content_hash=?",
        (person_id, provider_name, digest),
    ).fetchone()
    snapshot_id = snapshot["snapshot_id"]
    if validated and snapshot["provenance"].startswith("unvalidated:"):
        conn.execute("UPDATE person_snapshots SET provenance=? WHERE snapshot_id=?", (provenance, snapshot_id))
    if not validated:
        _set_state(conn, person_id, provider_name, "manual_review_required", last_enriched_at=now,
                   enrichment_count=count, first_enriched_at=first, completeness=completeness,
                   last_content_hash=digest, actual_cost_usd=actual,
                   external_run_id="", failure_reason="provider output mapping not validated; snapshot stored, not applied")
        return {"state": "manual_review_required", "snapshot_id": snapshot_id, "events": []}

    verification = "self_reported"
    fields = {k: profile[k] for k in ("headline", "location", "country") if profile.get(k)}
    if profile.get("summary"):
        fields["biography"] = profile["summary"]
    identifiers = {k: v for k, v in profile["research_ids"].items() if k in {"orcid", "openalex"}}
    if profile.get("linkedin_url"):
        identifiers["linkedin"] = profile["linkedin_url"]
    # Applied to this person_id directly: enrichment already knows who the
    # profile belongs to, so it must not go through name resolution.
    _apply_identifiers(conn, person_id, identifiers, provenance)
    _apply_fields(conn, person_id, fields)
    for position in profile["positions"]:
        _link_profile_founder(conn, person_id, profile["linkedin_url"], position, snapshot_id)
        entities.add_employment(conn, person_id, organization=position["organization"], title=position["title"],
                                start_date=position["start_date"], end_date=position["end_date"],
                                is_current=position["is_current"], description=position["description"],
                                source=provider_name, snapshot_id=snapshot_id, verification=verification)
    # Positions absent from the new snapshot are no longer current.
    current_keys = {(p["organization"].lower(), p["title"].lower()) for p in profile["positions"] if p["is_current"]}
    for emp in conn.execute("SELECT employment_id, organization, title FROM employment_history WHERE person_id=? "
                            "AND is_current=1 AND source=?", (person_id, provider_name)).fetchall():
        if (emp["organization"].lower(), emp["title"].lower()) not in current_keys:
            conn.execute("UPDATE employment_history SET is_current=0, updated_at=? WHERE employment_id=?",
                         (utc_now(), emp["employment_id"]))
    for school in profile["education"]:
        entities.add_education(conn, person_id, source=provider_name, snapshot_id=snapshot_id,
                               verification=verification, **school)
    for pub in profile["publications"]:
        entities.add_publication(conn, person_id, source=provider_name, **pub)
    for kind, items in (("patent", profile["patents"]), ("honor", profile["honors"])):
        for item in items:
            sub_kind = item.get("kind") or kind
            conn.execute(
                "INSERT INTO achievements(achievement_id,person_id,kind,title,issuer,year,url,source,verification,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(achievement_id) DO NOTHING",
                (stable_id("ach", person_id, sub_kind, item["title"].lower()), person_id, sub_kind, item["title"],
                 item.get("issuer", ""), item.get("year", ""), item.get("url", ""), provider_name, verification, utc_now()),
            )
    prior_applied = previous if not previous_unvalidated else None
    events = detect_career_events(conn, person_id, loads(prior_applied["normalized_json"], {}) if prior_applied else None,
                                  profile, from_snapshot=prior_applied["snapshot_id"] if prior_applied else "",
                                  to_snapshot=snapshot_id)
    state = "successfully_enriched" if completeness >= 0.5 else "partially_enriched"
    _set_state(conn, person_id, provider_name, state, last_enriched_at=now, first_enriched_at=first,
               enrichment_count=count, completeness=completeness, next_refresh_at=next_refresh,
               last_content_hash=digest, actual_cost_usd=actual, failure_reason="", retry_count=0, external_run_id="")
    entities.refresh_person_completeness(conn, person_id)
    # Marks the person dirty for the incremental scoring sweep.
    conn.execute("UPDATE people SET updated_at=? WHERE person_id=?", (utc_now(), person_id))
    return {"state": state, "snapshot_id": snapshot_id, "events": events}


def _link_profile_founder(conn, person_id, profile_url, position, snapshot_id):
    company_url = position.get("organization_linkedin_url")
    title = position["title"]
    if not (profile_url and company_url and position["is_current"] and _is_founder_title(title)):
        return
    company = conn.execute(
        "SELECT c.company_id FROM company_identifiers i JOIN companies c ON c.company_id=i.company_id "
        "WHERE i.scheme='linkedin_company' AND i.value=? AND c.status='active'",
        (company_url,),
    ).fetchone()
    if company:
        role = "co_founder" if re.search(r"\bco[\s-]?founder\b", title, re.I) else "founder"
        entities.link_person_company(
            conn, company_id=company["company_id"], person_id=person_id, relationship_type=role, title=title,
            source_url=profile_url, start_date=position["start_date"], confidence=0.75, verification="self_reported",
            evidence=[{"snapshot_id": snapshot_id, "source_url": profile_url, "company_profile": company_url}],
        )


def _apply_identifiers(conn, person_id: str, identifiers: dict[str, str], source: str) -> None:
    for scheme, value in identifiers.items():
        canonical = entities.canonical_identifier(scheme, value)
        if not canonical:
            continue
        owner = conn.execute("SELECT person_id FROM person_identifiers WHERE scheme=? AND value=?",
                             (scheme, canonical)).fetchone()
        if owner and owner["person_id"] != person_id:
            # Conflicting evidence: the identifier belongs to someone else.
            # Never silently re-point it; record for review.
            entities.audit(conn, "identifier_conflict", entity_type="person", entity_id=person_id,
                           after={"scheme": scheme, "value": canonical, "owner": owner["person_id"]})
            continue
        conn.execute(
            "INSERT INTO person_identifiers(scheme,value,person_id,verified,source,created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(scheme,value) DO NOTHING", (scheme, canonical, person_id, 0, source, utc_now()),
        )


def _apply_fields(conn, person_id: str, fields: dict[str, Any]) -> None:
    allowed = {"headline", "location", "country", "biography"}
    sets = [(k, str(v)[:4000]) for k, v in fields.items() if k in allowed and v]
    if not sets:
        return
    conn.execute(f"UPDATE people SET {', '.join(f'{k}=?' for k, _ in sets)}, updated_at=? WHERE person_id=?",
                 (*[v for _, v in sets], utc_now(), person_id))


# ----------------------------------------------------------- career events

FOUNDER_TITLE = re.compile(r"\bco[\s\-]?founder\b|\bfounder\b|\bfounding (?:partner|member)\b", re.I)
NON_FOUNDER_TITLE = re.compile(r"\b(?:former|aspiring|ex)[\s-]+(?:co[\s-]?)?founder\b|\bfounder[- ]in[- ]residence\b", re.I)
STEALTH = re.compile(r"^\s*stealth\s*$|\b(?:stealth (?:startup|company|venture|mode)|building in stealth)\b", re.I)
CEO_CTO = re.compile(r"\bceo\b|\bcto\b|\bchief (?:executive|technology) officer\b", re.I)
RESEARCH = re.compile(r"\bresearch(?:er)?\b|\bscientist\b|\bphd\b|\bpostdoc\b|\blab\b|\bprofessor\b", re.I)
RECENT_LOOKBACK_DAYS = 730


def _is_founder_title(title: str) -> bool:
    return bool(FOUNDER_TITLE.search(title)) and not NON_FOUNDER_TITLE.search(title)


def _position_key(position: dict[str, Any]) -> str:
    return f"{position.get('organization', '').lower()}|{position.get('title', '').lower()}"


def detect_career_events(conn, person_id: str, previous: dict[str, Any] | None, current: dict[str, Any], *,
                         from_snapshot: str = "", to_snapshot: str = "") -> list[dict[str, Any]]:
    """Diff two snapshots into dated career events (idempotent by dedupe key).

    On a first snapshot there is nothing to diff, so recent dated positions
    in the profile itself (started within two years) are emitted instead.
    """
    events: list[dict[str, Any]] = []
    now = utc_now()

    def emit(event_type: str, event_at: str, detail: dict[str, Any], key_suffix: str) -> None:
        dedupe = f"{person_id}:{event_type}:{key_suffix}"
        cursor = conn.execute(
            "INSERT INTO career_events(event_id,person_id,event_type,event_at,detected_at,from_snapshot_id,"
            "to_snapshot_id,detail_json,dedupe_key) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(dedupe_key) DO NOTHING",
            (stable_id("cev", dedupe), person_id, event_type, event_at or "", now, from_snapshot, to_snapshot,
             dumps(detail), dedupe),
        )
        if cursor.rowcount == 1:
            events.append({"event_type": event_type, "event_at": event_at, "detail": detail})

    old_positions = {_position_key(p): p for p in (previous or {}).get("positions", [])}
    new_positions = {_position_key(p): p for p in current.get("positions", [])}
    old_current = {k for k, p in old_positions.items() if p.get("is_current")}
    new_current = {k for k, p in new_positions.items() if p.get("is_current")}

    if previous is None:
        candidates = [p for p in current.get("positions", []) if p.get("is_current")]
        for position in candidates:
            started = position.get("start_date", "")
            age = age_days(started)
            if age is None or age > RECENT_LOOKBACK_DAYS:
                continue
            _classify_new_position(emit, position, started)
        for position in current.get("positions", []):
            ended = position.get("end_date", "")
            age = age_days(ended)
            if not position.get("is_current") and age is not None and age <= RECENT_LOOKBACK_DAYS:
                emit("left_employer", ended, {"organization": position["organization"], "title": position["title"]},
                     f"{position['organization'].lower()}|{ended}")
        return events

    for key in sorted(new_current - old_current):
        position = new_positions[key]
        _classify_new_position(emit, position, position.get("start_date", ""))
    for key in sorted(old_current - new_current):
        position = new_positions.get(key) or old_positions[key]
        ended = position.get("end_date", "") if key in new_positions else ""
        emit("left_employer", ended, {"organization": position["organization"], "title": position["title"],
                                      "end_date_known": bool(ended)}, f"{position['organization'].lower()}|{ended or to_snapshot}")
    if (previous.get("headline") or "") != (current.get("headline") or "") and current.get("headline"):
        was_founder = _is_founder_title(previous.get("headline") or "")
        is_founder = _is_founder_title(current["headline"])
        emit("headline_changed", "", {"from": previous.get("headline", ""), "to": current["headline"]},
             content_hash(current["headline"])[:12])
        if is_founder and not was_founder:
            emit("became_founder", "", {"evidence": current["headline"], "via": "headline"},
                 f"headline|{content_hash(current['headline'])[:12]}")
        if STEALTH.search(current["headline"]) and not STEALTH.search(previous.get("headline") or ""):
            emit("entered_stealth", "", {"evidence": current["headline"]}, f"headline|{content_hash(current['headline'])[:12]}")
    old_ids = set((previous.get("research_ids") or {}).items())
    for scheme, value in sorted(set((current.get("research_ids") or {}).items()) - old_ids):
        emit("new_research_identifier", "", {"scheme": scheme, "value": value}, f"{scheme}|{value}")
    old_pubs = {p.get("title", "").lower() for p in previous.get("publications", [])}
    for pub in current.get("publications", []):
        if pub.get("title", "").lower() not in old_pubs:
            emit("published_work", pub.get("year", ""), {"title": pub["title"], "venue": pub.get("venue", "")},
                 content_hash(pub["title"].lower())[:12])
    return events


def _classify_new_position(emit, position: dict[str, Any], started: str) -> None:
    detail = {"organization": position["organization"], "title": position["title"], "start_date": started}
    suffix = f"{position['organization'].lower()}|{started}"
    if _is_founder_title(position.get("title", "")):
        emit("founded_company", started, detail, suffix)
        emit("became_founder", started, detail, suffix)
    if STEALTH.search(position.get("organization", "")) or STEALTH.search(position.get("title", "")):
        emit("entered_stealth", started, detail, suffix)
    if CEO_CTO.search(position.get("title", "")):
        emit("became_ceo_or_cto", started, detail, suffix)
    if RESEARCH.search(position.get("title", "")) or RESEARCH.search(position.get("organization", "")):
        emit("new_research_affiliation", started, detail, suffix)
    emit("joined_organization", started, detail, suffix)


def mark_stale(conn) -> int:
    config = settings.get(conn, "enrichment")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(config["stale_after_days"]))).isoformat()
    cursor = conn.execute(
        "UPDATE person_enrichment SET state='stale', updated_at=? WHERE state IN ('successfully_enriched',"
        "'partially_enriched') AND last_enriched_at<>'' AND last_enriched_at<?", (utc_now(), cutoff),
    )
    return int(cursor.rowcount or 0)


def scheduled_refresh_limit(provider: PersonEnrichmentProvider, limit: int) -> int:
    if isinstance(provider, ApifyLinkedInProvider):
        ceiling = int(os.getenv("APIFY_SCHEDULED_REFRESH_LIMIT", "10"))
        return max(0, min(ceiling, provider.daily_limit, limit))
    return max(0, limit)


def watched_research_baselines(conn, *, provider: str, limit: int) -> list[str]:
    """Watch collection members with an explicit research source and no paid attempt yet."""
    rows = conn.execute(
        "SELECT p.person_id, MAX(ci.added_at) AS watched_at FROM collection_items ci "
        "JOIN people p ON ci.entity_type='person' AND ci.entity_id=p.person_id "
        "WHERE p.status='active' AND p.linkedin_url<>'' "
        "AND EXISTS (SELECT 1 FROM discovery_observations o WHERE o.entity_type='person' AND o.entity_id=p.person_id "
        "AND o.status='processed' AND o.event_type IN ('academic_lab_member','research_publication')) "
        "AND NOT EXISTS (SELECT 1 FROM person_enrichment pe WHERE pe.person_id=p.person_id AND pe.provider=? "
        "AND pe.state NOT IN ('not_requested','provider_disabled')) "
        "GROUP BY p.person_id ORDER BY watched_at DESC, p.person_id LIMIT ?",
        (provider, int(limit)),
    ).fetchall()
    return [row["person_id"] for row in rows]


def due_for_refresh(conn, *, provider: str, limit: int = 100) -> list[str]:
    rows = conn.execute(
        "SELECT p.person_id FROM person_enrichment pe JOIN people p ON p.person_id=pe.person_id "
        "WHERE pe.provider=? AND p.status='active' AND p.linkedin_url<>'' "
        "AND pe.state IN ('successfully_enriched','partially_enriched','stale') AND pe.next_refresh_at<>'' "
        # Re-buying a profile is only worth it for someone the team is tracking.
        f"AND pe.next_refresh_at<=? AND ({_INVESTOR_INTEREST}) "
        "ORDER BY pe.next_refresh_at, p.person_id LIMIT ?", (provider, utc_now(), int(limit)),
    ).fetchall()
    return [r["person_id"] for r in rows]


def provider_statuses() -> list[dict[str, Any]]:
    result = []
    active = active_provider()
    apify = ApifyLinkedInProvider()
    # Apify is an optional paid add-on; list it only when it is selected or partly configured.
    listed = [apify] if active.name == apify.name or apify.token or apify.enabled_flag else []
    for provider in (*listed, MockEnrichmentProvider(), DisabledProvider()):
        status = provider.status()
        result.append({"name": status.name, "enabled": status.enabled, "reason": status.reason, **status.details})
    for item in result:
        item["active"] = item["name"] == active.name
    return result
