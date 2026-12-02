# Venture Intelligence Platform (V2) — Architecture

Status: Phases 0–8 have a working, tested foundation. See
[`STATUS.md`](STATUS.md) for exactly what is built, what is stubbed, and what is
waiting on credentials or decisions.

## 1. Repository audit (Phase 0)

### What exists today

| Layer | Module(s) | Store | Notes |
|---|---|---|---|
| CertStream discovery | `continuous_pipeline.py`, `certstream_filter.py`, `intake_score.py`, `collector.py` | `pipeline.domains` (Postgres) / `data/pipeline_queue.sqlite3` | Hot path is latency-critical (see comments in `register_domain_events`). |
| CZDS zone snapshots + RDAP | `zone-universe/` (`zone_parser.py`, `rdap.py`, `worker.py`) | `zone_universe.*` | Daily deltas (`zone_daily_deltas`), registration dates (`domain_registration`). |
| `.ai` discovery / Common Crawl | `ai-domain-search-engine/` | `ai_search.*` | Own crawler and FTS. |
| SEC Form D | `form_d.py` | `public.form_d_filings` | Atom feed + XML parse + domain resolution. |
| Website screening | `filter.py` (6.2k lines) | `public.classifications` | Deterministic, Glasswing-specific thesis scoring and routing. |
| LLM diligence | `claude_classifier.py`, `claude_batch.py`, `claude_budget.py` | `public.claude_diligence` | KEEP/REJECT only. |
| Founder monitoring | `founder_signals.py` | `public.founder_*` | GitHub API + OpenAlex/Semantic Scholar pedigree. Person-centric; no company link. |
| Human labels | `classification_store.py`, `training_truth.py`, `training_data.py` | `public.manual_decisions`, `training_labels`, `movement_log` | Domain-keyed Yes/No. |
| Web | `web_api.py` (FastAPI) + `webapp/src/main.jsx` (React, one file) | — | One shared admin password; reads are public, writes need admin. |
| Ops | `runtime_control.py`, `health_monitor.py`, `funnel.py`, backups | `runtime.*` | Railway, 4 services + shared Postgres + R2. |

### Reusable as-is

- `db_backend.py` — the SQLite/Postgres dual backend, pool, advisory-lock and
  "schema already current" helpers. The new layer uses it unchanged.
- `common.stable_domain`, `clean` — domain and text normalisation.
- `zone_universe.rdap.parse_rdap` — RDAP event parsing.
- Every existing table, as a *source*. Nothing is copied wholesale.

### Architectural limits that shape V2

1. **Everything is keyed by domain and tuned to one thesis.** `classifications`
   mixes universal facts (title, description, availability) with Glasswing
   opinion (`fit_score`, `routing_bucket`). `filter.py` caps scores for
   non-US, consumer, mature companies — a different fund would want those.
2. **No person↔company model.** Founder Signals people are not linked to
   companies; screening finds founders only as regex "green flags".
3. **One identity.** A single shared admin password; no member identity, so
   no per-investor evaluations, workspaces, or blind review are possible.
4. **Storage is constrained.** Recent commits (`40121b4`, `a91fd36`) deal with
   the Postgres volume filling. Junk is purged by design
   (`automated_exclusions`). V2 must not re-import 250k queue rows.
5. **Hot paths are fragile.** The CertStream listener and the classification
   migration have documented incidents caused by extra synchronous work and
   repeated DDL. V2 must not add work to them.

### Technical debt noted (not fixed here)

- `web_api.py` and `main.jsx` are monoliths; V2 code is added as separate
  modules (`intel/`, `webapp/src/intel.jsx`) rather than growing them.
- 10 tests fail in the combined three-directory run and 3 fail in `tests/`
  alone on a fresh checkout without `data/` (Streamlit page smoke tests and
  order-dependent store tests). These failures predate V2 and are unchanged.

## 2. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | New package `intel/` with its own schema (`intel` in Postgres, `data/intel.sqlite3` locally). | Additive and separable. The legacy `public` schema is never altered, so the existing pipeline cannot be broken by a V2 migration, and the intel layer can be backed up, exported or dropped independently. |
| D2 | `INTEL_DATABASE_URL` selects Postgres; when unset it reuses the classification store's database variable. | Workers on separate Railway services must share one store. Falling back is safe here because the target schema is new and empty — unlike the existing subsystems, nothing populated can be silently redirected. |
| D3 | Discovery from existing pipelines is **pull-based** (`intel/providers/legacy.py`), using watermarks over existing tables. | Zero changes to the CertStream hot path, Form D, or zone workers. Bridges are idempotent and resumable. |
| D4 | Only retained companies are bridged by default (`INTEL_BRIDGE_MIN_FIT`, buckets). | Storage limits. Junk was already purged by the legacy pipeline; the CertStream first-seen time is recorded as an observation only for domains that became companies. |
| D5 | Universal intelligence (companies, people, observations, signals, scores) is workspace-free. Opinions (mandates, evaluations, comments, outreach, collections, saved searches) always carry `workspace_id`. | "Data collection must not depend on the thesis", and confidential data must not cross firms. |
| D6 | Every record carries `provenance` (`independent`, `licensed:<provider>`, `workspace:<id>`, `manual`). | Lets a later deployment answer "can this record be shown to firm B?". |
| D7 | Scores are append-only `score_runs` with contribution rows; the entity row holds only a pointer to the latest run. | Reproducibility and history; nothing is overwritten. |
| D8 | Scoring configs and mandate definitions are immutable versioned JSON. Editing creates a new version. | Reproduce any past score or evaluation exactly. |
| D9 | Member identity via signed `gw_member` cookie; the existing admin session maps to a built-in owner of the default workspace. | Adds per-investor identity without breaking the existing single-password login. |
| D10 | Persistent DB-backed job queue (`intel/jobs.py`), `FOR UPDATE SKIP LOCKED` on Postgres, `BEGIN IMMEDIATE` on SQLite. | The stack already runs DB-backed queues; no Redis/Celery needed. |
| D11 | Enrichment providers are disabled unless explicitly enabled *and* credentialed. Apify actor I/O is described by a configurable mapping and an unvalidated mapping routes results to `manual_review_required`. | "Do not assume an actor's schema"; app must work without credentials. |
| D12 | Website crawling uses an SSRF-guarded fetcher (scheme/port allow-list, DNS resolution checked against private ranges on every redirect hop, size cap, robots.txt). | Crawled URLs are attacker-controlled. |
| D13 | LLM use is optional and behind `intel/llm.py`; deterministic extraction runs first. Untrusted website text is fenced and outputs are schema-validated and logged. | Cost, prompt-injection safety, reproducibility. |

## 3. Layered architecture

```text
 Discovery providers ──► DiscoveryObservation ──► Entity resolution ──► companies / people / domains
 (certstream, czds,        (idempotent by            (domain, redirects,      company_people (typed, evidenced)
  rdap, form_d, csv,        provider+external_id)     linkedin, orcid, …)
  manual, legacy)                                                         │
                                                                          ▼
 Website crawl (SSRF-safe) ──► people + LinkedIn + roles ──► Enrichment providers (mock/apify/disabled)
                                                                          │   person_snapshots (append-only)
                                                                          ▼
                                       Signal detection (registry, correlation groups, evidence)
                                                                          │
                                                                          ▼
                       Scoring engine (versioned configs, freshness decay, coverage, contributions)
                                                                          │
                     ┌────────────────────────────────────────────────────┴──────────┐
                     ▼                                                               ▼
        Mandate engine (per workspace, versioned,                  Rankings (founders, companies,
        hard constraints / soft preferences, thesis fit)            composite per mandate)
                     │                                                               │
                     └──────────────► Human evaluation (blind) ◄─────────────────────┘
                                              │
                                              ▼
                                 Outreach tracking ──► Analytics / funnel / label export
```

Each arrow is a function in one module with a typed input; layers never reach
into another layer's tables directly except through that module.

## 4. Module map

| Module | Responsibility |
|---|---|
| `intel/db.py` | Connection, schema pinning, versioned migrations, `transaction()` helper. |
| `intel/schema.py` | Ordered migration list (DDL). |
| `intel/normalize.py` | Domain, URL and LinkedIn normalisation/classification; name normalisation. |
| `intel/entities.py` | Companies, people, domains, relationships, identifiers, observations; resolution, merge/split, audit. |
| `intel/discovery.py` | `DiscoveryProvider` protocol, `Observation`, `ingest_observations`, provider registry and run ledger. |
| `intel/providers/legacy.py` | Pull bridges: CertStream queue, classifications, Form D, zone/CZDS + RDAP, Founder Signals. |
| `intel/providers/manual.py` | Manual additions and CSV import. |
| `intel/website.py` | Safe fetcher, page selection, JSON-LD/OG/team-card/LinkedIn extraction, role classification, crawl priority + exploration queue. |
| `intel/enrichment.py` | `PersonEnrichmentProvider`, mock/disabled/Apify, enrichment state machine, snapshots, diff → career events. |
| `intel/signals.py` | Signal registry, detectors, correlation/dedupe, evidence. |
| `intel/scoring.py` | Configs (legacy + normalised), engine, freshness, coverage states, persistence, incremental + bulk recompute. |
| `intel/mandates.py` | Workspaces, members, mandates + versions, criteria evaluation, thesis fit, composite ranking. |
| `intel/evaluations.py` | Rubrics, evaluations with revisions, blind-review redaction, label export. |
| `intel/outreach.py` | Drafts, explicit state transitions, duplicate-outreach warnings. |
| `intel/jobs.py` | Persistent queues, retries/backoff, dead letter, cancel, budgets, usage. |
| `intel/llm.py` | Provider abstraction, fenced untrusted input, schema validation, call log, cache. |
| `intel/analytics.py` | Funnel, metrics, score-vs-label analysis. |
| `intel/api.py` | FastAPI router mounted at `/api/intel`. |
| `intel/worker.py` | Job runner entrypoint (`python -m intel.worker`). |
| `intel/pipeline.py` | Job handlers chaining the layers; scheduler `tick`. |
| `intel/queries.py` | Rankings, filter DSL, detail views, timeline, graph. |
| `intel/classify.py` | Deterministic sector/customer/maturity/HQ classification. |
| `intel/curation.py`, `intel/settings.py`, `intel/workspaces.py` | Collections and saved searches; system settings; workspaces, members, roles. |

## 5. Phase plan

| Phase | Scope | State |
|---|---|---|
| 0 | Audit, this document, baseline tests | Done |
| 1 | Schema, entities, observations, resolution, legacy bridges | Done |
| 2 | Website→founder pipeline | Done (deterministic; optional LLM hook) |
| 3 | Enrichment providers, states, snapshots, career events | Done (Apify needs credentials + actor validation) |
| 4 | Signals + scoring | Done |
| 5 | Workspaces, mandates, thesis fit, composite | Done |
| 6 | Frontend (`webapp/src/intel.jsx`) | Done (route-tested; not browser-tested) |
| 7 | Human evaluation incl. blind review | Done |
| 8 | Outreach + operational analytics | Done (no automatic sending, by design) |

Detailed docs: [`DATA_MODEL.md`](DATA_MODEL.md), [`SCORING.md`](SCORING.md),
[`MANDATES.md`](MANDATES.md), [`PROVIDERS.md`](PROVIDERS.md),
[`OPERATIONS.md`](OPERATIONS.md).
