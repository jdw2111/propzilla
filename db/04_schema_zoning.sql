-- =============================================================================
-- pzil — Schema 04: Zoning Layers & Rule Atlas (Deterministic Zoning Evaluator)
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS zoning;
CREATE SCHEMA IF NOT EXISTS rule_atlas;

CREATE TABLE IF NOT EXISTS zoning.jurisdictions (
    jurisdiction_id     TEXT PRIMARY KEY,           -- e.g. 'nc-37119-charlotte', 'nc-37183-raleigh'
    name                TEXT NOT NULL,
    jurisdiction_type   TEXT NOT NULL DEFAULT 'city',
    state_fips          CHAR(2) NOT NULL,
    place_fips          TEXT,
    county_fips         TEXT[] NOT NULL DEFAULT '{}',
    zoning_home_url     TEXT,
    serving_status      TEXT NOT NULL DEFAULT 'loaded',
    notes               TEXT,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS zoning.districts (
    jurisdiction_id     TEXT NOT NULL REFERENCES zoning.jurisdictions(jurisdiction_id),
    raw_code            TEXT NOT NULL,
    base_code           TEXT,
    name_as_published   TEXT,
    ordinance_ref       TEXT,
    ordinance_url       TEXT,
    conditional_flag    BOOLEAN DEFAULT false,
    polygon_count       INT,
    PRIMARY KEY (jurisdiction_id, raw_code)
);

CREATE TABLE IF NOT EXISTS zoning.overlays (
    jurisdiction_id     TEXT NOT NULL REFERENCES zoning.jurisdictions(jurisdiction_id),
    raw_code            TEXT NOT NULL,
    kind                TEXT,
    name                TEXT,
    ordinance_url       TEXT,
    polygon_count       INT,
    PRIMARY KEY (jurisdiction_id, raw_code)
);

CREATE TABLE IF NOT EXISTS zoning.parcel_zoning (
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3) NOT NULL,
    parcel_id           TEXT NOT NULL,
    canonical_id        UUID NOT NULL,
    jurisdiction_id     TEXT NOT NULL REFERENCES zoning.jurisdictions(jurisdiction_id),
    raw_code            TEXT NOT NULL,
    base_code           TEXT,
    overlay_codes       TEXT[] NOT NULL DEFAULT '{}',
    match_method        TEXT,
    match_confidence    NUMERIC(4, 2),
    split_zoned         BOOLEAN,                    -- NULL if unchecked; never default false
    split_source        TEXT,
    alt_codes           TEXT[] NOT NULL DEFAULT '{}',
    source_id           TEXT,
    source_url          TEXT,
    harvested_at        TIMESTAMPTZ,
    PRIMARY KEY (state_fips, county_fips, parcel_id, jurisdiction_id)
);

CREATE INDEX IF NOT EXISTS idx_parcel_zoning_canonical ON zoning.parcel_zoning (canonical_id);
CREATE INDEX IF NOT EXISTS idx_parcel_zoning_juris_code ON zoning.parcel_zoning (jurisdiction_id, base_code);

-- Rule Atlas: immutable JCS-hashed bundles + deterministic evaluation receipts
CREATE TABLE IF NOT EXISTS rule_atlas.bundles (
    digest              TEXT PRIMARY KEY,           -- SHA-256 of canonical bundle JSON
    bundle_id           TEXT NOT NULL,
    jurisdiction_id     TEXT NOT NULL,
    project_types       TEXT[] NOT NULL,
    compiler_version    TEXT,
    compiled_at         TIMESTAMPTZ,
    review_summary      JSONB NOT NULL DEFAULT '{}',
    bundle_json         JSONB NOT NULL,
    loaded_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS rule_atlas.bundle_releases (
    jurisdiction_id     TEXT NOT NULL,
    project_type        TEXT NOT NULL,
    bundle_digest       TEXT NOT NULL REFERENCES rule_atlas.bundles(digest),
    release_state       TEXT NOT NULL CHECK (release_state IN ('shadow', 'served', 'withdrawn')),
    released_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    notes               TEXT,
    PRIMARY KEY (jurisdiction_id, project_type, bundle_digest)
);

CREATE INDEX IF NOT EXISTS idx_ra_releases_active ON rule_atlas.bundle_releases (jurisdiction_id, project_type, released_at DESC)
    WHERE release_state IN ('served', 'shadow');

CREATE TABLE IF NOT EXISTS rule_atlas.evaluations (
    evaluation_id       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    canonical_id        UUID,
    jurisdiction_id     TEXT NOT NULL,
    project_type        TEXT NOT NULL,
    bundle_digest       TEXT NOT NULL REFERENCES rule_atlas.bundles(digest),
    verdict             TEXT NOT NULL,              -- pass, fail, unknown, manual_review, out_of_scope
    scope_reason        TEXT,
    inputs_json         JSONB NOT NULL,
    results_json        JSONB NOT NULL,
    receipt_sha256      TEXT NOT NULL,
    evaluated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ra_evals_canonical ON rule_atlas.evaluations (canonical_id, evaluated_at DESC);

CREATE TABLE IF NOT EXISTS rule_atlas.source_watch (
    id                  BIGSERIAL PRIMARY KEY,
    source_id           TEXT NOT NULL,
    jurisdiction_id     TEXT NOT NULL,
    url                 TEXT NOT NULL,
    checked_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    http_status         INT,
    content_sha256      TEXT,
    changed             BOOLEAN NOT NULL DEFAULT false,
    error_message       TEXT
);

CREATE INDEX IF NOT EXISTS idx_ra_watch_source ON rule_atlas.source_watch (source_id, checked_at DESC);
