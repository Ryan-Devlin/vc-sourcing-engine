# Legacy screening decoupling plan

This note inventories the policy embedded in the legacy screening path and
defines the cut line for making it workspace- and mandate-aware. It is the
implementation guide for the first item in `HANDOFF.md` §9.

The important constraint is that this cannot be completed by editing the LLM
prompt alone. The Python router chooses which rows reach the model, the model
returns a recommendation, and `diligence_logic.py` then recomputes the decision
with a second hard-coded policy. Those three stages must agree on the same
mandate version.

## Target data flow

```text
website / source record
        |
        v
universal extraction and viability checks
  - reachable operating website
  - company/product/founder facts
  - evidence, confidence and unknowns
        |
        +---------------------> shared intel entities, signals and scores
        |
        v
workspace + immutable mandate version
  - hard constraints
  - soft preferences
  - portfolio-conflict set
        |
        v
mandate evaluation / optional LLM explanation
        |
        +---------------------> workspace review queue and digest
        +---------------------> workspace-labelled training examples
```

Universal extraction must never decide that a known fact is good or bad for
all firms. In particular, geography, customer type, sector, funding stage,
amount raised and company maturity are facts. A mandate decides whether those
facts are eligible or preferred. Unknown remains unknown.

## Inventory

### `filter.py`

| Current construct | Classification | Destination |
|---|---|---|
| Parking, registrar template, inaccessible HTTP, personal page, non-operating investor detection | Universal source/entity viability | Keep in the intake layer. Record facts and exact evidence; do not call them thesis failures. |
| `THESIS`, `category_is_valid`, `glasswing_dimensions`, `enterprise_rescue_*`, `high_conviction_fit_assessment` | One firm's sector and product preferences | Remove from universal routing. Where still useful, translate detected phrases into neutral sector/technology/customer facts and let mandate criteria evaluate them. |
| `NON_US_*`, `US_*`, `company_location_assessment`, `location_assessment` | Fact extraction plus a policy decision | Keep location extraction. Remove `NON_US` as an automatic reject/cap; evaluate geography in the mandate. |
| `B2C_*`, `b2c_assessment` | Customer-type extraction plus a policy decision | Keep `consumer` as a customer-type fact. Remove automatic reject/cap. |
| `AGENCY`, hosting, media and commodity-wrapper rules | Mixed | Keep evidence that the entity is services/media/hosting rather than a product company. Do not encode a firm's preferred business model in the universal score. A genuinely non-operating or deceptive page may still fail viability. |
| `MATURE_*`, `investment_profile_label`, the `$8M` threshold | Funding/stage facts plus a policy decision | Extract disclosed funding, stage and maturity. Move thresholds and allowed stages to mandate hard constraints. |
| `STRONG_US_SCHOOLS`, `MID_US_SCHOOLS`, `BAD_US_SCHOOLS`, employer lists | Opinion embedded in a purported fact score | Emit dated education/employment facts only. Institution/employer list matches belong in a versioned score config or mandate, never intake routing. |
| `score_text`, `SCORE_COMPONENTS`, `venture_quality_assessment` | Mixed universal quality and thesis fit | Split into a universal evidence/product-quality score and mandate evaluation. Preserve the old result as `legacy_screening_fit`; never silently reinterpret historical values. |
| `investment_eligibility_adjusted_score` | One firm's hard constraints expressed as score caps | Retire after downstream readers use mandate eligibility. Missing/failed mandate criteria must not mutate a universal score. |
| `route_company` geography, consumer, commodity, thesis and score branches | One firm's retention/review policy | Limit the router to source/entity viability and storage safety. Queue membership becomes workspace + mandate scoped. |
| `GLASSWING_PORTFOLIO_DOMAINS` protection/overlap checks | Workspace-private conflict policy | Move to workspace-scoped portfolio relationships/settings. Never import a firm's portfolio into universal screening code. |
| `GLASSWING_*` operational environment names | Operational compatibility | Add neutral names, temporarily accept old aliases, document precedence, then remove aliases in a later release. Do not combine this rename with routing changes. |

The current `substantive_no_fit_evidence` fallback is especially important for
storage. It was added because the thesis lexicon missed real companies, but it
still deletes readable sites below a thesis-derived score. The replacement
must use source/entity viability and the existing intel exploration budget,
not a universal mandate.

### `claude_classifier.py`

The current system prompt embeds all of the following:

- firm name and analyst persona;
- six preferred categories;
- US-only, enterprise-only and early-stage requirements;
- `$8M`, Series A and institutional-round limits;
- a firm portfolio list and conflict rule;
- a fixed definition of `thesis_fit` and `stage_fit`.

The input payload also supplies `rule_thesis_pillar` and `rule_evidence`, so a
neutral-looking prompt would still be anchored by the old classifier.

The replacement request must receive an explicit immutable mandate snapshot
(`workspace_id`, `mandate_id`, `mandate_version_id`, definition hash and
definition). If no mandate is supplied, the model may extract evidence but
must not issue an investment-fit verdict. Both synchronous and Batch API calls
must use the same snapshot, and the batch state must retain it across runs.

Portfolio overlap is not an LLM-global hard guard. It is evaluated only when
the selected workspace supplies a portfolio/conflict set. The model may
explain a candidate collision, but the source list and final decision are
workspace-private and versioned.

### `diligence_logic.py`

This module currently overrides the model with another fixed mandate:

- `DILIGENCE_VERSION` contains a firm name;
- `SCORE_WEIGHTS`, `KEEP_THRESHOLD` and `CORE_MINIMUM` define one investment
  rubric;
- `OFFICIAL_CATEGORIES` fixes one sector taxonomy;
- `apply_hard_guards` rejects non-US, over `$8M`, Series A+, more than two
  rounds, mature companies and portfolio conflicts;
- `substantive_decision` discards the model recommendation and recomputes the
  verdict from the fixed dimensions.

Parsing and evidence normalization can remain pure and shared. Decision logic
must become one of:

1. deterministic evaluation through `intel.mandates` using extracted facts;
2. an explicitly versioned workspace rubric, when the legacy dimensions are
   intentionally retained for that workspace.

There must be no default investment mandate in this module. Historical rows
keep their old diligence version and meaning.

### `daily_digest.py`

The digest queries global `priority`/Claude rows using fixed score thresholds,
uses the legacy thesis category, and hard-codes firm/product wording and review
links. It needs:

- a required workspace and active mandate/version;
- `mandate_evaluations` eligibility/thesis-fit/composite as its selection
  source;
- branding from workspace settings for sender-visible names and links;
- a delivery uniqueness key that includes workspace + mandate version so one
  firm's delivery cannot suppress another's;
- neutral HTTP user-agent naming.

Digest thresholds remain workspace delivery preferences, not universal
scores.

### `training_data.py`

The current exports mix human labels, a protected firm portfolio, Claude
decisions and weak rule labels into firm-named files and instructions. A safe
replacement must separate:

- universal fact/extraction examples;
- workspace-private mandate verdicts, with workspace, mandate version, rubric
  version, blind-review state and provenance;
- weak labels, which may train triage for that same mandate only and must never
  be presented as universal ground truth.

Portfolio membership is not automatically a positive example: it may be
historical, out of current mandate, or used only for conflict detection.
Existing exports are compatibility artifacts and must not be relabelled in
place.

## Hidden couplings that make order matter

1. `filter.py` controls model eligibility. A mandate-aware prompt cannot recover
   companies that a previous mandate already discarded.
2. `claude_classifier.py` and `diligence_logic.py` independently enforce the
   same policy. They must switch in one release.
3. Claude batch responses arrive in a later process. The exact mandate
   snapshot must travel in `claude_batch` state or an old answer can be stored
   under a new mandate.
4. Diligence deduplication currently keys on a global diligence version/domain.
   Mandate-aware results require mandate-version identity in the key.
5. The digest and training exporter read legacy global tables. They must not
   consume a mixture of old global and new workspace-scoped verdicts.
6. Historical values are displayed and used as labels. Renaming a column does
   not change its semantics; old values stay explicitly `legacy_*`.

## Implementation sequence

### 1. Introduce an immutable screening context

Create a small value object containing mode (`facts_only` or `mandate`),
workspace, mandate/version ids, definition hash and definition. Resolve it once
at the worker/job boundary, never inside CertStream's listener and never once
per candidate. Require an explicit mandate when a fit verdict is requested.

Add tests for zero, one and multiple active mandates, cross-workspace mandate
ids, version changes, and synchronous/batch request equality.

### 2. Split LLM extraction from decision

Make the evidence schema neutral first. Extract location, funding, stage,
ownership, product, customers, founders and quoted evidence. Store/cache that
result independently of any workspace. Feed those facts to
`intel.mandates.evaluate_definition` for deterministic eligibility and fit.

An optional second LLM task may explain a mandate evaluation, but it must
receive the exact version and cannot overwrite deterministic criterion
results. Bump the diligence schema/version; never overwrite old rows.

### 3. Split deterministic screening

Replace the current composite `score_text` output with:

- source/entity viability facts and evidence;
- neutral product/evidence quality signals;
- legacy thesis output retained only as a compatibility observation;
- mandate evaluation performed after observation ingestion.

At this point remove geography, consumer, stage, funding and category decisions
from `route_company`. Keep storage bounded with intel crawl priority,
exploration sampling, retention windows and deduplication rather than a firm's
thesis.

### 4. Move consumers to workspace results

Change the review queue/digest first, then training export. Run old and new
selection in report-only comparison mode long enough to measure volume and
unexpected drops. Do not send duplicate digests during comparison.

### 5. Remove compatibility policy

After the new path has been deployed and observed, remove the portfolio import,
firm wording, fixed rubric and legacy environment aliases from live execution.
Keep readers for historical rows and exports.

## Verification gates

- No firm name, portfolio domain, preferred category or fixed investment
  threshold appears in the universal prompt/router.
- The same company facts produce different eligibility/fit under two synthetic
  mandates without a re-crawl or duplicate entity.
- Unknown geography/funding/stage is `unknown`, never negative evidence.
- Every decision records workspace, mandate id/version, rubric/schema version,
  input hash and evidence provenance.
- A batch submitted under mandate v1 cannot be stored as v2.
- Workspace A cannot infer Workspace B's portfolio or mandate from any API,
  log, prompt cache, digest or export.
- The CertStream hot path performs no new database or model work.
- Full SQLite and Postgres parity suites pass; storage growth is measured in
  report-only mode before the retention gate changes.

## First code slice

The safest first implementation slice is steps 1 and 2 for the LLM path:

1. ~~add the immutable screening context~~ — implemented in
   `intel/screening_context.py`, including version/hash verification and
   cross-workspace isolation;
2. ~~persist that context in batch state~~ — `claude_batch` now carries an
   opaque context snapshot through submission/collection without changing the
   legacy four-item collection API;
3. add a neutral fact-only prompt/schema;
4. store neutral evidence separately from the legacy verdict;
5. evaluate it through the existing mandate engine;
6. leave legacy routing and digest behavior unchanged until comparison data is
   available.

This produces useful shared intelligence immediately and avoids pretending
that a prompt-only edit has removed the policy enforced later in Python.
