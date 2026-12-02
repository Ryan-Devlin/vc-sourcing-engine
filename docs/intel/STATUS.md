# Status: what is built, what is pending

Last updated with the initial V2 implementation. Nothing here has been
deployed or committed; see "Before deploying".

## Verified

- 123 new tests (`tests/test_intel_*.py`) pass on SQLite, including the
  16-step workflow in `test_intel_legacy_integration.py`, which drives the
  real `continuous_pipeline.register_domain_event` and
  `classification_store.upsert_classifications` entry points.
- Full `tests/` suite: 1000 passed, 3 failed, 10 skipped. The 3 failures
  (`test_page_smoke.py`, Streamlit pages) fail identically on the untouched
  baseline; the 3 extra skips are the opt-in Postgres tests.
- Frontend builds cleanly; existing vitest tests pass; every API route the UI
  calls returned 200 against a live server on a scratch database.
- Legacy stores are provably untouched by the bridges (content hash of
  every legacy table before and after a bridge run).

## Not verified

- **Postgres path.** `tests/test_intel_postgres.py` (schema isolation,
  end-to-end crawl→enrich→score→mandate, `SKIP LOCKED` claiming) is written
  and runs in CI against `postgres:16`, but has not been run locally.
- **UI in a browser.** Routes were exercised; the screens were not clicked
  through.
- **Real websites.** The crawler was tested on synthetic HTML and with
  network calls mocked; it has not been pointed at live sites.

## Built (by phase)

| Phase | Delivered |
|---|---|
| 1 Data | `intel` schema (49 tables), versioned migrations, companies/people/relationships, 8 distinct domain dates, observations with provenance, identifier-based resolution, reversible merge/split, audit log, 4 read-only legacy bridges |
| 2 Website→founder | SSRF-safe IP-pinned fetcher, robots.txt, page ranking + sitemap, JSON-LD/team-card/prose extraction, structural-only LinkedIn attachment, role classification with section context, crawl priority + exploration queue |
| 3 Enrichment | Provider interface, disabled/mock/Apify adapters, 9-state machine, budgets (daily/monthly/concurrency), append-only snapshots, diff → dated career events, refresh policy |
| 4 Scoring | Signal registry (43 types), correlation groups, 5 score kinds, 6 built-in configs incl. both legacy frameworks, coverage states, freshness decay, persisted contributions, reproducibility, incremental + batch recompute |
| 5 Mandates | Workspaces, roles, hashed passcodes, versioned mandates, hard/soft criteria with unknown handling, thesis fit, composite with double-count removal, team aggregation, preview/compare/import/export |
| 6 Frontend | `webapp/src/intel.jsx`: 11 sections, filter builder, saved searches, detail pages with score explainability, timeline, graph, mandate editor |
| 7 Evaluation | Rubrics, blind review (whitelisted payload), verdicts, rejection reasons, revisions, comments, outcome labels, training export, exploration slice in the review queue |
| 8 Outreach + analytics | Draft/track outreach with explicit send confirmation and duplicate warnings; cohort funnel, calibration, signal usefulness, agreement, source quality, cost per qualified opportunity |

## Second round (UI rewire, firm-agnostic branding, RDAP/CZDS, storage)

- **Streamlit removed.** `dashboard.py`, `main.py`, `ui_theme.py`, `pages/`,
  `.streamlit/`, their tests, and the `streamlit`/`streamlit-autorefresh`
  dependencies are gone. The only UI is the React app served by FastAPI.
  Tests that also checked screening logic kept those checks.
- **UI shell rewired** (`webapp/src/shell.jsx`, `theme.css`, `ui.jsx`,
  `brand.js`): sticky header with brand, global search and menus; pill
  navigation for the investor workflow; a "More" menu for pipeline and
  operations pages; old hash routes still work. Pipeline pages moved from
  `main.jsx` to `legacy.jsx`.
- **Firm-agnostic branding:** product name, firm name, logo and accent colour
  are workspace settings (`branding`, validated server-side; public
  `GET /api/intel/branding` for the sign-in screen). Neutral by default. The
  intel crawler identifies itself neutrally (`INTEL_CRAWLER_USER_AGENT`).
- **RDAP** for every TLD (IANA bootstrap) for tracked companies only,
  once per domain, re-checked at expiry; zone-worker cache used first.
- **CZDS**: the zone worker streams each day's additions and records first-seen
  dates for tracked domains only (the bridge's earlier version read gzip
  files as text and could not see them on Railway; both fixed).
- **Storage**: see DATA_MODEL.md → "Storage efficiency". `GET /api/intel/storage`
  and `/api/intel/duplicates`; daily maintenance job prunes operational
  tables.

Still firm-specific: the **legacy screening pipeline** (`filter.py`,
`claude_classifier.py`, `daily_digest.py`, `training_data.py`, …) encodes one
firm's thesis and wording. The intel layer labels its output as a legacy
screening opinion and does not use it in universal scores, but making that
pipeline configurable per workspace (moving its thesis into mandates) is
separate work. The complete policy inventory, dependency graph and safe
migration order are in [`LEGACY_DECOUPLING.md`](LEGACY_DECOUPLING.md).

## Pending integrations (need credentials, licences or decisions)

| Item | What's needed |
|---|---|
| Apify LinkedIn enrichment | Off; no Apify account purchased. If one is bought: choose an actor, confirm data-use rights, set `APIFY_*`, validate the output mapping (PROVIDERS.md) |
| Crunchbase / licensed company data | Licence + key; implement `CrunchbaseProvider.fetch` |
| Accelerator / university directories | Approved source list; implement `fetch` |
| OpenAlex / ORCID enrichment for people | Founder Signals already queries OpenAlex; port into a `PersonEnrichmentProvider` |
| LLM evidence extraction in the crawl | Decide budget; call `llm.run_task("website_evidence", …)` from `deep_crawl_company` for ambiguous roles |
| Browser rendering for JS-only sites | Choose Playwright or a rendering service; crawls are already flagged `needs_browser_render` |
| First-certificate-issued date | The CertStream listener does not keep `not_before`; capturing it would touch the hot path, so it was left alone |

## Known limitations

- Workspace-specific scoring configs can be created and run, but mandate
  composites read the system-default score runs.
- Blind mode covers the review workflow and review API; the ranking tables
  still show scores, and the score-history endpoint is not blind-gated on
  the server (the review screen only calls it after submission).
- A workspace cannot blank its displayed firm name through branding: an empty
  value falls back to the workspace's own firm name.
- The talent-monitor CSV export now names the fit column
  `legacy_thesis_fit_score` (was the firm-named column).
- Text search uses `LIKE`; at millions of rows it should move to Postgres
  full-text search as `ai_search` did. Score-column sorts are indexed.
- The deterministic classifier (sectors, customers, maturity, HQ country) is
  keyword-based and conservative; it misses things a human would see.
- Funding events from Form D cannot say whether a round was institutional,
  so "first institutional round" preferences resolve to unknown.
- Collections are added from entity pages only (no bulk add), and the graph
  view is a simple radial layout.
- The UI's ranking rows issue a few per-row lookups; fine at 50 rows per page,
  worth folding into the main query before raising page sizes.

## Before deploying

1. Review and commit (nothing has been committed or pushed).
2. Set `INTEL_SESSION_SECRET` on the web service.
3. Run `python backup_database.py` once after first use to confirm an `intel` archive is produced.
4. Decide on a dedicated worker vs `INTEL_WORKER_IN_WEB`.
5. Watch volume headroom during the first bridge backfill.
