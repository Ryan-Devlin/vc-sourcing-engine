# Status: what is built, what is pending

Last updated 2026-12-02. Committed and pushed on `venture-intelligence-v2`
(PR #6, open, not merged); nothing here is deployed. See "Before deploying".

## Verified

- All Python suites (`tests/`, `ai-domain-search-engine/tests`,
  `zone-universe/tests`): 1,197 passed, 24 skipped (opt-in Postgres and live
  tests). Includes the 16-step workflow in `test_intel_legacy_integration.py`,
  which drives the real `continuous_pipeline.register_domain_event` and
  `classification_store.upsert_classifications` entry points.
- `tests/test_intel_postgres.py` passes locally against `postgres:16` and in CI.
- Frontend: vitest passes, `npm run build` is clean.
- UI walk-through (2026-12-02): a headless browser visited all 23 sections
  plus company, founder and review detail pages as a system admin and as an
  analyst, on synthetic data. No failed requests or script errors except the
  Domain intake, Domain crawler and System health pages, which fail locally
  only because the local crawl databases are empty files (production uses
  Postgres, where those tables exist). Fixes from that pass are covered by
  `tests/test_intel_walkthrough_fixes.py`.
- Legacy stores are provably untouched by the bridges (content hash of
  every legacy table before and after a bridge run).

## Not verified

- **Production data.** Migrations and the first backfill have not been run
  against a copy of the production database.
- **UI by a person.** The browser walk-through above was automated, on
  synthetic data; nobody has used the screens with real deal flow.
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

- **Screening-store retention runs report-only** until
  `LEGACY_RETENTION_APPLY=true` (see OPERATIONS.md). It covers
  classifications and everything keyed by their domain; it does not yet
  trim the pipeline queue's `domains` table (kept on purpose as CertStream's
  dedupe), `founder_github_events` or `founder_score_snapshots`.
- Intel retention does not see legacy human decisions (`manual_decisions`,
  `tracked_domains`): a company reviewed only in the legacy screens counts as
  unreviewed in intel. The legacy record itself is untouched.
- Claude spend outside the shared legacy cap: Form D domain lookups (off by
  default, 1 a day) and competitive landscape (admin-triggered; not
  auto-retried after a possibly billed failure). The daily digest reserves
  from the shared cap. The pipeline counts its calls after each run (including
  failed runs), so concurrent web and pipeline calls can overshoot the cap
  slightly.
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
- Ranking pages look up each page's extra columns in one batched query per
  column (not per row); only sorting founders by recent activity aggregates
  across all founders.

## Before deploying

1. CI green on PR #6.
2. Set `INTEL_SESSION_SECRET` on the web service.
3. Decide on a dedicated worker vs `INTEL_WORKER_IN_WEB`.
4. Watch volume headroom during the first bridge backfill.
5. Run `python backup_database.py` once after first use to confirm an `intel` archive is produced.
