"""Paid Claude calls count against the cap even when the classifier run fails.

A failing run used to return without recording anything, so the same
high-scoring domains were re-bought every attempt interval while the daily
cap never tripped and the retry cooldown never started.
"""

import json
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import patch

import continuous_pipeline


def _run(tmp_path, monkeypatch, behaviour):
    conn = sqlite3.connect(tmp_path / "queue.sqlite3")
    conn.execute("CREATE TABLE claude_calls (called_at TEXT NOT NULL, domain TEXT NOT NULL)")
    filtered, llm = tmp_path / "filtered", tmp_path / "llm"
    filtered.mkdir()
    llm.mkdir()
    (filtered / "all_screened.csv").write_text("domain\nalpha-synthetic.ai\n", encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic")
    monkeypatch.setattr(continuous_pipeline, "_last_claude_attempt", 0.0)

    def fake_subprocess(command):
        report = Path(command[command.index("--attempt-report") + 1])
        behaviour(report)

    reopened = sqlite3.connect(tmp_path / "queue.sqlite3")
    with patch.object(continuous_pipeline, "connect_db", return_value=conn), \
         patch.object(continuous_pipeline, "claude_allowance", return_value=10), \
         patch.object(continuous_pipeline, "using_classification_postgres", return_value=False), \
         patch.object(continuous_pipeline, "diligenced_domains", return_value=set()), \
         patch.object(continuous_pipeline, "subprocess_logged", side_effect=fake_subprocess), \
         patch.object(continuous_pipeline, "write_status"), \
         patch.object(continuous_pipeline.screening_filter, "persist_claude_decision_views"), \
         patch.object(continuous_pipeline, "FILTERED", filtered), \
         patch.object(continuous_pipeline, "LLM", llm):
        returned = continuous_pipeline.maybe_run_claude(Path("unused.csv"))
    recorded = [row[0] for row in reopened.execute("SELECT domain FROM claude_calls ORDER BY domain")]
    return returned, recorded


def test_calls_made_before_a_crash_are_counted(tmp_path, monkeypatch):
    def crash_after_paying(report):
        # The classifier records its paid calls before each step, then dies
        # (e.g. the batch submit raised).
        report.write_text(json.dumps({"attempted_domains": ["alpha-synthetic.ai", "beta-synthetic.ai"]}))
        raise subprocess.CalledProcessError(1, "claude_classifier.py")

    returned, recorded = _run(tmp_path, monkeypatch, crash_after_paying)
    assert returned == 2
    assert recorded == ["alpha-synthetic.ai", "beta-synthetic.ai"]


def test_a_successful_run_counts_only_its_own_calls(tmp_path, monkeypatch):
    def succeed(report):
        report.write_text(json.dumps({"attempted_domains": ["alpha-synthetic.ai"]}))

    returned, recorded = _run(tmp_path, monkeypatch, succeed)
    assert (returned, recorded) == (1, ["alpha-synthetic.ai"])


def test_a_crash_before_any_call_counts_nothing(tmp_path, monkeypatch):
    def crash_immediately(report):
        raise subprocess.CalledProcessError(1, "claude_classifier.py")

    assert _run(tmp_path, monkeypatch, crash_immediately) == (0, [])


def test_the_classifier_writes_the_report_before_paying():
    source = Path("claude_classifier.py").read_text(encoding="utf-8")
    sync = source.index("record_attempts()\n        raw_results = await asyncio.gather(")
    submit = source.index("submitted = await claude_batch.submit(")
    after_submit = source.index("record_attempts()", submit)
    assert sync < submit < after_submit


def test_the_digest_spends_from_the_shared_daily_allowance(tmp_path):
    import daily_digest

    conn = sqlite3.connect(tmp_path / "queue.sqlite3")
    conn.execute("CREATE TABLE claude_calls (called_at TEXT NOT NULL, domain TEXT NOT NULL)")
    reopened = sqlite3.connect(tmp_path / "queue.sqlite3")
    with patch.object(continuous_pipeline, "connect_db", return_value=conn), \
         patch.object(continuous_pipeline, "claude_allowance", return_value=2):
        allowed = daily_digest.reserve_shared_claude_calls(["a-synthetic.ai", "b-synthetic.ai", "c-synthetic.ai"])
    assert allowed == ["a-synthetic.ai", "b-synthetic.ai"]
    assert [r[0] for r in reopened.execute("SELECT domain FROM claude_calls ORDER BY domain")] == allowed
