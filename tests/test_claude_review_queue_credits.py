"""The LLM review queue never pays twice for one review."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import classification_store as store
from classification_store import (
    claim_claude_review,
    connect_store,
    enqueue_claude_review,
    recover_claude_review_queue,
)

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)


def _at(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def test_a_review_claimed_elsewhere_first_is_not_claimed_again(tmp_path):
    db = tmp_path / "classifications.sqlite3"
    enqueue_claude_review("alpha-synthetic.ai", path=db)
    real = store.connect_store

    class OtherProcessWinsTheRace:
        def __init__(self, conn):
            self.conn = conn

        def __enter__(self):
            self.inner = self.conn.__enter__()
            return self

        def __exit__(self, *exc):
            return self.conn.__exit__(*exc)

        def execute(self, sql, params=()):
            if sql.startswith("UPDATE claude_review_queue SET status='reviewing'"):
                # On Postgres another replica can claim the row between this
                # process's read and its update; the update then matches nothing.
                params = (params[0], "claimed-elsewhere.invalid")
            return self.inner.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    with patch.object(store, "connect_store", lambda path=db, **kw: OtherProcessWinsTheRace(real(path, **kw))):
        assert claim_claude_review(path=db) is None


def test_restart_requeues_only_stranded_reviews_and_never_rebuys_a_saved_verdict(tmp_path):
    db = tmp_path / "classifications.sqlite3"
    for domain in ("running-synthetic.ai", "stranded-synthetic.ai", "answered-synthetic.ai"):
        enqueue_claude_review(domain, path=db)
    with connect_store(db) as conn:
        conn.execute("UPDATE claude_review_queue SET status='reviewing', started_at=? WHERE domain='running-synthetic.ai'",
                     (_at(2),))
        conn.execute("UPDATE claude_review_queue SET status='reviewing', started_at=? WHERE domain IN "
                     "('stranded-synthetic.ai','answered-synthetic.ai')", (_at(30),))
        conn.execute("INSERT INTO claude_diligence(domain,decision,updated_at) VALUES ('answered-synthetic.ai','KEEP',?)",
                     (_at(25),))
        conn.commit()
    assert recover_claude_review_queue(path=db, now=NOW) == 2
    with connect_store(db, read_only=True) as conn:
        status = {r["domain"]: r["status"] for r in conn.execute("SELECT domain, status FROM claude_review_queue")}
    assert status == {"running-synthetic.ai": "reviewing", "stranded-synthetic.ai": "queued",
                      "answered-synthetic.ai": "completed"}
