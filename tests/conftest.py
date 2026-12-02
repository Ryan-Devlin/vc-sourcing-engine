"""Shared test fixtures.

Database-backend selection throughout the app is driven by the presence of
`DATABASE_URL` in the environment (see db_backend.py). If a developer's shell
happens to have that variable exported (e.g., left over from Postgres work),
every test that touches classification_store would silently redirect from its
intended isolated tmp_path SQLite database to a real, possibly production,
Postgres instance -- exactly the "never combine test data with live data"
failure this project explicitly guards against. This autouse fixture removes
`DATABASE_URL` for the duration of every test; a test that specifically wants
to exercise the Postgres path can still set it back with monkeypatch inside
that test.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_ambient_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)


_INTEL_ENV = (
    "PIPELINE_DATABASE_URL", "CLASSIFICATION_DATABASE_URL", "INTEL_DATABASE_URL", "INTEL_DB_SCHEMA",
    "APIFY_ENRICHMENT_ENABLED", "APIFY_API_TOKEN", "APIFY_LINKEDIN_ACTOR_ID", "APIFY_MAPPING_VALIDATED",
    "INTEL_ENRICHMENT_PROVIDER", "INTEL_LLM_ENABLED", "INTEL_WORKER_IN_WEB", "ZONE_UNIVERSE_DATABASE_URL",
)


@pytest.fixture
def intel_conn(tmp_path, monkeypatch):
    """An isolated, migrated SQLite intel store with no ambient providers."""
    for name in _INTEL_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GLASSWING_INTEL_DB", str(tmp_path / "intel.sqlite3"))
    from intel import db, enrichment, llm, website

    for reset in (enrichment.set_provider_override, llm.set_provider_override, website.set_fetcher_override):
        reset(None)
    conn = db.connect()
    yield conn
    conn.close()
    for reset in (enrichment.set_provider_override, llm.set_provider_override, website.set_fetcher_override):
        reset(None)
