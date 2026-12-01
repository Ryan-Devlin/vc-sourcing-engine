# Investment mandates and workspaces

Code: [`intel/mandates.py`](../../intel/mandates.py),
[`intel/workspaces.py`](../../intel/workspaces.py).

## Workspaces

A workspace is one firm (or team). It owns its members, mandates, rubrics,
evaluations, comments, outreach, collections and saved searches. Universal
intelligence is shared; nothing workspace-private is ever returned to another
workspace (enforced by deriving `workspace_id` from the session, never from
the request body, and tested over HTTP in `tests/test_intel_api.py`).

Roles: `viewer` (read), `analyst` (+ evaluate, outreach, comment, curate,
export), `admin` (+ mandates, jobs, settings, merges), `owner`
(+ members). Passcodes are PBKDF2-SHA256 hashed.

**Switching firms** means switching workspace, not code:

- Members sign in with `POST /api/intel/session {workspace, handle, passcode}`.
- The existing admin password maps to the `admin` owner of the
  `default` workspace; the system admin may create workspaces
  (`POST /api/intel/workspaces`) and act in one by sending
  `X-Intel-Workspace: <slug>` (the UI has a switcher).

Workspace settings: `blind_review`, verdict list, rejection reasons,
outreach firm introduction and signature, data-sharing flags.

## Mandate definition

Stored as immutable JSON versions (`mandate_versions`). Editing creates
version *n+1*; evaluations record the exact version they used.

```json
{
  "name": "Early-stage enterprise AI",
  "description": "…",
  "hard_constraints": [
    {"id": "us_hq", "label": "Headquartered in the US", "field": "company.hq_country", "op": "in", "value": ["US"]},
    {"id": "early_stage", "field": "company.funding_stage", "op": "in",
     "value": ["pre_seed", "seed"], "unknown_policy": "needs_info"}
  ],
  "soft_preferences": [
    {"id": "focus", "field": "company.sectors", "op": "any_of",
     "value": ["enterprise_ai", "ai_infrastructure", "cybersecurity"], "weight": 35},
    {"id": "technical_founders", "field": "team.has_technical_founder", "op": "is_true", "weight": 25}
  ],
  "composite": {
    "weights": {"company_quality": 20, "company_temperature": 15, "founder_quality": 20,
                "founder_temperature": 15, "thesis_fit": 30},
    "team_aggregation": "top_plus_depth",
    "confidence_adjustment": "none",
    "rank_ineligible": false
  }
}
```

Fields (`GET /api/intel/mandates/templates` returns the live list):
`company.sectors|sector|subsector|business_model|customer_types|technology|hq_country|funding_stage|total_raised_usd|product_maturity|founded_year|age_years|description|has_institutional_funding|funding_events|quality_score|temperature_score|legacy_screening_fit|data_confidence`,
`team.founder_count|has_technical_founder|has_prior_founder|has_research_founder|founder_countries|max_founder_quality|max_founder_temperature`.

Operators: `eq neq in not_in any_of all_of none_of gte lte gt lt between
exists contains_text is_true is_false`.

## Evaluation semantics

**Hard constraints** resolve to pass / fail / unknown. Any fail →
`ineligible`; else any unknown → `needs_more_information`; else `eligible`.
`unknown_policy` (`needs_info` default, `pass`, `fail`) overrides per
constraint. Unknown is never a silent pass or fail.

**Thesis fit** = 100 × matched weight / total soft weight, with
`fit_coverage` (evaluable / total) and an evidence-only variant. With no soft
preferences, fit is 100 / 50 / 0 by eligibility.

**Composite** = weighted mean of present components, renormalised over the
ones available (missing components are listed, never treated as zero).
Double counting is avoided: when Founder Quality is weighted, Company
Quality's founding-team criterion is removed from the company component.
`confidence_adjustment: shrink` multiplies by `0.5 + 0.5 × confidence`.
Ineligible companies are excluded from ranking unless `rank_ineligible`.

Team aggregation: `max`, `mean`, `weighted` (founders ×1.5),
`technical_emphasis` (technical roles ×1.5 more), `top_plus_depth`
(0.7 × best + 0.3 × mean of the rest). Unscored founders are ignored, not
counted as zero.

The same company can be evaluated against any number of mandates from the
same stored evidence; nothing is re-crawled or re-enriched.

## Templates (illustrative, not business logic)

`early_stage_enterprise_ai`, `generalist_seed`, `deep_tech`. Create from one
with `POST /api/intel/mandates {"template": "deep_tech"}`, then edit.

## Create a new mandate

UI: Venture Intelligence → Investment Mandates → *New* (template or blank),
edit rows or the JSON, **Preview** (ranks a sample without saving), save,
**Evaluate all**. API equivalents: `POST /mandates`, `POST /mandates/preview`,
`PUT /mandates/{id}` (new version), `POST /mandates/{id}/evaluate`,
`/duplicate`, `/active`, `/versions`, `/export`, `POST /mandates/import`,
`GET /mandates/compare?a=&b=`.

## Blind review

With `blind_review` on, `GET /api/intel/review/{type}/{id}` returns a
payload built from a whitelist of non-score fields (profile, history,
evidence facts) until the member submits. Scores, thesis fit, contributions,
other members' verdicts and comments are absent from the response, not
hidden by the client. Each evaluation stores whether it was blind, the
mandate and rubric versions, and the score snapshot as of submission; later
edits are new revisions.

Blind mode governs the review workflow. The Founders/Companies ranking tables
still show scores, so investors who want a fully blind process should review
from **My Prospects**.
