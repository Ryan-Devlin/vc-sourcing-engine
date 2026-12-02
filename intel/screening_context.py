"""Immutable identity for fact extraction and mandate-aware screening.

Workers resolve a context once at the job boundary and carry its serialized
form through asynchronous work. A mandate context contains the exact immutable
mandate version and definition that produced a decision; it never means
"whatever is active when the result comes back".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import mandates, workspaces
from .util import content_hash, dumps, loads

CONTEXT_FORMAT = "intel-screening-context/v1"
CONTEXT_MODES = frozenset({"facts_only", "mandate"})


@dataclass(frozen=True)
class ScreeningContext:
    """A hash-verified, JSON-serializable screening snapshot."""

    mode: str
    workspace_id: str = ""
    workspace_slug: str = ""
    mandate_id: str = ""
    mandate_version_id: str = ""
    definition_json: str = ""
    definition_hash: str = ""
    format: str = CONTEXT_FORMAT

    def __post_init__(self) -> None:
        if self.format != CONTEXT_FORMAT:
            raise ValueError("Unsupported screening context format")
        if self.mode not in CONTEXT_MODES:
            raise ValueError(f"Unknown screening context mode {self.mode!r}")
        if self.mode == "facts_only":
            if any((self.workspace_id, self.workspace_slug, self.mandate_id,
                    self.mandate_version_id, self.definition_json, self.definition_hash)):
                raise ValueError("facts_only context cannot contain workspace or mandate policy")
            return
        required = {
            "workspace_id": self.workspace_id,
            "workspace_slug": self.workspace_slug,
            "mandate_id": self.mandate_id,
            "mandate_version_id": self.mandate_version_id,
            "definition_json": self.definition_json,
            "definition_hash": self.definition_hash,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError(f"mandate context missing {', '.join(missing)}")
        definition = loads(self.definition_json)
        if not isinstance(definition, dict):
            raise ValueError("mandate context definition must be an object")
        if content_hash(definition) != self.definition_hash:
            raise ValueError("mandate context definition hash mismatch")

    @property
    def definition(self) -> dict[str, Any]:
        """Return a detached copy so callers cannot mutate the snapshot."""
        value = loads(self.definition_json, {})
        return loads(dumps(value), {})

    @property
    def context_hash(self) -> str:
        """Stable identity for caches, jobs and stored result provenance."""
        return self.to_dict()["context_hash"]

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "format": self.format,
            "mode": self.mode,
            "context_hash": "",
        }
        if self.mode == "mandate":
            payload.update({
                "workspace_id": self.workspace_id,
                "workspace_slug": self.workspace_slug,
                "mandate_id": self.mandate_id,
                "mandate_version_id": self.mandate_version_id,
                "definition": self.definition,
                "definition_hash": self.definition_hash,
            })
        # Hash the payload without a self-referential hash field.
        payload["context_hash"] = content_hash({**payload, "context_hash": ""})
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ScreeningContext":
        if not isinstance(payload, dict):
            raise ValueError("screening context must be an object")
        supplied_context_hash = str(payload.get("context_hash", ""))
        if not supplied_context_hash:
            raise ValueError("screening context hash required")
        expected_context_hash = content_hash({**payload, "context_hash": ""})
        if supplied_context_hash != expected_context_hash:
            raise ValueError("screening context hash mismatch")
        definition = payload.get("definition", {})
        if definition and not isinstance(definition, dict):
            raise ValueError("screening context definition must be an object")
        return cls(
            format=str(payload.get("format", "")),
            mode=str(payload.get("mode", "")),
            workspace_id=str(payload.get("workspace_id", "")),
            workspace_slug=str(payload.get("workspace_slug", "")),
            mandate_id=str(payload.get("mandate_id", "")),
            mandate_version_id=str(payload.get("mandate_version_id", "")),
            definition_json=dumps(definition) if definition else "",
            definition_hash=str(payload.get("definition_hash", "")),
        )


def facts_only() -> ScreeningContext:
    """Neutral extraction context; it is intentionally not a default fund."""
    return ScreeningContext(mode="facts_only")


def resolve_mandate(conn, *, workspace_slug: str, mandate_id: str) -> ScreeningContext:
    """Resolve one explicit workspace mandate to its current immutable version.

    There is deliberately no "choose the first active mandate" fallback. A
    worker with zero or multiple active mandates must still name the policy it
    is about to apply.
    """
    workspace_slug = str(workspace_slug or "").strip()
    mandate_id = str(mandate_id or "").strip()
    if not workspace_slug or not mandate_id:
        raise ValueError("workspace_slug and mandate_id are required for mandate screening")
    workspace = workspaces.workspace_by_slug(conn, workspace_slug)
    if workspace is None:
        raise LookupError("Workspace or mandate not found")
    try:
        mandate = mandates.get_mandate(conn, workspace["workspace_id"], mandate_id)
    except LookupError as exc:
        # Do not reveal whether a mandate exists in another workspace.
        raise LookupError("Workspace or mandate not found") from exc
    definition = mandate["definition"]
    return ScreeningContext(
        mode="mandate",
        workspace_id=workspace["workspace_id"],
        workspace_slug=workspace["slug"],
        mandate_id=mandate["mandate_id"],
        mandate_version_id=mandate["mandate_version_id"],
        definition_json=dumps(definition),
        definition_hash=content_hash(definition),
    )
