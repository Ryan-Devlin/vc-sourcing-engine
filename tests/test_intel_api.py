"""HTTP-level checks: authentication, roles, workspace isolation, blind review."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from intel import entities, scoring, workspaces


@pytest.fixture
def client(intel_conn):
    import web_api

    return TestClient(web_api.app)


def _login_admin(client):
    assert client.post("/api/auth/login", json={"password": "Glasswing"}).status_code == 200


def _member_client(member_workspace: str, handle: str, passcode: str):
    import web_api

    member = TestClient(web_api.app)
    response = member.post("/api/intel/session", json={"workspace": member_workspace, "handle": handle, "passcode": passcode})
    assert response.status_code == 200, response.text
    return member


def _setup_two_firms(intel_conn):
    alpha = workspaces.create_workspace(intel_conn, slug="alpha", name="Alpha")
    beta = workspaces.create_workspace(intel_conn, slug="beta", name="Beta")
    workspaces.add_member(intel_conn, alpha["workspace_id"], handle="ana", role="admin", passcode="alpha-pass-1", actor="t")
    workspaces.add_member(intel_conn, alpha["workspace_id"], handle="vic", role="viewer", passcode="viewer-pass-1", actor="t")
    workspaces.add_member(intel_conn, beta["workspace_id"], handle="bo", role="admin", passcode="beta-pass-11", actor="t")
    company_id, _ = entities.upsert_company(intel_conn, domain="vexlor.ai", name="Vexlor",
                                            fields={"sectors": ["enterprise_ai"], "hq_country": "US"})
    scoring.score_entity(intel_conn, "company", company_id)
    intel_conn.commit()
    return alpha, beta, company_id


def test_unauthenticated_requests_are_rejected(client):
    assert client.get("/api/intel/session").json() == {"authenticated": False}
    for path in ("/api/intel/weekly-deal-flow", "/api/intel/overview", "/api/intel/mandates", "/api/intel/outreach", "/api/intel/jobs"):
        assert client.get(path).status_code == 401
    assert client.post("/api/intel/companies/search", json={}).status_code == 401


def test_weekly_deal_flow_viewer_gets_published_data_only(client, intel_conn):
    from datetime import date, datetime, timezone

    from intel import weekly

    _setup_two_firms(intel_conn)
    viewer = _member_client("alpha", "vic", "viewer-pass-1")
    endpoint = "/api/intel/weekly-deal-flow"
    assert viewer.get(endpoint).json() == {"weeks": [], "release": None, "total": 0, "rows": []}
    release = date(2026, 3, 9)
    weekly.publish(intel_conn, release, now=datetime(2026, 3, 9, 5, 0, tzinfo=timezone.utc))
    intel_conn.commit()
    assert viewer.get(endpoint).json()["release"]["release_date"] == release.isoformat()
    assert viewer.get(endpoint, params={"week": "2026-03-02"}).status_code == 404


def test_legacy_admin_maps_to_default_workspace_owner(client):
    _login_admin(client)
    session = client.get("/api/intel/session").json()
    assert session["member"]["handle"] == "admin" and session["member"]["role"] == "owner"
    assert session["workspace"]["slug"] == "default"


def test_wrong_passcode_is_rejected(client, intel_conn):
    _setup_two_firms(intel_conn)
    response = client.post("/api/intel/session", json={"workspace": "alpha", "handle": "ana", "passcode": "nope"})
    assert response.status_code == 401


def test_workspace_isolation_over_http(client, intel_conn):
    alpha, beta, company_id = _setup_two_firms(intel_conn)
    ana = _member_client("alpha", "ana", "alpha-pass-1")
    bo = _member_client("beta", "bo", "beta-pass-11")
    created = ana.post("/api/intel/mandates", json={"template": "deep_tech"}).json()
    mandate_id = created["mandate_id"]
    # Beta cannot read, edit, export, evaluate or even confirm Alpha's mandate exists.
    assert bo.get(f"/api/intel/mandates/{mandate_id}").status_code == 404
    assert bo.put(f"/api/intel/mandates/{mandate_id}", json={"definition": created["definition"]}).status_code == 404
    assert bo.get(f"/api/intel/mandates/{mandate_id}/export").status_code == 404
    assert bo.post(f"/api/intel/mandates/{mandate_id}/evaluate?inline=true").status_code == 404
    assert bo.get("/api/intel/mandates").json()["rows"] == []
    # Alpha's evaluation, comment and outreach stay in Alpha.
    ana.post(f"/api/intel/review/company/{company_id}", json={"verdict": "worth_outreach", "ratings": {"overall": 5},
                                                              "notes": "alpha confidential"})
    ana.post("/api/intel/comments", json={"entity_type": "company", "entity_id": company_id, "body": "alpha note"})
    ana.post("/api/intel/outreach", json={"entity_type": "company", "entity_id": company_id})
    beta_view = bo.get(f"/api/intel/companies/{company_id}").json()
    assert beta_view["team_evaluations"] == [] and beta_view["comments"] == [] and beta_view["outreach"] == []
    assert "alpha confidential" not in json.dumps(beta_view)
    assert bo.get("/api/intel/outreach").json()["rows"] == []
    assert bo.get("/api/intel/training-export").json()["rows"] == []
    # Body fields cannot redirect a write into another workspace.
    bo.post("/api/intel/collections", json={"name": "Beta list", "workspace_id": alpha["workspace_id"]})
    assert ana.get("/api/intel/collections").json()["rows"] == []
    # Shared universal intelligence is visible to both.
    assert beta_view["primary_domain"] == "vexlor.ai"


def test_roles_are_enforced(client, intel_conn):
    _setup_two_firms(intel_conn)
    vic = _member_client("alpha", "vic", "viewer-pass-1")
    assert vic.get("/api/intel/overview").status_code == 200
    assert vic.post("/api/intel/mandates", json={"template": "deep_tech"}).status_code == 403
    assert vic.post("/api/intel/workspace/members", json={"handle": "x"}).status_code == 403
    assert vic.post("/api/intel/jobs/run").status_code == 403
    assert vic.post("/api/intel/workspaces", json={"slug": "gamma", "name": "G"}).status_code == 403
    ana = _member_client("alpha", "ana", "alpha-pass-1")
    assert ana.put("/api/intel/settings/deep_crawl", json={"values": {"min_priority": 0.1}}).status_code == 403


def test_blind_review_response_contains_no_scores(client, intel_conn):
    alpha, _, company_id = _setup_two_firms(intel_conn)
    workspaces.update_workspace_settings(intel_conn, alpha["workspace_id"], {"blind_review": True}, actor="t")
    intel_conn.commit()
    ana = _member_client("alpha", "ana", "alpha-pass-1")
    raw = ana.get(f"/api/intel/review/company/{company_id}").text
    payload = json.loads(raw)
    assert payload["revealed"] is False
    for forbidden in ('"quality_score"', '"temperature_score"', '"thesis_fit"', '"composite"', '"contributions"',
                      '"scores"', '"team_evaluations"', '"data_confidence"'):
        assert forbidden not in raw
    submitted = ana.post(f"/api/intel/review/company/{company_id}",
                         json={"verdict": "monitor", "ratings": {"overall": 3}}).json()
    assert submitted["revealed"] is True and "company_quality" in submitted["scores"]


def test_validation_errors_are_readable(client, intel_conn):
    _setup_two_firms(intel_conn)
    ana = _member_client("alpha", "ana", "alpha-pass-1")
    response = ana.post("/api/intel/mandates", json={"definition": {"name": "x", "hard_constraints": [
        {"id": "a", "field": "company.nope", "op": "eq"}]}})
    assert response.status_code == 400
    assert response.json()["detail"] == "hard_constraints.a: unknown field 'company.nope'"
    bad_filter = ana.post("/api/intel/companies/search", json={"filters": {"field": "password", "cmp": "eq", "value": 1}})
    assert bad_filter.status_code == 400 and "Unknown filter field" in bad_filter.json()["detail"]


def test_filter_language_is_parameterised(client, intel_conn):
    _setup_two_firms(intel_conn)
    ana = _member_client("alpha", "ana", "alpha-pass-1")
    nasty = "x' OR 1=1; DROP TABLE companies; --"
    response = ana.post("/api/intel/companies/search", json={"filters": {"op": "or", "conditions": [
        {"field": "text", "cmp": "contains", "value": nasty},
        {"op": "not", "conditions": [{"field": "name", "cmp": "eq", "value": nasty}]}]}})
    assert response.status_code == 200 and response.json()["total"] == 1
    assert intel_conn.execute("SELECT count(*) AS n FROM companies").fetchone()["n"] == 1
    bad_sort = ana.post("/api/intel/companies/search", json={"sort": "name; DROP TABLE x"})
    assert bad_sort.status_code == 200  # unknown sorts fall back to a whitelisted column


def test_admin_can_switch_workspace(client, intel_conn):
    _setup_two_firms(intel_conn)
    _login_admin(client)
    client.headers["X-Intel-Workspace"] = "beta"
    assert client.get("/api/intel/session").json()["workspace"]["slug"] == "beta"
    client.headers["X-Intel-Workspace"] = "missing"
    assert client.get("/api/intel/overview").status_code == 404


def test_branding_is_neutral_by_default_and_per_workspace(client, intel_conn):
    alpha, beta, _ = _setup_two_firms(intel_conn)
    default = client.get("/api/intel/branding").json()["branding"]
    assert default["product_name"] == "Sourcing Intelligence" and default["logo_url"] == ""
    assert "glasswing" not in json.dumps(default).lower()
    ana = _member_client("alpha", "ana", "alpha-pass-1")
    saved = ana.patch("/api/intel/workspace/settings", json={"values": {"branding": {
        "product_name": "Alpha Sourcing", "firm_name": "Alpha Partners", "accent": "#0F766E",
        "logo_url": "https://cdn.example.com/alpha.svg"}}})
    assert saved.status_code == 200
    assert client.get("/api/intel/branding?workspace=alpha").json()["branding"] == {
        "product_name": "Alpha Sourcing", "firm_name": "Alpha Partners", "accent": "#0f766e",
        "logo_url": "https://cdn.example.com/alpha.svg"}
    assert client.get("/api/intel/branding?workspace=beta").json()["branding"]["product_name"] == "Sourcing Intelligence"
    assert ana.get("/api/intel/session").json()["branding"]["firm_name"] == "Alpha Partners"


@pytest.mark.parametrize("branding,message", [
    ({"accent": "red"}, "hex colour"),
    ({"logo_url": "javascript:alert(1)"}, "https://"),
    ({"logo_url": "http://insecure.example.com/logo.png"}, "https://"),
    ({"logo_url": "data:text/html;base64,PHNjcmlwdD4="}, "base64 png"),
    ({"product_name": "x" * 41}, "40 characters"),
])
def test_branding_rejects_unsafe_values(client, intel_conn, branding, message):
    _setup_two_firms(intel_conn)
    ana = _member_client("alpha", "ana", "alpha-pass-1")
    response = ana.patch("/api/intel/workspace/settings", json={"values": {"branding": branding}})
    assert response.status_code == 400 and message in response.json()["detail"]
