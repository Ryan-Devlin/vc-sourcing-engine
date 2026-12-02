"""Deployable anywhere: one DATABASE_URL is enough, and no durable state on local disk."""

import json

import claude_batch
import db_backend
import runtime_control

URL = "postgresql://app:secret@db.example:5432/app"
STORES = ("PIPELINE_DATABASE_URL", "AI_SEARCH_DATABASE_URL", "ZONE_UNIVERSE_DATABASE_URL",
          "RUNTIME_CONTROL_DATABASE_URL")


def _clear(monkeypatch):
    for name in (*STORES, "DATABASE_URL", "GLASSWING_SEPARATE_DATABASES"):
        monkeypatch.delenv(name, raising=False)


def test_database_url_alone_puts_every_store_in_postgres(monkeypatch):
    _clear(monkeypatch)
    assert not any(db_backend.using_postgres(name) for name in STORES)
    monkeypatch.setenv("DATABASE_URL", URL)
    assert all(db_backend.database_url(name) == URL for name in STORES)


def test_a_stores_own_url_still_wins(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("AI_SEARCH_DATABASE_URL", "postgresql://search@other/search")
    assert db_backend.database_url("AI_SEARCH_DATABASE_URL") == "postgresql://search@other/search"
    assert db_backend.database_url("ZONE_UNIVERSE_DATABASE_URL") == URL


def test_separate_databases_restores_sqlite_for_unset_stores(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("GLASSWING_SEPARATE_DATABASES", "true")
    assert not any(db_backend.using_postgres(name) for name in STORES)
    assert db_backend.using_postgres("DATABASE_URL")


def _fake_store(monkeypatch):
    store = {}
    monkeypatch.setattr(claude_batch, "_shared_store", lambda path: path == claude_batch.BATCH_STATE)
    monkeypatch.setattr(runtime_control, "read_schedule_state", lambda key: store.get(key, ""))
    monkeypatch.setattr(runtime_control, "write_schedule_state", lambda key, value: store.__setitem__(key, value))
    return store


def test_in_flight_claude_batch_is_kept_in_the_database(monkeypatch, tmp_path):
    store = _fake_store(monkeypatch)
    monkeypatch.setattr(claude_batch, "BATCH_STATE", tmp_path / "claude_batch_state.json")
    state = claude_batch.BatchState(batch_id="msgbatch_synthetic", submitted_at="2026-12-02T00:00:00Z",
                                    domains={"c1": "alpha-synthetic.ai"}, rows={}, screening_context={})
    claude_batch.write_state(state, claude_batch.BATCH_STATE)
    assert not claude_batch.BATCH_STATE.exists()
    assert json.loads(store[claude_batch.STATE_KEY])["batch_id"] == "msgbatch_synthetic"
    assert claude_batch.read_state(claude_batch.BATCH_STATE).batch_id == "msgbatch_synthetic"


def test_a_batch_recorded_on_disk_before_the_move_is_still_read(monkeypatch, tmp_path):
    _fake_store(monkeypatch)
    monkeypatch.setattr(claude_batch, "BATCH_STATE", tmp_path / "claude_batch_state.json")
    claude_batch.BATCH_STATE.write_text(json.dumps({"batch_id": "msgbatch_old", "domains": {}, "rows": {}}))
    assert claude_batch.read_state(claude_batch.BATCH_STATE).batch_id == "msgbatch_old"


def test_a_deployed_server_refuses_the_built_in_admin_password(monkeypatch):
    from fastapi.testclient import TestClient

    import web_api

    monkeypatch.delenv("GLASSWING_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("INTEL_SESSION_SECRET", raising=False)
    monkeypatch.setenv("GLASSWING_RUNTIME_MODE", "cloud")
    client = TestClient(web_api.app)
    response = client.post("/api/auth/login", json={"password": "Glasswing"})
    assert response.status_code == 503 and "GLASSWING_ADMIN_PASSWORD" in response.json()["detail"]
    from intel import api as intel_api
    assert intel_api._secret() == b"" and intel_api._verify("mem_x.9999999999.sig") == ""

    monkeypatch.setenv("GLASSWING_ADMIN_PASSWORD", "a-long-deployment-password")
    assert client.post("/api/auth/login", json={"password": "a-long-deployment-password"}).status_code == 200
    assert intel_api._secret() != b""


def test_a_store_whose_worker_never_ran_reads_as_empty(monkeypatch, tmp_path):
    import sqlite3

    import health_monitor

    assert db_backend.is_missing_table(sqlite3.OperationalError("no such table: domains"))
    assert db_backend.is_missing_table(Exception('relation "domains" does not exist'))
    assert not db_backend.is_missing_table(Exception("connection refused"))
    empty = tmp_path / "queue.sqlite3"
    sqlite3.connect(empty).close()
    monkeypatch.setattr(health_monitor, "QUEUE_DB", empty)
    monkeypatch.delenv("PIPELINE_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    counts = {}
    try:
        health_monitor._pipeline_counts(counts)
    except Exception as exc:
        assert db_backend.is_missing_table(exc)
    assert counts == {}
