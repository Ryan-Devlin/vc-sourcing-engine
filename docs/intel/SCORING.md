# Scoring methodology

Engine: [`intel/scoring.py`](../../intel/scoring.py). Signals:
[`intel/signals.py`](../../intel/signals.py).

## Five universal scores, two mandate scores

| Score | Entity | Measures | Must not measure |
|---|---|---|---|
| Founder Quality | person | Enduring capability evidence | Recent activity, geography |
| Founder Temperature | person | Recency and intensity of entrepreneurial activity | Pedigree |
| Company Quality | company | Product, technology, execution evidence | Thesis alignment |
| Company Temperature | company | Recency of formation and activity | Quality |
| Data Confidence | both | How much we know and how well verified | Attractiveness |
| Thesis Fit | company × mandate | Soft-preference match for one workspace's mandate | Universal quality |
| Composite | company × mandate | Optional mandate-weighted ranking | — |

## Signals are facts; opinions live in configs

A signal is an observed fact or dated event with evidence, confidence,
verification status, event date and detection date. Whether a school is
"elite" or an employer "notable" is an **opinion**, so those are
`list_match` criteria evaluated at scoring time against lists inside the
config. Changing the list changes the score without touching the data.

Non-scoring observations (e.g. `has_research_identifier`, `based_in_us`)
are recorded but ignored by a criterion unless the config sets
`allow_non_scoring: true`. Having an ORCID is not evidence of excellence.

## Criterion statuses

| Status | Meaning | Earns | Counts toward coverage |
|---|---|---|---|
| `confirmed_positive` | Evidence matched | weight × strength × confidence × freshness | yes |
| `confirmed_negative` | Required data present, nothing matched | 0 | yes |
| `unknown` | Required data missing | 0 | **no** |
| `not_enriched` | Person never enriched | 0 | **no** |
| `conflicting` | Contradictory evidence | 0 | **no** |
| `correlated` | Same underlying event already credited to a heavier criterion | 0 | no |
| `excluded` | Expired (`max_age_days`) or disabled | 0 | no |

## Numbers

```text
possible  = Σ weight
evaluable = Σ weight where status ∈ {confirmed_positive, confirmed_negative}
earned    = Σ weight × strength × confidence × freshness
score (conservative, headline) = floor + (100 − floor) × earned / possible
evidence_score                 = floor + (100 − floor) × earned / evaluable
coverage                       = evaluable / possible
state = insufficient_data (coverage < min_coverage, or nothing evaluable → score is null)
      | provisional       (coverage < full_coverage)
      | scored
```

- **Missing ≠ negative:** unknowns earn nothing but are excluded from
  `evidence_score` and reported in `coverage`/`state`.
- **No inflation from sparsity:** the headline uses `possible`, so knowing
  one good fact cannot produce a high score.
- The floor is applied once to the normalised value; it is never added on top
  of an already-normalised 0–100 score.

## Freshness

```text
freshness = 0.5 ^ (age_in_days / half_life_days)
```

Per-criterion `half_life_days`, else the config's `default_half_life_days`.
Enduring signals use freshness 1. Undated events get freshness 0 (they cannot
claim to be recent). At a 180-day half-life: ~79% at 2 months, ~40% at
8 months. **This is a proposed approximation of the historically observed
multipliers; the original decay method was not available to verify.**

## Correlation groups

Each signal has a `correlation_key` naming the underlying event
(`org:acme`, `domain:acme.ai`). Re-observing an event adds evidence to the
existing signal instead of creating a new one. With
`correlation_policy: exclusive`, criteria are evaluated heaviest first and an
event already credited (e.g. "left Google" as a notable career move) cannot
be credited again under another criterion ("left employer"). The legacy
configs use `allow` to reproduce the historical method.

## Built-in configs

| Config id | Default | Notes |
|---|---|---|
| `founder_quality:standard:v1` | ✓ | Location removed (belongs to mandates); lists editable |
| `founder_quality:legacy-290:v1` | | Elite education 60, notable employer 60, US 10, olympiad 100, research 60 |
| `founder_temperature:standard:v1` | ✓ | Per-signal half-lives, exclusive correlation |
| `founder_temperature:legacy-585:v1` | | Domain live 150, founded 150, career move 150, became founder 100, stealth 35; 180-day decay |
| `company_quality:standard:v1` | ✓ | 20/15/15/15/10/10/10/5; `include_team` toggles the founding-team criterion |
| `company_temperature:standard:v1` | ✓ | 20/20/15/15/15/5/5/5 with event-specific half-lives |

All weights are initial defaults, **not validated predictive weights**. The
legacy configs reproduce the framework as specified; its exact historical
implementation was not in this repository.

## Change weights / decay / lists

1. `GET /api/intel/scoring/configs`, copy a definition.
2. Edit `weight`, `half_life_days`, `max_age_days`, `lists`, or add criteria
   (validated: known signal types, unique ids, weights ≥ 0).
3. `POST /api/intel/scoring/configs` → saved as the next version
   (`founder_quality:standard:v2`). Old versions are immutable.
4. Making it the default (system admin) queues asynchronous batch
   recomputation jobs; existing runs are kept.

## Add a signal

1. Add a `SignalDefinition` to `REGISTRY` in `intel/signals.py` (category,
   entity type, enduring or dated, scoring or observation-only).
2. Emit it from `detect_person_signals` / `detect_company_signals` (or via
   `add_manual_signal` / a provider) with evidence and a correlation key.
3. Reference it from a criterion in a new config version.
4. If a rule is *corrected* (not extended), bump `RULE_VERSION`.

## Incremental recomputation and history

`score_entity` recomputes one entity. A new run is stored only when the
inputs changed or freshness moved the score by ≥1 point; otherwise the
latest run stands. Triggers: new evidence (crawl, enrichment, manual
signal), the hourly dirty sweep, the daily freshness rescore, a config change
(bulk jobs), or an analyst's recompute.

Each run stores config id, engine version, `as_of`, the full input context
and its hash. `GET /api/intel/score-runs/{id}/reproduce` recomputes from
those and reports whether it matches. Score history:
`GET /api/intel/entities/{type}/{id}/score-history`.

## Evaluating signal performance

`GET /api/intel/analytics/signals` (positive-verdict rate with vs. without
each signal, small samples flagged), `/analytics/calibration` (positive rate
by score band, using the score shown at first rating), `/analytics/sources`,
`/analytics/agreement`. These are descriptive, not causal. Unrated entities
are never counted as negatives. No weight is changed automatically.
