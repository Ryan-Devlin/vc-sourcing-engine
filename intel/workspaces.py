"""Workspaces, members, roles and member authentication.

A workspace is one investment firm (or team) with its own mandates,
evaluations, comments, outreach, collections and saved searches. Universal
intelligence (companies, people, signals, scores) is shared; everything that
expresses an opinion or a private action is scoped to a workspace and every
query for it filters by ``workspace_id``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from typing import Any

from .entities import audit
from .util import dumps, loads, new_id, utc_now

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"view"},
    "analyst": {"view", "evaluate", "outreach", "comment", "curate", "export"},
    "admin": {"view", "evaluate", "outreach", "comment", "curate", "export", "manage_mandates", "run_jobs",
              "manage_settings", "merge_entities"},
    "owner": {"view", "evaluate", "outreach", "comment", "curate", "export", "manage_mandates", "run_jobs",
              "manage_settings", "merge_entities", "manage_members"},
}
DEFAULT_WORKSPACE_SETTINGS: dict[str, Any] = {
    "blind_review": False,
    "verdicts": ["strong_opportunity", "worth_outreach", "needs_research", "monitor", "not_thesis_fitting",
                 "not_investable", "insufficient_information"],
    "rejection_reasons": ["outside_geography", "outside_sector", "too_late_stage", "insufficient_technical_differentiation",
                          "weak_evidence", "not_actually_a_startup", "incorrect_founder_association", "duplicate_entity",
                          "insufficient_information"],
    "outreach": {"firm_intro": "", "signature": ""},
    "data_sharing": {"share_evaluations_across_workspaces": False},
    "branding": {},
}
# Neutral by default: the platform is not tied to any one firm. Each
# workspace sets its own name, logo and accent colour.
DEFAULT_BRANDING: dict[str, str] = {
    "product_name": "Sourcing Intelligence",
    "firm_name": "",
    "logo_url": "",
    "accent": "#3448c5",
}
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_DATA_IMAGE = re.compile(r"^data:image/(png|jpeg|webp|svg\+xml);base64,[A-Za-z0-9+/=]+$")


def validate_branding(value: Any) -> dict[str, str]:
    """Clean a branding payload; raise ValueError on anything unsafe."""
    if not isinstance(value, dict):
        raise ValueError("branding must be an object")
    clean: dict[str, str] = {}
    product = " ".join(str(value.get("product_name", "")).split())
    if len(product) > 40:
        raise ValueError("branding.product_name must be 40 characters or fewer")
    clean["product_name"] = product
    firm = " ".join(str(value.get("firm_name", "")).split())
    if len(firm) > 80:
        raise ValueError("branding.firm_name must be 80 characters or fewer")
    clean["firm_name"] = firm
    accent = str(value.get("accent", "") or "").strip()
    if accent and not _HEX.match(accent):
        raise ValueError("branding.accent must be a hex colour like #3448c5")
    clean["accent"] = accent.lower()
    logo = str(value.get("logo_url", "") or "").strip()
    if logo:
        # Only https images or inline raster/SVG data. An <img> never runs
        # script, but javascript:, http: (mixed content) and other schemes
        # are still refused.
        if logo.startswith("data:"):
            if len(logo) > 400_000 or not _DATA_IMAGE.match(logo):
                raise ValueError("branding.logo_url data must be a base64 png, jpeg, webp or svg under ~300 KB")
        elif not (logo.startswith("https://") and len(logo) <= 2000 and " " not in logo):
            raise ValueError("branding.logo_url must be an https:// URL or a data:image URL")
    clean["logo_url"] = logo
    return clean


def branding_for(workspace: dict[str, Any] | None) -> dict[str, str]:
    stored = ((workspace or {}).get("settings") or {}).get("branding") or {}
    merged = dict(DEFAULT_BRANDING)
    merged["firm_name"] = (workspace or {}).get("firm_name", "") or ""
    merged.update({k: v for k, v in stored.items() if k in DEFAULT_BRANDING and v})
    return merged


def _hash_passcode(passcode: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), salt, 200_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def _check_passcode(passcode: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$", 2)
    except ValueError:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", passcode.encode("utf-8"), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(candidate.hex(), digest_hex)


def get_workspace(conn, workspace_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM workspaces WHERE workspace_id=?", (workspace_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["settings"] = {**DEFAULT_WORKSPACE_SETTINGS, **loads(data.pop("settings_json"), {})}
    return data


def workspace_by_slug(conn, slug: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT workspace_id FROM workspaces WHERE slug=?", (slug,)).fetchone()
    return get_workspace(conn, row["workspace_id"]) if row else None


def create_workspace(conn, *, slug: str, name: str, firm_name: str = "", settings: dict | None = None,
                     actor: str = "system") -> dict[str, Any]:
    slug = re.sub(r"[^a-z0-9\-]+", "-", slug.lower()).strip("-")
    if not slug:
        raise ValueError("Workspace slug required")
    if workspace_by_slug(conn, slug):
        raise ValueError(f"Workspace {slug} already exists")
    workspace_id = new_id("ws")
    now = utc_now()
    conn.execute(
        "INSERT INTO workspaces(workspace_id,slug,firm_name,name,settings_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
        (workspace_id, slug, firm_name, name, dumps(settings or {}), now, now),
    )
    audit(conn, "workspace_created", entity_type="workspace", entity_id=workspace_id, actor=actor,
          workspace_id=workspace_id, after={"slug": slug, "firm_name": firm_name})
    return get_workspace(conn, workspace_id)


def update_workspace_settings(conn, workspace_id: str, values: dict[str, Any], *, actor: str) -> dict[str, Any]:
    workspace = get_workspace(conn, workspace_id)
    if not workspace:
        raise ValueError("Workspace not found")
    allowed = set(DEFAULT_WORKSPACE_SETTINGS)
    stored = loads(conn.execute("SELECT settings_json FROM workspaces WHERE workspace_id=?", (workspace_id,)).fetchone()["settings_json"], {})
    for key, value in values.items():
        if key == "branding":
            value = validate_branding(value)
        if key in allowed:
            stored[key] = value
    conn.execute("UPDATE workspaces SET settings_json=?, updated_at=? WHERE workspace_id=?",
                 (dumps(stored), utc_now(), workspace_id))
    audit(conn, "workspace_settings_updated", entity_type="workspace", entity_id=workspace_id, actor=actor,
          workspace_id=workspace_id, after=values)
    return get_workspace(conn, workspace_id)


def ensure_default_workspace(conn) -> dict[str, Any]:
    """The workspace the legacy single-password admin maps to."""
    slug = os.getenv("INTEL_DEFAULT_WORKSPACE_SLUG", "default")
    workspace = workspace_by_slug(conn, slug)
    if workspace is None:
        workspace = create_workspace(conn, slug=slug, name=os.getenv("INTEL_DEFAULT_WORKSPACE_NAME", "Default workspace"),
                                     firm_name=os.getenv("INTEL_DEFAULT_FIRM_NAME", ""))
    if not conn.execute("SELECT 1 FROM workspace_members WHERE workspace_id=? AND handle='admin'",
                        (workspace["workspace_id"],)).fetchone():
        conn.execute(
            "INSERT INTO workspace_members(member_id,workspace_id,handle,display_name,role,passcode_hash,active,created_at) "
            "VALUES (?,?,?,?,?,?,1,?)",
            (new_id("mem"), workspace["workspace_id"], "admin", "Admin", "owner", "", utc_now()),
        )
    return workspace


def admin_member(conn) -> dict[str, Any]:
    workspace = ensure_default_workspace(conn)
    row = conn.execute("SELECT * FROM workspace_members WHERE workspace_id=? AND handle='admin'",
                       (workspace["workspace_id"],)).fetchone()
    return member_dict(row)


def member_dict(row) -> dict[str, Any]:
    data = dict(row)
    data.pop("passcode_hash", None)
    data["permissions"] = sorted(ROLE_PERMISSIONS.get(data["role"], set()))
    return data


def add_member(conn, workspace_id: str, *, handle: str, display_name: str = "", role: str = "analyst",
               passcode: str = "", email: str = "", actor: str) -> dict[str, Any]:
    if role not in ROLE_PERMISSIONS:
        raise ValueError(f"Unknown role {role}")
    handle = re.sub(r"[^a-z0-9._\-]+", "", handle.lower())
    if not handle:
        raise ValueError("Handle required")
    if passcode and len(passcode) < 8:
        raise ValueError("Passcode must be at least 8 characters")
    existing = conn.execute("SELECT active FROM workspace_members WHERE workspace_id=? AND handle=?",
                            (workspace_id, handle)).fetchone()
    if existing:
        raise ValueError(f"The handle {handle} is already used in this workspace"
                         + ("" if existing["active"] else " by a removed member") + ". Choose another handle.")
    member_id = new_id("mem")
    conn.execute(
        "INSERT INTO workspace_members(member_id,workspace_id,handle,display_name,email,role,passcode_hash,active,created_at) "
        "VALUES (?,?,?,?,?,?,?,1,?)",
        (member_id, workspace_id, handle, display_name or handle, email, role,
         _hash_passcode(passcode) if passcode else "", utc_now()),
    )
    audit(conn, "member_added", entity_type="member", entity_id=member_id, actor=actor, workspace_id=workspace_id,
          after={"handle": handle, "role": role})
    return member_dict(conn.execute("SELECT * FROM workspace_members WHERE member_id=?", (member_id,)).fetchone())


def list_members(conn, workspace_id: str) -> list[dict[str, Any]]:
    return [member_dict(r) for r in conn.execute(
        "SELECT * FROM workspace_members WHERE workspace_id=? ORDER BY created_at", (workspace_id,)).fetchall()]


def get_member(conn, member_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM workspace_members WHERE member_id=? AND active=1", (member_id,)).fetchone()
    return member_dict(row) if row else None


def authenticate(conn, *, workspace_slug: str, handle: str, passcode: str) -> dict[str, Any] | None:
    workspace = workspace_by_slug(conn, workspace_slug)
    if not workspace:
        return None
    row = conn.execute("SELECT * FROM workspace_members WHERE workspace_id=? AND handle=? AND active=1",
                       (workspace["workspace_id"], handle.lower())).fetchone()
    if not row or not row["passcode_hash"] or not _check_passcode(passcode, row["passcode_hash"]):
        return None
    return member_dict(row)


def require(member: dict[str, Any], permission: str) -> None:
    if permission not in ROLE_PERMISSIONS.get(member.get("role", ""), set()):
        raise PermissionError(f"Role '{member.get('role')}' lacks permission '{permission}'")
