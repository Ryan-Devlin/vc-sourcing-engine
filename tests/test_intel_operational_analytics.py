"""Ranking and analytics regressions for the sourcing operation."""

from intel import analytics, discovery, enrichment, evaluations, llm, mandates, queries, website, workspaces


class CountedConnection:
    def __init__(self, conn):
        self.conn = conn
        self.statements = 0

    def execute(self, *args):
        self.statements += 1
        return self.conn.execute(*args)


def test_page_hydration_and_crawl_selection_use_constant_round_trips(intel_conn):
    for index in range(50):
        discovery.ingest_observations(intel_conn, [
            discovery.Observation(provider="test_roster", external_id=str(index), domain=f"test-{index}-synthetic.ai",
                                  people=[discovery.PersonRef(full_name=f"Founder {index}", relationship_type="founder")]),
        ])
    conn = CountedConnection(intel_conn)
    companies = queries.rank_companies(conn, workspace_id="test", limit=50)["rows"]
    assert len(companies) == 50 and companies[0]["discovery_sources"] == ["test_roster"]
    assert conn.statements <= 4
    conn.statements = 0
    founders = queries.rank_people(conn, workspace_id="test", limit=50)["rows"]
    assert len(founders) == 50 and founders[0]["company"]["relationship_type"] == "founder"
    # Constant, not per row. Latest activity is one indexed lookup for the
    # page rather than an aggregate over every founder's signals.
    assert conn.statements <= 10
    conn.statements = 0
    selected = website.select_crawl_candidates(conn, limit=25)
    assert conn.statements == 2
    assert all(candidate["components"]["founder_gap"] == 0.3 for candidate in selected)


def test_source_cohort_tracks_current_workspace_thesis_and_deduplicates_companies(intel_conn):
    first = workspaces.create_workspace(intel_conn, slug="first", name="First")
    other = workspaces.create_workspace(intel_conn, slug="other", name="Other")
    ws = first["workspace_id"]
    owner = workspaces.add_member(intel_conn, ws, handle="investor", role="owner", passcode="synth-pass", actor="test")
    observations = [
        discovery.Observation(provider=provider, external_id=key, domain="atlas-synthetic.ai", event_type=kind,
                              company_fields={"hq_country": "US"}, create_company=provider != "crunchbase")
        for provider, key, kind in [
            ("university_venture_pages", "one", "roster_listing"),
            ("university_venture_pages", "two", "roster_listing"),
            ("show_hn", "three", "public_product_demo"),
            ("crunchbase", "four", "funding_disclosed"),
        ]
    ]
    discovery.ingest_observations(intel_conn, observations)
    company = intel_conn.execute("SELECT company_id FROM companies").fetchone()["company_id"]
    def definition(country):
        return {"name": "Geography", "hard_constraints": [
            {"id": "geo", "field": "company.hq_country", "op": "eq", "value": country},
        ]}

    mandate = mandates.create_mandate(intel_conn, ws, definition("US"), actor="test")["mandate_id"]
    mandates.evaluate_and_store(intel_conn, ws, mandate, [company])
    evaluations.submit_evaluation(intel_conn, workspace_id=ws, member_id=owner["member_id"],
                                  entity_type="company", entity_id=company, ratings={}, verdict="worth_outreach")
    rows = analytics.source_quality(intel_conn, ws)
    assert {row["provider"] for row in rows} == {"university_venture_pages", "show_hn"}
    assert all(row["companies"] == row["eligible"] == row["shortlisted"] == 1 for row in rows)
    assert all(row["eligible"] == row["evaluated"] == 0 for row in analytics.source_quality(intel_conn, other["workspace_id"]))
    mandates.update_mandate(intel_conn, ws, mandate, definition("CA"), actor="test")
    assert all(row["positive"] == 1 and row["eligible"] == row["shortlisted"] == 0
               for row in analytics.source_quality(intel_conn, ws))
    intel_conn.execute("UPDATE companies SET first_observed_at='2000-01-01'")
    assert analytics.source_quality(intel_conn, ws) == []


def test_spend_report_preserves_reported_estimated_and_unpriced_usage(intel_conn, monkeypatch):
    monkeypatch.setattr(analytics, "_legacy_claude_usage", lambda since: (5, 2))
    monkeypatch.delenv("APIFY_MONTHLY_BUDGET_USD", raising=False)
    for state, price in (("reported", 0.015), ("estimated", 0.01)):
        enrichment.record_usage(intel_conn, "apify", "profile_lookup", cost_usd=price,
                                detail={"cost_state": state, "targets": ["synthetic"]})
    enrichment.record_usage(intel_conn, "crunchbase", "funding_lookup", detail={"cost_state": "unknown"})
    rows = {row["provider"]: row for row in analytics.spend_report(intel_conn)["rows"]}
    apify = rows["apify"]
    assert (apify["calls"], apify["repeat_units"], apify["tracked_units"]) == (2, 1, 2)
    assert (apify["reported_usd"], apify["estimated_usd"], apify["monthly_limit_usd"]) == (0.015, 0.01, 50.0)
    assert rows["legacy_claude"]["repeat_units"] == 2 and rows["legacy_claude"]["reported_usd"] is None
    assert rows["crunchbase"]["unpriced_units"] == 1 and rows["crunchbase"]["estimated_usd"] is None


def test_unconfigured_apify_is_hidden_from_spend_and_provider_lists(intel_conn, monkeypatch):
    monkeypatch.setattr(analytics, "_legacy_claude_usage", lambda since: (0, 0))
    providers = [row["provider"] for row in analytics.spend_report(intel_conn)["rows"]]
    assert "apify" not in providers and "crunchbase" in providers
    assert [p["name"] for p in enrichment.provider_statuses()] == ["mock", "disabled"]
    monkeypatch.setenv("INTEL_ENRICHMENT_PROVIDER", "apify")
    assert "apify" in [p["name"] for p in enrichment.provider_statuses()]


def test_claude_daily_limit_blocks_new_requests_and_keeps_cache_available(intel_conn, monkeypatch):
    monkeypatch.setenv("INTEL_LLM_DAILY_CALL_LIMIT", "1")

    class FakeAnthropic(llm.AnthropicProvider):
        def __init__(self):
            self.calls = 0

        def complete(self, **kwargs):
            self.calls += 1
            return llm.LLMResponse({"summary": "Synthetic", "facts": [], "inferences": [], "people": []},
                                   input_tokens=100, output_tokens=40, model=kwargs["model"])

    provider = FakeAnthropic()
    assert llm.run_task(intel_conn, "website_evidence", "page one", provider=provider)["ok"]
    assert llm.run_task(intel_conn, "website_evidence", "page one", provider=provider)["cached"]
    blocked = llm.run_task(intel_conn, "website_evidence", "page two", provider=provider)
    assert not blocked["ok"] and "daily call limit" in blocked["error"]
    assert provider.calls == 1
