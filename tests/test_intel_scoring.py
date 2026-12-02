"""Scoring engine: decay, normalisation, missing data, correlation, versions, reproducibility."""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest

from intel import enrichment, entities, scoring, signals
from intel.util import freshness
from intel_synthetic import TOBIAS_URL, days_ago, profiles


def test_freshness_matches_specified_approximation():
    assert freshness(60, 180) == pytest.approx(0.794, abs=0.005)   # ~2 months -> ~79%
    assert freshness(240, 180) == pytest.approx(0.397, abs=0.005)  # ~8 months -> ~40%
    assert freshness(0, 180) == 1.0
    assert freshness(None, None) == 1.0   # enduring signal
    assert freshness(None, 180) == 0.0    # undated event cannot claim to be fresh


def _context(signals_list, availability, entity_type="person", enriched=True, facts=None):
    return {"entity_type": entity_type, "entity_id": "x", "signals": signals_list,
            "availability": availability, "enriched": enriched, "facts": facts or {}}


def _sig(signal_type, *, event_at="", key="default", strength=1.0, confidence=1.0, value=None, verification="extracted"):
    return {"signal_id": f"s-{signal_type}-{key}", "signal_type": signal_type, "strength": strength,
            "confidence": confidence, "event_at": event_at, "correlation_key": key, "value": value or {},
            "verification": verification, "source": "test", "explanation": signal_type}


def test_normalization_floor_formula():
    definition = {"score_kind": "founder_quality", "normalization": {"floor": 20, "min_coverage": 0, "full_coverage": 0},
                  "criteria": [{"id": "a", "weight": 50, "type": "signal", "signal_types": ["technical_depth"], "requires": []},
                               {"id": "b", "weight": 50, "type": "signal", "signal_types": ["leadership_experience"], "requires": []}]}
    result = scoring.evaluate(definition, _context([_sig("technical_depth")], {}))
    assert result["score"] == pytest.approx(20 + 80 * 0.5)  # floor + (100-floor) * earned/possible
    empty = scoring.evaluate(definition, _context([], {}))
    assert empty["score"] == pytest.approx(20)
    full = scoring.evaluate(definition, _context([_sig("technical_depth"), _sig("leadership_experience")], {}))
    assert full["score"] == pytest.approx(100)


def test_missing_data_is_unknown_not_negative_and_not_inflated():
    definition = scoring._standard_founder_quality()
    # Only one fact known: technical depth. Everything else unknown (not enriched).
    sparse = scoring.evaluate(definition, _context([_sig("technical_depth")], {
        "employment": False, "education": False, "research": False, "achievements": False}, enriched=False))
    statuses = {c["criterion"]: c["status"] for c in sparse["contributions"]}
    assert statuses["research"] == "not_enriched" and statuses["achievements"] == "not_enriched"
    assert statuses["elite_education"] == "not_enriched"
    # Conservative headline: unknowns earn nothing, so one fact cannot look like a great founder...
    assert sparse["score"] < 20
    # ...the evidence-backed score shows what the known facts say...
    assert sparse["evidence_score"] > sparse["score"]
    # ...and the state says this is not a verdict.
    assert sparse["state"] == "insufficient_data"
    # Confirmed negative only when the data is present.
    known = scoring.evaluate(definition, _context([], {"employment": True, "education": True, "research": True,
                                                       "achievements": True}))
    assert all(c["status"] == "confirmed_negative" for c in known["contributions"])
    assert known["state"] == "scored" and known["score"] == 0


def test_conflicting_evidence_earns_nothing_and_is_not_evaluable():
    definition = {"score_kind": "founder_quality", "criteria": [
        {"id": "a", "weight": 10, "type": "signal", "signal_types": ["technical_depth"], "requires": []}]}
    result = scoring.evaluate(definition, _context([_sig("technical_depth", verification="conflicting")], {}))
    assert result["contributions"][0]["status"] == "conflicting"
    assert result["coverage"] == 0


def test_correlated_events_do_not_double_count():
    definition = scoring._legacy_founder_temperature()
    now = datetime.now(timezone.utc)
    sigs = [_sig("founded_company", event_at=days_ago(30), key="org:vexlor"),
            _sig("became_founder", event_at=days_ago(30), key="org:vexlor")]
    allow = scoring.evaluate(definition, _context(sigs, {"career": True, "company_link": True}), as_of=now)
    exclusive_def = copy.deepcopy(definition)
    exclusive_def["correlation_policy"] = "exclusive"
    exclusive = scoring.evaluate(exclusive_def, _context(sigs, {"career": True, "company_link": True}), as_of=now)
    assert exclusive["raw_points"] < allow["raw_points"]
    status = {c["criterion"]: c["status"] for c in exclusive["contributions"]}
    assert status["founded_company"] == "confirmed_positive" and status["became_founder"] == "correlated"


def test_non_scoring_observations_are_excluded_unless_config_opts_in():
    definition = {"score_kind": "founder_quality", "criteria": [
        {"id": "ids", "weight": 10, "type": "signal", "signal_types": ["has_research_identifier"], "requires": []}]}
    result = scoring.evaluate(definition, _context([_sig("has_research_identifier")], {}))
    assert result["raw_points"] == 0  # an ORCID is not evidence of excellence
    legacy = scoring.evaluate(scoring._legacy_founder_quality(), _context([_sig("based_in_us")], {"location": True}))
    us = next(c for c in legacy["contributions"] if c["criterion"] == "us_based")
    assert us["status"] == "confirmed_positive" and us["earned"] == 10  # legacy config opts in explicitly


def test_list_match_uses_configurable_lists_with_aliases():
    definition = scoring._standard_founder_quality()
    facts = {"education": [{"education_id": "e", "institution": "Massachusetts Institute of Technology", "verification": ""}],
             "employment": [{"employment_id": "j", "organization": "Small Local Agency", "verification": ""}]}
    result = scoring.evaluate(definition, _context([], {"education": True, "employment": True}, facts=facts))
    status = {c["criterion"]: c["status"] for c in result["contributions"]}
    assert status["elite_education"] == "confirmed_positive" and status["notable_employer"] == "confirmed_negative"
    edited = copy.deepcopy(definition)
    edited["lists"]["notable_employers"] = ["Small Local Agency"]
    changed = scoring.evaluate(edited, _context([], {"education": True, "employment": True}, facts=facts))
    assert {c["criterion"]: c["status"] for c in changed["contributions"]}["notable_employer"] == "confirmed_positive"


def test_team_aggregation_methods():
    team = [{"quality_score": 80, "quality_state": "scored", "relationship_type": "co_founder", "title": "CEO"},
            {"quality_score": 40, "quality_state": "scored", "relationship_type": "cto", "title": "CTO"},
            {"quality_score": None, "quality_state": "not_scored", "relationship_type": "founder", "title": ""}]
    assert scoring.aggregate_team(team, "max") == 80
    assert scoring.aggregate_team(team, "mean") == 60
    assert scoring.aggregate_team(team, "top_plus_depth") == pytest.approx(0.7 * 80 + 0.3 * 40)
    assert scoring.aggregate_team(team, "technical_emphasis") != scoring.aggregate_team(team, "weighted")
    assert scoring.aggregate_team([team[2]], "max") is None  # never zero for unknown


def test_config_validation_and_versioning(intel_conn):
    base = scoring._standard_founder_quality()
    bad = copy.deepcopy(base)
    bad["criteria"][0]["signal_types"] = ["made_up_signal"]
    with pytest.raises(ValueError, match="unknown signal type"):
        scoring.create_config_version(intel_conn, bad, actor="t")
    edited = copy.deepcopy(base)
    edited["criteria"][0]["weight"] = 99
    v2 = scoring.create_config_version(intel_conn, edited, actor="t", note="heavier prior founding")
    assert v2["config_id"] == "founder_quality:standard:v2"
    assert scoring.default_config(intel_conn, "founder_quality")["config_id"] == "founder_quality:standard:v1"
    scoring.set_default_config(intel_conn, v2["config_id"], actor="t")
    assert scoring.default_config(intel_conn, "founder_quality")["config_id"] == v2["config_id"]
    # v1 is still there, unchanged, for reproducing old runs.
    assert scoring.get_config(intel_conn, "founder_quality:standard:v1")["definition"]["criteria"][0]["weight"] == 50


def _enriched_person(conn):
    provider = enrichment.MockEnrichmentProvider(profiles())
    pid = entities.upsert_person(conn, full_name="Tobias Wrenfield", identifiers={"linkedin": TOBIAS_URL})[0]
    enrichment.run_enrichment(conn, pid, provider=provider)
    signals.detect_person_signals(conn, pid)
    return pid


def test_runs_are_persisted_reproducible_and_never_overwritten(intel_conn):
    pid = _enriched_person(intel_conn)
    first = scoring.score_entity(intel_conn, "person", pid)
    run_id = first["founder_quality"]["run_id"]
    assert scoring.reproduce_run(intel_conn, run_id)["matches"]
    detail = scoring.run_detail(intel_conn, run_id)
    assert detail["engine_version"] and detail["config_id"] == "founder_quality:standard:v1"
    assert all({"criterion", "weight", "strength", "confidence", "freshness", "earned", "status", "reason"} <= set(c)
               for c in detail["contributions"])
    # Unchanged inputs: no new run (incremental, not a full recompute).
    again = scoring.score_entity(intel_conn, "person", pid)
    assert again["founder_quality"]["run_id"] == run_id and not again["founder_quality"]["created"]
    # New evidence: a new run; the old one is kept and still reproducible.
    signals.add_manual_signal(intel_conn, entity_type="person", entity_id=pid, signal_type="successful_startup_outcome",
                              explanation="Prior company acquired (synthetic)", actor="analyst")
    changed = scoring.score_entity(intel_conn, "person", pid)
    assert changed["founder_quality"]["run_id"] != run_id
    assert changed["founder_quality"]["score"] > first["founder_quality"]["score"]
    history = scoring.score_history(intel_conn, "person", pid, score_kind="founder_quality")
    assert [h["run_id"] for h in history][-1] == run_id and len(history) == 2
    assert scoring.reproduce_run(intel_conn, run_id)["matches"]


def test_temperature_decays_with_time_and_is_recorded(intel_conn):
    pid = _enriched_person(intel_conn)
    config = scoring.default_config(intel_conn, "founder_temperature")["config_id"]
    now = scoring.score_with_config(intel_conn, "person", pid, config)
    later = scoring.score_with_config(intel_conn, "person", pid, config,
                                      as_of=datetime.now(timezone.utc) + timedelta(days=365))
    assert later["score"] < now["score"]
    assert later["created"]  # freshness moved the score: a new run is recorded


def test_legacy_config_reports_raw_points(intel_conn):
    pid = _enriched_person(intel_conn)
    legacy = scoring.score_with_config(intel_conn, "person", pid, "founder_quality:legacy-290:v1")
    assert legacy["possible_points"] == 290
    # Stanford (60) + Google (60) + US (10); olympiad unknown; research negative.
    assert legacy["raw_points"] == pytest.approx(0.75 * 60 + 0.75 * 60 + 0.8 * 10)
    assert legacy["score"] == pytest.approx(100 * legacy["raw_points"] / 290, abs=0.01)
