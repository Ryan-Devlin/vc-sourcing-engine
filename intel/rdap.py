"""RDAP registration dates for the companies the intel store tracks.

Efficiency rules:
- Only primary domains of active companies are looked up (thousands), never
  the CertStream or zone-file firehose (millions).
- The zone worker's existing RDAP cache is checked first; a domain it already
  looked up costs nothing.
- One successful lookup per domain. A registration date does not change, so
  the domain is re-checked only after its expiry date (to catch a drop and
  re-registration), never on a timer.
- Per-registry throttling (``INTEL_RDAP_MIN_INTERVAL_SECONDS``) and a daily
  cap (``INTEL_RDAP_DAILY_LIMIT``).
- Only structured fields are stored (registration date as a domain event,
  registrar, expiry). The RDAP JSON itself is discarded.

Server discovery uses IANA's RDAP bootstrap registry
(https://data.iana.org/rdap/dns.json), cached for a week, so every TLD with an
RDAP service is covered (.ai, .io, .dev, …), not only .com/.app.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from . import entities
from .enrichment import record_usage
from .util import as_bool, dumps, loads, parse_time, utc_now

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT / "zone-universe" / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "zone-universe" / "src"))

BOOTSTRAP_URL = "https://data.iana.org/rdap/dns.json"
BOOTSTRAP_MAX_AGE = timedelta(days=7)
USER_AGENT = "SourcingIntelligence-RDAP/1.0 (low-volume registration-date lookups)"
_LAST_REQUEST: dict[str, float] = {}
_THROTTLE = threading.Lock()


def enabled() -> bool:
    return as_bool(os.getenv("INTEL_RDAP_ENABLED", "true"))


def daily_limit() -> int:
    return max(0, int(os.getenv("INTEL_RDAP_DAILY_LIMIT", "300")))


def _later(**delta: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).isoformat().replace("+00:00", "Z")


def _fallback_services() -> dict[str, str]:
    try:
        from zone_universe.rdap import RDAP_BASES

        return dict(RDAP_BASES)
    except Exception:
        return {}


def parse_bootstrap(payload: dict[str, Any]) -> dict[str, str]:
    services: dict[str, str] = {}
    for entry in payload.get("services", []):
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        tlds, urls = entry[0], entry[1]
        https = [u for u in urls if isinstance(u, str) and u.startswith("https://")]
        if not https:
            continue
        for tld in tlds:
            services[str(tld).lower()] = https[0] if https[0].endswith("/") else https[0] + "/"
    return services


def bootstrap(conn, *, opener: Callable = urllib.request.urlopen, force: bool = False) -> dict[str, str]:
    """TLD → RDAP base URL, from IANA, cached in provider_state('rdap')."""
    row = conn.execute("SELECT config_json FROM provider_state WHERE provider='rdap'").fetchone()
    cached = loads(row["config_json"], {}) if row else {}
    fetched = parse_time(cached.get("fetched_at"))
    if not force and cached.get("services") and fetched and datetime.now(timezone.utc) - fetched < BOOTSTRAP_MAX_AGE:
        return cached["services"]
    services: dict[str, str] = {}
    try:
        request = urllib.request.Request(BOOTSTRAP_URL, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with opener(request, timeout=15) as response:
            services = parse_bootstrap(json.loads(response.read().decode("utf-8")))
    except (urllib.error.URLError, OSError, ValueError):
        services = {}
    if not services:
        # Keep a stale list rather than losing coverage; else the zone
        # worker's known registries.
        return cached.get("services") or _fallback_services()
    conn.execute(
        "INSERT INTO provider_state(provider,watermark,enabled,config_json,updated_at) VALUES ('rdap','',1,?,?) "
        "ON CONFLICT(provider) DO UPDATE SET config_json=excluded.config_json, updated_at=excluded.updated_at",
        (dumps({"services": services, "fetched_at": utc_now(), "source": BOOTSTRAP_URL}), utc_now()),
    )
    return services


def _throttle(host: str) -> None:
    interval = max(0.0, float(os.getenv("INTEL_RDAP_MIN_INTERVAL_SECONDS", "1.5")))
    with _THROTTLE:
        wait = interval - (time.monotonic() - _LAST_REQUEST.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        _LAST_REQUEST[host] = time.monotonic()


def lookup(domain: str, base: str, *, opener: Callable = urllib.request.urlopen):
    """One RDAP query. Returns zone_universe.rdap.RegistrationRecord."""
    from zone_universe.rdap import RegistrationRecord, parse_rdap

    url = f"{base}domain/{domain}"
    _throttle(urlsplit(base).hostname or base)
    request = urllib.request.Request(url, headers={"Accept": "application/rdap+json, application/json",
                                                   "User-Agent": USER_AGENT})
    tld = domain.rsplit(".", 1)[-1]
    try:
        with opener(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return parse_rdap(domain, payload, source_url=url, checked_at=utc_now())
    except urllib.error.HTTPError as exc:
        status = "not_found" if exc.code == 404 else "rate_limited" if exc.code == 429 else "error"
        return RegistrationRecord(domain=domain, tld=tld, lookup_status=status, lookup_error=f"HTTP {exc.code}",
                                  rdap_url=url, checked_at=utc_now())
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return RegistrationRecord(domain=domain, tld=tld, lookup_status="error", lookup_error=str(exc)[:200],
                                  rdap_url=url, checked_at=utc_now())


def _apply(conn, domain: str, *, registered: str, registrar: str, expires: str, source: str) -> None:
    entities.record_domain_event(conn, domain, "domain_registered", registered, source_provider=source,
                                 evidence={"registrar": registrar[:120]} if registrar else None)
    # Re-check only once the registration could have lapsed.
    recheck = expires if expires and parse_time(expires) else ""
    conn.execute(
        "UPDATE domains SET rdap_status='ok', registrar=?, expires_at=?, rdap_next_at=?, updated_at=? WHERE domain=?",
        (registrar[:120], expires, recheck, utc_now(), domain),
    )


def candidates(conn, limit: int) -> list[str]:
    now = utc_now()
    rows = conn.execute(
        "SELECT d.domain FROM domains d JOIN companies c ON c.company_id=d.company_id AND c.status='active' "
        "WHERE d.domain=c.primary_domain AND (d.registered_at='' OR (d.rdap_next_at<>'' AND d.rdap_next_at<=?)) "
        "AND (d.rdap_next_at='' OR d.rdap_next_at<=?) "
        "ORDER BY c.created_at DESC LIMIT ?", (now, now, int(limit)),
    ).fetchall()
    return [r["domain"] for r in rows]


def used_today(conn) -> int:
    day_start = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00")
    return int(conn.execute(
        "SELECT COALESCE(SUM(units),0) AS n FROM provider_usage WHERE provider='rdap' AND occurred_at>=?", (day_start,)
    ).fetchone()["n"])


def run_batch(conn, *, limit: int = 40, opener: Callable = urllib.request.urlopen) -> dict[str, Any]:
    if not enabled():
        return {"status": "disabled"}
    remaining = daily_limit() - used_today(conn)
    if remaining <= 0:
        return {"status": "daily_limit_reached", "limit": daily_limit()}
    domains = candidates(conn, min(limit, remaining) * 2)
    if not domains:
        return {"status": "nothing_to_do"}
    totals = {"from_zone_cache": 0, "looked_up": 0, "registered": 0, "not_found": 0, "unsupported": 0, "errors": 0}

    # 1. Free: what the zone worker already resolved.
    from .providers.legacy import rdap_observations

    cached = {o.domain: o for o in rdap_observations(domains)}
    for domain, obs in cached.items():
        _apply(conn, domain, registered=obs.event_at, registrar=str(obs.payload.get("registrar", "")),
               expires="", source="rdap")
        totals["from_zone_cache"] += 1
    services = bootstrap(conn, opener=opener)
    blocked_hosts: set[str] = set()
    for domain in [d for d in domains if d not in cached][: max(0, remaining)]:
        tld = domain.rsplit(".", 1)[-1]
        base = services.get(tld)
        if not base:
            conn.execute("UPDATE domains SET rdap_status='unsupported', rdap_next_at=? WHERE domain=?",
                         (_later(days=30), domain))
            totals["unsupported"] += 1
            continue
        host = urlsplit(base).hostname or base
        if host in blocked_hosts:
            continue
        record = lookup(domain, base, opener=opener)
        record_usage(conn, "rdap", "lookup", units=1, detail={"domain": domain, "status": record.lookup_status})
        totals["looked_up"] += 1
        if record.lookup_status == "ok" and record.registration_at:
            _apply(conn, domain, registered=record.registration_at, registrar=record.registrar,
                   expires=record.expiration_at, source="rdap")
            totals["registered"] += 1
        elif record.lookup_status == "not_found":
            conn.execute("UPDATE domains SET rdap_status='not_found', rdap_next_at=? WHERE domain=?",
                         (_later(days=90), domain))
            totals["not_found"] += 1
        else:
            if record.lookup_status == "rate_limited":
                blocked_hosts.add(host)
            row = conn.execute("SELECT rdap_attempts FROM domains WHERE domain=?", (domain,)).fetchone()
            attempts = int(row["rdap_attempts"] if row else 0) + 1
            status = "failed" if attempts >= 5 else "retry"
            conn.execute("UPDATE domains SET rdap_status=?, rdap_attempts=?, rdap_next_at=? WHERE domain=?",
                         (status, attempts, _later(hours=6 * attempts) if status == "retry" else _later(days=30), domain))
            totals["errors"] += 1
    conn.commit()
    return {"status": "ok", **totals}
