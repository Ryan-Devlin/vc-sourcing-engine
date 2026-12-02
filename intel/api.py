"""FastAPI router for the venture intelligence layer, mounted at /api/intel.

Authentication
--------------
- Member session: ``POST /api/intel/session`` with workspace slug, handle and
  passcode sets an HMAC-signed ``gw_member`` cookie.
- The existing admin session (one shared password) maps to the
  built-in ``admin`` owner of the default workspace, so the current login
  keeps working. An admin may act in another workspace by sending
  ``X-Intel-Workspace: <slug>``.

Every workspace-private route derives ``workspace_id`` from the principal,
never from the request body, so one firm can never address another firm's
mandates, evaluations, comments, outreach or collections.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import (analytics, curation, db, discovery, enrichment, entities, evaluations, jobs, llm, maintenance, mandates,
               outreach, pipeline, queries, rdap, scoring, settings, signals, weekly, workspaces)
from .providers import manual
from .util import as_bool, dumps

try:
    from psycopg import IntegrityError as _PostgresIntegrityError
except ImportError:  # SQLite-only installs
    _PostgresIntegrityError = sqlite3.IntegrityError
# A uniqueness or foreign-key violation is the caller's conflict, not a crash.
INTEGRITY_ERRORS = (sqlite3.IntegrityError, _PostgresIntegrityError)

router = APIRouter(prefix="/api/intel", tags=["intel"])
MEMBER_COOKIE = "gw_member"
SESSION_SECONDS = 12 * 3600
_admin_checker: Callable[[Request], bool] = lambda request: False  # noqa: E731


def set_admin_checker(checker: Callable[[Request], bool]) -> None:
    global _admin_checker
    _admin_checker = checker


def _secret() -> bytes:
    """Key for member session cookies, or b"" when member sign-in is off.

    A deployed server (GLASSWING_RUNTIME_MODE other than "local") needs
    INTEL_SESSION_SECRET or an admin password; falling back to a built-in
    value there would let anyone forge a session.
    """
    explicit = os.getenv("INTEL_SESSION_SECRET", "").strip()
    password = os.getenv("GLASSWING_ADMIN_PASSWORD", "")
    deployed = os.getenv("GLASSWING_RUNTIME_MODE", "local").strip().lower() != "local"
    if not explicit and not password and deployed:
        return b""
    base = explicit or ("intel-member-session:" + (password or "Glasswing"))
    return hashlib.sha256(base.encode()).digest()


def _sign(member_id: str, expires: int) -> str:
    if not _secret():
        raise HTTPException(503, "Member sign-in is off until INTEL_SESSION_SECRET is set on this server.")
    sig = hmac.new(_secret(), f"{member_id}.{expires}".encode(), hashlib.sha256).hexdigest()
    return f"{member_id}.{expires}.{sig}"


def _verify(token: str) -> str:
    try:
        member_id, expires, sig = token.rsplit(".", 2)
        if int(expires) < int(time.time()):
            return ""
    except (ValueError, AttributeError):
        return ""
    if not _secret():
        return ""
    expected = hmac.new(_secret(), f"{member_id}.{expires}".encode(), hashlib.sha256).hexdigest()
    return member_id if hmac.compare_digest(sig, expected) else ""


def principal(request: Request) -> dict[str, Any]:
    with db.session() as conn:
        member_id = _verify(request.cookies.get(MEMBER_COOKIE, ""))
        if member_id:
            member = workspaces.get_member(conn, member_id)
            if member:
                return {**member, "via": "member"}
        if _admin_checker(request):
            slug = request.headers.get("X-Intel-Workspace", "").strip()
            if slug:
                workspace = workspaces.workspace_by_slug(conn, slug)
                if not workspace:
                    raise HTTPException(404, "Workspace not found")
                row = conn.execute("SELECT * FROM workspace_members WHERE workspace_id=? AND handle='admin'",
                                   (workspace["workspace_id"],)).fetchone()
                if not row:
                    member = workspaces.add_member(conn, workspace["workspace_id"], handle="admin", display_name="Admin",
                                                   role="owner", actor="admin")
                else:
                    member = workspaces.member_dict(row)
                return {**member, "via": "admin", "system_admin": True}
            return {**workspaces.admin_member(conn), "via": "admin", "system_admin": True}
    raise HTTPException(401, "Sign in to a workspace (or log in as admin)")


def can(permission: str):
    def dependency(member: dict = Depends(principal)) -> dict:
        try:
            workspaces.require(member, permission)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return member
    return dependency


def _handle(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except HTTPException:
        raise
    except LookupError as exc:
        # KeyError is a LookupError whose str() is quoted; use the raw message.
        raise HTTPException(404, _message(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, _message(exc)) from exc
    except INTEGRITY_ERRORS as exc:
        raise HTTPException(409, "That conflicts with a record that already exists.") from exc


def _message(exc: Exception) -> str:
    return str(exc.args[0]) if exc.args else type(exc).__name__


def _with_conn(fn: Callable[[Any], Any], *, read_only: bool = False) -> Any:
    def run():
        with db.session(read_only=read_only) as conn:
            return fn(conn)
    return _handle(run)


# --------------------------------------------------------------- models

class SessionLogin(BaseModel):
    workspace: str
    handle: str
    passcode: str


class WorkspaceCreate(BaseModel):
    slug: str
    name: str
    firm_name: str = ""


class MemberCreate(BaseModel):
    handle: str
    display_name: str = ""
    role: str = "analyst"
    passcode: str = ""
    email: str = ""


class Values(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class SearchRequest(BaseModel):
    filters: dict[str, Any] | None = None
    sort: str = "quality"
    direction: str = "desc"
    mandate_id: str = ""
    limit: int = 50
    offset: int = 0


class CompanyAdd(BaseModel):
    domain: str = ""
    name: str = ""
    crawl: bool = True


class PersonAdd(BaseModel):
    full_name: str
    linkedin_url: str = ""
    company_domain: str = ""
    title: str = ""
    relationship_type: str = ""


class MergeRequest(BaseModel):
    entity_type: str
    survivor_id: str
    merged_id: str
    reason: str = ""


class SplitRequest(BaseModel):
    new_name: str
    identifiers: list[list[str]] = Field(default_factory=list)
    company_ids: list[str] = Field(default_factory=list)


class ManualSignal(BaseModel):
    signal_type: str
    explanation: str
    event_at: str = ""
    source_url: str = ""
    strength: float = 1.0
    confidence: float = 0.9


class MandateBody(BaseModel):
    definition: dict[str, Any] | None = None
    template: str = ""
    note: str = ""


class ActiveBody(BaseModel):
    active: bool


class EvaluationBody(BaseModel):
    ratings: dict[str, Any] = Field(default_factory=dict)
    verdict: str
    confidence: int | None = None
    rejection_reasons: list[str] = Field(default_factory=list)
    notes: str = ""
    mandate_id: str = ""


class OutcomeBody(BaseModel):
    entity_type: str
    entity_id: str
    label_type: str
    value: str = "true"
    occurred_at: str = ""


class CommentBody(BaseModel):
    entity_type: str
    entity_id: str
    body: str


class OutreachCreate(BaseModel):
    entity_type: str
    entity_id: str
    person_id: str = ""
    channel: str = "linkedin"


class OutreachStatus(BaseModel):
    status: str
    note: str = ""
    confirm_sent: bool = False
    at: str = ""
    draft_body: str | None = None


class CollectionCreate(BaseModel):
    name: str
    description: str = ""


class CollectionItem(BaseModel):
    entity_type: str
    entity_id: str
    note: str = ""


class SavedSearchBody(BaseModel):
    name: str
    entity_type: str
    query: dict[str, Any]
    shared: bool = False


class ConfigBody(BaseModel):
    definition: dict[str, Any]
    note: str = ""
    make_default: bool = False


# -------------------------------------------------------------- session

@router.get("/session")
def get_session(request: Request):
    try:
        member = principal(request)
    except HTTPException:
        return {"authenticated": False}
    with db.session() as conn:
        workspace = workspaces.get_workspace(conn, member["workspace_id"])
    return {"authenticated": True, "member": member, "workspace": workspace,
            "branding": workspaces.branding_for(workspace)}


@router.post("/session")
def login(body: SessionLogin, response: Response, request: Request):
    with db.session() as conn:
        member = workspaces.authenticate(conn, workspace_slug=body.workspace, handle=body.handle, passcode=body.passcode)
    if not member:
        time.sleep(0.4)
        raise HTTPException(401, "Invalid workspace, handle or passcode")
    expires = int(time.time()) + SESSION_SECONDS
    response.set_cookie(MEMBER_COOKIE, _sign(member["member_id"], expires), max_age=SESSION_SECONDS, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")
    return {"authenticated": True, "member": member}


@router.delete("/session")
def logout(response: Response):
    response.delete_cookie(MEMBER_COOKIE)
    return {"authenticated": False}


@router.get("/branding")
def branding(workspace: str = ""):
    """Public: name, logo and accent for the sign-in screen and page chrome.

    Branding is not confidential, but only these four fields are exposed.
    Without a slug it returns the default workspace's branding.
    """
    def run(conn):
        target = workspaces.workspace_by_slug(conn, workspace) if workspace else workspaces.ensure_default_workspace(conn)
        return {"branding": workspaces.branding_for(target)}
    return _with_conn(run)


@router.get("/workspaces")
def list_workspaces(member: dict = Depends(principal)):
    if not member.get("system_admin"):
        # Members see only their own workspace.
        return _with_conn(lambda c: {"rows": [workspaces.get_workspace(c, member["workspace_id"])]})
    return _with_conn(lambda c: {"rows": [workspaces.get_workspace(c, r["workspace_id"]) for r in
                                          c.execute("SELECT workspace_id FROM workspaces ORDER BY created_at").fetchall()]})


@router.post("/workspaces")
def create_workspace(body: WorkspaceCreate, member: dict = Depends(principal)):
    if not member.get("system_admin"):
        raise HTTPException(403, "Only the system admin can create workspaces")

    def run(conn):
        workspace = workspaces.create_workspace(conn, slug=body.slug, name=body.name, firm_name=body.firm_name, actor="admin")
        workspaces.add_member(conn, workspace["workspace_id"], handle="admin", display_name="Admin", role="owner", actor="admin")
        return workspace
    return _with_conn(run)


@router.get("/workspace")
def current_workspace(member: dict = Depends(principal)):
    return _with_conn(lambda c: {"workspace": workspaces.get_workspace(c, member["workspace_id"]),
                                 "members": workspaces.list_members(c, member["workspace_id"])})


@router.patch("/workspace/settings")
def workspace_settings(body: Values, member: dict = Depends(can("manage_settings"))):
    return _with_conn(lambda c: workspaces.update_workspace_settings(c, member["workspace_id"], body.values,
                                                                     actor=member["member_id"]))


@router.post("/workspace/members")
def add_member(body: MemberCreate, member: dict = Depends(can("manage_members"))):
    return _with_conn(lambda c: workspaces.add_member(c, member["workspace_id"], handle=body.handle,
                                                      display_name=body.display_name, role=body.role,
                                                      passcode=body.passcode, email=body.email, actor=member["member_id"]))


# ------------------------------------------------------------- overview

@router.get("/weekly-deal-flow")
def weekly_deal_flow(week: date | None = None, all_weeks: bool = False, limit: int = Query(50, ge=1, le=100),
                     offset: int = Query(0, ge=0), member: dict = Depends(can("view"))):
    if week and all_weeks:
        raise HTTPException(400, "Choose a specific release or all published pairs")
    return _with_conn(lambda c: weekly.read_release(c, week, all_weeks=all_weeks, limit=limit, offset=offset),
                      read_only=True)


@router.get("/overview")
def overview(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: analytics.overview(c, member["workspace_id"]))


@router.get("/providers")
def providers(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {
        "discovery": discovery.provider_status(c),
        "enrichment": enrichment.provider_statuses(),
        "llm": {"enabled": as_bool(os.getenv("INTEL_LLM_ENABLED", "false")), "provider": llm.active_provider().name,
                "default_model": llm.model_for("website_evidence")},
    })


@router.post("/providers/{name}/run")
def run_provider(name: str, limit: int = 500, member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"job_id": jobs.enqueue(c, "domain_discovery", "run_provider",
                                                        {"provider": discovery.get_provider(name).name, "limit": limit},
                                                        idempotency_key=f"provider:{name}:manual:{int(time.time())}")})


@router.post("/providers/{name}/enabled")
def provider_enabled(name: str, body: ActiveBody, member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: discovery.set_provider_enabled(c, name, body.active) or {"provider": name, "enabled": body.active})


# ------------------------------------------------------------ entities

@router.post("/companies")
def add_company(body: CompanyAdd, member: dict = Depends(can("curate"))):
    return _with_conn(lambda c: pipeline.add_and_process_company(c, body.domain, actor=member["member_id"], crawl=body.crawl)
                      if body.domain else manual.add_company(c, name=body.name, actor=member["member_id"]))


@router.post("/people")
def add_person(body: PersonAdd, member: dict = Depends(can("curate"))):
    return _with_conn(lambda c: manual.add_person(c, full_name=body.full_name, linkedin_url=body.linkedin_url,
                                                  company_domain=body.company_domain, title=body.title,
                                                  relationship_type=body.relationship_type, actor=member["member_id"]))


@router.post("/import/{kind}")
async def import_csv(kind: str, file: UploadFile = File(...), member: dict = Depends(can("curate"))):
    content = await file.read()
    if len(content) > 10_000_000:
        raise HTTPException(413, "CSV too large (10 MB max)")
    return await asyncio.to_thread(_with_conn, lambda c: manual.import_csv(c, content, kind=kind, actor=member["member_id"]))


@router.post("/companies/search")
def search_companies(body: SearchRequest, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: queries.rank_companies(c, workspace_id=member["workspace_id"], filters=body.filters,
                                                       sort=body.sort, direction=body.direction, mandate_id=body.mandate_id,
                                                       limit=body.limit, offset=body.offset), read_only=True)


@router.post("/people/search")
def search_people(body: SearchRequest, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: queries.rank_people(c, workspace_id=member["workspace_id"], filters=body.filters,
                                                    sort=body.sort, direction=body.direction, mandate_id=body.mandate_id,
                                                    limit=body.limit, offset=body.offset), read_only=True)


def _entity_extras(conn, member: dict, entity_type: str, entity_id: str) -> dict[str, Any]:
    ws = member["workspace_id"]
    extras = {
        "scores": scoring.latest_runs(conn, entity_type, entity_id),
        "my_evaluation": evaluations.get_evaluation(conn, ws, member["member_id"], entity_type, entity_id),
        "team_evaluations": evaluations.list_evaluations(conn, ws, entity_type, entity_id),
        "comments": evaluations.list_comments(conn, ws, entity_type, entity_id),
        "outreach": [o for o in outreach.list_outreach(conn, ws, limit=500) if o["entity_id"] == entity_id
                     or o["person_id"] == entity_id or o["company_id"] == entity_id],
    }
    if entity_type == "company":
        extras["mandate_evaluations"] = evaluations._mandate_summaries(conn, ws, "company", entity_id)
    else:
        extras["mandate_evaluations"] = [
            {**m, "via_company": comp["company_id"]}
            for comp in entities.companies_for_person(conn, entity_id)
            for m in evaluations._mandate_summaries(conn, ws, "company", comp["company_id"])
        ]
    return extras


@router.get("/companies/{company_id}")
def company(company_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {**queries.company_detail(c, company_id), **_entity_extras(c, member, "company", company_id)})


@router.get("/people/{person_id}")
def person(person_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {**queries.person_detail(c, person_id), **_entity_extras(c, member, "person", person_id)})


@router.get("/entities/{entity_type}/{entity_id}/timeline")
def entity_timeline(entity_type: str, entity_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": queries.timeline(c, entity_type, entity_id, workspace_id=member["workspace_id"])},
                      read_only=True)


@router.get("/entities/{entity_type}/{entity_id}/graph")
def entity_graph(entity_type: str, entity_id: str, depth: int = Query(1, ge=1, le=2), member: dict = Depends(can("view"))):
    return _with_conn(lambda c: queries.graph(c, entity_type, entity_id, depth=depth), read_only=True)


@router.get("/entities/{entity_type}/{entity_id}/score-history")
def entity_score_history(entity_type: str, entity_id: str, score_kind: str = "", member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": scoring.score_history(c, entity_type, entity_id, score_kind=score_kind)},
                      read_only=True)


@router.post("/entities/{entity_type}/{entity_id}/recompute")
def entity_recompute(entity_type: str, entity_id: str, member: dict = Depends(can("evaluate"))):
    if entity_type not in {"company", "person"}:
        raise HTTPException(400, "entity_type must be company or person")
    return _with_conn(lambda c: pipeline.detect_and_score(c, entity_type, entity_id, trigger=f"manual:{member['member_id']}"))


@router.post("/entities/{entity_type}/{entity_id}/signals")
def entity_manual_signal(entity_type: str, entity_id: str, body: ManualSignal, member: dict = Depends(can("evaluate"))):
    return _with_conn(lambda c: {"signal_id": signals.add_manual_signal(
        c, entity_type=entity_type, entity_id=entity_id, signal_type=body.signal_type, explanation=body.explanation,
        actor=member["member_id"], event_at=body.event_at, strength=body.strength, confidence=body.confidence,
        source_url=body.source_url)})


@router.post("/companies/{company_id}/crawl")
def crawl_company(company_id: str, member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"job_id": jobs.enqueue(c, "deep_crawl", "deep_crawl", {"company_id": company_id, "reason": "manual"},
                                                        idempotency_key=f"crawl:{company_id}:manual:{int(time.time())}", priority=10)})


@router.post("/people/{person_id}/enrich")
def enrich_person(person_id: str, force: bool = False, member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: enrichment.request_enrichment(c, person_id, reason=f"manual:{member['member_id']}", force=force))


@router.post("/merge")
def merge(body: MergeRequest, member: dict = Depends(can("merge_entities"))):
    def run(conn):
        fn = entities.merge_companies if body.entity_type == "company" else entities.merge_people
        merge_id = fn(conn, body.survivor_id, body.merged_id, actor=member["member_id"], reason=body.reason)
        return {"merge_id": merge_id}
    return _with_conn(run)


@router.post("/merges/{merge_id}/revert")
def revert_merge(merge_id: str, member: dict = Depends(can("merge_entities"))):
    return _with_conn(lambda c: entities.revert_merge(c, merge_id, actor=member["member_id"]))


@router.post("/people/{person_id}/split")
def split_person(person_id: str, body: SplitRequest, member: dict = Depends(can("merge_entities"))):
    return _with_conn(lambda c: {"new_person_id": entities.split_person(
        c, person_id, new_name=body.new_name, identifiers=[tuple(i) for i in body.identifiers],
        company_ids=body.company_ids, actor=member["member_id"])})


# --------------------------------------------------------------- signals

@router.get("/founder-alerts")
def founder_alerts(limit: int = Query(50, ge=1, le=200), member: dict = Depends(can("view"))):
    since = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat().replace("+00:00", "Z")
    return _with_conn(lambda c: {"rows": queries.watched_founder_alerts(c, member["workspace_id"], since=since, limit=limit)},
                      read_only=True)


@router.get("/signals")
def recent_signals(entity_type: str = "", signal_type: str = "", category: str = "", limit: int = Query(100, le=500),
                   member: dict = Depends(can("view"))):
    def run(conn):
        clauses, params = ["s.active=1"], []
        for column, value in (("s.entity_type", entity_type), ("s.signal_type", signal_type), ("s.category", category)):
            if value:
                clauses.append(f"{column}=?")
                params.append(value)
        rows = conn.execute(
            f"SELECT s.signal_id, s.entity_type, s.entity_id, s.signal_type, s.category, s.explanation, s.event_at, "
            f"s.detected_at, s.confidence, s.verification, s.source, COALESCE(c.name, p.full_name) AS entity_name "
            f"FROM signals s LEFT JOIN companies c ON s.entity_type='company' AND c.company_id=s.entity_id "
            f"LEFT JOIN people p ON s.entity_type='person' AND p.person_id=s.entity_id WHERE {' AND '.join(clauses)} "
            f"ORDER BY s.detected_at DESC LIMIT ?", (*params, limit)).fetchall()
        return {"rows": [dict(r) for r in rows]}
    return _with_conn(run, read_only=True)


@router.get("/signal-registry")
def signal_registry(member: dict = Depends(can("view"))):
    return {"rows": signals.registry_as_dicts()}


# --------------------------------------------------------------- scoring

@router.get("/scoring/configs")
def scoring_configs(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": scoring.list_configs(c)})


@router.post("/scoring/configs")
def create_scoring_config(body: ConfigBody, member: dict = Depends(can("manage_settings"))):
    def run(conn):
        config = scoring.create_config_version(conn, body.definition, actor=member["member_id"], note=body.note,
                                               make_default=body.make_default and bool(member.get("system_admin")))
        batches = 0
        if body.make_default and member.get("system_admin"):
            entity_type = scoring.ENTITY_FOR_KIND[config["score_kind"]]
            batches = scoring.enqueue_bulk_recompute(conn, entity_type=entity_type, reason="config_change",
                                                     config_id=config["config_id"])
        return {"config": config, "recompute_batches": batches}
    return _with_conn(run)


@router.post("/scoring/configs/{config_id}/default")
def make_default_config(config_id: str, member: dict = Depends(can("manage_settings"))):
    if not member.get("system_admin"):
        raise HTTPException(403, "Universal score defaults can only be changed by the system admin")

    def run(conn):
        scoring.set_default_config(conn, config_id, actor=member["member_id"])
        config = scoring.get_config(conn, config_id)
        return {"recompute_batches": scoring.enqueue_bulk_recompute(
            conn, entity_type=scoring.ENTITY_FOR_KIND[config["score_kind"]], reason="default_changed", config_id=config_id)}
    return _with_conn(run)


@router.get("/score-runs/{run_id}")
def score_run(run_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: scoring.run_detail(c, run_id), read_only=True)


@router.get("/score-runs/{run_id}/reproduce")
def reproduce(run_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: scoring.reproduce_run(c, run_id))


@router.post("/scoring/recompute")
def recompute(entity_type: str = "company", member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"batches": scoring.enqueue_bulk_recompute(c, entity_type=entity_type, reason="manual")})


# -------------------------------------------------------------- mandates

@router.get("/mandates")
def list_mandates(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": mandates.list_mandates(c, member["workspace_id"])})


@router.get("/mandates/templates")
def mandate_templates(member: dict = Depends(can("view"))):
    return {"templates": mandates.TEMPLATES, "fields": mandates.FIELDS, "ops": mandates.OPS,
            "composite_components": mandates.COMPOSITE_COMPONENTS,
            "team_aggregations": list(scoring.TEAM_AGGREGATIONS)}


@router.post("/mandates")
def create_mandate(body: MandateBody, member: dict = Depends(can("manage_mandates"))):
    def run(conn):
        if body.template:
            return mandates.create_from_template(conn, member["workspace_id"], body.template, actor=member["member_id"])
        return mandates.create_mandate(conn, member["workspace_id"], body.definition or {}, actor=member["member_id"],
                                       note=body.note)
    return _with_conn(run)


@router.post("/mandates/preview")
def preview_mandate(body: MandateBody, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: mandates.preview(c, member["workspace_id"], body.definition or {}), read_only=True)


@router.post("/mandates/import")
def import_mandate(body: Values, member: dict = Depends(can("manage_mandates"))):
    return _with_conn(lambda c: mandates.import_mandate(c, member["workspace_id"], body.values, actor=member["member_id"]))


@router.get("/mandates/compare")
def compare_mandates(a: str, b: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: mandates.compare(c, member["workspace_id"], a, b), read_only=True)


@router.get("/mandates/{mandate_id}")
def get_mandate(mandate_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: mandates.get_mandate(c, member["workspace_id"], mandate_id))


@router.put("/mandates/{mandate_id}")
def update_mandate(mandate_id: str, body: MandateBody, member: dict = Depends(can("manage_mandates"))):
    return _with_conn(lambda c: mandates.update_mandate(c, member["workspace_id"], mandate_id, body.definition or {},
                                                        actor=member["member_id"], note=body.note))


@router.post("/mandates/{mandate_id}/duplicate")
def duplicate_mandate(mandate_id: str, member: dict = Depends(can("manage_mandates"))):
    return _with_conn(lambda c: mandates.duplicate_mandate(c, member["workspace_id"], mandate_id, actor=member["member_id"]))


@router.post("/mandates/{mandate_id}/active")
def mandate_active(mandate_id: str, body: ActiveBody, member: dict = Depends(can("manage_mandates"))):
    return _with_conn(lambda c: mandates.set_active(c, member["workspace_id"], mandate_id, body.active,
                                                    actor=member["member_id"]) or {"active": body.active})


@router.get("/mandates/{mandate_id}/versions")
def mandate_versions(mandate_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": mandates.versions(c, member["workspace_id"], mandate_id)})


@router.get("/mandates/{mandate_id}/export")
def export_mandate(mandate_id: str, member: dict = Depends(can("export"))):
    return _with_conn(lambda c: mandates.export_mandate(c, member["workspace_id"], mandate_id))


@router.post("/mandates/{mandate_id}/evaluate")
def evaluate_mandate(mandate_id: str, inline: bool = False, member: dict = Depends(can("manage_mandates"))):
    def run(conn):
        mandate = mandates.get_mandate(conn, member["workspace_id"], mandate_id)
        if inline:
            return mandates.evaluate_and_store(conn, member["workspace_id"], mandate_id, limit=2000)
        return {"job_id": mandates.enqueue_refresh(conn, mandate)}
    return _with_conn(run)


# ----------------------------------------------------------- evaluations

@router.get("/review/queue")
def review_queue(entity_type: str = "company", mandate_id: str = "", limit: int = Query(50, le=200),
                 member: dict = Depends(can("evaluate"))):
    def run(conn):
        items = evaluations.review_queue(conn, member["workspace_id"], member["member_id"], entity_type=entity_type,
                                         mandate_id=mandate_id, limit=limit)
        table, pk, label = ("companies", "company_id", "name") if entity_type == "company" else ("people", "person_id", "full_name")
        for item in items:
            row = conn.execute(f"SELECT {label} AS label FROM {table} WHERE {pk}=?", (item["entity_id"],)).fetchone()
            item["label"] = row["label"] if row else ""
        return {"rows": items}
    return _with_conn(run)


@router.get("/review/{entity_type}/{entity_id}")
def review_entity(entity_type: str, entity_id: str, member: dict = Depends(can("evaluate"))):
    return _with_conn(lambda c: evaluations.review_payload(c, member["workspace_id"], member["member_id"], entity_type, entity_id))


@router.post("/review/{entity_type}/{entity_id}")
def submit_review(entity_type: str, entity_id: str, body: EvaluationBody, member: dict = Depends(can("evaluate"))):
    def run(conn):
        evaluations.submit_evaluation(conn, workspace_id=member["workspace_id"], member_id=member["member_id"],
                                      entity_type=entity_type, entity_id=entity_id, ratings=body.ratings,
                                      verdict=body.verdict, confidence=body.confidence,
                                      rejection_reasons=body.rejection_reasons, notes=body.notes, mandate_id=body.mandate_id)
        return evaluations.review_payload(conn, member["workspace_id"], member["member_id"], entity_type, entity_id)
    return _with_conn(run)


@router.get("/rubrics/{entity_type}")
def get_rubric(entity_type: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: evaluations.current_rubric(c, member["workspace_id"], entity_type))


@router.put("/rubrics/{entity_type}")
def put_rubric(entity_type: str, body: Values, member: dict = Depends(can("manage_settings"))):
    return _with_conn(lambda c: evaluations.save_rubric(c, member["workspace_id"], entity_type, body.values))


@router.post("/outcomes")
def add_outcome(body: OutcomeBody, member: dict = Depends(can("evaluate"))):
    return _with_conn(lambda c: {"label_id": evaluations.record_outcome(
        c, workspace_id=member["workspace_id"], entity_type=body.entity_type, entity_id=body.entity_id,
        label_type=body.label_type, value=body.value, occurred_at=body.occurred_at, actor=member["member_id"])})


@router.get("/training-export")
def training_export(format: str = "json", member: dict = Depends(can("export"))):
    rows = _with_conn(lambda c: evaluations.training_export(c, member["workspace_id"]))
    if format != "csv":
        return {"rows": rows}
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()) if rows else ["evaluation_id"])
    writer.writeheader()
    for row in rows:
        writer.writerow({k: dumps(v) if isinstance(v, (dict, list)) else v for k, v in row.items()})
    return StreamingResponse(iter([buffer.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=evaluation_labels.csv"})


@router.post("/comments")
def add_comment(body: CommentBody, member: dict = Depends(can("comment"))):
    return _with_conn(lambda c: evaluations.add_comment(c, workspace_id=member["workspace_id"], member_id=member["member_id"],
                                                        entity_type=body.entity_type, entity_id=body.entity_id, body=body.body))


# --------------------------------------------------------------- outreach

@router.get("/outreach")
def list_outreach(status: str = "", member: dict = Depends(can("outreach"))):
    return _with_conn(lambda c: {"rows": outreach.list_outreach(c, member["workspace_id"], status=status)})


@router.post("/outreach")
def create_outreach(body: OutreachCreate, member: dict = Depends(can("outreach"))):
    return _with_conn(lambda c: outreach.create_draft(c, workspace_id=member["workspace_id"], member_id=member["member_id"],
                                                      entity_type=body.entity_type, entity_id=body.entity_id,
                                                      person_id=body.person_id, channel=body.channel))


@router.get("/outreach/{outreach_id}")
def get_outreach(outreach_id: str, member: dict = Depends(can("outreach"))):
    return _with_conn(lambda c: outreach.get_outreach(c, member["workspace_id"], outreach_id))


@router.post("/outreach/{outreach_id}/status")
def outreach_status(outreach_id: str, body: OutreachStatus, member: dict = Depends(can("outreach"))):
    return _with_conn(lambda c: outreach.transition(c, workspace_id=member["workspace_id"], outreach_id=outreach_id,
                                                    member_id=member["member_id"], status=body.status, note=body.note,
                                                    confirm_sent=body.confirm_sent, at=body.at, draft_body=body.draft_body))


# ---------------------------------------------------------- collections

@router.get("/collections")
def list_collections(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": curation.list_collections(c, member["workspace_id"])})


@router.post("/collections")
def create_collection(body: CollectionCreate, member: dict = Depends(can("curate"))):
    return _with_conn(lambda c: curation.create_collection(c, member["workspace_id"], name=body.name,
                                                           description=body.description, actor=member["member_id"]))


@router.get("/collections/{collection_id}")
def get_collection(collection_id: str, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": curation.collection_items(c, member["workspace_id"], collection_id)})


@router.post("/collections/{collection_id}/items")
def add_collection_item(collection_id: str, body: CollectionItem, member: dict = Depends(can("curate"))):
    return _with_conn(lambda c: curation.add_item(c, member["workspace_id"], collection_id, entity_type=body.entity_type,
                                                  entity_id=body.entity_id, note=body.note, actor=member["member_id"]) or {"ok": True})


@router.delete("/collections/{collection_id}/items/{entity_type}/{entity_id}")
def remove_collection_item(collection_id: str, entity_type: str, entity_id: str, member: dict = Depends(can("curate"))):
    return _with_conn(lambda c: curation.remove_item(c, member["workspace_id"], collection_id, entity_type=entity_type,
                                                     entity_id=entity_id) or {"ok": True})


@router.get("/saved-searches")
def list_saved_searches(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": curation.list_searches(c, member["workspace_id"], member["member_id"])})


@router.post("/saved-searches")
def create_saved_search(body: SavedSearchBody, member: dict = Depends(can("curate"))):
    return _with_conn(lambda c: curation.save_search(c, member["workspace_id"], member["member_id"], name=body.name,
                                                     entity_type=body.entity_type, query=body.query, shared=body.shared))


@router.delete("/saved-searches/{search_id}")
def delete_saved_search(search_id: str, member: dict = Depends(can("curate"))):
    return _with_conn(lambda c: curation.delete_search(c, member["workspace_id"], member["member_id"], search_id) or {"ok": True})


# -------------------------------------------------------------- analytics

@router.get("/analytics/funnel")
def analytics_funnel(cohort_days: int = Query(90, ge=1, le=3650), member: dict = Depends(can("view"))):
    return _with_conn(lambda c: analytics.funnel(c, member["workspace_id"], cohort_days=cohort_days), read_only=True)


@router.get("/analytics/calibration")
def analytics_calibration(entity_type: str = "company", score_kind: str = "quality", member: dict = Depends(can("view"))):
    return _with_conn(lambda c: analytics.score_calibration(c, member["workspace_id"], entity_type=entity_type,
                                                            score_kind=score_kind), read_only=True)


@router.get("/analytics/signals")
def analytics_signals(entity_type: str = "company", member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": analytics.signal_usefulness(c, member["workspace_id"], entity_type=entity_type)},
                      read_only=True)


@router.get("/analytics/agreement")
def analytics_agreement(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: analytics.investor_agreement(c, member["workspace_id"]), read_only=True)


@router.get("/analytics/sources")
def analytics_sources(cohort_days: int = Query(90, ge=1, le=3650), member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": analytics.source_quality(c, member["workspace_id"], cohort_days=cohort_days)},
                      read_only=True)


@router.get("/analytics/spend")
def analytics_spend(days: int = Query(30, ge=1, le=365), member: dict = Depends(can("view"))):
    return _with_conn(lambda c: analytics.spend_report(c, days=days), read_only=True)


@router.get("/analytics/cost")
def analytics_cost(days: int = 90, member: dict = Depends(can("view"))):
    return _with_conn(lambda c: analytics.enrichment_cost_per_qualified(c, member["workspace_id"], days), read_only=True)


# ------------------------------------------------------------- operations

@router.get("/jobs")
def list_jobs(status: str = "", queue: str = "", member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": jobs.list_jobs(c, status=status, queue=queue), **jobs.stats(c)})


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"cancelled": jobs.cancel(c, job_id)})


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"requeued": jobs.retry_dead(c, job_id)})


@router.post("/jobs/run")
def run_jobs_now(max_jobs: int = Query(25, ge=1, le=200), member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"results": jobs.run_pending(c, max_jobs=max_jobs)})


@router.post("/tick")
def tick(member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: pipeline.tick(c))


@router.get("/storage")
def storage(member: dict = Depends(can("view"))):
    """Where the bytes go, and what is pruned or bounded."""
    return _with_conn(lambda c: maintenance.storage_report(c), read_only=True)


@router.get("/duplicates")
def duplicates(limit: int = Query(100, le=500), member: dict = Depends(can("view"))):
    return _with_conn(lambda c: maintenance.duplicate_candidates(c, limit), read_only=True)


@router.post("/maintenance/run")
def run_maintenance(member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"pruned": maintenance.prune(c)})


@router.post("/rdap/run")
def run_rdap(limit: int = Query(40, ge=1, le=200), member: dict = Depends(can("run_jobs"))):
    return _with_conn(lambda c: {"job_id": jobs.enqueue(c, "domain_verification", "rdap_lookup", {"limit": limit},
                                                        coalesce_key="rdap_lookup:manual")})


@router.get("/settings")
def get_settings(member: dict = Depends(can("view"))):
    return _with_conn(lambda c: settings.all_settings(c))


@router.put("/settings/{key}")
def put_settings(key: str, body: Values, member: dict = Depends(can("manage_settings"))):
    if not member.get("system_admin"):
        raise HTTPException(403, "System settings can only be changed by the system admin")
    return _with_conn(lambda c: settings.put(c, key, body.values, actor=member["member_id"]))


@router.get("/audit")
def audit_log(limit: int = Query(100, le=500), member: dict = Depends(can("view"))):
    return _with_conn(lambda c: {"rows": [dict(r) for r in c.execute(
        "SELECT * FROM audit_log WHERE workspace_id=? OR workspace_id='' ORDER BY created_at DESC LIMIT ?",
        (member["workspace_id"], limit)).fetchall()]}, read_only=True)


# --------------------------------------------------------- background loop

async def background_loop(automation_enabled: Callable[[], bool] | None = None) -> None:
    """Optional in-process worker for single-service deployments.

    Off unless ``INTEL_WORKER_IN_WEB=true``. A dedicated worker
    (``python -m intel.worker``) is preferred for volume.
    """
    if not as_bool(os.getenv("INTEL_WORKER_IN_WEB", "false")):
        return
    interval = max(15, int(os.getenv("INTEL_WORKER_INTERVAL_SECONDS", "60")))
    while True:
        await asyncio.sleep(interval)
        try:
            if automation_enabled and not await asyncio.to_thread(automation_enabled):
                continue

            def cycle():
                with db.session() as conn:
                    pipeline.tick(conn)
                    jobs.run_pending(conn, max_jobs=int(os.getenv("INTEL_WORKER_BATCH", "25")))
            await asyncio.to_thread(cycle)
        except Exception as exc:
            print(f"Intel background cycle deferred: {exc}", file=sys.stderr)
