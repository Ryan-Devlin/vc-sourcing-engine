# Handoff: venture intelligence platform (state as of 2026-12-02)

Read this first if you are picking up this repository (human or AI assistant).
It is written to be self-contained.

## 1. Where things stand right now

- **PR #6 is merged into `main`** (2026-12-02). Work continues on `main`.
- **Not hosted anywhere.** The app is built to deploy to any host from one
  `Dockerfile` with one `DATABASE_URL`; `docker-compose.yml` runs it on one
  machine. See `docs/DEPLOYMENT.md`. Keep it that way: durable state in
  Postgres, settings in environment variables, no host-only features.
- Locally verified: 1,217 Python tests pass (`tests/`, `ai-domain-search-engine/tests`,
  `zone-universe/tests`), frontend vitest 11/11, `npm run build` clean, and
  `tests/test_intel_postgres.py` against a local `postgres:16`. An automated
  browser walk-through of every page as admin and analyst found no errors
  outside the local-only crawl pages (see `docs/intel/STATUS.md`).
- **Not verified:** migrations and the first backfill against a copy of the
  production database, the UI used by a person on real deal flow, and the
  crawler against live websites.

## 2. What the product is (and the rules that govern it)

A venture sourcing platform evolving into **firm-agnostic venture intelligence**:
discover companies and founders, enrich, detect signals, score, evaluate against
each firm's own investment mandates, collect investor feedback for future ML.

Hard constraints the owner set — keep honouring them:

1. **Not tied to any one firm.** No firm's logo, name, colour, thesis or wording in
   product code or UI. Branding (product name, firm name, logo, accent colour) is a
   per-workspace setting with a neutral default. Thesis lives in per-workspace
   **mandates**, never in universal scores.
2. **No Streamlit.** The UI is React (Vite) served by FastAPI.
3. **Don't break the existing pipelines** (CertStream listener, screening, zone
   worker, Form D, Founder Signals). The new layer *reads* them; it never writes
   to their tables. The CertStream listener hot path is latency-critical — don't
   add work to it.
4. **No destructive DB operations**; migrations are additive only.
5. **Storage efficiency matters** (the Postgres volume has filled before): no
   duplicate rows, no bulky raw payloads, prune operational data.
6. **Missing data is not negative evidence**; scores must be explainable,
   versioned, reproducible; historical scores are never overwritten.
7. **Never require unavailable credentials**; integrations stay off until configured.

## 3. Repository map

| Path | What |
|---|---|
| `continuous_pipeline.py`, `certstream_filter.py`, `filter.py`, `classification_store.py` | **Legacy** CertStream intake + screening (still encodes one firm's thesis — see §9) |
| `zone-universe/` | CZDS zone files, daily deltas, its own RDAP client, `.com/.app` crawler |
| `ai-domain-search-engine/` | `.ai` discovery/crawler |
| `form_d.py`, `founder_signals.py` | SEC Form D intake; GitHub-based founder monitoring |
| `web_api.py` | FastAPI app; mounts the new router at `/api/intel` |
| **`intel/`** | **New venture intelligence layer** (below) |
| `webapp/src/` | React app: `shell.jsx` (header, nav, routing, auth, branding), `theme.css` (design system), `ui.jsx` (shared components), `brand.js`, `intel.jsx` (investor pages), `legacy.jsx` (pipeline/ops pages), `pages-*.css` |
| `webapp/dist/` | **Committed** production build (Railway serves it). Rebuild with `cd webapp && npm run build` after frontend changes. |
| `docs/intel/` | ARCHITECTURE, DATA_MODEL, SCORING, MANDATES, PROVIDERS, OPERATIONS, STATUS |

### `intel/` modules

| Module | Responsibility |
|---|---|
| `db.py`, `schema.py` | Connection + migrations. SQLite locally (`data/intel.sqlite3`), Postgres schema `intel` when a DB URL is set. Own connection pool pinned to the schema. |
| `entities.py` | Companies, people, domains (8 distinct dates), relationships, identity resolution, reversible merge/split, audit |
| `discovery.py`, `providers/` | `Observation` + idempotent `ingest_observation` (the only path from source to entity); legacy bridges; manual/CSV; credentialed placeholders (Crunchbase etc.) |
| `website.py` | SSRF-safe fetcher (IP-pinned, redirect-validated), team/founder extraction, LinkedIn classification, crawl priority + exploration queue |
| `enrichment.py` | Person enrichment providers (disabled / mock / Apify), state machine, snapshots, snapshot diff → dated career events |
| `signals.py` | Signal registry (43 types) + detectors; facts/events only, never opinions |
| `scoring.py` | Versioned configs (incl. the user's legacy 290/585-point frameworks), coverage states, freshness decay, persisted runs + contributions, reproduce |
| `mandates.py`, `workspaces.py` | Workspaces, roles, branding, mandates (hard constraints / soft preferences / composite), thesis fit |
| `evaluations.py`, `outreach.py`, `curation.py` | Blind review, rubrics, revisions, outcome labels, training export; outreach state machine; collections/saved searches |
| `rdap.py`, `zone_bridge.py` | RDAP for tracked companies (all TLDs via IANA bootstrap); CZDS first-seen via zone-worker hook |
| `maintenance.py` | Pruning, storage report, duplicate review |
| `jobs.py`, `pipeline.py`, `worker.py` | DB-backed job queue (idempotency + coalescing, retries, dead letter), handlers, scheduler `tick`, `python -m intel.worker` |
| `llm.py` | Optional LLM layer (off by default): fenced untrusted input, schema validation, quote verification, call log/cache |
| `api.py` | FastAPI router `/api/intel/*` (auth, workspaces, search, detail, scoring, mandates, review, outreach, analytics, ops) |

## 4. Conventions that are easy to break

- **SQL is written once for both SQLite and Postgres.** Use `?` placeholders
  (the Postgres adapter rewrites `?` → `%s`). Never put a literal `?` or `%` in
  SQL text — pass LIKE patterns as parameters. Booleans are `INTEGER 0/1`,
  timestamps ISO `TEXT`. `ON CONFLICT ... DO UPDATE` works on both.
- **Migrations:** append to `intel/schema.py` `MIGRATIONS`; `CREATE ... IF NOT
  EXISTS` / `ADD COLUMN` only. Migration 1 was amended during development because
  nothing has been deployed yet — **once PR #6 is deployed, never edit migration 1
  again; add migration 2.**
- **SQLite `BEGIN IMMEDIATE`** fails inside an open implicit transaction — commit first.
- **Jobs:** `idempotency_key` = "at most once ever" (scheduler ticks);
  `coalesce_key` = "merge only while still queued" (follow-up work such as
  re-detecting a person's signals). Using an idempotency key for follow-ups drops
  real work — this bug was found and fixed once.
- **Time zones:** store timestamps in UTC (`utc_now()`), but every calendar
  boundary (daily quotas, monthly budgets, once-a-day job keys, weekly
  releases) and every date shown in the UI is America/New_York. Use
  `intel/util.py` (`eastern_today`, `eastern_day_start`, `eastern_month_start`)
  and `webapp/src/domain.js` (`formatEasternDate`, `formatEasternDateTime`,
  `easternDaysAgo`); never `utc_now()[:10]` or a bare `toLocaleString()`.
  Hourly job keys stay UTC (an Eastern clock repeats an hour in November), and
  stored dedupe keys built from event dates are left as they are.
- **Pipeline extension sets use a leading dot**: `{".ai", ".com"}`.
- **Resolution rules:** companies by identifier → registrable domain (following
  redirects); people by strong identifier → name **plus** same company. Never merge
  on a name alone.
- **Signals are facts.** "Elite school" / "notable employer" are list matches
  evaluated at scoring time from the config's lists.
- **Tests** isolate DBs: the `intel_conn` fixture in `tests/conftest.py`; legacy
  stores are redirected by monkeypatching `continuous_pipeline.QUEUE_DB`,
  `common.QUEUE_DB`, `classification_store.CLASSIFICATION_DB`,
  `zone_universe.database.DATABASE`. Use synthetic fixtures only
  (`tests/intel_synthetic.py`) — never real founder/company data.
- Several older tests assert React behaviour by reading `webapp/src/legacy.jsx`
  / `shell.jsx` as text. If you rename UI strings, update those tests to keep the
  *behaviour* they protect, not just the string.

## 5. How to run and test

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e "ai-domain-search-engine[test]" -e "zone-universe[test]"
(cd webapp && npm ci && npm run build)

export PYTHONPATH="$PWD/ai-domain-search-engine/src:$PWD/zone-universe/src:$PWD"
.venv/bin/python -m pytest tests ai-domain-search-engine/tests zone-universe/tests -q   # all suites
.venv/bin/python -m pytest tests/test_intel_*.py -q                                      # new layer only
(cd webapp && npx vitest run)

./run_dashboard.sh        # local app at http://localhost:8501 (admin password from GLASSWING_ADMIN_PASSWORD, default local value)
python -m intel.worker --once   # one scheduler tick + job drain
```

Tests with a live Postgres: `TEST_DATABASE_URL=postgresql://… pytest tests/test_intel_postgres.py`
(uses a throwaway schema and drops only that).

## 6. Auth model (short)

- Existing single admin password → owner of workspace `default` (and can switch
  workspaces via `X-Intel-Workspace`).
- Workspace members sign in with workspace slug + handle + passcode (PBKDF2),
  HMAC-signed `gw_member` cookie. Roles: viewer, analyst, admin, owner.
- Every workspace-private query derives `workspace_id` from the session, never
  from the request body. Isolation is tested over HTTP (`tests/test_intel_api.py`).

## 7. Key environment variables

`INTEL_DATABASE_URL` (else falls back to the classification DB URL), `INTEL_DB_SCHEMA`,
`INTEL_SQLITE_PATH`, `INTEL_SESSION_SECRET` (**set in production**),
`INTEL_WORKER_IN_WEB`, `INTEL_RDAP_ENABLED/DAILY_LIMIT/MIN_INTERVAL_SECONDS`,
`INTEL_ZONE_BRIDGE` (`auto`), `INTEL_ENRICHMENT_PROVIDER` + `APIFY_*`,
`INTEL_LLM_ENABLED`, `INTEL_CRAWLER_USER_AGENT`, retention `INTEL_RETAIN_*_DAYS`.
Full list with defaults: `.env.example` and `docs/intel/OPERATIONS.md`.

## 8. Before the first deployment

Follow `docs/DEPLOYMENT.md`. Moving data between hosts is one repeatable
process: `python transfer.py export|import|verify` (see "Moving to a new host"
there). In short:

- [ ] Postgres, and `DATABASE_URL` on every service.
- [ ] `GLASSWING_ADMIN_PASSWORD` and `INTEL_SESSION_SECRET` on web (a deployed
      server refuses the built-in local defaults).
- [ ] Run web and the intel worker; add the discovery workers as needed.
- [ ] Watch database size during the first `legacy_screening` backfill
      (500 rows per scheduler hour).
- [ ] Read Operations → Data retention before setting `LEGACY_RETENTION_APPLY=true`.
- [ ] Back up once after first use; set your firm's branding (Settings → Branding).

## 9. Next work, in priority order

1. **Make the legacy screening pipeline firm-agnostic.** `filter.py`,
   `claude_classifier.py` (LLM review prompt), `daily_digest.py`,
   `training_data.py`, `diligence_logic.py` still encode one firm's thesis and
   wording. Direction: keep deterministic universal facts in screening, move
   thesis judgement into workspace mandates, and have LLM review take the active
   mandate as input. Multi-session. The inventory and safe migration sequence are
   complete in `docs/intel/LEGACY_DECOUPLING.md`. The immutable, hash-verified
   context is implemented in `intel/screening_context.py` and `claude_batch.py`
   can persist it across the async Batch API boundary. Next, wire a neutral
   fact-only prompt/schema to that context before changing live routing.
2. **Founder enrichment.** Off: no Apify account has been bought for this
   project, so do not set `APIFY_*` or assume a key exists. Only if the owner
   buys one: choose an Apify LinkedIn actor, confirm data-use rights, set
   `APIFY_*`, validate the output mapping (stays in
   `manual_review_required` until `APIFY_MAPPING_VALIDATED=true`). See
   `docs/intel/PROVIDERS.md`. Also port Founder Signals' OpenAlex lookup into a
   `PersonEnrichmentProvider`.
3. **Blind review everywhere:** server-side blind gating for ranking/detail/
   score-history endpoints, not only the review endpoint.
4. **LLM evidence extraction** in deep crawls for ambiguous roles
   (`llm.run_task("website_evidence", …)` exists; not wired in).
5. **Scale:** Postgres full-text search for entity text search; fold the per-row
   lookups in `queries.rank_*` into the main query before raising page sizes.
6. **Licensed sources:** implement `CrunchbaseProvider.fetch` etc. once credentials exist.

## 10. Known limitations

See `docs/intel/STATUS.md` → "Known limitations". Notable: blind mode doesn't hide
scores in ranking tables; mandate composites read system-default score configs
only; deterministic sector/HQ classifier is keyword-based; Form D funding cannot
say whether a round was institutional; collections can't be bulk-added from tables.
