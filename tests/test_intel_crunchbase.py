"""Synthetic fixtures for the credentialed Crunchbase funding pull."""

import io
import json
from urllib.error import URLError

import pytest

from intel import discovery, entities, mandates, queries
from intel.providers import crunchbase

DOMAIN = "funded-synthetic.ai"
ORG = "11111111-1111-4111-8111-111111111111"
ROUND = "22222222-2222-4222-8222-222222222222"


def test_crunchbase_limits_pulls_reuses_uuid_and_updates_a_round_in_place(intel_conn, monkeypatch):
    monkeypatch.setenv("CRUNCHBASE_API_KEY", "synthetic-key")
    monkeypatch.setenv("INTEL_CRUNCHBASE_DOMAINS", f"unknown-synthetic.ai,{DOMAIN}")
    monkeypatch.delenv("INTEL_CRUNCHBASE_ENABLED", raising=False)
    calls = []
    round_amount = 800_000

    def opener(request, timeout):
        calls.append(request)
        if request.get_method() == "POST":
            predicate = json.loads(request.data)["query"][0]
            assert predicate["operator_id"] == "domain_eq" and predicate["values"] == [DOMAIN]
            result = {"count": 1, "entities": [{"uuid": ORG, "properties": {"website_url": f"https://www.{DOMAIN}"}}]}
        else:
            result = {
                "properties": {"identifier": {"uuid": ORG, "permalink": "synthetic"},
                               "website": {"value": f"https://{DOMAIN}"}, "last_equity_funding_type": "seed",
                               "funding_total": {"currency": "EUR", "value": 700_000, "value_usd": round_amount}},
                "cards": {"raised_funding_rounds": [
                    {"identifier": {"uuid": ROUND}, "announced_on": "2026-08-03", "investment_type": "seed",
                     "money_raised": {"currency": "USD", "value": round_amount},
                     "investor_identifiers": [{"value": "Synthetic Capital"}]}
                ]},
            }
        return io.BytesIO(json.dumps(result).encode())

    provider = crunchbase.CrunchbaseProvider(opener)
    monkeypatch.setitem(discovery._REGISTRY, "crunchbase", lambda: provider)
    cid = entities.upsert_company(intel_conn, domain=DOMAIN)[0]
    assert discovery.run_provider(intel_conn, "crunchbase")["status"] == "unavailable"
    assert calls == []
    monkeypatch.setenv("INTEL_CRUNCHBASE_ENABLED", "true")
    first = discovery.run_provider(intel_conn, "crunchbase")
    assert first["status"] == "succeeded" and first["created"] == 2
    assert len(calls) == 2 and DOMAIN not in first["watermark"]
    assert all(dict((k.lower(), v) for k, v in req.header_items())["x-cb-user-key"] == "synthetic-key"
               and "synthetic-key" not in req.full_url for req in calls)
    assert discovery.run_provider(intel_conn, "crunchbase")["status"] == "cooldown"
    assert provider.fetch(first["watermark"], 10)[0] == []

    # Model a provider correction after the refresh interval.
    round_amount = 900_000
    corrected, _ = provider.fetch("", 1)
    discovery.ingest_observations(intel_conn, corrected)
    assert [request.get_method() for request in calls] == ["POST", "GET", "GET"]
    profile = queries.company_detail(intel_conn, cid)
    [round_] = profile["funding"]
    assert round_["amount_usd"] == 900_000 and round_["source"] == "crunchbase"
    assert profile["total_raised_usd"] == 900_000 and profile["funding_stage"] == "seed"
    assert mandates.company_facts(intel_conn, cid)["company.has_institutional_funding"] is None


def test_crunchbase_ambiguous_domain_never_requests_funding_history(monkeypatch):
    requests = []
    provider = crunchbase.CrunchbaseProvider()

    def fetch(path, domain, operation, body=None):
        requests.append(path)
        return {"count": 2, "entities": [{"uuid": ORG, "properties": {"website_url": DOMAIN}}]}

    monkeypatch.setattr(provider, "_request", fetch)
    assert provider._match(DOMAIN) == ""
    assert requests == ["/searches/organizations"]


def test_crunchbase_retains_failed_request_usage_and_does_not_retry_the_daily_run(intel_conn, monkeypatch):
    monkeypatch.setenv("CRUNCHBASE_API_KEY", "synthetic-key")
    monkeypatch.setenv("INTEL_CRUNCHBASE_ENABLED", "true")
    monkeypatch.setenv("INTEL_CRUNCHBASE_DOMAINS", DOMAIN)
    entities.upsert_company(intel_conn, domain=DOMAIN)

    def unavailable(request, timeout):
        raise URLError("synthetic timeout")

    provider = crunchbase.CrunchbaseProvider(unavailable)
    monkeypatch.setitem(discovery._REGISTRY, "crunchbase", lambda: provider)
    with pytest.raises(RuntimeError, match="Crunchbase request failed"):
        discovery.run_provider(intel_conn, "crunchbase")
    assert discovery.run_provider(intel_conn, "crunchbase")["status"] == "cooldown"
    [usage] = intel_conn.execute("SELECT * FROM provider_usage WHERE provider='crunchbase'").fetchall()
    assert usage["operation"] == "organization_search"
    detail = json.loads(usage["detail_json"])
    assert detail["cost_state"] == "unknown" and len(detail["targets"]) == 1
    assert DOMAIN not in usage["detail_json"]
