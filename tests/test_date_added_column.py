"""Every table that lists records shows how long ago the record arrived.

The column has to be built on the timestamp that means "when we found this".
updated_at is refreshed by every re-screen, so a column built on it dates
every long-standing record as today -- which is worse than no column.
"""

from functools import partial
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import classification_store
import web_api

client = TestClient(web_api.app)
# Pipeline pages live in legacy.jsx since the UI shell was split out of main.jsx.
JSX = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
DOMAIN_JS = Path("webapp/src/domain.js").read_text(encoding="utf-8")


def test_one_shared_column_definition():
    """Defined once so the column cannot mean different things per page."""
    assert JSX.count("const ADDED_COLUMN = {") == 1
    assert 'label: "Date added"' in JSX


def test_the_column_is_on_every_record_listing_table():
    # companyCols (classifications + both corpus pages), the shared basket
    # columns (both training baskets), and Form D.
    company_cols = JSX.split("const companyCols = [", 1)[1].split("\n];", 1)[0]
    basket_cols = JSX.split("const basketCols = [", 1)[1].split("\n];", 1)[0]
    form_d = JSX.split("function FormDPage()", 1)[1].split("\nfunction ", 1)[0]
    for block in (company_cols, basket_cols, form_d):
        assert "ADDED_COLUMN," in block
    assert JSX.count("columns={basketCols}") >= 2, "both training baskets use the shared columns"


def test_updated_at_is_the_last_resort_not_the_first():
    """The ordering is the whole correctness of this column."""
    order = [
        DOMAIN_JS.index("row.first_seen"),
        DOMAIN_JS.index("row.classified_at"),
        DOMAIN_JS.index("row.updated_at"),
    ]
    assert order == sorted(order)


def test_the_corpus_query_selects_the_date_it_needs():
    """The corpus pages carried only updated_at, so the column would have
    read "Today" for every row on them."""
    source = Path("classification_store.py").read_text(encoding="utf-8")
    start = source.index("def query_source_classifications")
    body = source[start:start + 3000]
    assert "classified_at" in body


@pytest.fixture
def classified_at(tmp_path, monkeypatch):
    database = tmp_path / "classifications.sqlite3"
    monkeypatch.delenv("CLASSIFICATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("PIPELINE_DATABASE_URL", raising=False)
    for name in ("query_classifications", "classification_bucket_counts", "query_source_classifications",
                 "source_bucket_counts", "claude_decisions_for_domains", "connect_store"):
        monkeypatch.setattr(web_api, name, partial(getattr(classification_store, name), path=database))
    monkeypatch.setattr(web_api, "_count_cache", None)
    seen = "2026-01-05T14:00:00Z"
    classification_store.upsert_classifications(pd.DataFrame([{
        "domain": "date-added-synthetic.app", "routing_bucket": "priority",
        "content_source": web_api.CORPUS_SOURCES["zone"][0], "screened_at": seen,
        "rule_score": 80,
    }]), path=database)
    return seen


@pytest.mark.parametrize("path", ("/api/corpus/zone?bucket=investable", "/api/classifications?bucket=all"))
def test_listing_carries_the_first_screening_date(path, classified_at):
    rows = client.get(f"{path}&page_size=25").json()["rows"]
    assert [(row["domain"], row["classified_at"]) for row in rows] == [
        ("date-added-synthetic.app", classified_at)
    ]


def test_calendar_days_not_elapsed_hours():
    """Something added at 11pm yesterday must read "Yesterday" this morning,
    not "Today" -- the column is compared against dates, not durations.
    The days are Eastern calendar days (executed in domain.test.js)."""
    window = DOMAIN_JS[DOMAIN_JS.index("export function easternDaysAgo"):]
    assert "easternDateKey(value)" in window and "easternDateKey(now)" in window
    assert "easternDaysAgo(value, now)" in DOMAIN_JS
    assert '"Yesterday"' in DOMAIN_JS
    assert '"Today"' in DOMAIN_JS


def test_a_missing_date_renders_a_dash_not_today():
    """No date is not the same claim as "arrived today"."""
    window = DOMAIN_JS[DOMAIN_JS.index("export function daysAgoLabel"):]
    assert 'if (!value) return "—";' in window
    assert 'if (days === null) return "—";' in window
    # An unparseable date yields no calendar day, hence null, hence the dash.
    assert 'Number.isNaN(instant.getTime()) ? "" :' in DOMAIN_JS
