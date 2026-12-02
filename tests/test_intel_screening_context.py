"""Immutable screening context for neutral extraction and mandate fit."""

from __future__ import annotations

import copy

import pytest

from intel import mandates, screening_context, workspaces


def _workspace(conn, slug: str):
    return workspaces.create_workspace(conn, slug=slug, name=slug.title())


def test_facts_only_context_contains_no_implicit_workspace_policy(intel_conn):
    context = screening_context.facts_only()
    assert context.mode == "facts_only"
    assert context.definition == {}
    assert context.to_dict() == {
        "format": screening_context.CONTEXT_FORMAT,
        "mode": "facts_only",
        "context_hash": context.context_hash,
    }
    assert intel_conn.execute("SELECT count(*) AS n FROM workspaces").fetchone()["n"] == 0


def test_mandate_context_is_an_immutable_versioned_snapshot(intel_conn):
    workspace = _workspace(intel_conn, "alpha")
    mandate = mandates.create_from_template(
        intel_conn, workspace["workspace_id"], "generalist_seed", actor="test"
    )
    context = screening_context.resolve_mandate(
        intel_conn, workspace_slug="alpha", mandate_id=mandate["mandate_id"]
    )
    original = context.definition
    edited = copy.deepcopy(original)
    edited["name"] = "Later policy"
    mandates.update_mandate(
        intel_conn, workspace["workspace_id"], mandate["mandate_id"], edited,
        actor="test",
    )

    assert context.mandate_version_id.endswith(":v1")
    assert context.definition["name"] == original["name"]
    current = screening_context.resolve_mandate(
        intel_conn, workspace_slug="alpha", mandate_id=mandate["mandate_id"]
    )
    assert current.mandate_version_id.endswith(":v2")
    assert current.context_hash != context.context_hash
    assert screening_context.ScreeningContext.from_dict(context.to_dict()) == context


def test_returned_definition_cannot_mutate_context(intel_conn):
    workspace = _workspace(intel_conn, "alpha")
    mandate = mandates.create_from_template(
        intel_conn, workspace["workspace_id"], "deep_tech", actor="test"
    )
    context = screening_context.resolve_mandate(
        intel_conn, workspace_slug="alpha", mandate_id=mandate["mandate_id"]
    )
    detached = context.definition
    detached["name"] = "Mutated by caller"
    assert context.definition["name"] == "Deep tech"


def test_mandate_context_requires_an_explicit_workspace_and_mandate(intel_conn):
    with pytest.raises(ValueError, match="workspace_slug and mandate_id"):
        screening_context.resolve_mandate(intel_conn, workspace_slug="", mandate_id="")


def test_cross_workspace_mandate_is_not_disclosed(intel_conn):
    alpha = _workspace(intel_conn, "alpha")
    _workspace(intel_conn, "beta")
    mandate = mandates.create_from_template(
        intel_conn, alpha["workspace_id"], "deep_tech", actor="test"
    )
    with pytest.raises(LookupError, match="Workspace or mandate not found"):
        screening_context.resolve_mandate(
            intel_conn, workspace_slug="beta", mandate_id=mandate["mandate_id"]
        )


def test_serialized_context_rejects_tampering(intel_conn):
    workspace = _workspace(intel_conn, "alpha")
    mandate = mandates.create_from_template(
        intel_conn, workspace["workspace_id"], "generalist_seed", actor="test"
    )
    payload = screening_context.resolve_mandate(
        intel_conn, workspace_slug="alpha", mandate_id=mandate["mandate_id"]
    ).to_dict()
    payload["definition"]["name"] = "Tampered"
    with pytest.raises(ValueError, match="context hash mismatch"):
        screening_context.ScreeningContext.from_dict(payload)


def test_serialized_context_requires_its_identity_hash():
    with pytest.raises(ValueError, match="context hash required"):
        screening_context.ScreeningContext.from_dict({
            "format": screening_context.CONTEXT_FORMAT,
            "mode": "facts_only",
        })
