-- =============================================================================
-- Schema 28: Wave 4 NC Opportunity-Signal Identifiers ($0 Official Public Data)
--   1. NC Commerce WARN Act Plant Closings & Mass Layoffs (2025–2026)
--   2. NC DEQ Active USTs, Dry-Cleaning (DSCA) & Inactive Hazardous Sites
--   3. HIFLD NC Electric Power Substations (kV capacity for industrial/IOS/DC)
--   4. NC OneMap Official Public Schools (2,594 schools)
--   5. Parcel-Level Opportunity Flags (`enrichment.parcel_opportunity_flags`):
--      Heirs/Estate, Out-of-State Long-Hold, Excess-Land IOS, Covered-Land
--      Teardown, UST/DSCA/Hazmat, WARN Closure Corridor, High-Voltage Substation
-- =============================================================================

CREATE TABLE IF NOT EXISTS enrichment.nc_warn_notices (
    warn_uid            TEXT PRIMARY KEY,
    warn_number         TEXT,
    notice_year         SMALLINT,
    company_name        TEXT NOT NULL,
    notice_type         TEXT,                  -- Closure | Layoff
    layoff_permanence   TEXT,                  -- Permanent | Temporary
    workers_affected    INTEGER,
    notice_date         DATE,
    received_date       DATE,
    effective_date      DATE,
    address_raw         TEXT,
    city                TEXT,
    county_name         TEXT,
    county_fips         CHAR(3),
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    canonical_id        UUID,
    geom                GEOMETRY(Point, 4326),
    source_url          TEXT,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_nc_warn_geom ON enrichment.nc_warn_notices USING gist (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_warn_canonical ON enrichment.nc_warn_notices (canonical_id) WHERE canonical_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.nc_deq_env_sites (
    env_uid             TEXT PRIMARY KEY,
    program             TEXT NOT NULL CHECK (program IN ('ust_active', 'dsca_drycleaner', 'inactive_hazardous')),
    facility_id         TEXT,
    site_name           TEXT NOT NULL,
    shopping_center     TEXT,
    address             TEXT,
    city                TEXT,
    county_name         TEXT,
    zip5                CHAR(5),
    status              TEXT,
    tank_count          INTEGER,
    owner_type          TEXT,
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    canonical_id        UUID,
    geom                GEOMETRY(Point, 4326),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_nc_deq_env_geom ON enrichment.nc_deq_env_sites USING gist (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_deq_env_canonical ON enrichment.nc_deq_env_sites (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_deq_env_program ON enrichment.nc_deq_env_sites (program);

CREATE TABLE IF NOT EXISTS enrichment.nc_power_substations (
    substation_uid      TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    city                TEXT,
    county_name         TEXT,
    county_fips         CHAR(3),
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    sub_type            TEXT,
    status              TEXT,
    lines_count         INTEGER,
    max_volt_kv         NUMERIC(8, 1),
    min_volt_kv         NUMERIC(8, 1),
    geom                GEOMETRY(Point, 4326),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_nc_substations_geom ON enrichment.nc_power_substations USING gist (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_substations_kv ON enrichment.nc_power_substations (max_volt_kv DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS enrichment.nc_public_schools (
    school_uid          TEXT PRIMARY KEY,
    lea_school_id       TEXT,
    school_name         TEXT NOT NULL,
    principal           TEXT,
    address             TEXT,
    city                TEXT,
    zip5                CHAR(5),
    county_name         TEXT,
    phone               TEXT,
    website             TEXT,
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    canonical_id        UUID,
    geom                GEOMETRY(Point, 4326),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_nc_schools_geom ON enrichment.nc_public_schools USING gist (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_schools_canonical ON enrichment.nc_public_schools (canonical_id) WHERE canonical_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.parcel_opportunity_flags (
    canonical_id              UUID PRIMARY KEY,
    state_fips                CHAR(2) NOT NULL DEFAULT '37',
    county_fips               CHAR(3),
    is_heir_estate            BOOLEAN NOT NULL DEFAULT FALSE,
    is_out_of_state_long_hold BOOLEAN NOT NULL DEFAULT FALSE,
    is_excess_land_ios        BOOLEAN NOT NULL DEFAULT FALSE,
    excess_land_coverage_pct  NUMERIC(6, 2),
    is_covered_land_teardown  BOOLEAN NOT NULL DEFAULT FALSE,
    has_deq_ust               BOOLEAN NOT NULL DEFAULT FALSE,
    has_deq_dsca_or_hazmat    BOOLEAN NOT NULL DEFAULT FALSE,
    env_site_label            TEXT,
    near_warn_closure_3mi     BOOLEAN NOT NULL DEFAULT FALSE,
    warn_company_label        TEXT,
    nearest_substation_mi     NUMERIC(6, 2),
    nearest_substation_kv     NUMERIC(8, 1),
    nearest_school_mi         NUMERIC(6, 2),
    nearest_school_name       TEXT,
    opportunity_tags          TEXT[] NOT NULL DEFAULT '{}'::text[],
    opportunity_score         SMALLINT NOT NULL DEFAULT 0,
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_pof_tags_gin ON enrichment.parcel_opportunity_flags USING gin (opportunity_tags);
CREATE INDEX IF NOT EXISTS idx_pof_county_score ON enrichment.parcel_opportunity_flags (county_fips, opportunity_score DESC);
CREATE INDEX IF NOT EXISTS idx_pof_heir ON enrichment.parcel_opportunity_flags (county_fips) WHERE is_heir_estate IS TRUE;
CREATE INDEX IF NOT EXISTS idx_pof_ios ON enrichment.parcel_opportunity_flags (county_fips) WHERE is_excess_land_ios IS TRUE;
CREATE INDEX IF NOT EXISTS idx_pof_teardown ON enrichment.parcel_opportunity_flags (county_fips) WHERE is_covered_land_teardown IS TRUE;

GRANT SELECT ON
    enrichment.nc_warn_notices,
    enrichment.nc_deq_env_sites,
    enrichment.nc_power_substations,
    enrichment.nc_public_schools,
    enrichment.parcel_opportunity_flags
TO pzil_app;

GRANT ALL ON
    enrichment.nc_warn_notices,
    enrichment.nc_deq_env_sites,
    enrichment.nc_power_substations,
    enrichment.nc_public_schools,
    enrichment.parcel_opportunity_flags
TO pzil_etl;
