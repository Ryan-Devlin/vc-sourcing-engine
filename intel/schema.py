"""Ordered, additive migrations for the ``intel`` schema.

Rules:
- Never edit a released migration; append a new one.
- Only CREATE ... IF NOT EXISTS and ADD COLUMN. No DROP, no destructive ALTER.
- DDL must be valid on both SQLite and PostgreSQL: TEXT, INTEGER, BIGINT,
  DOUBLE PRECISION only; booleans are INTEGER 0/1; timestamps are ISO TEXT
  (matching the rest of the codebase).
- No literal ``?`` or ``%`` characters: the Postgres adapter rewrites ``?``.
"""

from __future__ import annotations

MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS system_settings (
    setting_key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'system',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    firm_name TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_members (
    member_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
    handle TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'analyst',
    passcode_hash TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE(workspace_id, handle)
);

CREATE TABLE IF NOT EXISTS companies (
    company_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    primary_domain TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    sector TEXT NOT NULL DEFAULT '',
    subsector TEXT NOT NULL DEFAULT '',
    sectors_json TEXT NOT NULL DEFAULT '[]',
    business_model TEXT NOT NULL DEFAULT '',
    customer_types_json TEXT NOT NULL DEFAULT '[]',
    technology_json TEXT NOT NULL DEFAULT '[]',
    hq_city TEXT NOT NULL DEFAULT '',
    hq_region TEXT NOT NULL DEFAULT '',
    hq_country TEXT NOT NULL DEFAULT '',
    founded_on TEXT NOT NULL DEFAULT '',
    funding_stage TEXT NOT NULL DEFAULT '',
    total_raised_usd BIGINT,
    product_maturity TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    merged_into TEXT NOT NULL DEFAULT '',
    data_completeness DOUBLE PRECISION NOT NULL DEFAULT 0,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    provenance TEXT NOT NULL DEFAULT 'independent',
    facts_json TEXT NOT NULL DEFAULT '{}',
    first_observed_at TEXT NOT NULL DEFAULT '',
    last_enriched_at TEXT NOT NULL DEFAULT '',
    quality_score DOUBLE PRECISION,
    quality_state TEXT NOT NULL DEFAULT 'not_scored',
    temperature_score DOUBLE PRECISION,
    temperature_state TEXT NOT NULL DEFAULT 'not_scored',
    team_score DOUBLE PRECISION,
    data_confidence DOUBLE PRECISION,
    scored_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_companies_domain ON companies(primary_domain);
CREATE INDEX IF NOT EXISTS idx_companies_quality ON companies(status, quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_companies_temperature ON companies(status, temperature_score DESC);
CREATE INDEX IF NOT EXISTS idx_companies_created ON companies(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_companies_first_observed ON companies(status, first_observed_at DESC);

CREATE TABLE IF NOT EXISTS company_identifiers (
    scheme TEXT NOT NULL,
    value TEXT NOT NULL,
    company_id TEXT NOT NULL REFERENCES companies(company_id),
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY(scheme, value)
);
CREATE INDEX IF NOT EXISTS idx_company_identifiers_company ON company_identifiers(company_id);

CREATE TABLE IF NOT EXISTS domains (
    domain TEXT PRIMARY KEY,
    company_id TEXT NOT NULL DEFAULT '',
    is_primary INTEGER NOT NULL DEFAULT 0,
    registered_at TEXT NOT NULL DEFAULT '',
    first_cert_issued_at TEXT NOT NULL DEFAULT '',
    first_ct_observed_at TEXT NOT NULL DEFAULT '',
    first_zone_seen_at TEXT NOT NULL DEFAULT '',
    first_live_at TEXT NOT NULL DEFAULT '',
    first_substantive_at TEXT NOT NULL DEFAULT '',
    first_platform_seen_at TEXT NOT NULL DEFAULT '',
    last_meaningful_update_at TEXT NOT NULL DEFAULT '',
    redirects_to TEXT NOT NULL DEFAULT '',
    website_status TEXT NOT NULL DEFAULT 'unknown',
    registrar TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    rdap_status TEXT NOT NULL DEFAULT '',
    rdap_attempts INTEGER NOT NULL DEFAULT 0,
    rdap_next_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_domains_company ON domains(company_id);
CREATE INDEX IF NOT EXISTS idx_domains_rdap ON domains(rdap_status, rdap_next_at);
CREATE TABLE IF NOT EXISTS domain_events (
    event_id TEXT PRIMARY KEY,
    domain TEXT NOT NULL,
    event_type TEXT NOT NULL,
    event_at TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL,
    source_provider TEXT NOT NULL,
    observation_id TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE(domain, event_type, source_provider)
);

CREATE TABLE IF NOT EXISTS people (
    person_id TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL DEFAULT '',
    aliases_json TEXT NOT NULL DEFAULT '[]',
    headline TEXT NOT NULL DEFAULT '',
    biography TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    linkedin_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    merged_into TEXT NOT NULL DEFAULT '',
    data_completeness DOUBLE PRECISION NOT NULL DEFAULT 0,
    provenance TEXT NOT NULL DEFAULT 'independent',
    quality_score DOUBLE PRECISION,
    quality_state TEXT NOT NULL DEFAULT 'not_scored',
    temperature_score DOUBLE PRECISION,
    temperature_state TEXT NOT NULL DEFAULT 'not_scored',
    data_confidence DOUBLE PRECISION,
    scored_at TEXT NOT NULL DEFAULT '',
    first_observed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_people_name ON people(normalized_name);
CREATE INDEX IF NOT EXISTS idx_people_quality ON people(status, quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_people_temperature ON people(status, temperature_score DESC);
CREATE INDEX IF NOT EXISTS idx_people_created ON people(status, created_at DESC);

CREATE TABLE IF NOT EXISTS person_identifiers (
    scheme TEXT NOT NULL,
    value TEXT NOT NULL,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    verified INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY(scheme, value)
);
CREATE INDEX IF NOT EXISTS idx_person_identifiers_person ON person_identifiers(person_id);

CREATE TABLE IF NOT EXISTS company_people (
    rel_id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL REFERENCES companies(company_id),
    person_id TEXT NOT NULL REFERENCES people(person_id),
    relationship_type TEXT NOT NULL DEFAULT 'unknown',
    title TEXT NOT NULL DEFAULT '',
    is_current INTEGER NOT NULL DEFAULT 1,
    start_date TEXT NOT NULL DEFAULT '',
    end_date TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    source_url TEXT NOT NULL DEFAULT '',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    verification TEXT NOT NULL DEFAULT 'extracted',
    last_verified_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(company_id, person_id)
);
CREATE INDEX IF NOT EXISTS idx_company_people_person ON company_people(person_id);

CREATE TABLE IF NOT EXISTS institutions (
    institution_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'organization',
    country TEXT NOT NULL DEFAULT '',
    external_ids_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS employment_history (
    employment_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    organization TEXT NOT NULL,
    organization_company_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    start_date TEXT NOT NULL DEFAULT '',
    end_date TEXT NOT NULL DEFAULT '',
    is_current INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    snapshot_id TEXT NOT NULL DEFAULT '',
    verification TEXT NOT NULL DEFAULT 'self_reported',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_employment_person ON employment_history(person_id, is_current);
CREATE TABLE IF NOT EXISTS education_history (
    education_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    institution TEXT NOT NULL,
    institution_id TEXT NOT NULL DEFAULT '',
    degree TEXT NOT NULL DEFAULT '',
    field_of_study TEXT NOT NULL DEFAULT '',
    start_year TEXT NOT NULL DEFAULT '',
    end_year TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    snapshot_id TEXT NOT NULL DEFAULT '',
    verification TEXT NOT NULL DEFAULT 'self_reported',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_education_person ON education_history(person_id);
CREATE TABLE IF NOT EXISTS publications (
    publication_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    title TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    doi TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_publications_person ON publications(person_id);
CREATE TABLE IF NOT EXISTS achievements (
    achievement_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    kind TEXT NOT NULL DEFAULT 'other',
    title TEXT NOT NULL,
    issuer TEXT NOT NULL DEFAULT '',
    year TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    verification TEXT NOT NULL DEFAULT 'self_reported',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_achievements_person ON achievements(person_id);
CREATE TABLE IF NOT EXISTS funding_events (
    funding_id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL REFERENCES companies(company_id),
    round_type TEXT NOT NULL DEFAULT '',
    amount_usd BIGINT,
    announced_on TEXT NOT NULL DEFAULT '',
    investors_json TEXT NOT NULL DEFAULT '[]',
    institutional INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    observation_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_funding_company ON funding_events(company_id, announced_on DESC);

CREATE TABLE IF NOT EXISTS discovery_observations (
    observation_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    external_id TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT NOT NULL UNIQUE,
    original_url TEXT NOT NULL DEFAULT '',
    domain TEXT NOT NULL DEFAULT '',
    discovered_at TEXT NOT NULL,
    event_at TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT 'discovered',
    raw_ref TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'new',
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    provenance TEXT NOT NULL DEFAULT 'independent',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    processed_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_observations_domain ON discovery_observations(domain);
CREATE INDEX IF NOT EXISTS idx_observations_provider ON discovery_observations(provider, discovered_at DESC);
CREATE INDEX IF NOT EXISTS idx_observations_status ON discovery_observations(status, created_at);
CREATE INDEX IF NOT EXISTS idx_observations_entity ON discovery_observations(entity_type, entity_id);

CREATE TABLE IF NOT EXISTS provider_state (
    provider TEXT PRIMARY KEY,
    watermark TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_runs (
    run_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    watermark_before TEXT NOT NULL DEFAULT '',
    watermark_after TEXT NOT NULL DEFAULT '',
    observed INTEGER NOT NULL DEFAULT 0,
    created INTEGER NOT NULL DEFAULT 0,
    duplicates INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    detail_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_provider_runs_provider ON provider_runs(provider, started_at DESC);

CREATE TABLE IF NOT EXISTS website_crawls (
    crawl_id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'threshold',
    priority DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'queued',
    pages_fetched INTEGER NOT NULL DEFAULT 0,
    people_found INTEGER NOT NULL DEFAULT 0,
    linkedin_found INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_website_crawls_company ON website_crawls(company_id, created_at DESC);
CREATE TABLE IF NOT EXISTS website_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL DEFAULT '',
    domain TEXT NOT NULL,
    url TEXT NOT NULL,
    page_kind TEXT NOT NULL DEFAULT 'other',
    http_status INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    text_excerpt TEXT NOT NULL DEFAULT '',
    jsonld_json TEXT NOT NULL DEFAULT '[]',
    og_json TEXT NOT NULL DEFAULT '{}',
    crawl_id TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    UNIQUE(url, content_hash)
);
CREATE INDEX IF NOT EXISTS idx_website_snapshots_company ON website_snapshots(company_id, fetched_at DESC);
CREATE TABLE IF NOT EXISTS person_extractions (
    extraction_id TEXT PRIMARY KEY,
    crawl_id TEXT NOT NULL DEFAULT '',
    company_id TEXT NOT NULL,
    person_id TEXT NOT NULL DEFAULT '',
    full_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'unknown',
    role_confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    linkedin_url TEXT NOT NULL DEFAULT '',
    linkedin_kind TEXT NOT NULL DEFAULT '',
    linkedin_association TEXT NOT NULL DEFAULT '',
    bio TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    method TEXT NOT NULL DEFAULT '',
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    extracted_at TEXT NOT NULL,
    first_extracted_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_person_extractions_company ON person_extractions(company_id);
CREATE INDEX IF NOT EXISTS idx_person_extractions_person ON person_extractions(person_id);

CREATE TABLE IF NOT EXISTS person_enrichment (
    person_id TEXT NOT NULL REFERENCES people(person_id),
    provider TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'not_requested',
    requested_at TEXT NOT NULL DEFAULT '',
    first_enriched_at TEXT NOT NULL DEFAULT '',
    last_enriched_at TEXT NOT NULL DEFAULT '',
    enrichment_count INTEGER NOT NULL DEFAULT 0,
    completeness DOUBLE PRECISION NOT NULL DEFAULT 0,
    estimated_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    actual_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    failure_reason TEXT NOT NULL DEFAULT '',
    external_run_id TEXT NOT NULL DEFAULT '',
    next_refresh_at TEXT NOT NULL DEFAULT '',
    last_content_hash TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(person_id, provider)
);
CREATE INDEX IF NOT EXISTS idx_person_enrichment_state ON person_enrichment(state, next_refresh_at);
CREATE TABLE IF NOT EXISTS person_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    provider TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    normalized_json TEXT NOT NULL,
    raw_ref TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT 'independent',
    created_at TEXT NOT NULL,
    UNIQUE(person_id, provider, content_hash)
);
CREATE INDEX IF NOT EXISTS idx_person_snapshots_person ON person_snapshots(person_id, observed_at DESC);
CREATE TABLE IF NOT EXISTS company_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    company_id TEXT NOT NULL REFERENCES companies(company_id),
    provider TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    normalized_json TEXT NOT NULL,
    raw_ref TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT 'independent',
    created_at TEXT NOT NULL,
    UNIQUE(company_id, provider, content_hash)
);
CREATE INDEX IF NOT EXISTS idx_company_snapshots_company ON company_snapshots(company_id, observed_at DESC);
CREATE TABLE IF NOT EXISTS career_events (
    event_id TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id),
    event_type TEXT NOT NULL,
    event_at TEXT NOT NULL DEFAULT '',
    detected_at TEXT NOT NULL,
    from_snapshot_id TEXT NOT NULL DEFAULT '',
    to_snapshot_id TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    dedupe_key TEXT NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_career_events_person ON career_events(person_id, detected_at DESC);

CREATE TABLE IF NOT EXISTS signals (
    signal_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    signal_type TEXT NOT NULL,
    category TEXT NOT NULL,
    value_json TEXT NOT NULL DEFAULT '{}',
    strength DOUBLE PRECISION NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT '',
    event_at TEXT NOT NULL DEFAULT '',
    detected_at TEXT NOT NULL,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    verification TEXT NOT NULL DEFAULT 'extracted',
    active INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT NOT NULL DEFAULT '',
    rule_version TEXT NOT NULL DEFAULT '',
    correlation_key TEXT NOT NULL DEFAULT '',
    scoring INTEGER NOT NULL DEFAULT 1,
    explanation TEXT NOT NULL DEFAULT '',
    UNIQUE(entity_type, entity_id, signal_type, correlation_key)
);
CREATE INDEX IF NOT EXISTS idx_signals_entity ON signals(entity_type, entity_id, active);
CREATE INDEX IF NOT EXISTS idx_signals_type ON signals(signal_type, event_at DESC);
CREATE INDEX IF NOT EXISTS idx_signals_detected ON signals(detected_at DESC);
CREATE TABLE IF NOT EXISTS signal_evidence (
    evidence_id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL REFERENCES signals(signal_id),
    source_type TEXT NOT NULL,
    source_id TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    excerpt TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL,
    UNIQUE(signal_id, source_type, source_id)
);

CREATE TABLE IF NOT EXISTS scoring_configs (
    config_id TEXT PRIMARY KEY,
    score_kind TEXT NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    definition_json TEXT NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0,
    workspace_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    UNIQUE(score_kind, name, version)
);
CREATE TABLE IF NOT EXISTS score_inputs (
    inputs_hash TEXT PRIMARY KEY,
    inputs_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS score_runs (
    run_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    score_kind TEXT NOT NULL,
    config_id TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    score DOUBLE PRECISION,
    conservative_score DOUBLE PRECISION,
    raw_points DOUBLE PRECISION NOT NULL DEFAULT 0,
    possible_points DOUBLE PRECISION NOT NULL DEFAULT 0,
    coverage DOUBLE PRECISION NOT NULL DEFAULT 0,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    state TEXT NOT NULL,
    input_signal_ids_json TEXT NOT NULL DEFAULT '[]',
    inputs_hash TEXT NOT NULL DEFAULT '',
    evidence_score DOUBLE PRECISION,
    has_contributions INTEGER NOT NULL DEFAULT 1,
    trigger TEXT NOT NULL DEFAULT '',
    calculated_at TEXT NOT NULL,
    as_of TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_score_runs_entity ON score_runs(entity_type, entity_id, score_kind, calculated_at DESC);
CREATE INDEX IF NOT EXISTS idx_score_runs_config ON score_runs(config_id, calculated_at DESC);
CREATE TABLE IF NOT EXISTS score_contributions (
    run_id TEXT NOT NULL REFERENCES score_runs(run_id),
    position INTEGER NOT NULL,
    criterion TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    signal_id TEXT NOT NULL DEFAULT '',
    weight DOUBLE PRECISION NOT NULL DEFAULT 0,
    strength DOUBLE PRECISION NOT NULL DEFAULT 0,
    confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    freshness DOUBLE PRECISION NOT NULL DEFAULT 1,
    earned DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY(run_id, position)
);

CREATE TABLE IF NOT EXISTS mandates (
    mandate_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    current_version INTEGER NOT NULL DEFAULT 1,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mandates_workspace ON mandates(workspace_id, active);
CREATE TABLE IF NOT EXISTS mandate_versions (
    mandate_version_id TEXT PRIMARY KEY,
    mandate_id TEXT NOT NULL REFERENCES mandates(mandate_id),
    version INTEGER NOT NULL,
    definition_json TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(mandate_id, version)
);
CREATE TABLE IF NOT EXISTS mandate_evaluations (
    evaluation_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    mandate_id TEXT NOT NULL,
    mandate_version_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    eligibility TEXT NOT NULL,
    thesis_fit DOUBLE PRECISION,
    fit_coverage DOUBLE PRECISION NOT NULL DEFAULT 0,
    composite DOUBLE PRECISION,
    result_json TEXT NOT NULL,
    inputs_hash TEXT NOT NULL DEFAULT '',
    is_latest INTEGER NOT NULL DEFAULT 1,
    evaluated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mandate_evals_latest ON mandate_evaluations(mandate_id, is_latest, composite DESC);
CREATE INDEX IF NOT EXISTS idx_mandate_evals_entity ON mandate_evaluations(entity_type, entity_id, mandate_id, evaluated_at DESC);

CREATE TABLE IF NOT EXISTS evaluation_rubrics (
    rubric_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    version INTEGER NOT NULL,
    definition_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(workspace_id, entity_type, version)
);
CREATE TABLE IF NOT EXISTS investor_evaluations (
    evaluation_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    mandate_id TEXT NOT NULL DEFAULT '',
    mandate_version_id TEXT NOT NULL DEFAULT '',
    rubric_id TEXT NOT NULL DEFAULT '',
    ratings_json TEXT NOT NULL DEFAULT '{}',
    verdict TEXT NOT NULL DEFAULT '',
    confidence INTEGER,
    rejection_reasons_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    blind INTEGER NOT NULL DEFAULT 0,
    score_snapshot_json TEXT NOT NULL DEFAULT '{}',
    evidence_snapshot_json TEXT NOT NULL DEFAULT '{}',
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(workspace_id, member_id, entity_type, entity_id)
);
CREATE INDEX IF NOT EXISTS idx_investor_evals_entity ON investor_evaluations(workspace_id, entity_type, entity_id);
CREATE TABLE IF NOT EXISTS evaluation_revisions (
    revision_id TEXT PRIMARY KEY,
    evaluation_id TEXT NOT NULL REFERENCES investor_evaluations(evaluation_id),
    revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    UNIQUE(evaluation_id, revision)
);
CREATE TABLE IF NOT EXISTS outcome_labels (
    label_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    label_type TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT 'true',
    occurred_at TEXT NOT NULL DEFAULT '',
    recorded_by TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outcome_labels_entity ON outcome_labels(workspace_id, entity_type, entity_id);
CREATE TABLE IF NOT EXISTS comments (
    comment_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    body TEXT NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comments_entity ON comments(workspace_id, entity_type, entity_id, created_at);

CREATE TABLE IF NOT EXISTS outreach_records (
    outreach_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    person_id TEXT NOT NULL DEFAULT '',
    company_id TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT 'linkedin',
    status TEXT NOT NULL DEFAULT 'drafted',
    draft_subject TEXT NOT NULL DEFAULT '',
    draft_body TEXT NOT NULL DEFAULT '',
    personalization_json TEXT NOT NULL DEFAULT '[]',
    sent_confirmed_at TEXT NOT NULL DEFAULT '',
    replied_at TEXT NOT NULL DEFAULT '',
    meeting_at TEXT NOT NULL DEFAULT '',
    follow_up_at TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outreach_workspace ON outreach_records(workspace_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_outreach_entity ON outreach_records(workspace_id, entity_type, entity_id);
CREATE TABLE IF NOT EXISTS outreach_events (
    event_id TEXT PRIMARY KEY,
    outreach_id TEXT NOT NULL REFERENCES outreach_records(outreach_id),
    status TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collections (
    collection_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_items (
    collection_id TEXT NOT NULL REFERENCES collections(collection_id),
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    added_by TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL,
    PRIMARY KEY(collection_id, entity_type, entity_id)
);
CREATE TABLE IF NOT EXISTS saved_searches (
    search_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    name TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    query_json TEXT NOT NULL,
    shared INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    queue TEXT NOT NULL,
    job_type TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    coalesce_key TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 100,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    run_after TEXT NOT NULL,
    locked_by TEXT NOT NULL DEFAULT '',
    lease_expires_at TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_claim ON jobs(queue, status, run_after, priority);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_coalesce ON jobs(coalesce_key, status);
CREATE TABLE IF NOT EXISTS provider_usage (
    usage_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    operation TEXT NOT NULL,
    units INTEGER NOT NULL DEFAULT 1,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    occurred_at TEXT NOT NULL,
    job_id TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_provider_usage_provider ON provider_usage(provider, occurred_at DESC);

CREATE TABLE IF NOT EXISTS llm_calls (
    call_id TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    input_ref TEXT NOT NULL DEFAULT '',
    output_json TEXT NOT NULL DEFAULT '{}',
    valid INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_cache ON llm_calls(task, prompt_version, model, input_hash);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'system',
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    before_json TEXT NOT NULL DEFAULT '{}',
    after_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity_type, entity_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_workspace ON audit_log(workspace_id, created_at DESC);
CREATE TABLE IF NOT EXISTS entity_merges (
    merge_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    survivor_id TEXT NOT NULL,
    merged_id TEXT NOT NULL,
    moved_json TEXT NOT NULL DEFAULT '{}',
    actor TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    reverted_at TEXT NOT NULL DEFAULT ''
);
"""

MIGRATIONS: list[tuple[int, str, str]] = [
    (1, "initial venture intelligence schema", MIGRATION_1),
    (2, "index company interest for crawl priority", """
        CREATE INDEX IF NOT EXISTS idx_collection_items_entity ON collection_items(entity_type, entity_id);
        CREATE INDEX IF NOT EXISTS idx_investor_evals_interest ON investor_evaluations(entity_type, entity_id, verdict);
        CREATE INDEX IF NOT EXISTS idx_llm_calls_provider_date ON llm_calls(provider, created_at);
    """),
    (3, "index due profile refreshes and founder outreach", """
        CREATE INDEX IF NOT EXISTS idx_person_enrichment_due_provider
            ON person_enrichment(provider, next_refresh_at, person_id)
            WHERE state IN ('successfully_enriched', 'partially_enriched', 'stale') AND next_refresh_at<>'';
        CREATE INDEX IF NOT EXISTS idx_outreach_records_person ON outreach_records(person_id);
    """),
    (4, "weekly startup releases", """
        CREATE TABLE IF NOT EXISTS weekly_deal_flow_weeks (
            release_date TEXT PRIMARY KEY,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            published_at TEXT NOT NULL
        );
        -- When each founder relationship was first seen; consumed by a release.
        CREATE TABLE IF NOT EXISTS weekly_deal_flow_pairs (
            rel_id TEXT PRIMARY KEY,
            paired_at TEXT NOT NULL,
            release_date TEXT NOT NULL DEFAULT ''
        );
        -- One row per startup, ever: the release it first appeared in, with
        -- the founder shown for it and the scores frozen at publication.
        CREATE TABLE IF NOT EXISTS weekly_deal_flow_startups (
            company_id TEXT PRIMARY KEY,
            release_date TEXT NOT NULL,
            person_id TEXT NOT NULL DEFAULT '',
            founders INTEGER NOT NULL DEFAULT 1,
            paired_at TEXT NOT NULL,
            score DOUBLE PRECISION,
            founder_score DOUBLE PRECISION,
            company_score DOUBLE PRECISION
        );
        CREATE INDEX IF NOT EXISTS idx_weekly_deal_flow_pending
            ON weekly_deal_flow_pairs(paired_at) WHERE release_date='';
        CREATE INDEX IF NOT EXISTS idx_weekly_deal_flow_release
            ON weekly_deal_flow_startups(release_date, score DESC, company_id);
        CREATE INDEX IF NOT EXISTS idx_company_people_founder_created
            ON company_people(created_at) WHERE relationship_type IN ('founder', 'co_founder') AND is_current=1;
    """),
    (5, "retention: disqualified companies and pruned domains", """
        -- status='disqualified' takes a company off every list early; why and when.
        ALTER TABLE companies ADD COLUMN disqualified_reason TEXT NOT NULL DEFAULT '';
        ALTER TABLE companies ADD COLUMN disqualified_at TEXT NOT NULL DEFAULT '';
        -- Domains whose records retention deleted. Automatic sources skip them,
        -- so a deleted startup is not re-created, re-crawled or re-enriched.
        CREATE TABLE IF NOT EXISTS pruned_domains (
            domain TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            pruned_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_score_runs_inputs ON score_runs(inputs_hash);
        CREATE INDEX IF NOT EXISTS idx_companies_merged_into ON companies(merged_into) WHERE merged_into<>'';
        CREATE INDEX IF NOT EXISTS idx_people_merged_into ON people(merged_into) WHERE merged_into<>'';
    """),
]
