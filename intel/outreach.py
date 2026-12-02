"""Outreach drafting and tracking. Nothing is ever sent automatically.

State model::

    drafted ─► copied ─► profile_opened ─► sent (manually confirmed) ─► replied ─► meeting_booked
        └────────────────────────────────────┴──► follow_up_required ─► closed

Copying a draft or opening a LinkedIn profile is recorded as exactly that. A
record only becomes ``sent`` when a person explicitly confirms it was sent.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from . import entities, signals
from .evaluations import record_outcome
from .util import dumps, loads, new_id, utc_now
from .workspaces import get_workspace

STATUSES = ("drafted", "copied", "profile_opened", "sent", "replied", "meeting_booked", "follow_up_required", "closed")
TRANSITIONS: dict[str, set[str]] = {
    "drafted": {"copied", "profile_opened", "sent", "closed"},
    "copied": {"copied", "profile_opened", "sent", "closed"},
    "profile_opened": {"copied", "profile_opened", "sent", "closed"},
    "sent": {"replied", "follow_up_required", "meeting_booked", "closed"},
    "follow_up_required": {"sent", "replied", "meeting_booked", "closed"},
    "replied": {"meeting_booked", "follow_up_required", "closed"},
    "meeting_booked": {"follow_up_required", "closed"},
    "closed": set(),
}
DUPLICATE_WINDOW_DAYS = 180


def duplicate_warnings(conn, workspace_id: str, *, person_id: str = "", company_id: str = "") -> list[dict[str, Any]]:
    since = (datetime.now(timezone.utc) - timedelta(days=DUPLICATE_WINDOW_DAYS)).isoformat()
    rows = conn.execute(
        "SELECT o.outreach_id, o.status, o.member_id, m.display_name, o.updated_at, o.person_id, o.company_id "
        "FROM outreach_records o JOIN workspace_members m ON m.member_id=o.member_id WHERE o.workspace_id=? AND "
        "o.updated_at>=? AND o.status<>'drafted' AND ((?<>'' AND o.person_id=?) OR (?<>'' AND o.company_id=?))",
        (workspace_id, since, person_id, person_id, company_id, company_id)).fetchall()
    return [dict(r) for r in rows]


def _personalization(conn, entity_type: str, entity_id: str) -> list[dict[str, str]]:
    items = []
    for signal in signals.list_signals(conn, entity_type, entity_id)[:8]:
        if signal["explanation"]:
            items.append({"signal_type": signal["signal_type"], "text": signal["explanation"],
                          "source": (signal["evidence"][0]["source_url"] if signal["evidence"] else signal["source"])})
    return items[:4]


def create_draft(conn, *, workspace_id: str, member_id: str, entity_type: str, entity_id: str,
                 person_id: str = "", channel: str = "linkedin") -> dict[str, Any]:
    workspace = get_workspace(conn, workspace_id)
    member = conn.execute("SELECT display_name FROM workspace_members WHERE member_id=?", (member_id,)).fetchone()
    company_id = entity_id if entity_type == "company" else ""
    if entity_type == "person":
        person_id = entity_id
        link = conn.execute("SELECT company_id FROM company_people WHERE person_id=? ORDER BY confidence DESC LIMIT 1",
                            (person_id,)).fetchone()
        company_id = link["company_id"] if link else ""
    elif not person_id:
        team = entities.team_for_company(conn, entity_id)
        person_id = team[0]["person_id"] if team else ""
    person = entities.get_person(conn, person_id) if person_id else None
    company = entities.get_company(conn, company_id) if company_id else None
    hooks = _personalization(conn, "person", person_id) if person_id else []
    hooks += _personalization(conn, "company", company_id) if company_id else []
    first_name = (person["full_name"].split()[0] if person else "there")
    intro = (workspace["settings"].get("outreach") or {}).get("firm_intro", "") if workspace else ""
    signature = (workspace["settings"].get("outreach") or {}).get("signature", "") if workspace else ""
    hook_line = hooks[0]["text"] if hooks else ""
    body_lines = [f"Hi {first_name},", ""]
    if company:
        body_lines.append(f"I came across {company['name'] or company['primary_domain']}"
                          + (f" — {hook_line[0].lower() + hook_line[1:]}" if hook_line else "") + ".")
    elif hook_line:
        body_lines.append(f"I noticed {hook_line[0].lower() + hook_line[1:]}.")
    if intro:
        body_lines += ["", intro]
    body_lines += ["", "Would you be open to a short conversation?", "", signature or (member["display_name"] if member else "")]
    outreach_id = new_id("out")
    now = utc_now()
    conn.execute(
        "INSERT INTO outreach_records(outreach_id,workspace_id,member_id,entity_type,entity_id,person_id,company_id,channel,"
        "status,draft_subject,draft_body,personalization_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (outreach_id, workspace_id, member_id, entity_type, entity_id, person_id, company_id, channel, "drafted",
         f"Introduction — {company['name'] if company else (person['full_name'] if person else '')}".strip(" —"),
         "\n".join(body_lines).strip(), dumps(hooks), now, now),
    )
    _event(conn, outreach_id, "drafted", member_id, "draft created")
    record = get_outreach(conn, workspace_id, outreach_id)
    record["duplicate_warnings"] = [w for w in duplicate_warnings(conn, workspace_id, person_id=person_id, company_id=company_id)
                                    if w["outreach_id"] != outreach_id]
    record["linkedin_url"] = person["linkedin_url"] if person else ""
    return record


def _event(conn, outreach_id: str, status: str, actor: str, note: str = "") -> None:
    conn.execute("INSERT INTO outreach_events(event_id,outreach_id,status,note,actor,at) VALUES (?,?,?,?,?,?)",
                 (new_id("oev"), outreach_id, status, note[:1000], actor, utc_now()))


def get_outreach(conn, workspace_id: str, outreach_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT o.*, p.linkedin_url FROM outreach_records o LEFT JOIN people p ON p.person_id=o.person_id "
                       "WHERE o.outreach_id=? AND o.workspace_id=?", (outreach_id, workspace_id)).fetchone()
    if not row:
        raise LookupError("Outreach record not found")
    data = dict(row)
    data["personalization"] = loads(data.pop("personalization_json"), [])
    data["events"] = [dict(e) for e in conn.execute(
        "SELECT status, note, actor, at FROM outreach_events WHERE outreach_id=? ORDER BY at", (outreach_id,))]
    return data


def transition(conn, *, workspace_id: str, outreach_id: str, member_id: str, status: str, note: str = "",
               confirm_sent: bool = False, at: str = "", draft_body: str | None = None) -> dict[str, Any]:
    record = get_outreach(conn, workspace_id, outreach_id)
    if status not in STATUSES:
        raise ValueError(f"Unknown status {status}")
    if status not in TRANSITIONS[record["status"]]:
        raise ValueError(f"Cannot move outreach from {record['status']} to {status}")
    if status == "sent" and not confirm_sent:
        raise ValueError("Marking as sent requires explicit confirmation (confirm_sent=true)")
    now = utc_now()
    sets = {"status": status, "updated_at": now}
    if status == "sent":
        sets["sent_confirmed_at"] = at or now
    elif status == "replied":
        sets["replied_at"] = at or now
    elif status == "meeting_booked":
        sets["meeting_at"] = at or now
    elif status == "follow_up_required":
        sets["follow_up_at"] = at or now
    if note:
        sets["notes"] = (record["notes"] + "\n" if record["notes"] else "") + note
    if draft_body is not None and record["status"] in {"drafted", "copied", "profile_opened"}:
        sets["draft_body"] = draft_body[:10000]
    conn.execute(f"UPDATE outreach_records SET {', '.join(f'{k}=?' for k in sets)} WHERE outreach_id=?",
                 (*sets.values(), outreach_id))
    _event(conn, outreach_id, status, member_id, note)
    entity_type, entity_id = record["entity_type"], record["entity_id"]
    if status == "replied":
        record_outcome(conn, workspace_id=workspace_id, entity_type=entity_type, entity_id=entity_id,
                       label_type="outreach_response", value="replied", occurred_at=at or now, actor=member_id, source="outreach")
    elif status == "meeting_booked":
        record_outcome(conn, workspace_id=workspace_id, entity_type=entity_type, entity_id=entity_id,
                       label_type="meeting_booked", value="true", occurred_at=at or now, actor=member_id, source="outreach")
    return get_outreach(conn, workspace_id, outreach_id)


def list_outreach(conn, workspace_id: str, *, status: str = "", limit: int = 200) -> list[dict[str, Any]]:
    clause = "AND o.status=?" if status else ""
    params = (workspace_id, status, int(limit)) if status else (workspace_id, int(limit))
    rows = conn.execute(
        f"SELECT o.*, p.full_name, p.linkedin_url, c.name AS company_name, c.primary_domain, m.display_name FROM outreach_records o "
        f"LEFT JOIN people p ON p.person_id=o.person_id LEFT JOIN companies c ON c.company_id=o.company_id "
        f"JOIN workspace_members m ON m.member_id=o.member_id WHERE o.workspace_id=? {clause} "
        f"ORDER BY o.updated_at DESC LIMIT ?", params).fetchall()
    return [{**dict(r), "personalization": loads(r["personalization_json"], [])} for r in rows]
