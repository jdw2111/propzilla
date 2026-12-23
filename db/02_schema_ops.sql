-- =============================================================================
-- pzil — Schema 02: Operational Registry, Pull Ledger, Jobs & MCP Audit
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS ops;

CREATE TABLE IF NOT EXISTS ops.sources (
    source_id          TEXT PRIMARY KEY,
    state_fips         CHAR(2) NOT NULL,
    county_fips        CHAR(3),                    -- NULL for statewide / federal sources
    jurisdiction_name  TEXT NOT NULL,
    feature_type       TEXT NOT NULL CHECK (feature_type IN (
        'parcel', 'permit', 'deed', 'assessor_roll', 'zoning',
        'code_violation', 'tax_delinquency', 'ordinance_version',
        'fema_flood', 'census_acs', 'sos_entities', 'voter_file',
        'environmental', 'economic', 'planning_case', 'boundary', 'other'
    )),
    access_method      TEXT NOT NULL,              -- arcgis_rest, bulk_download, socrata, ckan, api, http
    adapter            TEXT NOT NULL,              -- nconemap, arcgis_keyset, socrata, ckan, raw_landing, fema, census, ncsbe, ncsos
    endpoint           TEXT NOT NULL,
    cadence_days       INT NOT NULL DEFAULT 7,
    enabled            BOOLEAN NOT NULL DEFAULT false,
    status             TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
        'active', 'degraded', 'broken', 'candidate', 'disabled', 'retired'
    )),
    status_reason      TEXT,
    last_attempt_at    TIMESTAMPTZ,
    last_success_at    TIMESTAMPTZ,
    consecutive_fails  INT NOT NULL DEFAULT 0,
    metadata           JSONB NOT NULL DEFAULT '{}',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ops_sources_state_ft ON ops.sources (state_fips, feature_type) WHERE enabled;
CREATE INDEX IF NOT EXISTS idx_ops_sources_due ON ops.sources (last_success_at NULLS FIRST) WHERE enabled AND status = 'active';

-- Immutable pull ledger (ops.sources.status records health; ops.pulls records what actually landed)
CREATE TABLE IF NOT EXISTS ops.pulls (
    pull_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id          TEXT NOT NULL REFERENCES ops.sources(source_id),
    state_fips         CHAR(2) NOT NULL,
    county_fips        CHAR(3),
    started_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at        TIMESTAMPTZ,
    status             TEXT NOT NULL CHECK (status IN (
        'running', 'delivered', 'no_new_publication', 'failed', 'quarantined'
    )),
    row_count          BIGINT,
    byte_size          BIGINT,
    sha256             TEXT,
    publisher_vintage  TEXT,
    local_path         TEXT,
    error_message      TEXT,
    metrics            JSONB NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_ops_pulls_source_time ON ops.pulls (source_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_ops_pulls_state ON ops.pulls (state_fips, status, started_at DESC);

-- State/regional build runs (DuckDB build + quality gates + Postgres partition swap)
CREATE TABLE IF NOT EXISTS ops.build_runs (
    build_id           TEXT PRIMARY KEY,           -- e.g. 'v=2026-12-17-37-a1b2c3'
    state_fips         CHAR(2) NOT NULL,
    started_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at        TIMESTAMPTZ,
    status             TEXT NOT NULL CHECK (status IN (
        'running', 'gated_failed', 'sealed', 'serving', 'superseded', 'rolled_back'
    )),
    parcel_count       BIGINT,
    gate_report        JSONB NOT NULL DEFAULT '{}',
    parquet_path       TEXT,
    notes              TEXT
);

CREATE INDEX IF NOT EXISTS idx_ops_build_runs_state ON ops.build_runs (state_fips, started_at DESC);

-- Lightweight Postgres-backed job queue (replaces BullMQ Cloud + Dagster)
CREATE TABLE IF NOT EXISTS ops.jobs (
    job_id             BIGSERIAL PRIMARY KEY,
    job_type           TEXT NOT NULL,              -- collect_source, build_state, match_state, build_tiles, enrich_fema, enrich_census, build_identity
    state_fips         CHAR(2),
    payload            JSONB NOT NULL DEFAULT '{}',
    status             TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts           INT NOT NULL DEFAULT 0,
    max_attempts       INT NOT NULL DEFAULT 3,
    run_after          TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_at          TIMESTAMPTZ,
    locked_by          TEXT,
    finished_at        TIMESTAMPTZ,
    last_error         TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ops_jobs_claim ON ops.jobs (status, run_after) WHERE status = 'queued';

-- Strict audit trail for every MCP tool invocation
CREATE TABLE IF NOT EXISTS ops.mcp_audit_log (
    id                 BIGSERIAL PRIMARY KEY,
    called_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    tool_name          TEXT NOT NULL,
    caller_handle      TEXT NOT NULL DEFAULT 'local',
    args_sanitized     JSONB NOT NULL DEFAULT '{}',
    latency_ms         INT,
    status             TEXT NOT NULL,
    error_message      TEXT
);

CREATE INDEX IF NOT EXISTS idx_ops_mcp_audit_time ON ops.mcp_audit_log (called_at DESC);
