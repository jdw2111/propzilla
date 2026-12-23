-- =============================================================================
-- pzil — Schema 09: Normalized Multi-Grain Enrichment Engine (Propzilla 583+)
-- =============================================================================
-- Design principles (Propzilla Operations Manual §5.6, §6.12, §12.2, §12.6):
--   1. ZERO frozen monolithic Snowflake tables — every column has a live,
--      repeatable, $0 primary-source producer with explicit provenance.
--   2. Natural grain storage (County / Tract / ZIP5 / Parcel-Spatial) joined
--      at query time via `core.v_parcel_enriched` (<5 ms per parcel lookup).
--   3. Honest NULL semantics: NULL means unknown/uncovered, never fake 0/false.
--   4. Strictly composite-keyed (`state_fips`, `county_fips`, `tract_geoid`,
--      `zip5`, `canonical_id`) with least-privilege `pzil_app` / `pzil_etl` roles.

CREATE SCHEMA IF NOT EXISTS enrichment;

-- ---------------------------------------------------------------------------
-- 1. County-Grain Intelligence (~100 NC rows, ~500 SE rows)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.county_intel (
    county_geoid                    VARCHAR(5) PRIMARY KEY,     -- SSCCC (e.g. 37119)
    state_fips                      CHAR(2) NOT NULL,
    county_fips                     CHAR(3) NOT NULL,
    county_name                     TEXT,

    -- Crime (County Health Rankings FBI UCR + Homicide)
    county_violent_crime_rate       NUMERIC(10, 2),             -- per 100k pop
    county_property_crime_rate      NUMERIC(10, 2),             -- per 100k pop (NULL if unavailable)
    county_homicide_rate            NUMERIC(10, 2),             -- per 100k pop
    crime_score                     NUMERIC(5, 1),              -- 0-100 (higher = safer)
    crime_tier                      TEXT,                       -- Low / Moderate / Elevated / High
    crime_vintage                   TEXT,
    crime_source                    TEXT,

    -- OpenFEMA Disaster Declarations (v2 API)
    fema_disaster_count             INT,
    fema_disaster_count_10y         INT,
    fema_ia_declarations            INT,
    fema_pa_declarations            INT,
    fema_top_incident_type          TEXT,
    fema_latest_declaration_date    DATE,
    fema_fire_disasters             INT,
    fema_flood_disasters            INT,
    fema_hurricane_disasters        INT,
    fema_tornado_disasters          INT,
    fema_earthquake_disasters       INT,
    fema_sev_storm_disasters        INT,
    fema_biological_disasters       INT,

    -- HUD Fair Market Rents (County baseline — fallback when ZIP SAFMR absent)
    hud_area_code                   TEXT,
    hud_area_name                   TEXT,
    hud_is_metro                    BOOLEAN,
    hud_fmr_fy                      SMALLINT,
    hud_fmr_effective_date          DATE,
    hud_fmr_0br                     INT,
    hud_fmr_1br                     INT,
    hud_fmr_2br                     INT,
    hud_fmr_3br                     INT,
    hud_fmr_4br                     INT,

    -- County Health Rankings 2025 socioeconomic & housing indicators
    chr_unemployment_pct            NUMERIC(6, 2),
    chr_severe_housing_problems_pct NUMERIC(6, 2),
    chr_income_inequality_ratio     NUMERIC(6, 2),
    chr_children_poverty_pct        NUMERIC(6, 2),
    chr_high_school_pct             NUMERIC(6, 2),
    chr_some_college_pct            NUMERIC(6, 2),
    chr_uninsured_pct               NUMERIC(6, 2),

    -- USGS ASCE 7-22 Seismic Design Baseline (county centroid)
    seismic_sdc                     VARCHAR(4),                 -- A, B, C, D, E, F
    seismic_ss                      NUMERIC(8, 4),
    seismic_s1                      NUMERIC(8, 4),
    seismic_sds                     NUMERIC(8, 4),
    seismic_sd1                     NUMERIC(8, 4),
    seismic_pgam                    NUMERIC(8, 4),
    seismic_source                  TEXT,

    -- Extensible Wave 2/3 structured buckets (BEA, IRS SOI, BLS QCEW, NOAA, SBA, FHFA, EPA, EIA, FAA, NBI, FARS)
    econ_macro                      JSONB NOT NULL DEFAULT '{}',
    climate_storms                  JSONB NOT NULL DEFAULT '{}',
    credit_lending                  JSONB NOT NULL DEFAULT '{}',
    infrastructure_env              JSONB NOT NULL DEFAULT '{}',
    provenance                      JSONB NOT NULL DEFAULT '{}',
    updated_at                      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_county_intel_state ON enrichment.county_intel (state_fips, county_fips);

-- ---------------------------------------------------------------------------
-- 2. Census Tract-Grain Intelligence (2,672 NC rows, ~10,690 SE rows)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.tract_intel (
    tract_geoid                     VARCHAR(11) PRIMARY KEY,    -- SSCCCTTTTTT
    state_fips                      CHAR(2) NOT NULL,
    county_fips                     CHAR(3) NOT NULL,
    tract_code                      CHAR(6) NOT NULL,
    tract_name                      TEXT,
    tract_land_sqmi                 NUMERIC(12, 4),
    tract_water_sqmi                NUMERIC(12, 4),
    geom                            GEOMETRY(MultiPolygon, 4326),

    -- FEMA National Risk Index (NRI Census Tracts)
    nri_risk_score                  NUMERIC(6, 2),
    nri_risk_rating                 TEXT,
    nri_eal_total                   NUMERIC(14, 2),
    nri_sovi_score                  NUMERIC(6, 2),
    nri_sovi_rating                 TEXT,
    nri_resl_score                  NUMERIC(6, 2),
    nri_resl_rating                 TEXT,
    nri_hurricane_rating            TEXT,
    nri_hurricane_score             NUMERIC(6, 2),
    nri_tornado_rating              TEXT,
    nri_tornado_score               NUMERIC(6, 2),
    nri_wildfire_rating             TEXT,
    nri_wildfire_score              NUMERIC(6, 2),
    nri_earthquake_rating           TEXT,
    nri_earthquake_score            NUMERIC(6, 2),
    nri_riverine_flood_rating       TEXT,
    nri_riverine_flood_score        NUMERIC(6, 2),
    nri_coastal_flood_rating        TEXT,
    nri_coastal_flood_score         NUMERIC(6, 2),
    nri_strong_wind_rating          TEXT,
    nri_strong_wind_score           NUMERIC(6, 2),
    nri_hail_rating                 TEXT,
    nri_hail_score                  NUMERIC(6, 2),
    nri_population                  INT,
    nri_building_value              NUMERIC(16, 2),

    -- Tax Incentives & Affordable Housing (IRS Opportunity Zones + HUD QCT)
    is_opportunity_zone             BOOLEAN,
    oz_rural                        BOOLEAN,
    is_lihtc_qct                    BOOLEAN,
    qct_vintage                     TEXT,

    -- Optional tract-level USGS Seismic override
    seismic_sdc                     VARCHAR(4),
    seismic_ss                      NUMERIC(8, 4),
    seismic_s1                      NUMERIC(8, 4),
    seismic_sds                     NUMERIC(8, 4),
    seismic_sd1                     NUMERIC(8, 4),
    seismic_pgam                    NUMERIC(8, 4),

    -- Extensible Wave 2/3 structured buckets (NFIP, LODES, HMDA, HUD CHAS, EPA ECHO, CDC PLACES/SVI, HRSA, FRA)
    nfip_flood                      JSONB NOT NULL DEFAULT '{}',
    jobs_lending                    JSONB NOT NULL DEFAULT '{}',
    health_env                      JSONB NOT NULL DEFAULT '{}',
    provenance                      JSONB NOT NULL DEFAULT '{}',
    updated_at                      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_tract_intel_state_county ON enrichment.tract_intel (state_fips, county_fips);
CREATE INDEX IF NOT EXISTS idx_tract_intel_geom ON enrichment.tract_intel USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tract_intel_oz_qct ON enrichment.tract_intel (state_fips) WHERE is_opportunity_zone IS TRUE OR is_lihtc_qct IS TRUE;

-- ---------------------------------------------------------------------------
-- 3. ZIP5-Grain Intelligence (~800 NC rows, ~3,500 SE rows)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.zip_intel (
    zip5                            CHAR(5) PRIMARY KEY,
    hud_area_code                   TEXT,
    hud_area_name                   TEXT,
    hud_fmr_fy                      SMALLINT,
    hud_fmr_effective_date          DATE,
    hud_fmr_0br                     INT,
    hud_fmr_1br                     INT,
    hud_fmr_2br                     INT,
    hud_fmr_3br                     INT,
    hud_fmr_4br                     INT,
    hud_ps90_1br                    INT,
    hud_ps110_1br                   INT,
    hud_ps90_2br                    INT,
    hud_ps110_2br                   INT,
    hud_ps90_3br                    INT,
    hud_ps110_3br                   INT,

    -- Extensible Wave 2/3 structured buckets (ZBP, CMS, NPI, AFDC EV, FCC Broadband, Zillow ZHVI/ZORI)
    business_health                 JSONB NOT NULL DEFAULT '{}',
    infra_market                    JSONB NOT NULL DEFAULT '{}',
    provenance                      JSONB NOT NULL DEFAULT '{}',
    updated_at                      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 4. Spatial Reference Layers (Traffic AADT Stations & NPS Historic Places)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.traffic_stations (
    station_uid                     TEXT PRIMARY KEY,           -- e.g. '37:0010000002'
    state_fips                      CHAR(2) NOT NULL,
    county_name                     TEXT,
    location_id                     TEXT,
    route_name                      TEXT,
    route_class                     TEXT,
    location_desc                   TEXT,
    latest_aadt                     INT,
    latest_aadt_year                SMALLINT,
    prior_aadt                      INT,
    prior_aadt_year                 SMALLINT,
    aadt_5y_growth_pct              NUMERIC(8, 2),
    aadt_history                    JSONB NOT NULL DEFAULT '{}',
    source_id                       TEXT NOT NULL,
    retrieved_at                    TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                            GEOMETRY(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_traffic_stations_state ON enrichment.traffic_stations (state_fips);
CREATE INDEX IF NOT EXISTS idx_traffic_stations_geom ON enrichment.traffic_stations USING GIST (geom);

CREATE TABLE IF NOT EXISTS enrichment.historic_places (
    place_uid                       TEXT PRIMARY KEY,           -- e.g. '37:polygon:73001319'
    state_fips                      CHAR(2) NOT NULL,
    nris_refnum                     TEXT,
    geom_kind                       TEXT NOT NULL CHECK (geom_kind IN ('polygon', 'point')),
    res_name                        TEXT,
    res_type                        TEXT,
    is_nhl                          BOOLEAN,
    address                         TEXT,
    city                            TEXT,
    county_name                     TEXT,
    cert_date                       TEXT,
    status                          TEXT,
    nara_url                        TEXT,
    source_id                       TEXT NOT NULL,
    retrieved_at                    TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                            GEOMETRY(Geometry, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_historic_places_state ON enrichment.historic_places (state_fips, geom_kind);
CREATE INDEX IF NOT EXISTS idx_historic_places_geom ON enrichment.historic_places USING GIST (geom);

-- ---------------------------------------------------------------------------
-- 5. Parcel-Grain Spatial & Derived Intelligence (1:1 per parcel)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.parcel_intel (
    canonical_id                    UUID PRIMARY KEY,
    state_fips                      CHAR(2) NOT NULL,
    county_fips                     CHAR(3) NOT NULL,

    -- Traffic & Visibility (DOT AADT KNN)
    direct_vpd                      INT,
    direct_vpd_year                 SMALLINT,
    direct_vpd_road                 TEXT,
    direct_vpd_route_class          TEXT,
    direct_vpd_distance_ft          NUMERIC(10, 1),
    direct_vpd_5y_growth_pct        NUMERIC(8, 2),
    nearby_vpd                      INT,
    nearby_vpd_road                 TEXT,
    nearby_vpd_distance_ft          NUMERIC(10, 1),
    vpd_visibility_score            NUMERIC(5, 1),              -- 0-100

    -- NPS National Register of Historic Places (feeds NC G.S. 160D-702 check!)
    is_historic_district            BOOLEAN,
    is_historic_landmark            BOOLEAN,
    historic_site_name              TEXT,
    historic_nris_refnum            TEXT,

    -- Derived Building, Tax, Ownership, Hold & Flip Metrics
    property_age                    INT,
    land_value_pct                  NUMERIC(6, 2),
    improvement_value_pct           NUMERIC(6, 2),
    land_to_building_ratio          NUMERIC(10, 2),
    land_improvement_ratio          NUMERIC(10, 2),
    is_redevelopment_candidate      BOOLEAN,
    price_per_sqft                  NUMERIC(10, 2),
    days_since_sale                 INT,
    hold_years                      NUMERIC(6, 2),
    is_long_hold                    BOOLEAN,
    deed_count                      INT,
    prior_sale_date                 DATE,
    prior_sale_price                NUMERIC(14, 2),
    is_flip                         BOOLEAN,
    flip_profit                     NUMERIC(14, 2),
    flip_hold_days                  INT,

    -- Derived Permit Velocity Rollups (from core.permits)
    permit_count_12m                INT,
    permit_count_24m                INT,
    permit_count_36m                INT,
    permit_value_12m                NUMERIC(14, 2),
    permit_value_24m                NUMERIC(14, 2),
    permit_value_36m                NUMERIC(14, 2),
    permit_velocity_score           NUMERIC(5, 1),
    permit_new_construction         BOOLEAN,
    permit_renovation               BOOLEAN,

    -- Derived Rent & Yield Underwriting (HUD SAFMR/FMR + bedrooms + value)
    estimated_monthly_rent          NUMERIC(10, 2),
    rent_basis                      TEXT,                       -- e.g. 'hud_safmr_zip_3br', 'hud_fmr_county_2br'
    rent_yield_pct                  NUMERIC(6, 2),              -- annual gross rent / value * 100
    gross_rent_multiplier           NUMERIC(8, 2),              -- value / annual gross rent
    rent_to_income_ratio            NUMERIC(6, 2),              -- annual rent / tract median HH income * 100

    -- Composite Climate & Coverage Summary
    climate_composite_score         NUMERIC(5, 1),              -- 0-100 (higher = higher hazard risk)
    climate_risk_tier               TEXT,
    flood_score                     NUMERIC(5, 1),
    wildfire_score                  NUMERIC(5, 1),
    storm_score                     NUMERIC(5, 1),
    enrichment_completeness         NUMERIC(5, 2),              -- % of Wave 1 intelligence groups populated

    -- Wave 2/3 extensible buckets (EPA 1mi, OSM/Overture POIs & occupants, footprints, AVM, deal_score)
    env_proximity                   JSONB NOT NULL DEFAULT '{}',
    pois_occupants                  JSONB NOT NULL DEFAULT '{}',
    footprints_scores               JSONB NOT NULL DEFAULT '{}',
    updated_at                      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_parcel_intel_state_county ON enrichment.parcel_intel (state_fips, county_fips);
CREATE INDEX IF NOT EXISTS idx_parcel_intel_historic ON enrichment.parcel_intel (state_fips) WHERE is_historic_district IS TRUE OR is_historic_landmark IS TRUE;
CREATE INDEX IF NOT EXISTS idx_parcel_intel_vpd ON enrichment.parcel_intel (state_fips, direct_vpd DESC NULLS LAST) WHERE direct_vpd IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_parcel_intel_redev ON enrichment.parcel_intel (state_fips, county_fips) WHERE is_redevelopment_candidate IS TRUE;

-- Helpful index on core.parcels_37 for tract lookups
CREATE INDEX IF NOT EXISTS parcels_37_tract_idx ON core.parcels_37 (census_tract_geoid) WHERE census_tract_geoid IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 6. Unified Serving View (`core.v_parcel_enriched`) — Fast <5ms Single Lookup
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW core.v_parcel_enriched AS
SELECT
    -- Core Parcel Identity, Location, Building, Assessment & Zoning
    p.canonical_id,
    p.state_fips,
    p.county_fips,
    (p.state_fips || p.county_fips) AS county_geoid,
    p.parcel_id,
    p.alt_parcel_id,
    p.latitude,
    p.longitude,
    p.situs_address,
    p.situs_city,
    p.situs_state,
    p.situs_zip5,
    p.normalized_address,
    p.owner_name,
    p.owner_name_norm,
    p.owner_type,
    p.mail_address,
    p.mail_city,
    p.mail_state,
    p.mail_zip5,
    p.is_absentee,
    p.land_value,
    p.improvement_value,
    p.assessed_total,
    p.tax_year,
    p.lot_sqft,
    p.lot_acres,
    p.building_sqft,
    p.year_built,
    p.bedrooms,
    p.bathrooms,
    p.stories,
    p.property_class,
    p.land_use_code,
    p.land_use_desc,
    p.subdivision,
    p.last_transfer_id,
    p.last_sale_date,
    p.last_sale_price,
    p.last_sale_price_basis,
    p.last_transfer_total_price,
    p.last_transfer_parcel_count,
    p.zoning_code,
    p.zoning_jurisdiction_id,
    p.split_zoned,
    p.fema_flood_zone,
    p.is_sfha,
    p.census_tract_geoid,
    p.permit_count,
    p.last_permit_date,
    p.open_violation_count,
    p.tax_delinquent_flag,
    p.source_id,
    p.effective_date,
    p.retrieved_at,
    p.built_at,
    p.served_at,

    -- Parcel-Spatial & Derived Intelligence
    pi.direct_vpd,
    pi.direct_vpd_year,
    pi.direct_vpd_road,
    pi.direct_vpd_route_class,
    pi.direct_vpd_distance_ft,
    pi.direct_vpd_5y_growth_pct,
    pi.nearby_vpd,
    pi.nearby_vpd_road,
    pi.nearby_vpd_distance_ft,
    pi.vpd_visibility_score,
    pi.is_historic_district,
    pi.is_historic_landmark,
    pi.historic_site_name,
    pi.historic_nris_refnum,
    pi.property_age,
    pi.land_value_pct,
    pi.improvement_value_pct,
    pi.land_to_building_ratio,
    pi.land_improvement_ratio,
    pi.is_redevelopment_candidate,
    pi.price_per_sqft,
    pi.days_since_sale,
    pi.hold_years,
    pi.is_long_hold,
    pi.deed_count,
    pi.prior_sale_date,
    pi.prior_sale_price,
    pi.is_flip,
    pi.flip_profit,
    pi.flip_hold_days,
    pi.permit_count_12m,
    pi.permit_count_24m,
    pi.permit_count_36m,
    pi.permit_value_12m,
    pi.permit_value_24m,
    pi.permit_value_36m,
    pi.permit_velocity_score,
    pi.permit_new_construction,
    pi.permit_renovation,
    pi.estimated_monthly_rent,
    pi.rent_basis,
    pi.rent_yield_pct,
    pi.gross_rent_multiplier,
    pi.rent_to_income_ratio,
    pi.climate_composite_score,
    pi.climate_risk_tier,
    pi.flood_score,
    pi.wildfire_score,
    pi.storm_score,
    pi.enrichment_completeness,

    -- Census ACS 5-Year Tract Demographics
    acs.acs_vintage,
    acs.total_population            AS tract_population,
    acs.median_household_income     AS tract_median_hh_income,
    acs.median_home_value           AS tract_median_home_value,
    acs.median_gross_rent           AS tract_median_gross_rent,
    acs.total_housing_units         AS tract_housing_units,
    acs.owner_occupied_units        AS tract_owner_occupied_units,
    acs.renter_occupied_units       AS tract_renter_occupied_units,
    acs.vacant_units                AS tract_vacant_units,
    acs.median_age                  AS tract_median_age,

    -- Tract-Grain Intelligence (FEMA NRI + IRS OZ + HUD QCT)
    ti.tract_name,
    ti.tract_land_sqmi,
    ti.tract_water_sqmi,
    ti.nri_risk_score,
    ti.nri_risk_rating,
    ti.nri_eal_total,
    ti.nri_sovi_score,
    ti.nri_sovi_rating,
    ti.nri_resl_score,
    ti.nri_resl_rating,
    ti.nri_hurricane_rating,
    ti.nri_hurricane_score,
    ti.nri_tornado_rating,
    ti.nri_tornado_score,
    ti.nri_wildfire_rating,
    ti.nri_wildfire_score,
    ti.nri_earthquake_rating,
    ti.nri_earthquake_score,
    ti.nri_riverine_flood_rating,
    ti.nri_riverine_flood_score,
    ti.nri_coastal_flood_rating,
    ti.nri_coastal_flood_score,
    ti.nri_strong_wind_rating,
    ti.nri_hail_rating,
    ti.is_opportunity_zone,
    ti.oz_rural,
    ti.is_lihtc_qct,
    ti.qct_vintage,

    -- ZIP5 + County HUD Fair Market Rents (prefer ZIP SAFMR, fall back to County FMR)
    COALESCE(zi.hud_area_name, ci.hud_area_name) AS hud_area_name,
    COALESCE(zi.hud_fmr_fy, ci.hud_fmr_fy)       AS hud_fmr_fy,
    COALESCE(zi.hud_fmr_0br, ci.hud_fmr_0br)     AS hud_fmr_0br,
    COALESCE(zi.hud_fmr_1br, ci.hud_fmr_1br)     AS hud_fmr_1br,
    COALESCE(zi.hud_fmr_2br, ci.hud_fmr_2br)     AS hud_fmr_2br,
    COALESCE(zi.hud_fmr_3br, ci.hud_fmr_3br)     AS hud_fmr_3br,
    COALESCE(zi.hud_fmr_4br, ci.hud_fmr_4br)     AS hud_fmr_4br,
    (zi.zip5 IS NOT NULL)                        AS hud_fmr_is_zip_safmr,

    -- County-Grain Intelligence (Crime, OpenFEMA Disasters, CHR, USGS Seismic)
    ci.county_name,
    ci.county_violent_crime_rate,
    ci.county_property_crime_rate,
    ci.county_homicide_rate,
    ci.crime_score,
    ci.crime_tier,
    ci.crime_vintage,
    ci.fema_disaster_count,
    ci.fema_disaster_count_10y,
    ci.fema_ia_declarations,
    ci.fema_pa_declarations,
    ci.fema_top_incident_type,
    ci.fema_latest_declaration_date,
    ci.fema_fire_disasters,
    ci.fema_flood_disasters,
    ci.fema_hurricane_disasters,
    ci.fema_tornado_disasters,
    ci.fema_earthquake_disasters,
    ci.fema_sev_storm_disasters,
    ci.fema_biological_disasters,
    ci.chr_unemployment_pct,
    ci.chr_severe_housing_problems_pct,
    ci.chr_income_inequality_ratio,
    ci.chr_children_poverty_pct,
    ci.chr_high_school_pct,
    ci.chr_some_college_pct,
    ci.chr_uninsured_pct,
    COALESCE(ti.seismic_sdc, ci.seismic_sdc)     AS seismic_sdc,
    COALESCE(ti.seismic_ss, ci.seismic_ss)       AS seismic_ss,
    COALESCE(ti.seismic_s1, ci.seismic_s1)       AS seismic_s1,
    COALESCE(ti.seismic_sds, ci.seismic_sds)     AS seismic_sds,
    COALESCE(ti.seismic_sd1, ci.seismic_sd1)     AS seismic_sd1,
    COALESCE(ti.seismic_pgam, ci.seismic_pgam)   AS seismic_pgam
FROM core.parcels AS p
LEFT JOIN enrichment.parcel_intel     AS pi  ON pi.canonical_id = p.canonical_id
LEFT JOIN enrichment.tract_intel      AS ti  ON ti.tract_geoid = p.census_tract_geoid
LEFT JOIN enrichment.census_acs_tract AS acs ON acs.tract_geoid = p.census_tract_geoid
LEFT JOIN enrichment.zip_intel        AS zi  ON zi.zip5 = p.situs_zip5
LEFT JOIN enrichment.county_intel     AS ci  ON ci.county_geoid = (p.state_fips || p.county_fips);

-- Least-privilege role grants
GRANT USAGE ON SCHEMA enrichment TO pzil_app, pzil_etl;
GRANT SELECT ON ALL TABLES IN SCHEMA enrichment TO pzil_app;
GRANT SELECT ON core.v_parcel_enriched TO pzil_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA enrichment TO pzil_etl;
GRANT ALL PRIVILEGES ON core.v_parcel_enriched TO pzil_etl;
ALTER DEFAULT PRIVILEGES IN SCHEMA enrichment GRANT SELECT ON TABLES TO pzil_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA enrichment GRANT ALL PRIVILEGES ON TABLES TO pzil_etl;
