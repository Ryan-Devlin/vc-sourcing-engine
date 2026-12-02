"""Calendar boundaries are Eastern; stored timestamps stay UTC."""

from datetime import datetime, timezone
from types import SimpleNamespace

from intel import enrichment, util


def test_eastern_day_and_month_start_follow_new_york_including_dst():
    winter_evening = datetime(2026, 12, 3, 2, 30, tzinfo=timezone.utc)  # 9:30pm Dec 2 in New York
    assert util.eastern_today(winter_evening) == "2026-12-02"
    assert util.eastern_day_start(winter_evening) == "2026-12-02T05:00:00.000000Z"
    assert util.eastern_month_start(winter_evening) == "2026-12-01T05:00:00.000000Z"
    summer_evening = datetime(2026, 7, 1, 3, 30, tzinfo=timezone.utc)  # 11:30pm Jun 30 in New York
    assert util.eastern_today(summer_evening) == "2026-06-30"
    assert util.eastern_day_start(summer_evening) == "2026-06-30T04:00:00.000000Z"
    assert util.eastern_month_start(summer_evening) == "2026-06-01T04:00:00.000000Z"


def test_daily_quota_resets_at_eastern_midnight(intel_conn, monkeypatch):
    provider = SimpleNamespace(name="synthetic_paid", daily_limit=1, monthly_budget=None)
    # 11pm Eastern on Dec 1 is already Dec 2 in UTC; it belongs to the previous day.
    intel_conn.execute(
        "INSERT INTO provider_usage(usage_id,provider,operation,units,cost_usd,occurred_at,job_id,detail_json) "
        "VALUES ('u1','synthetic_paid','lookup',1,0,'2026-12-02T04:00:00.000000Z','','{}')"
    )
    monkeypatch.setattr(enrichment, "eastern_day_start", lambda: "2026-12-02T05:00:00.000000Z")
    assert enrichment.budget_check(intel_conn, provider, 1, include_concurrency=False) == (True, "")
    monkeypatch.setattr(enrichment, "eastern_day_start", lambda: "2026-12-01T05:00:00.000000Z")
    ok, reason = enrichment.budget_check(intel_conn, provider, 1, include_concurrency=False)
    assert not ok and "daily profile limit" in reason
