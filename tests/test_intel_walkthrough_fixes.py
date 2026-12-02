"""Problems found clicking through the app with realistic data."""

import sqlite3

import pytest
from fastapi import HTTPException

from intel import api, entities, queries, signals, workspaces


def _company_with_founder(conn, key="a"):
    company = entities.upsert_company(conn, domain=f"walk-{key}-synthetic.ai", name=f"Walk {key}")[0]
    person = entities.upsert_person(conn, full_name=f"Founder {key}")[0]
    entities.link_person_company(conn, person_id=person, company_id=company, relationship_type="founder")
    return company, person


def test_reusing_a_member_handle_is_a_clear_error_not_a_crash(intel_conn):
    ws = workspaces.ensure_default_workspace(intel_conn)
    workspaces.add_member(intel_conn, ws["workspace_id"], handle="analyst1", passcode="long-enough-1", actor="t")
    with pytest.raises(ValueError, match="already used in this workspace"):
        workspaces.add_member(intel_conn, ws["workspace_id"], handle="Analyst1", passcode="long-enough-2", actor="t")


def test_database_conflicts_become_409_responses():
    def conflict():
        raise sqlite3.IntegrityError("UNIQUE constraint failed")
    with pytest.raises(HTTPException) as caught:
        api._handle(conflict)
    assert caught.value.status_code == 409


def test_completeness_counts_jobs_and_schools_added_after_the_person(intel_conn):
    _, person = _company_with_founder(intel_conn)
    assert entities.get_person(intel_conn, person)["data_completeness"] == 0
    entities.add_employment(intel_conn, person, organization="Google DeepMind", title="Research Scientist")
    entities.add_education(intel_conn, person, institution="Stanford University", degree="PhD")
    assert entities.get_person(intel_conn, person)["data_completeness"] == pytest.approx(2 / 6, abs=0.001)


def test_total_raised_falls_back_to_recorded_rounds(intel_conn):
    company, _ = _company_with_founder(intel_conn)
    for n, amount in enumerate((1_200_000, 3_500_000)):
        intel_conn.execute(
            "INSERT INTO funding_events(funding_id,company_id,round_type,amount_usd,announced_on,investors_json,"
            "institutional,source,source_url,observation_id,created_at) VALUES (?,?,?,?,?,'[]',0,'manual','','','x')",
            (f"fund_{n}", company, "seed", amount, f"2026-11-0{n + 1}"))
    detail = queries.company_detail(intel_conn, company)
    assert detail["total_raised_usd"] == 4_700_000
    labels = [item["label"] for item in queries.timeline(intel_conn, "company", company) if item["kind"] == "funding"]
    assert sorted(labels) == ["Funding: Seed · $1,200,000", "Funding: Seed · $3,500,000"]


def test_a_redetected_signal_reports_the_current_count(intel_conn):
    company, _ = _company_with_founder(intel_conn)
    signals.detect_company_signals(intel_conn, company)
    second = entities.upsert_person(intel_conn, full_name="Founder b")[0]
    entities.link_person_company(intel_conn, person_id=second, company_id=company, relationship_type="co_founder")
    signals.detect_company_signals(intel_conn, company)
    [team] = [s for s in signals.list_signals(intel_conn, "company", company) if s["signal_type"] == "team_disclosed"]
    assert team["explanation"] == "2 founders on record"
    assert team["value"] == {"founders": 2}
    rows = intel_conn.execute("SELECT count(*) AS n FROM signals WHERE entity_id=? AND signal_type='team_disclosed'",
                              (company,)).fetchone()["n"]
    assert rows == 1


def test_a_weaker_reading_keeps_the_stronger_wording(intel_conn):
    company, _ = _company_with_founder(intel_conn)
    kwargs = dict(entity_type="company", entity_id=company, signal_type="execution_evidence")
    signals.upsert_signal(intel_conn, **kwargs, strength=1.0, value={"indicators": 3}, explanation="3 execution indicators")
    signals.upsert_signal(intel_conn, **kwargs, strength=0.33, value={"indicators": 1}, explanation="1 execution indicator")
    [row] = [s for s in signals.list_signals(intel_conn, "company", company) if s["signal_type"] == "execution_evidence"]
    assert (row["strength"], row["explanation"], row["value"]) == (1.0, "3 execution indicators", {"indicators": 3})
