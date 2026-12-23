-- =============================================================================
-- pzil — Schema 03: Core Property Data (State-Partitioned, Composite Keys Only)
-- =============================================================================
-- Hard rules enforced here (Propzilla Ch. 11 & v2.1):
--   1. Every parcel is keyed by (state_fips, county_fips, parcel_id) + UUIDv5 canonical_id.
--   2. Narrow, 100% live schema (~60 columns). Zero frozen bridge columns.
--   3. Four explicit dates: effective_date, retrieved_at, built_at, served_at.
--   4. Multi-parcel deeds live in core.parcel_transfers; bundle prices NEVER copy onto member parcels.
--   5. NULL means unknown (never 0 or false for permit_count / split_zoned).

CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.parcels (
    -- Canonical composite identity
    state_fips                 CHAR(2) NOT NULL,
    county_fips                CHAR(3) NOT NULL,
    parcel_id                  TEXT NOT NULL,
    canonical_id               UUID NOT NULL,
    alt_parcel_id              TEXT,

    -- Geometry (strictly EPSG:4326, validated against county/state bbox before load)
    geom                       GEOMETRY(MultiPolygon, 4326),
    centroid                   GEOMETRY(Point, 4326),
    latitude                   DOUBLE PRECISION,
    longitude                  DOUBLE PRECISION,

    -- Situs address (property's own address — never confused with owner mailing ZIP)
    situs_address              TEXT,
    situs_city                 TEXT,
    situs_state                CHAR(2),
    situs_zip5                 CHAR(5),
    normalized_address         TEXT,

    -- Ownership (current primary record)
    owner_name                 TEXT,
    owner_name_norm            TEXT,
    owner_type                 TEXT CHECK (owner_type IN ('individual', 'llc', 'corp', 'trust', 'gov', 'hoa', 'unknown')),
    mail_address               TEXT,
    mail_city                  TEXT,
    mail_state                 CHAR(2),
    mail_zip5                  CHAR(5),
    is_absentee                BOOLEAN,

    -- Land, building & assessment (all live from primary GIS / assessor)
    land_value                 NUMERIC(14, 2),
    improvement_value          NUMERIC(14, 2),
    assessed_total             NUMERIC(14, 2),
    tax_year                   SMALLINT,
    lot_sqft                   NUMERIC(14, 2),
    lot_acres                  NUMERIC(12, 4),
    building_sqft              NUMERIC(12, 2),
    year_built                 SMALLINT,
    bedrooms                   SMALLINT,
    bathrooms                  NUMERIC(4, 1),
    stories                    NUMERIC(4, 1),
    property_class             TEXT,
    land_use_code              TEXT,
    land_use_desc              TEXT,
    subdivision                TEXT,
    legal_description          TEXT,

    -- Last sale (transfer-aware: last_sale_price is NULL with basis='multi_parcel_unallocated' for bundles)
    last_transfer_id           UUID,
    last_sale_date             DATE,
    last_sale_price            NUMERIC(14, 2),
    last_sale_price_basis      TEXT,
    last_transfer_total_price  NUMERIC(14, 2),
    last_transfer_parcel_count SMALLINT,

    -- Live overlays & rollups (NULL = unknown / uncovered, never fake 0/false)
    zoning_code                TEXT,
    zoning_jurisdiction_id     TEXT,
    split_zoned                BOOLEAN,
    fema_flood_zone            TEXT,
    is_sfha                    BOOLEAN,
    census_tract_geoid         VARCHAR(11),
    permit_count               INT,
    last_permit_date           DATE,
    open_violation_count       INT,
    tax_delinquent_flag        BOOLEAN,

    -- Explicit provenance & withhold-not-drop store
    source_id                  TEXT NOT NULL,
    effective_date             DATE,
    retrieved_at               TIMESTAMPTZ NOT NULL,
    built_at                   TIMESTAMPTZ NOT NULL,
    served_at                  TIMESTAMPTZ NOT NULL DEFAULT now(),
    build_id                   TEXT NOT NULL,
    withheld_fields            JSONB NOT NULL DEFAULT '{}',   -- {"field": {"raw": ..., "basis": "..."}}
    raw_attributes             JSONB NOT NULL DEFAULT '{}',

    PRIMARY KEY (state_fips, county_fips, parcel_id)
) PARTITION BY LIST (state_fips);

-- Helper to create a properly indexed state partition (NC=37 active; SC=45, TN=47, VA=51 on demand)
CREATE OR REPLACE FUNCTION core.ensure_state_partition(p_state_fips TEXT) RETURNS VOID AS $$
DECLARE
    part_name TEXT := format('parcels_%s', p_state_fips);
BEGIN
    EXECUTE format(
        'CREATE TABLE IF NOT EXISTS core.%I PARTITION OF core.parcels FOR VALUES IN (%L)',
        part_name, p_state_fips
    );
    EXECUTE format('CREATE UNIQUE INDEX IF NOT EXISTS %I ON core.%I (canonical_id)', part_name || '_canonical_uidx', part_name);
    EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON core.%I USING GIST (geom)', part_name || '_geom_gix', part_name);
    EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON core.%I USING GIST (centroid)', part_name || '_centroid_gix', part_name);
    EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON core.%I (county_fips, situs_zip5)', part_name || '_county_zip_idx', part_name);
    EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON core.%I USING GIN (normalized_address gin_trgm_ops) WHERE normalized_address IS NOT NULL', part_name || '_addr_trgm_idx', part_name);
    EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON core.%I USING GIN (owner_name_norm gin_trgm_ops) WHERE owner_name_norm IS NOT NULL', part_name || '_owner_trgm_idx', part_name);
    EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON core.%I (zoning_jurisdiction_id, zoning_code) WHERE zoning_code IS NOT NULL', part_name || '_zoning_idx', part_name);
    EXECUTE format('CREATE INDEX IF NOT EXISTS %I ON core.%I (last_sale_date DESC NULLS LAST) WHERE last_sale_date IS NOT NULL', part_name || '_sale_date_idx', part_name);
END;
$$ LANGUAGE plpgsql;

-- Create NC partition immediately; SC (45), TN (47), VA (51) can be added anytime via ensure_state_partition()
SELECT core.ensure_state_partition('37');

-- Multi-parcel transfer entity (v2.1 P2.7: never split or copy bundle price onto member parcels)
CREATE TABLE IF NOT EXISTS core.parcel_transfers (
    transfer_id         UUID PRIMARY KEY,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3) NOT NULL,
    instrument_number   TEXT,
    deed_book           TEXT,
    deed_page           TEXT,
    recording_date      DATE,
    sale_date           DATE,
    total_consideration NUMERIC(14, 2),
    parcel_count        SMALLINT NOT NULL DEFAULT 1,
    is_multi_parcel     BOOLEAN GENERATED ALWAYS AS (parcel_count > 1) STORED,
    is_arms_length      BOOLEAN,
    deed_type           TEXT,
    grantor_name        TEXT,
    grantee_name        TEXT,
    source_id           TEXT NOT NULL,
    retrieved_at        TIMESTAMPTZ NOT NULL,
    raw_attributes      JSONB NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_transfers_county_date ON core.parcel_transfers (state_fips, county_fips, recording_date DESC);
CREATE INDEX IF NOT EXISTS idx_transfers_grantor_trgm ON core.parcel_transfers USING GIN (grantor_name gin_trgm_ops) WHERE grantor_name IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_transfers_grantee_trgm ON core.parcel_transfers USING GIN (grantee_name gin_trgm_ops) WHERE grantee_name IS NOT NULL;

CREATE TABLE IF NOT EXISTS core.parcel_transfer_members (
    transfer_id         UUID NOT NULL REFERENCES core.parcel_transfers(transfer_id) ON DELETE CASCADE,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3) NOT NULL,
    parcel_id           TEXT NOT NULL,
    canonical_id        UUID NOT NULL,
    allocated_price     NUMERIC(14, 2),             -- NULL unless publisher explicitly allocates
    price_basis         TEXT NOT NULL DEFAULT 'single_parcel',
    match_lane          TEXT NOT NULL,              -- direct_parcel_id, pip, county_address
    match_confidence    NUMERIC(4, 3) NOT NULL DEFAULT 1.000,
    PRIMARY KEY (transfer_id, state_fips, county_fips, parcel_id)
);

CREATE INDEX IF NOT EXISTS idx_transfer_members_canonical ON core.parcel_transfer_members (canonical_id);

-- Building permits (matched via true point-in-polygon or county-bounded address only)
CREATE TABLE IF NOT EXISTS core.permits (
    permit_uid          TEXT PRIMARY KEY,           -- deterministic hash(source_id, source_record_id)
    source_id           TEXT NOT NULL,
    source_record_id    TEXT NOT NULL,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3),
    matched_parcel_id   TEXT,
    canonical_id        UUID,
    match_lane          TEXT,                       -- direct_parcel_id, pip, county_address, unmatched
    match_confidence    NUMERIC(4, 3),
    permit_number       TEXT,
    permit_type         TEXT,
    work_class          TEXT,
    status              TEXT,
    description         TEXT,
    issued_date         DATE,
    applied_date        DATE,
    completed_date      DATE,
    valuation           NUMERIC(14, 2),
    site_address        TEXT,
    contractor_name     TEXT,
    latitude            DOUBLE PRECISION,
    longitude           DOUBLE PRECISION,
    retrieved_at        TIMESTAMPTZ NOT NULL,
    raw_attributes      JSONB NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_permits_canonical ON core.permits (canonical_id, issued_date DESC NULLS LAST) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_permits_state_issued ON core.permits (state_fips, issued_date DESC NULLS LAST);

-- Code enforcement violations (separate from permits per Lesson L55)
CREATE TABLE IF NOT EXISTS core.code_violations (
    violation_uid       TEXT PRIMARY KEY,
    source_id           TEXT NOT NULL,
    source_record_id    TEXT NOT NULL,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3),
    matched_parcel_id   TEXT,
    canonical_id        UUID,
    match_lane          TEXT,
    case_number         TEXT,
    violation_type      TEXT,
    status              TEXT,
    opened_date         DATE,
    closed_date         DATE,
    site_address        TEXT,
    description         TEXT,
    retrieved_at        TIMESTAMPTZ NOT NULL,
    raw_attributes      JSONB NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_violations_canonical ON core.code_violations (canonical_id) WHERE canonical_id IS NOT NULL;

-- Tax delinquency & foreclosures
CREATE TABLE IF NOT EXISTS core.tax_delinquency (
    record_uid          TEXT PRIMARY KEY,
    source_id           TEXT NOT NULL,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3) NOT NULL,
    parcel_id           TEXT,
    canonical_id        UUID,
    tax_year            SMALLINT,
    amount_due          NUMERIC(14, 2),
    status              TEXT,
    filing_date         DATE,
    owner_name          TEXT,
    site_address        TEXT,
    retrieved_at        TIMESTAMPTZ NOT NULL,
    raw_attributes      JSONB NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_tax_delinq_canonical ON core.tax_delinquency (canonical_id) WHERE canonical_id IS NOT NULL;
