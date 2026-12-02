# Discovery and enrichment providers

## Discovery providers

Interface ([`intel/discovery.py`](../../intel/discovery.py)):

```python
class DiscoveryProvider(Protocol):
    name: str
    description: str
    required_env: tuple[str, ...]
    def available(self) -> tuple[bool, str]: ...          # (ok, reason if not)
    def fetch(self, watermark: str, limit: int) -> tuple[list[Observation], str]: ...
    # optional: def bind(self, intel_conn): ...           # filter against known entities
```

`run_provider` records a `provider_runs` row, ingests the batch through
`ingest_observation` (the only path from observation to entity), and
advances `provider_state.watermark` only after the batch commits. Each
`Observation` has a `dedupe_key` (`provider:external_id`), so re-reads are
counted as duplicates rather than re-applied.

| Provider | Source | State |
|---|---|---|
| `legacy_screening` | `classifications` (CertStream, .AI, .COM/.APP screening), plus CertStream `first_seen` and RDAP dates for the same domains | Live, read-only |
| `sec_form_d` | Startup candidates from EDGAR Form D via the legacy Form D table | Read-only bridge, screened for recent operating issuers |
| `czds_delta` | Zone worker's daily added-domain files → `zone_first_seen` for **known** domains | On Railway the zone worker applies each day's file itself (`intel/zone_bridge.py`); this provider covers single-machine setups |
| `legacy_founder_signals` | `founder_candidates` + verified OpenAlex/ORCID | Live, read-only |
| `show_hn` | Official Hacker News Show HN API, external product/project domains only | On by default. One list and up to 24 item requests per six-hour window. |
| `crossref_research` | Recent papers and authors with authenticated ORCID | Set `INTEL_CROSSREF_TOPICS`. One query per day and at most 24 author–paper observations. |
| `accelerator_directories`, `university_directories` | Approved CSV rosters of companies and founders | Set one approved public HTTPS CSV URL per provider. Up to 100 source rows per day. |
| `university_venture_pages` | Official .edu cohort pages with named venture cards | MIT delta v and NYU Summer Launchpad included. One page checked per weekly cycle. |
| `crunchbase` | Licensed organization funding history | Off until the key, enable flag and domain shortlist are set. |
| `research_databases` | — | Reserved for licensed research adapters |
| `manual`, `csv_import` | UI/API | Push-style (`intel/providers/manual.py`) |

Bridges never write to legacy stores and add nothing to the CertStream
listener's hot path. Storage policy: only companies the legacy screening
judged worth a look are copied -- its `priority` and `review` buckets
(`INTEL_BRIDGE_BUCKETS`), not ghost, not parked/placeholder, live content, and
≥40 words or a legacy fit ≥25 (`INTEL_BRIDGE_MIN_WORDS`, `INTEL_BRIDGE_MIN_FIT`).

### Public discovery and approved rosters

Set `INTEL_CROSSREF_TOPICS` to a semicolon-separated list of technical topics.
The worker rotates through one topic each day and saves selected bibliographic
metadata. Paper authors appear as research leads in Founders. Founder roles
and company websites require separate source evidence. Crossref
topics are deployment settings and may be shared with Crossref as queries.
Keep private mandate language out of those settings.

Set `INTEL_ACCELERATOR_SOURCES` or `INTEL_UNIVERSITY_SOURCES` to an authorized
public HTTPS CSV in the same format. List the newest records first. Required
columns are `startup_id` (stable within the feed) and `source_url` (the public
source for the claim). Optional columns are `company_url`, `company_name`,
`description`, `founder_name`, `founder_linkedin`, `founder_orcid`,
`launch_status`, and `announced_on` (ISO date). A founder without a company
URL needs a personal LinkedIn or ORCID identifier. The value `stealth` in
`launch_status` records an expressly disclosed stealth signal.

These sources write compact, deduplicated observations to the intel store.
Scoring applies the workspace's current mandate locally. Discovery makes
zero Apify and LLM calls. Website follow-up uses the existing priority
threshold, exploration slice and page budget.

### University venture pages

The worker rotates weekly between MIT's 2026 delta v Demo Day cohort and
NYU's 2026 Summer Launchpad cohort. It checks robots.txt, skips unchanged
venture cards and takes company domains from links inside each named venture
card. Founder data comes from explicitly configured founder elements.
Disable the provider with
`INTEL_UNIVERSITY_PAGES_ENABLED=false`. To replace the list, set
`INTEL_UNIVERSITY_VENTURE_PAGES` to a JSON array of up to four objects with
`url`, `card`, `name`, and `website` CSS selectors. The `description`
and `founder` selectors are optional. Use `:scope` for a description that
shares the card's text with a leading venture name. Use official HTTPS .edu pages.

### University lab researchers

The public lab adapter starts with the University of Maryland's Perception
and Robotics Group roster. It checks one official page per week and saves
named people whose card publishes a unique personal LinkedIn URL. People
enter the Founders browser as researchers and can gain research evidence
before they have a company or a paid profile snapshot.

Use `INTEL_ACADEMIC_LABS_ENABLED=false` to disable the adapter. Set
`INTEL_ACADEMIC_LAB_PAGES` to override the default with up to four approved
HTTPS .edu rosters. Each entry specifies `url`, `card`, `name` and
`linkedin`. The `title` selector is optional. This provider makes no paid
calls and uses profile links published in the roster.

### Startup Form D

The startup bridge screens for recent incorporation and offering evidence.
It excludes pooled funds, holding vehicles, SPVs, debt-only issuers,
amendments and business combinations. Broad industry categories require
corroborating website evidence. Filings with a verified company website can
join the domain list. Other accepted issuers stay searchable by name and CIK.

The company profile shows offering size and amount reported sold separately.
These are filing disclosures. Round stage and institutional funding status
require separate evidence. Domain resolution reuses an existing CIK match.
Optional paid lookups require `FORM_D_PAID_DOMAIN_LOOKUP=true` and an
Anthropic key, with one batch of up to ten screened issuers per Eastern day.

### Licensed Crunchbase funding history

Set `CRUNCHBASE_API_KEY`, `INTEL_CRUNCHBASE_ENABLED=true` and
`INTEL_CRUNCHBASE_DOMAINS` with up to 100 approved domains already in the
platform. The key's plan must support organization search and the
`raised_funding_rounds` card. Confirm the licence permits your intended use.

The worker checks up to five due domains per Eastern day with a 30-day refresh
interval. A fresh match uses an exact website lookup and the organization
card. An already matched organization needs only the card lookup. Ambiguous
matches are skipped. The integration keeps a compact history of up to 100
rounds per response, their disclosed USD amounts and investor names. The
provider's rollup can supply a fallback total and stage for mandate scoring.
Set `INTEL_CRUNCHBASE_DAILY_COMPANY_LIMIT` to lower the cap or to zero to
pause requests. Analytics counts requests as unpriced usage.

### Add a discovery provider

1. Create a class with the interface above in `intel/providers/<name>.py`;
   map each record to an `Observation` (domain, `company_identifiers`,
   `company_fields`, `domain_events`, `people`, `funding`, `provenance`).
2. `register_provider(MyProvider.name, MyProvider)` at module bottom, and
   import the module in `discovery._load_builtin_providers`.
3. List credentials in `required_env`; `available()` must return `False`
   with a reason when they are missing.
4. Use `provenance="licensed:<name>"` for licensed data.
5. Add a test with a fake upstream.

## RDAP and CZDS

Both are used for dates, and only for domains the intel store already
tracks. The zone worker already turns CZDS into new-company discovery: it
crawls each day's new registrations, and the ones its screening keeps arrive
here through `legacy_screening`.

**RDAP** (`intel/rdap.py`, job `rdap_lookup`, hourly, 40 per run, 300 per
day by default)

- Candidates: the primary domain of each active company with no registration
  date. Never the CertStream or zone firehose.
- The zone worker's existing RDAP cache is read first; those cost nothing.
- Servers come from IANA's bootstrap registry (`data.iana.org/rdap/dns.json`,
  cached for 7 days), so `.ai`, `.io`, `.dev` and the rest are covered, not
  just `.com`/`.app`. If IANA is unreachable, the cached list (or the zone
  worker's `.com`/`.app` servers) is used.
- Per-registry throttle; a 429 stops calls to that registry for the batch.
- Stored: registration date (as a `domain_registered` domain event),
  registrar, expiry. The RDAP JSON is discarded.
- Re-checked only after expiry (to catch a drop and re-registration). Not
  found: 90 days. No RDAP for the TLD: 30 days. Errors: back off, give up
  after 5 tries for 30 days.

**CZDS** (`intel/zone_bridge.py`)

- After each successful daily import, the zone worker streams that day's
  `added.txt.gz` (100–165k names for `.com`) once, compares it against the
  set of tracked domains for that TLD, and records `zone_first_seen` only for
  matches. Nothing else from the file is stored.
- It runs in the zone worker because the files live on that service's volume.
  It is isolated: a failure is logged as an `intel_zone_bridge` event and
  never fails the import. It only writes when the intel store is the shared
  Postgres database (the zone worker already has `DATABASE_URL`).
- Domains that become companies after their zone day get their date from
  RDAP instead.

## Website crawling

[`intel/website.py`](../../intel/website.py). `SafeFetcher` allows only
http/https on ports 80/443, rejects credentials in URLs and local hostnames,
resolves every hop (including each redirect) and refuses if *any* address is
non-public, then connects to the validated IP (no re-resolution, so DNS
rebinding cannot redirect it). Bodies are capped at 2 MB; robots.txt is
honoured (`deep_crawl.respect_robots`). Client-rendered pages are flagged
`needs_browser_render`; no headless browser is bundled.

Deep-crawl selection (`system_settings.deep_crawl`): priority = weighted sum
of relevance (max mandate fit, else legacy screening fit, else 0.5 if
unknown), freshness, data gap, founder gap, investor interest and mandate
matches, independent of founder scores; threshold `min_priority`. A random
`exploration_rate` slice of below-threshold companies is crawled too.

Scheduled crawls can reuse successful crawler text from the last 24 hours
when a live sitemap and team page yield a structurally associated founder
profile. The crawl then skips the homepage request. Manual crawls always fetch
the homepage. Set `deep_crawl.source_cache_max_age_hours` to `0` to turn off reuse.

**Who counts as the startup's founder.** Checked against real startup sites,
whose homepages are full of testimonials and investor logos. A wrong founder
is worse than a missing one, so:

- Founder, CEO and team cards count only on team, founders, leadership and
  about pages. On the homepage only a "Jane Doe, co-founder" sentence counts;
  on blog, press and other pages only the site's own JSON-LD.
- Testimonial, customer, press and partner sections are skipped. Under an
  investors or advisors heading the section decides the role ("Founder of
  Acme" there is an advisor).
- A leadership title tied to another organisation ("CEO at Vercel", "founder
  of Gumroad", JSON-LD about a different organisation) is not this company's.
- Names cannot contain role or page words ("Engineering Blog", "Founder
  Christian Bach"); a bare name with no role, LinkedIn link or bio is not stored.

## Person enrichment

Interface ([`intel/enrichment.py`](../../intel/enrichment.py)):

```python
class PersonEnrichmentProvider(Protocol):
    name: str
    def status(self) -> ProviderStatus: ...
    def estimate_cost(self, count: int) -> float: ...
    def submit(self, requests: list[EnrichmentRequest]) -> list[EnrichmentResult]: ...   # ok | pending | not_found | error
    def poll(self, external_run_id: str, requests) -> list[EnrichmentResult] | None: ... # None = still running
```

Implementations: `DisabledProvider` (default), `MockEnrichmentProvider`
(fixtures only; output stamped `synthetic`; never invents profiles),
`ApifyLinkedInProvider`.

States (`person_enrichment.state`): `not_requested`, `queued`, `running`,
`partially_enriched`, `successfully_enriched`, `stale`, `failed`,
`provider_disabled`, `manual_review_required`, plus first/last enriched,
count, completeness, estimated and actual cost, retries, failure reason and
next refresh. Fresh profiles are not re-requested; refresh intervals are 30
days with investor interest, 60 with recent activity, 180 otherwise.

### Configure an authorised Apify integration

Before enabling, confirm that the actor's data collection is permitted for
your use (LinkedIn's terms restrict automated collection; the existing
Founder Signals module deliberately does not scrape LinkedIn). This platform
only collects professional fields; `normalize_profile` drops everything else.

```env
INTEL_ENRICHMENT_PROVIDER=apify
APIFY_ENRICHMENT_ENABLED=true
APIFY_API_TOKEN=…                      # sent as a Bearer header, never in URLs
APIFY_LINKEDIN_ACTOR_ID=harvestapi/linkedin-profile-scraper
APIFY_PROFILE_BATCH_SIZE=10
APIFY_MAX_CONCURRENT_RUNS=1
APIFY_AUTO_ENRICH_FOUNDERS=true
APIFY_DAILY_PROFILE_LIMIT=100
APIFY_SCHEDULED_REFRESH_LIMIT=10
APIFY_MONTHLY_BUDGET_USD=50
APIFY_ESTIMATED_COST_PER_PROFILE_USD=0.01
APIFY_MAPPING_VALIDATED=false          # set true only after checking real output
```

The HarvestAPI actor has built-in input and output mapping for its profile
details mode without email collection. Other actors can override the input
template and dotted-path output mapping. The worker pools due jobs by
canonical profile URL and polls each actor run once per interval. It reserves
the estimated cost at submission, sets a per-run charge cap, and replaces
the estimate with the reported charge after completion. The Eastern-calendar monthly
limit defaults to $50 and covers Sourcing's recorded runs. Set it to zero
to pause paid submissions.

The daily scheduler queues up to ten due Apify profiles by default. A
founder already tracked through a collection, investor review, or outreach
gets priority. Refreshes use the active provider's own records. Set
`APIFY_SCHEDULED_REFRESH_LIMIT=0` to pause automatic refreshes. Manual
enrichment shares the existing daily and monthly provider caps.

Start with **Enrich profile** on a few approved founders with known URLs.
With `APIFY_MAPPING_VALIDATED=false` the worker saves normalized snapshots in
`manual_review_required`. Once you validate the output, set the flag to
`true` and request enrichment again to populate the profile page.
`APIFY_AUTO_ENRICH_FOUNDERS` defaults to true once Apify is enabled and
validated. Set it to false to pause enrichment from deep crawls.

Automatic website enrichment requires a validated mapping. The crawl
checks every fetched page for personal LinkedIn links and prioritizes
team and about pages, including one level of nested team links, within the
existing page budget. Automatic enrichment applies to the configured
founder and executive roles with a named profile link. A validated
LinkedIn snapshot can link a current founder to an existing company when
the experience lists the exact company LinkedIn page already on record.

Add a researcher to a collection to watch for new activity. With validated
Apify enabled, the scheduler can use up to two slots in the existing daily
refresh allowance to establish a baseline for watched researchers with
known LinkedIn URLs. Subsequent snapshots follow the normal refresh rules.
Signals includes an in-app feed of new founder links and observed founding
or stealth disclosures from the last 90 days. Initial profile history is
eligible for scoring and is excluded from transition alerts.

### Add an enrichment provider

Implement the interface, add it to `active_provider()` behind an env
selector, report usage through `record_usage`, keep credentials in env vars,
and add a test with a fake transport (see `_FakeHTTP` in
`tests/test_intel_enrichment_jobs.py`).

## LLM provider

[`intel/llm.py`](../../intel/llm.py). Off unless `INTEL_LLM_ENABLED=true`.
`AnthropicProvider` uses the official SDK with structured JSON output and
server-side refusal fallback. Model per task: `INTEL_LLM_MODEL_<TASK>`, else
`INTEL_LLM_MODEL`, else `claude-opus-5-5`. Website text is fenced as
untrusted data; outputs are schema-validated; quotes not found verbatim in
the source are dropped; calls are logged and cached in `llm_calls`. Nothing
in the default pipeline calls it yet; `run_task(conn, "website_evidence", text)`
is the integration point.
