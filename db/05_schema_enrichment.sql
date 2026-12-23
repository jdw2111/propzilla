-- =============================================================================
-- pzil — Schema 05: Live Federal Enrichment Layers (FEMA NFHL + Census ACS)
-- =============================================================================
-- Strictly live producers with explicit vintage & grain (never frozen Snowflake exports).

CREATE SCHEMA IF NOT EXISTS enrichment;

CREATE TABLE IF NOT EXISTS enrichment.fema_flood_zones (
    id                  BIGSERIAL PRIMARY KEY,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3),
    dfirm_id            TEXT,
    fld_zone            TEXT NOT NULL,              -- e.g. AE, X, A, VE, AO
    zone_subty          TEXT,
    is_sfha             BOOLEAN NOT NULL,           -- true for Special Flood Hazard Area (A*/V*)
    static_bfe          NUMERIC(10, 2),
    effective_date      DATE,
    retrieved_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                GEOMETRY(MultiPolygon, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fema_geom ON enrichment.fema_flood_zones USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_fema_state_zone ON enrichment.fema_flood_zones (state_fips, fld_zone);

CREATE TABLE IF NOT EXISTS enrichment.census_acs_tract (
    tract_geoid         VARCHAR(11) PRIMARY KEY,    -- SSCCCTTTTTT (e.g. 37119000100)
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3) NOT NULL,
    tract_code          CHAR(6) NOT NULL,
    acs_vintage         TEXT NOT NULL,              -- e.g. 'acs5-2023' or 'acs5-2024'
    total_population    INT,
    median_household_income NUMERIC(12, 2),
    median_home_value   NUMERIC(12, 2),
    median_gross_rent   NUMERIC(10, 2),
    total_housing_units INT,
    owner_occupied_units INT,
    renter_occupied_units INT,
    vacant_units        INT,
    median_age          NUMERIC(5, 1),
    retrieved_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                GEOMETRY(MultiPolygon, 4326)
);

CREATE INDEX IF NOT EXISTS idx_acs_state_county ON enrichment.census_acs_tract (state_fips, county_fips);
CREATE INDEX IF NOT EXISTS idx_acs_geom ON enrichment.census_acs_tract USING GIST (geom) WHERE geom IS NOT NULL;
