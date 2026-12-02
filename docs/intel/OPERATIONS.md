# Operations: setup, deployment, running the pipeline

## Local development

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt -e "ai-domain-search-engine[test]" -e "zone-universe[test]"
(cd webapp && npm ci && npm run build)
PYTHONPATH="$PWD/ai-domain-search-engine/src:$PWD/zone-universe/src:$PWD" \
  .venv/bin/uvicorn web_api:app --port 8501
```

Open `http://localhost:8501/#intel`, log in with the existing admin password,
and you are the owner of the `default` workspace. With no database variables
set the intel store is `data/intel.sqlite3` (`INTEL_SQLITE_PATH` overrides).

Demo without any external calls (synthetic data only):

```bash
INTEL_ENRICHMENT_PROVIDER=mock .venv/bin/python -m intel.worker --once
```

(The mock provider has no fixtures outside tests, so enrichment requests end
in `manual_review_required`; use the test fixtures in
`tests/intel_synthetic.py` to see a full run.)

Tests:

```bash
PYTHONPATH="$PWD/ai-domain-search-engine/src:$PWD/zone-universe/src:$PWD" \
  .venv/bin/python -m pytest tests/test_intel_*.py -q
# Postgres parity (CI runs this automatically):
TEST_DATABASE_URL=postgresql://… .venv/bin/python -m pytest tests/test_intel_postgres.py -q
```

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `INTEL_DATABASE_URL` | unset → reuse `CLASSIFICATION_DATABASE_URL` / `DATABASE_URL` / `PIPELINE_DATABASE_URL`; `sqlite` forces local | Intel store |
| `INTEL_DB_SCHEMA` | `intel` | Postgres schema name |
| `INTEL_DB_POOL_SIZE` | 4 | Dedicated pool size per process |
| `INTEL_SQLITE_PATH` (or legacy `GLASSWING_INTEL_DB`) | `data/intel.sqlite3` | Local SQLite path |
| `INTEL_SESSION_SECRET` | derived from admin password | Member-cookie HMAC key. **Set in production.** |
| `INTEL_DEFAULT_WORKSPACE_SLUG` / `_NAME` / `INTEL_DEFAULT_FIRM_NAME` | `default` | The workspace the admin login maps to |
| `INTEL_WORKER_IN_WEB` | false | Run the worker loop inside the web service |
| `INTEL_WORKER_INTERVAL_SECONDS` / `INTEL_WORKER_BATCH` | 30–60 / 25 | Worker cadence |
| `INTEL_BRIDGE_MIN_WORDS` / `INTEL_BRIDGE_MIN_FIT` | 40 / 25 | Which legacy screening rows are bridged |
| `INTEL_BRIDGE_BUCKETS` | `priority,review` | Which screener buckets are bridged. Its hard rejects are left out so they do not each become a company to crawl and store; add `reject` for a thesis that differs from the screener's |
| `INTEL_RDAP_ENABLED` / `_DAILY_LIMIT` / `_MIN_INTERVAL_SECONDS` | true / 300 / 1.5 | RDAP lookups for tracked companies |
| `INTEL_ZONE_BRIDGE` | auto | Zone worker records CZDS first-seen dates (auto = only with shared Postgres) |
| `INTEL_RETAIN_*_DAYS` | 14/90/30/400/30 | Retention for jobs, dead jobs, provider runs, usage, failed LLM calls |
| `INTEL_SCORE_FRESHNESS_STEP` | 5 | Points a time-only score change must move before it is recorded |
| `INTEL_ENRICHMENT_PROVIDER` | unset → disabled | `apify` or `mock` |
| `APIFY_*` | unset (no Apify account) | Optional Apify adapter, unused unless an account is bought. See PROVIDERS.md. Once configured, it has a $50 monthly budget (Eastern calendar month) and up to ten scheduled refreshes per day by default |
| `INTEL_LLM_ENABLED`, `INTEL_LLM_MODEL`, `INTEL_LLM_DAILY_CALL_LIMIT` | false / `claude-opus-5-5` / 20 | Optional Claude tasks and their daily request cap (Eastern day) |
| `INTEL_UNIVERSITY_PAGES_ENABLED`, `INTEL_UNIVERSITY_VENTURE_PAGES` | true / MIT and NYU rosters | Rotate across up to four official university venture pages |
| `INTEL_ACCELERATOR_SOURCES`, `INTEL_UNIVERSITY_SOURCES`, `INTEL_CROSSREF_TOPICS` | unset | Enable approved accelerator or university CSV rosters and topic-based Crossref discovery |
| `CRUNCHBASE_API_KEY`, `INTEL_CRUNCHBASE_ENABLED`, `INTEL_CRUNCHBASE_DOMAINS` | unset / false / unset | Enable licensed funding history for an explicit shortlist |
| `INTEL_CRUNCHBASE_DAILY_COMPANY_LIMIT` | 5 | Daily company cap (Eastern day), configurable from 0 to 5 |
| `INTEL_RESEARCH_PROVIDER` | unset | Reserved for licensed research adapters |

## Deployment (Railway)

The intel layer needs no new infrastructure. On first use it runs
`CREATE SCHEMA IF NOT EXISTS intel` and its tables in the existing Postgres
(additive only; nothing in `public`, `pipeline`, `ai_search` or
`zone_universe` changes). Migration is lazy, on the first `/api/intel` write
or worker start, not at web boot.

1. Set `INTEL_SESSION_SECRET` on `web`.
2. Choose where jobs run:
   - **Dedicated worker (recommended):** a new service using
     `railway.intel-worker.json` (`python -m intel.worker`) with the same DB
     variables as `web`. Respects the platform-wide pause
     (`runtime_control.automation_enabled`).
   - **In-process:** `INTEL_WORKER_IN_WEB=true` on `web` for low volume.
3. Storage: the bridges copy only retained companies. Watch volume headroom
   (`health_monitor`) after the first `legacy_screening` backfill, which
   pages through the whole classification table 500 rows per hour by
   default. Trigger more batches from Research → *Run* if you want it faster.
4. Backups: `backup_database.py` includes the `intel` schema once it exists
   (the table list is derived from the migrations). Run it once after first
   use to confirm an `intel` archive appears.

## Running and inspecting the pipeline

**Navigation.** Four tabs: **This week** (the weekly list, the signed-in
landing page), **Review queue**, **Companies & founders**, and **Tracked**
(collections, outreach and watched founders). Mandates and workspace settings
are in the user menu. System administrators get three more pages from
**More**: **Operations** (overview, sources & jobs, signals, system health,
data retention), **Analytics** (sourcing, pipeline funnel) and **Pipeline
monitors** (screening, CertStream, domain intake and crawler, SEC Form D,
talent monitor, LLM review queue, competitive landscape). A company page has a
**Competitor workbook** button for admins. Old links keep working.

The worker publishes each Monday at or after midnight America/New_York.
On its first run it starts from the week of the oldest waiting founder, so
startups found before the worker first ran still appear in their own week.
It processes missed releases in order, one per scheduler tick, and retries a
release whose job failed on the next tick. Each release lists the startups
whose first current founder or co-founder was identified that week
(including existing relationships newly identified as founders), **one row
per startup, ever**. Each row shows one founder: the highest founder-quality
score; when nobody is scored, the CEO, then a founder over a co-founder. A
co-founder found in a later week joins the existing row and does not re-list
the startup. The order is the mean of the shown founder's and the company's
quality scores captured at publication; startups with no usable score appear
at the bottom. Publishing uses existing evidence and makes no external API
calls.

**Analytics** reports provider usage across the installation. Reported Apify
charges and outstanding estimates appear separately. Claude tasks show token
estimates where rates are recorded. Legacy Claude and Crunchbase usage may
have no recorded price. Repeat counts cover tracked targets in the reporting
window and include scheduled refreshes. Legacy Claude's hourly and daily
limits apply to ordinary jobs. Administrator overrides are audited.

Discovery source metrics follow the selected company cohort. Each company
counts once per discovery provider. Shortlisted companies have a positive
investor verdict and qualify under at least one current active mandate in
the viewer's workspace.

The crawl worker fetches pages outside the database write transaction and
checks that the company still has the same domain before applying evidence.
The crawler checks robots.txt for the homepage, sitemap, and redirect targets.

- **Scheduler tick** (`pipeline.tick`, hourly keys): runs every available
  discovery provider, schedules deep crawls (threshold + exploration), daily
  enrichment refresh, hourly dirty-entity sweep, daily freshness rescore.
- **Queues:** `domain_discovery`, `deep_crawl`, `founder_enrichment`,
  `signal_detection`, `score_calculation`, `mandate_evaluation`, …
  (`jobs.QUEUES`). `python -m intel.worker --queues deep_crawl` dedicates a
  worker to one queue.
- **Retries:** exponential backoff with jitter (30 s doubling, 1 h cap);
  `dead` after `max_attempts` (dead-letter). Retry or cancel from Research →
  Jobs or `POST /api/intel/jobs/{id}/retry|cancel`. Expired leases return to
  the queue automatically.
- **Idempotency:** scheduled work uses `idempotency_key` (at most once per
  window); follow-up work uses `coalesce_key` (merged only while still
  waiting, so a change after a run started is never lost).

## Spending credits and keeping data

**Paid founder enrichment** (Apify, off until an account is bought) runs
automatically only when the founder's LinkedIn profile is linked from their
own startup's crawled website, on the founder's own entry (a structural or
JSON-LD link). A profile URL from anywhere else waits for someone to press
**Enrich**. Scheduled refreshes re-buy a profile only for founders the team is
tracking (saved, contacted, or evaluated as worth pursuing). An automatic
request without a reason writes nothing (`enrichment.automatic_basis`).

**Claude (legacy screening).** Every call the classifier pays for is recorded
in `claude_calls` before the run can fail: the classifier writes its attempt
report before the immediate calls and again after a batch is submitted, and
the pipeline records that report even when the run exits with an error. So the
100-per-24-hours cap and the 7-day retry cooldown always see the spend. Pausing
automation also pauses the LLM review queue; queued reviews run on resume.

**Retention** (`intel/retention.py`, run by the daily maintenance job):

- Kept indefinitely: any company or founder someone in a workspace evaluated,
  commented on, saved to a collection, contacted or labelled, plus the
  founders and companies linked to it.
- Disqualified early: a company whose website has failed both of its last two
  crawls and has never loaded (blocked by robots.txt does not count) gets
  `status='disqualified'`. That takes it off every list and stops crawls,
  scoring and enrichment. A person's review always wins over this rule.
- Deleted: disqualified companies after `INTEL_RETAIN_DISQUALIFIED_DAYS`
  (14); anything else nobody reviewed after `INTEL_RETAIN_UNREVIEWED_DAYS`
  (90) from when it was first found. Its founders go too unless something
  kept links to them. Founders found on their own (academic and talent
  monitoring) have no company and are left alone.
- A deleted domain is recorded in `pruned_domains`. Automatic sources skip it
  for `INTEL_PRUNED_DOMAIN_DAYS` (365) so it is not re-created, re-crawled or
  re-enriched. Adding it manually, or a new funding filing, brings it back.
- Each company page shows whether it is kept or the date it will be deleted.
- `INTEL_DELETE_UNREVIEWED=false` turns deletion off (disqualification still
  applies).

**Screening-store retention** (`legacy_retention.py`, run once per Eastern
day after 3am by the web service) applies the same rule to the legacy store:

- Kept: human or portfolio labels, tracked companies, manual overrides, and
  domains whose Claude review is queued or running.
- Deleted, leaving an `automated_exclusions` tombstone so no crawler screens
  the domain again and Claude is never paid for it twice: machine rejects 45
  days after first screening (after the 14- and 30-day revisits), everything
  else unreviewed after 90. The classification, run membership, movement
  log, Claude verdict and review-queue row, machine training labels, .AI and
  zone page text and orphan HTML go; the queue row stays as `discarded` so
  CertStream never re-queues it.
- **Report only until `LEGACY_RETENTION_APPLY=true`** is set on the web
  service. At most `LEGACY_RETENTION_DAILY_LIMIT` (10,000) domains are
  deleted a day, in batches of 500, so the write-ahead log stays small.
- The report is under **More → Operations → Data retention**. From a shell:
  `python legacy_retention.py` (report) or `python legacy_retention.py --apply`.

## Recompute scores

- One entity: `POST /api/intel/entities/{type}/{id}/recompute`.
- Everything of a type: `POST /api/intel/scoring/recompute?entity_type=company`
  (batched jobs).
- After changing the default config: automatic batch jobs.
- Mandate results: `POST /api/intel/mandates/{id}/evaluate` (or `?inline=true`
  for small sets). Companies are also re-evaluated whenever they are rescored.

## Review historical scores

`GET /api/intel/entities/{type}/{id}/score-history` lists every run (config,
engine version, score, coverage, state, trigger, time). `GET
/api/intel/score-runs/{run_id}` returns its contribution breakdown;
`…/reproduce` recomputes it from stored inputs and reports whether it
matches. Investor evaluations store the score snapshot they were made
against.

## Export training data

`GET /api/intel/training-export?format=csv` (workspace-scoped): one row per
evaluation with first (independent) and current verdicts and ratings, blind
flag, mandate and rubric versions, the score snapshot at first rating, all
outcome labels, and whether the entity came from an exploration queue.
Unrated entities are excluded (no rating ≠ negative).
