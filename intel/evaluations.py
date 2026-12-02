"""Investor evaluations, blind review, outcome labels, comments, label export.

Blind review
------------
When a workspace has ``blind_review`` on, ``review_payload`` builds the entity
view from an explicit **whitelist** of non-score fields until the requesting
member has saved their own evaluation. Scores, contribution breakdowns,
thesis fit, other members' verdicts and comments are not in the payload at
all — not hidden by the client, absent from the response.

Labels
------
Evaluations are versioned training data: each revision stores the ratings,
the score and mandate versions the investor could see (or could not, if
blind), and an evidence snapshot. Outcomes (reply, meeting, diligence, IC,
investment) are separate ``outcome_labels`` and never conflated with interest.
An entity nobody rated is *unlabelled*, never a negative example.
"""

from __future__ import annotations

import copy
from typing import Any

from . import entities, scoring, signals
from .util import dumps, eastern_today, loads, new_id, utc_now
from .workspaces import get_workspace

RATING_SCALE = (1, 2, 3, 4, 5)
INSUFFICIENT = "insufficient_information"
DEFAULT_RUBRICS: dict[str, dict[str, Any]] = {
    "person": {"criteria": [
        {"id": "overall", "label": "Overall founder attractiveness"},
        {"id": "technical_capability", "label": "Technical capability"},
        {"id": "domain_expertise", "label": "Domain expertise"},
        {"id": "entrepreneurial_potential", "label": "Entrepreneurial potential"},
        {"id": "relevant_experience", "label": "Relevant professional experience"},
        {"id": "evidence_strength", "label": "Strength of evidence"},
        {"id": "outreach_interest", "label": "Outreach interest"},
    ]},
    "company": {"criteria": [
        {"id": "overall", "label": "Overall investment attractiveness"},
        {"id": "product_differentiation", "label": "Product differentiation"},
        {"id": "market_opportunity", "label": "Market opportunity"},
        {"id": "technical_defensibility", "label": "Technical defensibility"},
        {"id": "mandate_alignment", "label": "Investment mandate alignment"},
        {"id": "stage_suitability", "label": "Stage suitability"},
        {"id": "commercial_potential", "label": "Commercial potential"},
        {"id": "outreach_interest", "label": "Outreach interest"},
    ]},
}
OUTCOME_TYPES = ("investor_interest", "outreach_response", "meeting_booked", "diligence_initiated",
                 "investment_committee_review", "investment_completed", "investment_performance")


# ------------------------------------------------------------------ rubrics

def current_rubric(conn, workspace_id: str, entity_type: str) -> dict[str, Any]:
    if entity_type not in DEFAULT_RUBRICS:
        raise ValueError("entity_type must be person or company")
    row = conn.execute(
        "SELECT * FROM evaluation_rubrics WHERE workspace_id=? AND entity_type=? ORDER BY version DESC LIMIT 1",
        (workspace_id, entity_type)).fetchone()
    if row:
        return {**dict(row), "definition": loads(row["definition_json"], {})}
    return save_rubric(conn, workspace_id, entity_type, copy.deepcopy(DEFAULT_RUBRICS[entity_type]))


def save_rubric(conn, workspace_id: str, entity_type: str, definition: dict[str, Any]) -> dict[str, Any]:
    criteria = definition.get("criteria") or []
    ids = [c.get("id") for c in criteria]
    if not criteria or len(ids) != len(set(ids)) or not all(ids):
        raise ValueError("Rubric criteria need unique ids")
    latest = conn.execute("SELECT MAX(version) AS v FROM evaluation_rubrics WHERE workspace_id=? AND entity_type=?",
                          (workspace_id, entity_type)).fetchone()["v"]
    version = int(latest or 0) + 1
    rubric_id = f"rub_{workspace_id}_{entity_type}_v{version}"
    conn.execute(
        "INSERT INTO evaluation_rubrics(rubric_id,workspace_id,entity_type,version,definition_json,created_at) "
        "VALUES (?,?,?,?,?,?)", (rubric_id, workspace_id, entity_type, version, dumps(definition), utc_now()))
    return {"rubric_id": rubric_id, "workspace_id": workspace_id, "entity_type": entity_type, "version": version,
            "definition": definition}


# ----------------------------------------------------------- entity views

def _entity_exists(conn, entity_type: str, entity_id: str) -> bool:
    table, pk = ("people", "person_id") if entity_type == "person" else ("companies", "company_id")
    return bool(conn.execute(f"SELECT 1 FROM {table} WHERE {pk}=?", (entity_id,)).fetchone())


def _blind_safe_profile(conn, entity_type: str, entity_id: str) -> dict[str, Any]:
    """Whitelisted, score-free view of an entity."""
    if entity_type == "person":
        person = entities.get_person(conn, entity_id) or {}
        allowed = ("person_id", "full_name", "headline", "biography", "location", "linkedin_url", "aliases",
                   "data_completeness", "created_at")
        profile = {k: person.get(k) for k in allowed}
        profile["employment"] = [dict(r) for r in conn.execute(
            "SELECT organization,title,start_date,end_date,is_current,verification,source FROM employment_history "
            "WHERE person_id=? ORDER BY is_current DESC, start_date DESC", (entity_id,))]
        profile["education"] = [dict(r) for r in conn.execute(
            "SELECT institution,degree,field_of_study,end_year,verification,source FROM education_history WHERE person_id=?",
            (entity_id,))]
        profile["companies"] = [{k: c.get(k) for k in ("company_id", "company_name", "primary_domain", "relationship_type", "title")}
                                for c in entities.companies_for_person(conn, entity_id)]
    else:
        company = entities.get_company(conn, entity_id) or {}
        allowed = ("company_id", "name", "primary_domain", "description", "sector", "sectors", "business_model",
                   "customer_types", "hq_country", "founded_on", "funding_stage", "product_maturity",
                   "data_completeness", "first_observed_at")
        profile = {k: company.get(k) for k in allowed}
        profile["team"] = [{k: m.get(k) for k in ("person_id", "full_name", "relationship_type", "title", "linkedin_url")}
                           for m in entities.team_for_company(conn, entity_id)]
        profile["funding"] = [dict(r) for r in conn.execute(
            "SELECT round_type,amount_usd,announced_on,source FROM funding_events WHERE company_id=?", (entity_id,))]
    # Signals are evidence, not scores: facts and dates only, no strength or
    # weights, so they cannot be used to back out a number.
    profile["evidence"] = [
        {"signal_type": s["signal_type"], "label": s["label"], "explanation": s["explanation"], "event_at": s["event_at"],
         "verification": s["verification"], "evidence": s["evidence"]}
        for s in signals.list_signals(conn, entity_type, entity_id)
    ]
    return profile


def has_submitted(conn, workspace_id: str, member_id: str, entity_type: str, entity_id: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM investor_evaluations WHERE workspace_id=? AND member_id=? AND entity_type=? AND entity_id=?",
        (workspace_id, member_id, entity_type, entity_id)).fetchone())


def review_payload(conn, workspace_id: str, member_id: str, entity_type: str, entity_id: str) -> dict[str, Any]:
    if not _entity_exists(conn, entity_type, entity_id):
        raise LookupError("Entity not found")
    workspace = get_workspace(conn, workspace_id)
    blind = bool(workspace and workspace["settings"].get("blind_review"))
    submitted = has_submitted(conn, workspace_id, member_id, entity_type, entity_id)
    payload: dict[str, Any] = {
        "entity_type": entity_type, "entity_id": entity_id, "blind_mode": blind, "submitted": submitted,
        "revealed": (not blind) or submitted, "rubric": current_rubric(conn, workspace_id, entity_type),
        "profile": _blind_safe_profile(conn, entity_type, entity_id),
        "verdicts": workspace["settings"]["verdicts"] if workspace else [],
        "rejection_reasons": workspace["settings"]["rejection_reasons"] if workspace else [],
    }
    if submitted:
        payload["my_evaluation"] = get_evaluation(conn, workspace_id, member_id, entity_type, entity_id)
    if payload["revealed"]:
        payload["scores"] = scoring.latest_runs(conn, entity_type, entity_id)
        payload["mandate_evaluations"] = _mandate_summaries(conn, workspace_id, entity_type, entity_id)
        payload["team_evaluations"] = list_evaluations(conn, workspace_id, entity_type, entity_id)
        payload["comments"] = list_comments(conn, workspace_id, entity_type, entity_id)
    return payload


def _mandate_summaries(conn, workspace_id: str, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    if entity_type != "company":
        return []
    rows = conn.execute(
        "SELECT me.*, m.name FROM mandate_evaluations me JOIN mandates m ON m.mandate_id=me.mandate_id "
        "JOIN mandate_versions v ON v.mandate_id=m.mandate_id AND v.version=m.current_version "
        "WHERE me.workspace_id=? AND me.entity_type='company' AND me.entity_id=? AND me.is_latest=1 "
        "AND me.mandate_version_id=v.mandate_version_id AND m.active=1 AND m.archived=0",
        (workspace_id, entity_id)).fetchall()
    return [{"mandate_id": r["mandate_id"], "name": r["name"], "mandate_version_id": r["mandate_version_id"],
             "eligibility": r["eligibility"], "thesis_fit": r["thesis_fit"], "composite": r["composite"],
             "result": loads(r["result_json"], {})} for r in rows]


# -------------------------------------------------------------- evaluations

def _score_snapshot(conn, workspace_id: str, entity_type: str, entity_id: str, mandate_id: str) -> dict[str, Any]:
    runs = scoring.latest_runs(conn, entity_type, entity_id)
    snapshot = {kind: {"run_id": r["run_id"], "config_id": r["config_id"], "score": r["score"], "state": r["state"],
                       "coverage": r["coverage"], "engine_version": r["engine_version"]} for kind, r in runs.items()}
    if mandate_id:
        row = conn.execute(
            "SELECT evaluation_id, mandate_version_id, eligibility, thesis_fit, composite FROM mandate_evaluations "
            "WHERE workspace_id=? AND mandate_id=? AND entity_id=? AND is_latest=1", (workspace_id, mandate_id, entity_id)).fetchone()
        if row:
            snapshot["mandate"] = dict(row)
    return snapshot


def submit_evaluation(conn, *, workspace_id: str, member_id: str, entity_type: str, entity_id: str,
                      ratings: dict[str, Any], verdict: str, confidence: int | None = None,
                      rejection_reasons: list[str] | None = None, notes: str = "", mandate_id: str = "") -> dict[str, Any]:
    if not _entity_exists(conn, entity_type, entity_id):
        raise LookupError("Entity not found")
    workspace = get_workspace(conn, workspace_id)
    rubric = current_rubric(conn, workspace_id, entity_type)
    valid_ids = {c["id"] for c in rubric["definition"]["criteria"]}
    clean_ratings: dict[str, Any] = {}
    for key, value in (ratings or {}).items():
        if key not in valid_ids:
            raise ValueError(f"Unknown rubric criterion {key}")
        if value == INSUFFICIENT:
            clean_ratings[key] = INSUFFICIENT
        elif isinstance(value, (int, float)) and int(value) in RATING_SCALE and float(value) == int(value):
            clean_ratings[key] = int(value)
        else:
            raise ValueError(f"Rating for {key} must be 1-5 or '{INSUFFICIENT}'")
    if verdict not in workspace["settings"]["verdicts"]:
        raise ValueError(f"Unknown verdict {verdict}")
    reasons = list(dict.fromkeys(rejection_reasons or []))
    unknown_reasons = set(reasons) - set(workspace["settings"]["rejection_reasons"])
    if unknown_reasons:
        raise ValueError(f"Unknown rejection reasons: {sorted(unknown_reasons)}")
    if confidence is not None and not (1 <= int(confidence) <= 5):
        raise ValueError("confidence must be 1-5")
    mandate_version_id = ""
    if mandate_id:
        row = conn.execute("SELECT current_version FROM mandates WHERE mandate_id=? AND workspace_id=?",
                           (mandate_id, workspace_id)).fetchone()
        if not row:
            raise LookupError("Mandate not found")
        mandate_version_id = f"{mandate_id}:v{row['current_version']}"
    existing = conn.execute(
        "SELECT * FROM investor_evaluations WHERE workspace_id=? AND member_id=? AND entity_type=? AND entity_id=?",
        (workspace_id, member_id, entity_type, entity_id)).fetchone()
    # Blind means: this member had not seen scores when forming this
    # judgement. True only for a first submission in a blind workspace.
    blind = bool(workspace["settings"].get("blind_review")) and existing is None
    now = utc_now()
    snapshot = _score_snapshot(conn, workspace_id, entity_type, entity_id, mandate_id)
    evidence = {"signal_ids": [s["signal_id"] for s in signals.list_signals(conn, entity_type, entity_id)],
                "profile": _blind_safe_profile(conn, entity_type, entity_id)}
    payload = {"ratings": clean_ratings, "verdict": verdict, "confidence": confidence, "rejection_reasons": reasons,
               "notes": notes, "mandate_id": mandate_id, "mandate_version_id": mandate_version_id,
               "rubric_id": rubric["rubric_id"], "blind": blind, "score_snapshot": snapshot}
    if existing is None:
        evaluation_id = new_id("ev")
        revision = 1
        conn.execute(
            "INSERT INTO investor_evaluations(evaluation_id,workspace_id,member_id,entity_type,entity_id,mandate_id,"
            "mandate_version_id,rubric_id,ratings_json,verdict,confidence,rejection_reasons_json,notes,blind,"
            "score_snapshot_json,evidence_snapshot_json,revision,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (evaluation_id, workspace_id, member_id, entity_type, entity_id, mandate_id, mandate_version_id,
             rubric["rubric_id"], dumps(clean_ratings), verdict, confidence, dumps(reasons), notes, int(blind),
             dumps(snapshot), dumps(evidence), revision, now, now),
        )
    else:
        evaluation_id = existing["evaluation_id"]
        revision = int(existing["revision"]) + 1
        # The original blind flag is kept on the evaluation; each revision
        # records its own (always non-blind after the reveal).
        conn.execute(
            "UPDATE investor_evaluations SET mandate_id=?, mandate_version_id=?, rubric_id=?, ratings_json=?, verdict=?, "
            "confidence=?, rejection_reasons_json=?, notes=?, score_snapshot_json=?, evidence_snapshot_json=?, revision=?, "
            "updated_at=? WHERE evaluation_id=?",
            (mandate_id, mandate_version_id, rubric["rubric_id"], dumps(clean_ratings), verdict, confidence,
             dumps(reasons), notes, dumps(snapshot), dumps(evidence), revision, now, evaluation_id),
        )
    conn.execute(
        "INSERT INTO evaluation_revisions(revision_id,evaluation_id,revision,payload_json,changed_by,changed_at) "
        "VALUES (?,?,?,?,?,?)", (new_id("evr"), evaluation_id, revision, dumps(payload), member_id, now),
    )
    if verdict in {"strong_opportunity", "worth_outreach"}:
        record_outcome(conn, workspace_id=workspace_id, entity_type=entity_type, entity_id=entity_id,
                       label_type="investor_interest", value=verdict, actor=member_id, source="evaluation")
    entities.audit(conn, "evaluation_submitted", entity_type=entity_type, entity_id=entity_id, actor=member_id,
                   workspace_id=workspace_id, after={"evaluation_id": evaluation_id, "revision": revision, "blind": blind})
    return get_evaluation(conn, workspace_id, member_id, entity_type, entity_id)


def _evaluation_dict(row) -> dict[str, Any]:
    data = dict(row)
    data["ratings"] = loads(data.pop("ratings_json"), {})
    data["rejection_reasons"] = loads(data.pop("rejection_reasons_json"), [])
    data["score_snapshot"] = loads(data.pop("score_snapshot_json"), {})
    data.pop("evidence_snapshot_json", None)
    data["blind"] = bool(data["blind"])
    return data


def get_evaluation(conn, workspace_id: str, member_id: str, entity_type: str, entity_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM investor_evaluations WHERE workspace_id=? AND member_id=? AND entity_type=? AND entity_id=?",
        (workspace_id, member_id, entity_type, entity_id)).fetchone()
    if not row:
        return None
    data = _evaluation_dict(row)
    data["revisions"] = [{**dict(r), "payload": loads(r["payload_json"], {})} for r in conn.execute(
        "SELECT revision, changed_by, changed_at, payload_json FROM evaluation_revisions WHERE evaluation_id=? ORDER BY revision",
        (row["evaluation_id"],))]
    for rev in data["revisions"]:
        rev.pop("payload_json", None)
    return data


def list_evaluations(conn, workspace_id: str, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT e.*, m.display_name FROM investor_evaluations e JOIN workspace_members m ON m.member_id=e.member_id "
        "WHERE e.workspace_id=? AND e.entity_type=? AND e.entity_id=? ORDER BY e.updated_at DESC",
        (workspace_id, entity_type, entity_id)).fetchall()
    return [_evaluation_dict(r) for r in rows]


def review_queue(conn, workspace_id: str, member_id: str, *, entity_type: str = "company", mandate_id: str = "",
                 limit: int = 50, exploration_share: float = 0.2, seed: str = "") -> list[dict[str, Any]]:
    """Unreviewed entities for this member: top-ranked plus an exploration
    slice drawn from lower ranks, to limit selection bias in the labels."""
    import random

    if entity_type == "company" and mandate_id:
        rows = conn.execute(
            "SELECT me.entity_id AS id, me.composite AS rank_value FROM mandate_evaluations me WHERE me.workspace_id=? "
            "AND me.mandate_id=? AND me.is_latest=1 AND me.eligibility<>'ineligible' AND NOT EXISTS (SELECT 1 FROM "
            "investor_evaluations e WHERE e.workspace_id=? AND e.member_id=? AND e.entity_type='company' AND e.entity_id=me.entity_id) "
            "ORDER BY me.composite DESC", (workspace_id, mandate_id, workspace_id, member_id)).fetchall()
    else:
        table, pk = ("people", "person_id") if entity_type == "person" else ("companies", "company_id")
        rows = conn.execute(
            f"SELECT {pk} AS id, quality_score AS rank_value FROM {table} t WHERE status='active' AND NOT EXISTS (SELECT 1 "
            f"FROM investor_evaluations e WHERE e.workspace_id=? AND e.member_id=? AND e.entity_type=? AND e.entity_id=t.{pk}) "
            f"ORDER BY COALESCE(quality_score,-1) DESC LIMIT 5000", (workspace_id, member_id, entity_type)).fetchall()
    ids = [r["id"] for r in rows]
    explore_n = int(round(limit * exploration_share))
    top = ids[: limit - explore_n]
    rest = ids[limit - explore_n:]
    random.Random(seed or f"{member_id}:{eastern_today()}").shuffle(rest)
    picked = [{"entity_type": entity_type, "entity_id": i, "queue": "ranked"} for i in top]
    picked += [{"entity_type": entity_type, "entity_id": i, "queue": "exploration"} for i in rest[:explore_n]]
    return picked


# ------------------------------------------------------------------ outcomes

def record_outcome(conn, *, workspace_id: str, entity_type: str, entity_id: str, label_type: str, value: str = "true",
                   occurred_at: str = "", actor: str, source: str = "manual") -> str:
    if label_type not in OUTCOME_TYPES:
        raise ValueError(f"label_type must be one of {OUTCOME_TYPES}")
    label_id = new_id("lbl")
    conn.execute(
        "INSERT INTO outcome_labels(label_id,workspace_id,entity_type,entity_id,label_type,value,occurred_at,recorded_by,"
        "source,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (label_id, workspace_id, entity_type, entity_id, label_type, str(value), occurred_at or utc_now(), actor, source,
         utc_now()),
    )
    return label_id


def training_export(conn, workspace_id: str) -> list[dict[str, Any]]:
    """One row per evaluation revision-1 (independent judgement) with the
    score snapshot the investor had and every outcome label recorded since.

    Unrated entities are excluded by design: no rating is not a 'no'.
    """
    rows = conn.execute(
        "SELECT * FROM investor_evaluations WHERE workspace_id=? ORDER BY created_at", (workspace_id,)).fetchall()
    exported = []
    for row in rows:
        first = conn.execute("SELECT payload_json FROM evaluation_revisions WHERE evaluation_id=? AND revision=1",
                             (row["evaluation_id"],)).fetchone()
        first_payload = loads(first["payload_json"], {}) if first else {}
        outcomes = [dict(o) for o in conn.execute(
            "SELECT label_type, value, occurred_at, source FROM outcome_labels WHERE workspace_id=? AND entity_type=? AND entity_id=?",
            (workspace_id, row["entity_type"], row["entity_id"]))]
        explored = conn.execute(
            "SELECT 1 FROM website_crawls WHERE company_id=? AND reason='exploration'", (row["entity_id"],)).fetchone()
        exported.append({
            "evaluation_id": row["evaluation_id"], "member_id": row["member_id"], "entity_type": row["entity_type"],
            "entity_id": row["entity_id"], "blind": bool(row["blind"]), "mandate_version_id": row["mandate_version_id"],
            "rubric_id": row["rubric_id"], "first_verdict": first_payload.get("verdict"),
            "first_ratings": first_payload.get("ratings"), "current_verdict": row["verdict"],
            "current_ratings": loads(row["ratings_json"], {}), "rejection_reasons": loads(row["rejection_reasons_json"], []),
            "score_snapshot_at_first_rating": first_payload.get("score_snapshot"), "revisions": int(row["revision"]),
            "outcomes": outcomes, "from_exploration_queue": bool(explored), "evaluated_at": row["created_at"],
        })
    return exported


# ------------------------------------------------------------------ comments

def add_comment(conn, *, workspace_id: str, member_id: str, entity_type: str, entity_id: str, body: str) -> dict[str, Any]:
    body = str(body or "").strip()
    if not body:
        raise ValueError("Comment body required")
    comment_id = new_id("cmt")
    now = utc_now()
    conn.execute(
        "INSERT INTO comments(comment_id,workspace_id,member_id,entity_type,entity_id,body,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)", (comment_id, workspace_id, member_id, entity_type, entity_id, body[:5000], now, now))
    return {"comment_id": comment_id, "body": body, "created_at": now}


def list_comments(conn, workspace_id: str, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(
        "SELECT c.comment_id, c.member_id, m.display_name, c.body, c.created_at FROM comments c JOIN workspace_members m "
        "ON m.member_id=c.member_id WHERE c.workspace_id=? AND c.entity_type=? AND c.entity_id=? AND c.deleted=0 "
        "ORDER BY c.created_at", (workspace_id, entity_type, entity_id))]
