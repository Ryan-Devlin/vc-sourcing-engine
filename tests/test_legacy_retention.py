"""Screening-store retention: report first, keep human reviews, tombstone the rest."""

import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd

import legacy_retention
from classification_store import connect_store, upsert_classifications

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat().replace("+00:00", "Z")


ROWS = {
    # domain: (bucket, age in days)
    "old-reject-synthetic.ai": ("reject", 60),
    "new-reject-synthetic.ai": ("reject", 10),
    "old-review-synthetic.ai": ("review", 100),
    "new-review-synthetic.ai": ("priority", 50),
    "labelled-synthetic.ai": ("priority", 200),
    "tracked-synthetic.ai": ("review", 200),
    "queued-synthetic.ai": ("review", 200),
}


def _store(tmp_path):
    db = tmp_path / "classifications.sqlite3"
    upsert_classifications(pd.DataFrame([{"domain": d, "routing_bucket": b} for d, (b, _) in ROWS.items()]), db)
    with connect_store(db) as conn:
        for domain, (_, age) in ROWS.items():
            conn.execute("UPDATE classifications SET classified_at=? WHERE domain=?", (_ago(age), domain))
        conn.execute("INSERT INTO tracked_domains(domain,tracked_at) VALUES ('tracked-synthetic.ai',?)", (_ago(1),))
        conn.execute("INSERT INTO claude_review_queue(domain,status,requested_at) VALUES ('queued-synthetic.ai','queued',?)",
                     (_ago(1),))
        conn.execute("INSERT INTO claude_diligence(domain,decision,updated_at) VALUES ('old-review-synthetic.ai','KEEP',?)",
                     (_ago(5),))
        conn.execute("INSERT INTO training_labels(domain,label,source,labeled_at) VALUES "
                     "('old-review-synthetic.ai','yes','claude',?)", (_ago(5),))
        conn.commit()
    queue = tmp_path / "queue.sqlite3"
    with sqlite3.connect(queue) as conn:
        conn.execute("CREATE TABLE domains(domain TEXT PRIMARY KEY,status TEXT,classification TEXT,"
                     "last_error TEXT,next_attempt_at TEXT)")
        conn.executemany("INSERT INTO domains VALUES (?,'complete','x','','')", [(d,) for d in ROWS])
    stores = {"queue_db": queue, "ai_search_db": tmp_path / "none-ai.sqlite3", "zone_db": tmp_path / "none-zone.sqlite3",
              "data_root": tmp_path}
    return db, queue, stores


def _protected():
    return {"labelled-synthetic.ai"}


def test_report_counts_what_would_go_and_deletes_nothing(tmp_path, monkeypatch):
    db, _, _ = _store(tmp_path)
    monkeypatch.delenv("LEGACY_RETENTION_APPLY", raising=False)
    with patch.object(legacy_retention, "protected_training_domains", _protected):
        result = legacy_retention.report(now=NOW, path=db)
    assert result["mode"] == "report_only"
    assert result["due_rows"] == 2
    assert {b: c["rows"] for b, c in result["due_by_bucket"].items()} == {"reject": 1, "review": 1}
    assert result["claude_verdicts_among_due"] == 1
    assert result["kept_domains"] == 3
    with connect_store(db, read_only=True) as conn:
        assert conn.execute("SELECT count(*) AS n FROM classifications").fetchone()["n"] == len(ROWS)


def test_apply_tombstones_and_deletes_only_unreviewed_old_rows(tmp_path):
    db, queue, stores = _store(tmp_path)
    with patch.object(legacy_retention, "protected_training_domains", _protected), \
         patch("rejection_cleanup.protected_training_domains", _protected):
        totals = legacy_retention.apply(now=NOW, path=db, stores=stores)
    assert (totals["domains"], totals["classification_rows"], totals["claude_verdicts"]) == (2, 2, 1)
    with connect_store(db, read_only=True) as conn:
        left = {row["domain"] for row in conn.execute("SELECT domain FROM classifications")}
        tombstones = {row["domain"]: row["reason"] for row in conn.execute("SELECT domain, reason FROM automated_exclusions")}
        labels = conn.execute("SELECT count(*) AS n FROM training_labels").fetchone()["n"]
    assert left == set(ROWS) - {"old-reject-synthetic.ai", "old-review-synthetic.ai"}
    assert set(tombstones) == {"old-reject-synthetic.ai", "old-review-synthetic.ai"}
    assert all(reason.startswith("retention:") for reason in tombstones.values())
    assert labels == 0  # the machine label went with the row
    with sqlite3.connect(queue) as conn:
        status = dict(conn.execute("SELECT domain, status FROM domains").fetchall())
    # The queue row stays, discarded, so CertStream never re-queues the domain.
    assert status["old-reject-synthetic.ai"] == "discarded" and status["labelled-synthetic.ai"] == "complete"
    # Running again finds nothing new.
    with patch.object(legacy_retention, "protected_training_domains", _protected), \
         patch("rejection_cleanup.protected_training_domains", _protected):
        assert legacy_retention.apply(now=NOW, path=db, stores=stores)["domains"] == 0


def test_daily_run_only_deletes_when_switched_on(tmp_path, monkeypatch):
    db, _, stores = _store(tmp_path)
    monkeypatch.setattr(legacy_retention, "REPORT_PATH", tmp_path / "report.json")
    monkeypatch.setattr(legacy_retention, "CLASSIFICATION_DB", db)
    calls = []
    monkeypatch.setattr(legacy_retention, "report", lambda now=None: {"due_rows": 2})
    monkeypatch.setattr(legacy_retention, "apply", lambda now=None: calls.append(1) or {"domains": 2})
    monkeypatch.delenv("LEGACY_RETENTION_APPLY", raising=False)
    assert "deleted" not in legacy_retention.run_daily(now=NOW) and calls == []
    monkeypatch.setenv("LEGACY_RETENTION_APPLY", "true")
    assert legacy_retention.run_daily(now=NOW)["deleted"] == {"domains": 2} and calls == [1]
    assert legacy_retention.latest_report()["due_rows"] == 2


def test_retention_status_is_admin_only(tmp_path, monkeypatch, intel_conn):
    from fastapi.testclient import TestClient

    import web_api

    monkeypatch.delenv("GLASSWING_ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr(legacy_retention, "REPORT_PATH", tmp_path / "report.json")
    client = TestClient(web_api.app)
    assert client.get("/api/retention").status_code == 401
    assert client.post("/api/auth/login", json={"password": "Glasswing"}).status_code == 200
    body = client.get("/api/retention").json()
    assert body["legacy_mode"] == "report_only" and body["legacy"] is None
    assert body["intel"]["enabled"] is True and body["intel"]["due_now"] == 0
