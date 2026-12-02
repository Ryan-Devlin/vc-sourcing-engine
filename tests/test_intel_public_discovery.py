"""Discovery adapters use bounded public pulls and produce attributable leads."""

import json
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from intel import discovery, entities, jobs, mandates, pipeline, queries, signals, website, workspaces
from intel.providers import public


def test_show_hn_watermarks_external_domains_without_guessing_founders(intel_conn):
    api = public.HN_API
    fetcher = _Fetcher({
        f"{api}/showstories.json": [4, 3, 2, 1],
        f"{api}/item/3.json": {"title": "Show HN: Synthetic warehouse robotics", "url": "https://synth-robots.example.org",
                              "time": 1783000000, "by": "unverified"},
        f"{api}/item/4.json": {"title": "Show HN: Example repository", "url": "https://github.com/sample/project"},
    })
    provider = public.ShowHNProvider(fetcher)
    observations, watermark = provider.fetch("", 2)
    assert watermark == "4" and len(observations) == 1
    ids = discovery.ingest_observations(intel_conn, observations)
    assert ids["companies_created"] == 1
    assert intel_conn.execute("SELECT count(*) AS n FROM people").fetchone()["n"] == 0
    assert provider.fetch(watermark, 24) == ([], "4")
    assert len(fetcher.requests) == 4
    result = queries.rank_companies(
        intel_conn, workspace_id="test", filters={"field": "discovery_source", "value": "show_hn"})
    [row] = result["rows"]
    assert row["primary_domain"] == "example.org"
    [source] = queries.company_detail(intel_conn, row["company_id"])["observations"]
    assert source["original_url"].endswith("/item?id=3")
    signals.detect_company_signals(intel_conn, row["company_id"])
    assert "recent_product_launch" in {s["signal_type"] for s in signals.list_signals(intel_conn, "company", row["company_id"])}


def test_crossref_only_attaches_authenticated_orcid_and_deduplicates_publications(intel_conn, monkeypatch):
    monkeypatch.setenv("INTEL_CROSSREF_TOPICS", "robotics;materials")
    author = {"given": "Avery", "family": "Robins", "ORCID": "https://orcid.org/0000-0000-0000-123X",
              "authenticated-orcid": True}
    provider = public.CrossrefProvider(_Fetcher({
        public.CROSSREF_API: {"message": {"items": [{
            "DOI": "10.1234/example", "title": ["A synthetic paper"], "published": {"date-parts": [[2026, 4, 5]]},
            "author": [author, {**author, "authenticated-orcid": False, "ORCID": "0000-0000-0000-5555"}],
        }]}},
    }))
    first, watermark = provider.fetch("", 500)
    assert watermark == "1"
    assert len(first) == 1 and first[0].event_at == "2026-04-05"
    assert parse_qs(urlsplit(provider.fetcher.requests[0]).query)["rows"] == ["24"]
    second, _ = provider.fetch(watermark, 500)
    assert parse_qs(urlsplit(provider.fetcher.requests[1]).query)["query.bibliographic"] == ["materials"]
    assert discovery.ingest_observations(intel_conn, first)["created"] == 1
    assert discovery.ingest_observations(intel_conn, second)["duplicates"] == 1
    [row] = queries.rank_people(intel_conn, workspace_id="test",
                               filters={"field": "discovery_source", "value": "crossref_research"})["rows"]
    assert row["company"] is None
    profile = queries.person_detail(intel_conn, row["person_id"])
    assert profile["observations"][0]["original_url"] == "https://doi.org/10.1234/example"
    assert profile["publications"][0]["doi"] == "10.1234/example"
    assert intel_conn.execute("SELECT count(*) AS n FROM companies").fetchone()["n"] == 0
    assert intel_conn.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0


def test_roster_links_named_founders_and_only_flags_disclosed_stealth(intel_conn, monkeypatch):
    url = "https://program.example.com/cohort.csv"
    monkeypatch.setenv("INTEL_ACCELERATOR_SOURCES", url)
    fetcher = _Fetcher({url: (
        "startup_id,source_url,company_url,company_name,founder_name,founder_linkedin,launch_status,announced_on\n"
        "stealth,https://program.example.com/stealth,,,Eleanor Synthetic,https://linkedin.com/in/eleanor-synthetic,stealth,2026-11-01\n"
        "named,https://program.example.com/new,https://synthetic.example.net,Named Co,Tobi Synthetic,,beta,2026-11-02\n"
        "anonymous,https://program.example.com/other,,,Unknown Synthetic,,stealth,2026-11-02\n"
    )})
    provider = public.AcceleratorRosterProvider(fetcher)
    watermark = ""
    all_observations = []
    for _ in range(3):
        more, watermark = provider.fetch(watermark, 1)
        all_observations += more
    assert len(all_observations) == 3
    assert provider.fetch(watermark, 100) == ([], watermark)
    discovery.ingest_observations(intel_conn, all_observations)
    pipeline.sweep_dirty(intel_conn)
    people = queries.rank_people(intel_conn, workspace_id="test",
                                 filters={"field": "discovery_source", "value": "accelerator_directories"})["rows"]
    assert {person["full_name"] for person in people} == {"Eleanor Synthetic", "Tobi Synthetic"}
    [stealth] = queries.rank_people(intel_conn, workspace_id="test",
                                   filters={"field": "signal", "value": "entered_stealth"})["rows"]
    assert stealth["full_name"] == "Eleanor Synthetic" and stealth["company"] is None
    assert stealth["top_signal"]["event_at"] == "2026-11-01"
    [company] = queries.rank_companies(intel_conn, workspace_id="test")["rows"]
    assert company["product_maturity"] == "beta"
    assert len(entities.team_for_company(intel_conn, company["company_id"])) == 1


def test_university_pages_read_structural_venture_cards_and_cache_unchanged_pages(intel_conn, monkeypatch):
    url = "https://venture.synthetic.edu/cohort"
    config = {
        "url": url, "card": "article", "name": "h2", "website": ".site",
        "description": ".summary", "founder": ".founder",
    }
    monkeypatch.setenv("INTEL_UNIVERSITY_VENTURE_PAGES", json.dumps([config]))
    provider = public.UniversityPageProvider(_Fetcher({url: """
      <a href="https://sponsor-example.net">Sponsor</a>
      <article>
        <h2>Orchard Synthetic</h2><p class="summary">Robotics warehouse automation</p>
        <a class="site" href="https://synthetic-orchard.ai">Company website</a>
        <a class="founder" href="https://www.linkedin.com/in/a-synthetic-founder">Avery Synthetic</a>
      </article>
      <article><h2>Ambiguous team</h2>
        <a class="site" href="https://first-example.net">First website</a>
        <a class="site" href="https://second-example.net">Second website</a>
      </article>
    """}))
    assert provider.available()[0]
    items, watermark = provider.fetch("", 30)
    assert len(items) == 2 and {item.domain for item in items} == {"synthetic-orchard.ai"}
    discovery.ingest_observations(intel_conn, items)
    [row] = queries.rank_people(intel_conn, workspace_id="test",
                               filters={"field": "discovery_source", "value": provider.name})["rows"]
    assert row["full_name"] == "Avery Synthetic"
    assert row["company"]["primary_domain"] == "synthetic-orchard.ai"
    provider.fetcher.routes[url] += '<footer><a href="https://new-sponsor.example.net">New sponsor</a></footer>'
    assert provider.fetch(watermark, 30)[0] == []
    monkeypatch.setenv("INTEL_UNIVERSITY_VENTURE_PAGES", json.dumps([{**config, "description": "h2"}]))
    changed, _ = provider.fetch(watermark, 30)
    assert changed[0].company_fields["description"] == "Orchard Synthetic"


def test_default_university_sources_rotate_after_failure_and_scope_nyu_company_links(monkeypatch):
    monkeypatch.delenv("INTEL_UNIVERSITY_VENTURE_PAGES", raising=False)
    cycle = 2
    provider = public.UniversityPageProvider()
    monkeypatch.setattr(public, "datetime", SimpleNamespace(
        now=lambda tz: datetime.fromtimestamp(cycle * provider.interval_hours * 3600, tz),
    ))
    mit = public.MIT_DELTA_V["url"]
    nyu = public.NYU_SUMMER_LAUNCHPAD["url"]
    provider.fetcher = _Fetcher({
        mit: website.FetchResult(mit, mit, 503),
        nyu: """
        <div class="article-content">
          <hr><p><a href="https://alumni.example.org">An alum</a><span>Past cohort</span></p>
          <h2>Meet the teams</h2>
          <hr><p><a href="https://nyu-synthetic.ai">Atlas Synthetic:</a>
                 <span>Inventory automation</span> for distributors.</p>
          <p><strong>Team:</strong><a href="https://www.linkedin.com/in/nyu-synthetic">Avery Synthetic</a></p>
          <hr><p><a href="https://sponsors.example.net">Sponsor</a></p>
        </div>
        """,
    })
    with pytest.raises(RuntimeError, match="HTTP 503"):
        provider.fetch("", 32)
    cycle += 1
    [observation], watermark = provider.fetch("", 32)
    assert observation.original_url == nyu.rstrip("/")
    assert observation.domain == "nyu-synthetic.ai"
    assert observation.company_name == "Atlas Synthetic"
    assert observation.company_fields["description"] == "Inventory automation for distributors."
    assert provider.fetch(watermark, 32) == ([], watermark)


def test_academic_lab_roster_ingests_people_with_explicit_links_without_creating_companies(intel_conn, monkeypatch):
    url = "https://robotics.synthetic.edu/lab"
    monkeypatch.setenv("INTEL_ACADEMIC_LAB_PAGES", json.dumps([{
        "url": url, "card": "article", "name": "h2", "linkedin": "a[href]", "title": "p",
    }]))
    provider = public.AcademicLabProvider(_Fetcher({url: """
      <a href="https://linkedin.com/in/outside-synthetic">Unrelated Synthetic</a>
      <article><h2>Aria Synthetic</h2><p>Doctoral researcher</p>
        <a href="https://www.linkedin.com/in/aria-synthetic">LinkedIn</a>
      </article>
      <article><h2>Group Synthetic</h2>
        <a href="https://linkedin.com/in/shared-one-synthetic">One</a>
        <a href="https://linkedin.com/in/shared-two-synthetic">Two</a>
      </article>
    """}))
    [observation], checkpoint = provider.fetch("", 32)
    assert observation.people[0].identifiers == {"linkedin": "https://www.linkedin.com/in/aria-synthetic"}
    discovery.ingest_observations(intel_conn, [observation])
    pipeline.sweep_dirty(intel_conn)
    [person] = queries.rank_people(intel_conn, workspace_id="test",
                                  filters={"field": "discovery_source", "value": provider.name})["rows"]
    assert person["company"] is None and person["headline"] == "Doctoral researcher"
    assert any(s["signal_type"] == "research_experience" for s in signals.list_signals(intel_conn, "person", person["person_id"]))
    assert intel_conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert provider.fetch(checkpoint, 32) == ([], checkpoint)


def test_rankings_switch_versions_and_backfill_in_bounded_jobs(intel_conn):
    ws = workspaces.create_workspace(intel_conn, slug="synthetic", name="Synthetic")["workspace_id"]
    targets = {}
    for region in ("CA", "US"):
        targets[region] = entities.upsert_company(
            intel_conn, domain=f"implant-{region.lower()}-synthetic.ai",
            fields={"hq_country": region})[0]
    for index in range(101):
        entities.upsert_company(intel_conn, domain=f"candidate-{index}-synthetic.ai")

    def policy(country):
        return {"name": "Geography", "hard_constraints": [
            {"id": "hq", "field": "company.hq_country", "op": "eq", "value": country}
        ]}

    mandate = mandates.create_mandate(intel_conn, ws, policy("US"), actor="t")
    mandate_id = mandate["mandate_id"]
    first = jobs.run_pending(intel_conn, queues=["mandate_evaluation"], max_jobs=1)
    assert first[0]["result"]["evaluated"] == 100
    jobs.run_pending(intel_conn, queues=["mandate_evaluation"])
    def rank():
        return queries.rank_companies(intel_conn, workspace_id=ws, mandate_id=mandate_id, sort="thesis_fit")["rows"]

    assert rank()[0]["company_id"] == targets["US"]
    mandates.update_mandate(intel_conn, ws, mandate_id, policy("CA"), actor="t")
    assert all(row["thesis_fit"] is None for row in rank())
    jobs.run_pending(intel_conn, queues=["mandate_evaluation"])
    assert rank()[0]["company_id"] == targets["CA"]


class _Fetcher:
    delay_seconds = 0

    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    def fetch(self, url):
        self.requests.append(url)
        if url.endswith("/robots.txt"):
            return website.FetchResult(url, url, 404)
        body = self.routes.get(urlsplit(url)._replace(query="").geturl())
        assert body is not None, url
        if isinstance(body, website.FetchResult):
            return body
        return website.FetchResult(url, url, 200, text=body if isinstance(body, str) else json.dumps(body))
