from form_d import resolve_official_domains, score_filing


def test_form_d_fund_is_hard_denied():
    score, bucket, reason = score_filing({
        "company_name": "Example Venture Fund III LP",
        "industry": "Pooled Investment Fund",
        "entity_type": "Limited Partnership",
    })
    assert score == 0
    assert bucket == "denied"
    assert reason == "pooled_or_investment_fund"


def test_form_d_venture_scale_technology_raise_is_investable():
    score, bucket, reason = score_filing({
        "company_name": "New Robotics Inc",
        "industry": "Other Technology",
        "entity_type": "Corporation",
        "offering_amount": 8_000_000,
        "amount_sold": 2_000_000,
        "investors": 12,
    })
    assert score >= 72
    assert bucket == "investable"
    assert "venture_scale_raise" in reason


def test_form_d_missing_evidence_routes_to_review_not_fake_reject():
    score, bucket, _ = score_filing({
        "company_name": "Sparse New Co",
        "industry": "Other",
        "entity_type": "Corporation",
        "investors": 2,
    })
    assert score >= 0
    assert bucket == "review"


def test_form_d_real_estate_vehicle_is_hard_denied():
    score, bucket, reason = score_filing({
        "company_name": "Example Property DST",
        "industry": "Other Real Estate",
        "entity_type": "Other",
        "offering_amount": 20_000_000,
    })
    assert score == 0
    assert bucket == "denied"
    assert reason == "real_estate_or_investment_vehicle"


def test_form_d_later_stage_raise_is_filtered_out():
    score, bucket, reason = score_filing({
        "company_name": "Mature Technology Inc",
        "industry": "Other Technology",
        "entity_type": "Corporation",
        "offering_amount": 19_000_000,
        "amount_sold": 19_000_000,
        "investors": 40,
    })
    assert score == 0
    assert bucket == "denied"
    assert reason == "raise_above_target_stage"


def test_form_d_domain_resolution_stays_blank_without_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert resolve_official_domains([{
        "accession": "0000000000-26-000001",
        "company_name": "Example Robotics Inc",
    }]) == {}


def test_nested_edgar_flags_on_funds_and_young_issuers():
    import xml.etree.ElementTree as ET

    from form_d import _filing_flags, startup_filing_rejection

    form = ET.fromstring("""
        <edgarSubmission><primaryIssuer><yearOfInc>
          <withinFiveYears>true</withinFiveYears><yearWithinFiveYears>2025</yearWithinFiveYears>
        </yearOfInc></primaryIssuer><typesOfSecuritiesOffered>
          <isPooledInvestmentFundType>true</isPooledInvestmentFundType>
        </typesOfSecuritiesOffered></edgarSubmission>
    """)
    flags = _filing_flags(form)
    assert flags["issuer_year"] == "2025" and flags["within_five_years"]
    row = {**flags, "cik": "0009990001", "company_name": "Synthetic Issuer Inc", "entity_type": "Corporation",
           "industry": "Technology", "filing_date": "2026-11-01", "offering_amount": 2_000_000}
    assert startup_filing_rejection(row) == "pooled_or_investment_fund"
    row["pooled_fund"] = False
    assert startup_filing_rejection(row) == ""
    assert startup_filing_rejection({**row, "amendment": True}) == "amendment_or_business_combination"
    assert startup_filing_rejection({**row, "issuer_year": "2010"}) == "issuer_older_than_five_years"
