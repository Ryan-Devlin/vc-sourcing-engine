"""Founder-market fit: past expertise that matches what the company builds."""

from intel import entities, market_fit, scoring

FACTORY = "We build 3D world models of factory floors from limited sensor data."
VISION_BIO = ("Avery leads the team at Floorplane. Previously, Avery was a research scientist at Google DeepMind, "
              "where she worked on vision models.")


def _startup(conn, *, description=FACTORY, bio="", headline=""):
    company = entities.upsert_company(conn, domain="floorplane-synthetic.ai", name="Floorplane",
                                      fields={"description": description})[0]
    person = entities.upsert_person(conn, full_name="Avery Synthetic",
                                    fields={"biography": bio, "headline": headline})[0]
    entities.link_person_company(conn, person_id=person, company_id=company, relationship_type="founder", title="CEO")
    return company, person


def _fit(conn, company_id):
    run = scoring.score_with_config(conn, "company", company_id, scoring.default_config(conn, "company_quality")["config_id"])
    detail = scoring.run_detail(conn, run["run_id"])
    return next(c for c in detail["contributions"] if c["criterion"] == "founder_market_fit"), run


def test_deepmind_vision_founder_fits_a_factory_world_model_startup(intel_conn):
    company, person = _startup(intel_conn, bio=VISION_BIO)
    fit, run = _fit(intel_conn, company)
    assert fit["status"] == "confirmed_positive" and fit["earned"] > 0
    assert "vision models" in fit["reason"] and "3D world" in fit["reason"]
    assert fit["evidence"] == [{"person_id": person, "shared_areas": ["vision_3d"]}]
    # About 9% of company quality at most: 10 of 110 points.
    assert fit["weight"] == 10 and run["possible_points"] == 110


def test_a_bio_about_the_current_startup_is_not_prior_expertise(intel_conn):
    company, _ = _startup(intel_conn, bio="At Floorplane, Avery builds 3D world models for factories.")
    fit, _ = _fit(intel_conn, company)
    assert fit["status"] == "unknown" and fit["earned"] == 0


def test_known_but_unrelated_background_is_recorded_as_no_fit(intel_conn):
    company, _ = _startup(intel_conn, bio="Previously, Avery spent six years building payments infrastructure platforms.")
    fit, _ = _fit(intel_conn, company)
    assert fit["status"] == "confirmed_negative" and fit["earned"] == 0


def test_missing_founder_background_is_unknown_not_negative(intel_conn):
    company, _ = _startup(intel_conn)
    fit, run = _fit(intel_conn, company)
    assert fit["status"] == "unknown"
    assert "founder_background" in fit["reason"]


def test_matching_market_and_technical_experience_scores_highest():
    company_areas = market_fit.match_areas(FACTORY)
    assert set(company_areas) == {"vision_3d", "manufacturing"}
    both = market_fit.best_fit({"company_areas": company_areas, "members": [
        {"person_id": "p1", "areas": {"vision_3d": {"phrase": "vision models", "source": "bio", "confidence": 0.75},
                                      "manufacturing": {"phrase": "factory", "source": "employment", "confidence": 0.85}}},
        {"person_id": "p2", "areas": {"vision_3d": {"phrase": "computer vision", "source": "bio", "confidence": 0.75}}},
    ]})
    assert both["member"]["person_id"] == "p1" and both["strength"] == 1.0


def test_new_builtin_version_becomes_default_once(intel_conn):
    assert scoring.default_config(intel_conn, "company_quality")["config_id"] == "company_quality:standard:v2"
    scoring.set_default_config(intel_conn, "company_quality:standard:v1", actor="test")
    assert scoring.default_config(intel_conn, "company_quality")["config_id"] == "company_quality:standard:v1"
