"""One repeatable move between hosts: export, import into a fresh database, verify."""

import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import transfer

ADMIN_URL = os.getenv("TEST_DATABASE_URL", "")
needs_postgres = pytest.mark.skipif(not ADMIN_URL, reason="set TEST_DATABASE_URL to a reachable Postgres to run this")


def _database(name: str) -> str:
    import psycopg

    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
        conn.execute(f'CREATE DATABASE "{name}"')
    base, _, _ = ADMIN_URL.rpartition("/")
    return f"{base}/{name}"


def _drop(name: str) -> None:
    import psycopg

    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _point_everything_at(monkeypatch, url: str) -> None:
    for name in transfer.STORE_URL_VARS:
        monkeypatch.setenv(name, url)
    monkeypatch.delenv("GLASSWING_SEPARATE_DATABASES", raising=False)


@needs_postgres
def test_export_then_import_reproduces_every_table(tmp_path, monkeypatch):
    import pandas as pd

    import web_api
    from classification_store import connect_store, upsert_classifications
    from intel import db as intel_db
    from intel import entities

    suffix = uuid.uuid4().hex[:8]
    source_name, target_name = f"transfer_src_{suffix}", f"transfer_dst_{suffix}"
    source, target = _database(source_name), _database(target_name)
    try:
        _point_everything_at(monkeypatch, source)
        assert web_api.prepare_stores() == []
        upsert_classifications(pd.DataFrame([{"domain": "moved-synthetic.ai", "routing_bucket": "review"}]))
        with connect_store() as conn:
            conn.execute("INSERT INTO movement_log(domain,from_bucket,to_bucket,source,moved_at) "
                         "VALUES ('moved-synthetic.ai','review','priority','human','2026-12-01T00:00:00Z')")
            conn.commit()
        with intel_db.session() as conn:
            company = entities.upsert_company(conn, domain="moved-synthetic.ai", name="Moved")[0]
            person = entities.upsert_person(conn, full_name="Founder Moved")[0]
            entities.link_person_company(conn, person_id=person, company_id=company, relationship_type="founder")

        archive = tmp_path / "transfer.zip"
        exported = transfer.export(archive, source)
        assert exported["rows"] > 0 and (tmp_path / "transfer.zip.sha256").exists()

        _point_everything_at(monkeypatch, target)
        imported = transfer.import_(archive, target)
        assert imported["tables"] >= exported["tables"] - 1  # schema_migrations stays the target's own
        with connect_store(read_only=True) as conn:
            assert conn.execute("SELECT routing_bucket FROM classifications WHERE domain='moved-synthetic.ai'"
                                ).fetchone()["routing_bucket"] == "review"
        with connect_store() as conn:
            # The id sequence continues past the imported rows.
            conn.execute("INSERT INTO movement_log(domain,from_bucket,to_bucket,source,moved_at) "
                         "VALUES ('next-synthetic.ai','review','priority','human','2026-12-02T00:00:00Z')")
            conn.commit()
        with intel_db.session() as conn:
            assert entities.team_for_company(conn, company)[0]["person_id"] == person
        with connect_store(read_only=True) as conn:
            # Tables a worker would otherwise create on its first run exist too.
            assert conn.execute("SELECT count(*) AS n FROM form_d_filings").fetchone()["n"] == 0

        with pytest.raises(RuntimeError, match="already holds data"):
            transfer.import_(archive, target)
        assert transfer.import_(archive, target, replace=True)["rows"] == imported["rows"]
    finally:
        _drop(source_name)
        _drop(target_name)


def test_a_changed_export_is_refused(tmp_path):
    archive = tmp_path / "transfer.zip"
    archive.write_bytes(b"not the file that was exported")
    (tmp_path / "transfer.zip.sha256").write_text("0" * 64 + "\n")
    with pytest.raises(RuntimeError, match="does not match"):
        transfer.import_(archive, "postgresql://unused")


def test_verify_checks_health_sign_in_and_dashboards():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            seen.append((self.command, self.path))
            failing = self.path == "/api/funnel"
            self.send_response(500 if failing else 200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = do_POST = _answer

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        results = dict(transfer.verify(f"http://127.0.0.1:{server.server_port}", "secret"))
    finally:
        server.shutdown()
    assert results["/api/healthz"] == 200 and results["POST /api/auth/login"] == 200
    assert results["/api/funnel"] == 500
    assert ("POST", "/api/auth/login") in seen
