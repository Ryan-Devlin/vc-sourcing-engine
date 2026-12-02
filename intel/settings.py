"""System-level (not workspace) settings with code defaults.

Workspace-specific configuration lives on the workspace and its mandates.
These settings govern shared infrastructure: crawl thresholds, enrichment
refresh, provider budgets.
"""

from __future__ import annotations

import copy
from typing import Any

from .util import dumps, loads, utc_now

DEFAULTS: dict[str, Any] = {
    "deep_crawl": {
        # Independent of founder scoring by design: this decides who gets a
        # deeper website crawl, not who is a good founder.
        # Relevance dominates so the threshold means "promising screening
        # result". Gaps and freshness only reorder within that; on their own
        # (0.35 max) they cannot clear the 0.5 bar. Unknown relevance counts
        # as 0.5, so un-screened manual adds still qualify.
        "min_priority": 0.50,
        "max_pages": 8,
        "exploration_rate": 0.10,
        "refresh_days": 30,
        "source_cache_max_age_hours": 24,
        "respect_robots": True,
        "delay_seconds": 1.0,
        "weights": {
            "relevance": 0.55, "freshness": 0.15, "data_gap": 0.10, "founder_gap": 0.10,
            "investor_interest": 0.05, "mandate_matches": 0.05,
        },
        "cost_per_page_usd": 0.0,
    },
    "enrichment": {
        "auto_enqueue_founders": True,
        "auto_enqueue_roles": ["founder", "co_founder", "ceo", "cto"],
        "refresh_days_default": 180,
        "refresh_days_high_interest": 30,
        "refresh_days_recent_activity": 60,
        "stale_after_days": 365,
        "max_retries": 3,
    },
    "scoring": {
        "auto_recompute": True,
    },
}


def get(conn, key: str) -> Any:
    row = conn.execute("SELECT value_json FROM system_settings WHERE setting_key=?", (key,)).fetchone()
    default = copy.deepcopy(DEFAULTS.get(key))
    if not row:
        return default
    stored = loads(row["value_json"], None)
    if isinstance(default, dict) and isinstance(stored, dict):
        merged = default
        for name, value in stored.items():
            if isinstance(value, dict) and isinstance(merged.get(name), dict):
                merged[name] = {**merged[name], **value}
            else:
                merged[name] = value
        return merged
    return stored if stored is not None else default


def put(conn, key: str, value: Any, *, actor: str) -> Any:
    if key not in DEFAULTS:
        raise KeyError(f"Unknown setting {key}")
    conn.execute(
        "INSERT INTO system_settings(setting_key,value_json,updated_by,updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(setting_key) DO UPDATE SET value_json=excluded.value_json, updated_by=excluded.updated_by, "
        "updated_at=excluded.updated_at",
        (key, dumps(value), actor, utc_now()),
    )
    return get(conn, key)


def all_settings(conn) -> dict[str, Any]:
    return {key: get(conn, key) for key in DEFAULTS}
