# Data model

All tables live in the `intel` Postgres schema (or `data/intel.sqlite3`
locally). DDL: [`intel/schema.py`](../../intel/schema.py). Migrations are
ordered, additive, and recorded in `schema_migrations`.

## Ownership classes

| Class | Tables | Visible to |
|---|---|---|
| **Universal intelligence** | `companies`, `company_identifiers`, `domains`, `domain_events`, `people`, `person_identifiers`, `company_people`, `employment_history`, `education_history`, `publications`, `achievements`, `funding_events`, `institutions`, `discovery_observations`, `website_*`, `person_extractions`, `person_*snapshots`, `company_snapshots`, `career_events`, `signals`, `signal_evidence`, `score_runs`, `score_contributions` | Every workspace |
| **Shared configuration** | `scoring_configs` (default flag is system-wide), `system_settings`, `provider_state`, `provider_runs`, `provider_usage`, `jobs`, `llm_calls` | Operators |
| **Workspace-private** (always filtered by `workspace_id`) | `workspaces`, `workspace_members`, `mandates`, `mandate_versions`, `mandate_evaluations`, `evaluation_rubrics`, `investor_evaluations`, `evaluation_revisions`, `outcome_labels`, `comments`, `outreach_records`, `outreach_events`, `collections`, `collection_items`, `saved_searches` | That workspace only |
| **Audit** | `audit_log`, `entity_merges` | Workspace rows + system rows |

Every universal row carries `provenance` (`independent`, `manual`,
`synthetic`, `licensed:<provider>`), so a future multi-firm deployment can
decide what may be shown to whom.

## Core relationships

```text
companies 1─* domains ─* domain_events          (8 distinct dated events per domain)
companies 1─* company_identifiers                (cik, crunchbase, linkedin_company, …)
companies *─* people   via company_people        (typed, evidenced, confidence, verification)
people    1─* person_identifiers                 (linkedin, orcid, openalex, github, provider, …)
people    1─* employment_history / education_history / publications / achievements
people    1─* person_snapshots ─► career_events  (append-only; diffed)
company|person 1─* discovery_observations        (one per source sighting; dedupe_key UNIQUE)
company|person 1─* signals 1─* signal_evidence   (UNIQUE entity+type+correlation_key)
company|person 1─* score_runs 1─* score_contributions  (append-only)
workspaces 1─* mandates 1─* mandate_versions 1─* mandate_evaluations
workspaces 1─* investor_evaluations 1─* evaluation_revisions
```

## Domain dates (never interchangeable)

| Column on `domains` | Event type | Source |
|---|---|---|
| `registered_at` | `domain_registered` | RDAP (zone worker's `domain_registration`) |
| `first_cert_issued_at` | `certificate_issued` | Certificate `not_before` (not captured by the current listener) |
| `first_ct_observed_at` | `ct_observed` | First CertStream sighting (`pipeline.domains.first_seen`) |
| `first_zone_seen_at` | `zone_first_seen` | CZDS daily delta |
| `first_live_at` | `website_live` | Screening or crawl returned content |
| `first_substantive_at` | `website_substantive` | ≥150 words of content |
| `first_platform_seen_at` | `platform_discovered` | First time any source told this platform |
| `last_meaningful_update_at` | `website_meaningful_update` | Homepage content hash changed between crawls |

The columns are roll-ups (`min`, or `max` for updates). `domain_events` keeps
one row per source for each event, so you can see which source saw it first.

## Identity resolution

- **Companies:** external identifier → registrable domain (following
  `redirects_to`). A name alone never resolves to an existing company.
  Name-only companies are created only from deliberate manual input.
- **People:** strong identifier (canonical LinkedIn, ORCID, OpenAlex,
  GitHub, provider id) → normalised name **plus** an existing link to the
  same company. A shared name alone never merges people.
- **Conflicts:** an identifier already owned by another person is never
  re-pointed automatically; an `identifier_conflict` audit row is written.
- **Merge/split:** `entities.merge_companies`, `merge_people` (recorded in
  `entity_merges` with every moved row, reversible via `revert_merge`),
  `split_person`. All audited.

## Storage efficiency (no duplicates, nothing bulky or stale)

| Where | Rule |
|---|---|
| Companies, people | One row per real entity: resolved by domain/identifier, never by name alone. `GET /api/intel/duplicates` lists same-name records for human review (two different LinkedIn profiles are treated as distinct people). |
| `discovery_observations` | One row per source sighting (unique `dedupe_key`); payloads keep scalar fields only, capped at 2 KB. Page text and raw API documents are never stored here. |
| `domain_events` | One row per (domain, event, source), holding the earliest date (latest for "meaningful update"). Re-crawls do not add rows. |
| `website_snapshots` | Stored only when a page changes (content hash); at most two per URL (current and previous); 2 KB text excerpt; JSON-LD only for entity types we read. |
| `person_extractions` | One row per (company, person, page), refreshed in place on re-crawl. |
| `funding_events` | Keyed by company, date and amount, so two sources reporting one round store one row. |
| `score_inputs` | Content-addressed: identical inputs (re-runs, legacy and standard configs over the same facts) are stored once. |
| `score_runs` | A new run only when inputs change, or when time alone moves the score at least 5 points or changes its band or state. Those time-only checkpoints store no contribution rows; their breakdown is recomputed exactly on demand. |
| `score_contributions` | Signal-backed rows point at the signal instead of copying it. |
| `mandate_evaluations` | A new row only when inputs change; stored results omit the company's page text. |
| `audit_log` | Human actions, merges and settings changes. Automated creation is not re-recorded (its observation already is). |
| `companies.facts_json` | The excerpt copied from screening is dropped once a deep crawl has stored the page itself. |
| Operational tables | `jobs`, `provider_runs`, `provider_usage`, failed `llm_calls` are pruned daily (`intel/maintenance.py`). |

`GET /api/intel/storage` reports rows and bytes per table.

## Append-only by design

`discovery_observations`, `person_snapshots`,
`career_events`, `score_runs`, `score_contributions`, `mandate_versions`,
`mandate_evaluations` (previous rows flagged `is_latest=0`),
`evaluation_revisions`, `outcome_labels`, `audit_log`. Signals are
deactivated (`active=0`), never deleted, because historical runs reference
them.
