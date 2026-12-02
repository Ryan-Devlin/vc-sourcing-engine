from pathlib import Path


def test_react_app_has_every_primary_page_and_no_streamlit_dependency():
    shell = Path("webapp/src/shell.jsx").read_text(encoding="utf-8")
    source = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
    # Pipeline pages are tabs under "Pipeline monitors" in the shell's "More" menu.
    for label in (
        "Pipeline monitors",
        '["screening", "Screening"]',
        '["certstream", "CertStream"]',
        "SEC Form D",
        "Domain intake",
        "Domain crawler",
        "System health",
    ):
        assert label in shell
    for page in ("legacy.HomePage", "legacy.CertStreamPage", "legacy.FormDPage", "legacy.SearchCorpusPage",
                 "legacy.HealthPage"):
        assert page in shell
    for text in (shell, source, Path("webapp/src/main.jsx").read_text(encoding="utf-8")):
        assert "streamlit" not in text.lower()
    for bucket in ("Investable", "Needs review", "Hard denied", "Labelled YES", "Labelled NO"):
        assert bucket in source
    assert 'aria-label="Classification bucket"' not in source
    assert 'aria-label="Crawler bucket"' not in source
    assert '"/api/ai/domain"' in source
    assert "Run through platform" in source
    assert '"Screening complete"' in Path("web_api.py").read_text(encoding="utf-8")
    assert "source_run_id=source" in Path("web_api.py").read_text(encoding="utf-8")
    assert 'quickBusy ? "Processing…"' in source
    assert '["search", "Search", Search]' not in source
    assert 'search: <GlobalSearchPage />' not in source
    assert "Search everything" not in source
    assert "Search corpus" not in source
    assert "Search basket domains" not in source
    assert "Search indexed website content" not in source
    assert "global-searchbar" not in source
    for metric in ("Domains available", "Waiting to scrape"):
        assert metric in source
    assert "Searchable pages" not in source
    for zone_metric in ("Investable retained", "Discarded", "Fetch failures"):
        # Legacy corpus counters were replaced with deal-funnel metrics. Match
        # the metric declaration rather than the bare word -- "Discarded" is a
        # substring of legitimate copy elsewhere (e.g. the "Discarded by rules"
        # audit page), and a loose check fails on unrelated additions.
        assert f'label="{zone_metric}"' not in source
    # The crawler tiles as the page actually renders them. This list drifted
    # from the UI once already and sat red on main; keep it matching the
    # Metric labels in the !isAi branch of the corpus page.
    for zone_metric in (
        "New domains today",
        # Not "Waiting to check": that read as a backlog when it is an 87-row
        # queue residue, while the number worth showing -- 84% of the delta
        # dropped below the priority ceiling before any request -- had no tile.
        "Skipped as low priority",
        "Domains checked",
        "Passed quick screen",
        "Scraped",
        "Failed to reach",
    ):
        assert zone_metric in source
    assert 'label="Waiting to check"' not in source
    # One funnel. The zone crawl had its own table on this page for exactly
    # one commit; both sources now share the six-step funnel, because below
    # intake they share every step.
    assert "zone_funnel" not in source
    # Two tables now, one per unit: sightings at intake, domains at screening.
    # They are not one chain, and rendering them as one is what required a
    # reconciliation step to stand in as the second-largest "loss".
    assert source.count("<FunnelTable funnel=") == 2
    # Reasons are detail on a step, not steps themselves.
    assert "ops-reasons" in source
    assert "stage.reasons" in source
    assert "Deal-first mode · qualified-candidate storage only" not in source
    assert "controlCrawler" in source
    assert "function GlobalWorkerControls" in source
    # Worker controls sit above the pipeline pages that use them.
    assert "<legacy.GlobalWorkerControls />" in shell
    assert "function FormDPage" in source
    assert "/api/form-d/control" in source
    assert '["formd", "Form D Deal Flow"' not in source
    assert "formd: () => <legacy.FormDPage />" in shell
    assert "sort=Recently%20detected" in source
    assert "<ClaudeTopPicks />" not in source
    assert "[502, 503, 504].includes(r.status)" in source
    assert '["meeting", "Meeting", meetingCount]' in source
    assert 'sessionStorage.setItem("landscape_prefill", row.domain)' in source
    assert "Resume all" in source
    assert "Pause all" in source
    assert "Send to LLM" in source
    assert "Queued for LLM review" in source
    assert "LLM reviewing" in source
    assert "claude_queue_status" in source
    assert "Positive diligence signals" in source
    assert "GreenFlagTags" in source
    assert "/api/claude/review/" in source
    assert "sort.key, sort.direction" in source
    assert "LLM review calls per day" in source
    assert 'className="ops-tip" role="tooltip"' in source
    assert "Pause CertStream to unlock" in source
    assert "<RunFilters running={Boolean(desiredRunning)} />" in source
    assert "<CompaniesTable showRunScope={false} />" in source
    assert "<CompaniesTable showRunScope />" in source
    assert "function FastReviewQueue()" in source
    assert "<FastReviewQueue />" in source
    assert 'event.key.toLowerCase() === "y"' in source
    assert 'event.key.toLowerCase() === "r"' in source
    assert 'event.key.toLowerCase() === "t"' in source
    assert "Decisions save immediately and advance the queue" in source
    assert "Keyboard shortcuts {keyboardEnabled ? \"on\" : \"off\"}" in source
    assert "aria-pressed={keyboardEnabled}" in source
    assert "if (!keyboardEnabled) return undefined" in source
    assert "ops-clamp" in source
    # Background action refreshes must retain mounted content so the document
    # does not collapse and force the user's scroll position toward the top.
    assert "deals.loading && !deals.data" in source
    assert "result.loading && !result.data" in source
    assert "set((current) => ({" in source
    assert "responseCache" in source
    # Recover quickly after Railway swaps containers instead of leaving the
    # page in stacked loading placeholders for several seconds.
    assert "window.setTimeout(load, 1000)" in source
    assert "<DeferredContent minHeight={420}>" in source
    assert "Qualified new candidates" in source
    assert "/api/corpus/zone/candidates?limit=25" in source
    # The zone corpus keeps only retained companies, so it has no Hard denied tab.
    assert 'tabs={kind === "zone" ? ZONE_BUCKET_TABS : BUCKET_TABS}' in source
    assert 'const ZONE_BUCKET_TABS = BUCKET_TABS.filter(([id]) => id !== "denied");' in source

    # Fonts are self-hosted (bundled npm packages), never fetched from Google.
    styles = Path("webapp/src/theme.css").read_text(encoding="utf-8")
    html = Path("webapp/index.html").read_text(encoding="utf-8")
    assert "fonts.googleapis.com" not in styles + html
    assert '@import "@fontsource-variable/inter";' in styles
    assert '@import "@fontsource-variable/source-serif-4";' in styles


def test_production_entrypoint_is_fastapi():
    # The image's default command serves the web app on $PORT; Railway's
    # config adds the health check, and the Procfile covers buildpack hosts.
    assert "uvicorn web_api:app --host 0.0.0.0 --port ${PORT:-8000}" in Path("Dockerfile").read_text(encoding="utf-8")
    assert "web: " in Path("Procfile").read_text(encoding="utf-8") and "uvicorn web_api:app" in Path("Procfile").read_text(encoding="utf-8")
    railway = Path("railway.json").read_text(encoding="utf-8")
    assert '"healthcheckPath": "/api/healthz"' in railway and '"builder": "DOCKERFILE"' in railway


def test_compiled_react_assets_exist():
    assert Path("webapp/dist/index.html").exists()
    assert any(Path("webapp/dist/assets").glob("*.js"))
    assert any(Path("webapp/dist/assets").glob("*.css"))


def test_retired_search_ui_is_not_shipped():
    source = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
    assert "function GlobalSearchPage()" not in source
    assert "/api/search" not in source


def test_tables_render_only_one_negative_action():
    source = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
    table = source.split("function Table(", 1)[1].split("\nfunction ", 1)[0]
    assert "onLabel(row, \"no\")" not in table
    assert "aria-label={`Reject ${row.domain}`}" in table
    assert table.count("onClick={() => onReject(row)}") == 1


def test_decision_modal_recovers_from_api_failure():
    source = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
    modal = source.split("function LabelModal(", 1)[1].split("\nfunction ", 1)[0]
    assert "catch (requestError)" in modal
    assert "setSaving(false)" in modal
    assert '<Notice tone="error">{error}</Notice>' in modal


def test_the_company_table_can_track_a_company():
    """Tracking existed only on the deal cards, so a company found by reading
    the table on the home page could be labelled, rejected or sent to Claude --
    but not tracked, which is the one action that puts it in front of the team.
    """
    source = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
    # The table renders it as an action of its own.
    assert "onTrack" in source
    assert source.count("onTrack={() => setRefresh") == 2, (
        "both company tables -- Classifications and the corpus views -- should "
        "offer it"
    )
    # The old card style was absolutely positioned for a card corner, so in a
    # table the button left its cell and the column rendered empty. The
    # button is now an ordinary in-flow button everywhere.
    track = source.split("function TrackButton(", 1)[1].split("\nfunction ", 1)[0]
    assert "card-track" not in source
    assert "position" not in track
    assert 'className={`button small' in track


def test_an_empty_table_still_shows_its_header():
    """The controls live in the header, so dropping it on an empty result took
    away the only way to undo the filter that emptied it. Narrow the date to 24
    hours on a quiet table and it was stuck there permanently -- no sort, no
    filter, no way back without a reload.
    """
    source = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
    table = source.split("function Table(", 1)[1].split("\nfunction ", 1)[0]
    # No early return that skips the table entirely.
    assert "if (!rows?.length) return" not in table
    assert "const empty = !rows?.length" in table
    # The header renders unconditionally and the empty state is a row in the body.
    head, body = table.split("<tbody>", 1)
    assert "<thead>" in head and "empty &&" not in head
    assert "{empty && (" in body and "<tr>" in body.split("{empty && (", 1)[1][:80]


def test_date_added_sorts_rather_than_filtering():
    """Fixed windows -- any date, 24 hours, 7 days, 30 days -- answered a
    narrower question than anyone wanted, and could empty the table outright.
    Ordering by the date makes "what came in recently" legible without hiding
    anything, and cannot get stuck.
    """
    source = Path("webapp/src/legacy.jsx").read_text(encoding="utf-8")
    assert '"Date added: newest first"' in source
    assert '"Date added: oldest first"' in source
    # And the window control is gone rather than sitting beside it.
    assert "ADDED_WITHIN_OPTIONS" not in source
    assert "useAddedWithin" not in source
    assert "added_within_days" not in source
