"""Opt-in, budgeted Crunchbase v4 funding history for known companies."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from ..discovery import Observation, env_ready, register_provider
from ..enrichment import record_usage
from ..normalize import normalize_domain, normalize_host
from ..util import age_days, as_bool, content_hash, dumps, loads

API = "https://api.crunchbase.com/v4/data"
MAX_BODY = 1_000_000
MAX_DAILY_COMPANIES = 5


def daily_company_limit():
    return min(MAX_DAILY_COMPANIES, max(0, int(os.getenv("INTEL_CRUNCHBASE_DAILY_COMPANY_LIMIT", "5"))))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _identifier(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        return ""


def _usd(money):
    if not isinstance(money, dict):
        return None
    raw = money.get("value_usd")
    if raw is None and money.get("currency") == "USD":
        raw = money.get("value")
    try:
        amount = Decimal(str(raw))
        return int(amount) if amount.is_finite() and 0 <= amount <= 9_000_000_000_000_000_000 else None
    except (InvalidOperation, ValueError):
        return None


def _clean_stage(value):
    value = str(value or "").lower()
    return value if re.fullmatch(r"[a-z][a-z_]{0,40}", value) else ""


class CrunchbaseProvider:
    name = "crunchbase"
    description = "Licensed Crunchbase funding rounds for an approved shortlist of existing company domains."
    required_env = ("CRUNCHBASE_API_KEY",)
    interval_hours = 24
    batch_limit = MAX_DAILY_COMPANIES
    daily_budget = True

    def __init__(self, opener=None):
        self.opener = opener or build_opener(_NoRedirect()).open
        self.conn = None

    @property
    def domains(self):
        return list(dict.fromkeys(
            domain for part in os.getenv("INTEL_CRUNCHBASE_DOMAINS", "").replace(",", ";").split(";")
            if (domain := normalize_domain(part.strip()))
        ))[:100]

    def available(self):
        ok, reason = env_ready(self.required_env)
        if not ok:
            return ok, reason
        if not as_bool(os.getenv("INTEL_CRUNCHBASE_ENABLED", "false")):
            return False, "Set INTEL_CRUNCHBASE_ENABLED after confirming funding data access"
        if not daily_company_limit():
            return False, "Crunchbase daily company limit is zero"
        return (True, "") if self.domains else (False, "Set INTEL_CRUNCHBASE_DOMAINS to an approved shortlist")

    def bind(self, conn):
        self.conn = conn

    def _request(self, path, domain, operation, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(API + path, data=data, headers={
            "X-cb-user-key": os.getenv("CRUNCHBASE_API_KEY", "").strip(),
            "Accept": "application/json", "Content-Type": "application/json",
        })
        # Persist attempted usage before I/O, including failures with unknown
        # billing. Discovery commits the daily reservation before fetch.
        record_usage(self.conn, self.name, operation, detail={
            "cost_state": "unknown", "targets": [content_hash(domain)[:24]],
        })
        self.conn.commit()
        try:
            with self.opener(request, timeout=12) as response:
                payload = response.read(MAX_BODY + 1)
        except HTTPError as exc:
            if exc.code == 404:
                return {}
            raise RuntimeError(f"Crunchbase returned HTTP {exc.code}; check key access or provider limits") from None
        except (URLError, OSError):
            raise RuntimeError("Crunchbase request failed") from None
        if len(payload) > MAX_BODY:
            raise RuntimeError("Crunchbase response exceeded the size limit")
        try:
            result = json.loads(payload)
        except (ValueError, UnicodeError):
            raise RuntimeError("Crunchbase returned invalid JSON") from None
        if not isinstance(result, dict):
            raise RuntimeError("Crunchbase returned an unexpected response")
        return result

    def _match(self, domain):
        result = self._request("/searches/organizations", domain, "organization_search", {
            "field_ids": ["identifier", "website_url"],
            "query": [{"field_id": "website_url", "operator_id": "domain_eq", "type": "predicate", "values": [domain]}],
            "limit": 3,
        })
        matches = result.get("entities") or []
        if len(matches) != 1 or int(result.get("count", len(matches))) != 1:
            return ""
        item = matches[0]
        properties = item.get("properties") or {}
        if normalize_host(properties.get("website_url") or "") != domain:
            return ""
        return _identifier(item.get("uuid") or (properties.get("identifier") or {}).get("uuid"))

    def fetch(self, watermark, limit):
        if self.conn is None or not self.available()[0]:
            return [], watermark
        cfg = self.domains
        state = loads(watermark, {}) if watermark.startswith("{") else {}
        cursor = int(state.get("cursor", 0)) % len(cfg)
        keys = {domain: content_hash(domain)[:20] for domain in cfg}
        checked = {key: value for key, value in (state.get("checked") or {}).items() if key in keys.values()}
        today = datetime.now(timezone.utc).date().isoformat()
        taken = 0
        observations = []
        for step in range(len(cfg)):
            index = (cursor + step) % len(cfg)
            domain = cfg[index]
            age = age_days(checked.get(keys[domain]))
            if age is not None and age < 30:
                continue
            company = self.conn.execute("SELECT company_id FROM companies WHERE status='active' AND primary_domain=?",
                                        (domain,)).fetchone()
            if not company:
                continue
            observations.extend(self._history(domain, company["company_id"]))
            checked[keys[domain]] = today
            taken += 1
            if taken >= min(max(1, limit), daily_company_limit()):
                cursor = (index + 1) % len(cfg)
                break
        return observations, dumps({"cursor": cursor, "checked": checked})

    def _history(self, domain, company_id):
        known = self.conn.execute(
            "SELECT value FROM company_identifiers WHERE company_id=? AND scheme='crunchbase' LIMIT 2", (company_id,),
        ).fetchall()
        if len(known) > 1:
            return []
        org_id = _identifier(known[0]["value"]) if known else self._match(domain)
        if not org_id:
            return []
        owner = self.conn.execute("SELECT company_id FROM company_identifiers WHERE scheme='crunchbase' AND value=?",
                                  (org_id,)).fetchone()
        if owner and owner["company_id"] != company_id:
            return []
        params = urlencode({"field_ids": "identifier,website,funding_total,last_equity_funding_type",
                            "card_ids": "raised_funding_rounds"})
        entity = self._request(f"/entities/organizations/{org_id}?{params}", domain, "funding_lookup")
        fields = entity.get("properties") or {}
        ident = fields.get("identifier") or {}
        site = fields.get("website")
        site = site.get("value") if isinstance(site, dict) else site
        if _identifier(ident.get("uuid")) != org_id or normalize_host(site or fields.get("website_url") or "") != domain:
            return []
        source_url = "https://www.crunchbase.com/organization/" + quote(ident.get("permalink") or org_id, safe="")
        total = _usd(fields.get("funding_total"))
        last_equity = _clean_stage(fields.get("last_equity_funding_type"))
        stage = last_equity if last_equity in {"pre_seed", "seed", "angel"} or re.fullmatch(r"series_[a-z]", last_equity) else ""
        rollup = {"total_raised_usd": total, "funding_stage": stage}
        observations = [Observation(
            provider=self.name, external_id=f"org:{org_id}:{content_hash(rollup)[:16]}", domain=domain,
            original_url=source_url, create_company=False, event_type="funding_profile", confidence=0.9,
            company_identifiers={"crunchbase": org_id}, company_fields={"facts": {"crunchbase_funding": rollup}},
            payload=rollup, provenance="licensed:crunchbase",
        )]
        for record in ((entity.get("cards") or {}).get("raised_funding_rounds") or [])[:100]:
            if not isinstance(record, dict):
                continue
            identifier = record.get("identifier") or {}
            round_id = _identifier(identifier.get("uuid"))
            if not round_id:
                continue
            announced = str(record.get("announced_on") or "")
            try:
                announced = datetime.strptime(announced, "%Y-%m-%d").date().isoformat()
            except ValueError:
                announced = ""
            funding = {
                "external_id": round_id, "amount_usd": _usd(record.get("money_raised")),
                "round_type": _clean_stage(record.get("investment_type")) or "undisclosed", "announced_on": announced,
                "investors": [str(i["value"])[:160] for i in (record.get("investor_identifiers") or [])[:20]
                              if isinstance(i, dict) and i.get("value")],
            }
            observations.append(Observation(
                provider=self.name, external_id=f"round:{round_id}:{content_hash(funding)[:16]}", domain=domain,
                original_url=source_url, create_company=False, event_type="funding_disclosed", event_at=announced,
                confidence=0.9, funding=funding, provenance="licensed:crunchbase",
                payload={"round_type": funding["round_type"], "amount_usd": funding["amount_usd"]},
            ))
        return observations


register_provider(CrunchbaseProvider.name, CrunchbaseProvider)
