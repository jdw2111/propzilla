-- =============================================================================
-- Schema 32: Major Brand Expansion, Saturation & White-Space Site-Selection
--            Engine (Top 31 QSRs, 14 Grocery/Fuel Anchors, 10 Big-Box Anchors,
--            10 Major Hotel Chains = 65 Market-Driving Brands in NC)
-- =============================================================================

SET statement_timeout = 0;

-- ---------------------------------------------------------------------------
-- 1. Brand Expansion & Saturation Profiles (`enrichment.brand_expansion_profiles`)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.brand_expansion_profiles (
    brand_code                  TEXT PRIMARY KEY,
    brand_name                  TEXT NOT NULL,
    sector                      TEXT NOT NULL CHECK (sector IN ('qsr', 'grocery_fuel', 'big_box_anchor', 'hotel')),
    sub_sector                  TEXT NOT NULL,
    ticker                      TEXT,
    parent_company              TEXT,

    -- Stated strategy & physical site-selection DNA
    stated_growth_strategy      TEXT NOT NULL,
    stated_annual_us_openings   INT NOT NULL DEFAULT 0,
    stated_annual_nc_target     INT NOT NULL DEFAULT 0,
    target_prototype_summary    TEXT NOT NULL,
    min_acres                   NUMERIC(8, 2),
    max_acres                   NUMERIC(8, 2),
    min_vpd                     INT NOT NULL DEFAULT 15000,
    min_med_income              INT NOT NULL DEFAULT 55000,
    target_wealth_tiers         TEXT[] NOT NULL DEFAULT '{}',
    re_structure                TEXT,                   -- 'ground_lease', 'fee_simple', 'bts_inline', 'franchise_bts'

    -- Live NC Footprint, Saturation & Pace vs Plan
    existing_nc_locations       INT NOT NULL DEFAULT 0,
    counties_present            INT NOT NULL DEFAULT 0,
    zips_present                INT NOT NULL DEFAULT 0,
    nc_stores_per_1m_pop        NUMERIC(8, 2) NOT NULL DEFAULT 0,
    saturation_tier             TEXT NOT NULL DEFAULT 'EARLY_ENTRY' CHECK (saturation_tier IN (
                                    'EARLY_ENTRY',
                                    'EXPANSION_WAVE',
                                    'GROWTH_MATURING',
                                    'MATURE_SELECTIVE',
                                    'SATURATED'
                                )),
    recent_additions_24m        INT NOT NULL DEFAULT 0,
    planned_announced_count     INT NOT NULL DEFAULT 0,
    pace_vs_plan_pct            NUMERIC(6, 1) NOT NULL DEFAULT 0,
    pace_vs_plan_status         TEXT NOT NULL DEFAULT 'ON_PACE' CHECK (pace_vs_plan_status IN (
                                    'SURGING_AHEAD',
                                    'ON_PACE',
                                    'RAMPING_WHITE_SPACE',
                                    'SELECTIVE_MAINTAIN'
                                )),
    top_expansion_counties_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    top_whitespace_zips_json    JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bep_sector ON enrichment.brand_expansion_profiles (sector, planned_announced_count DESC);

-- ---------------------------------------------------------------------------
-- 2. Geocoded Brand Locations: Existing, Recent Openings & Planned/Announced
--    (`enrichment.brand_locations`)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.brand_locations (
    location_uid        TEXT PRIMARY KEY,
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    brand_code          TEXT NOT NULL REFERENCES enrichment.brand_expansion_profiles(brand_code) ON DELETE CASCADE,
    brand_name          TEXT NOT NULL,
    sector              TEXT NOT NULL,
    status              TEXT NOT NULL CHECK (status IN ('existing', 'recent_opening', 'planned_announced')),

    canonical_id        UUID,
    county_fips         CHAR(3),
    city                TEXT,
    zip5                CHAR(5),
    address             TEXT,
    location_name       TEXT,
    evidence_source     TEXT NOT NULL,                  -- 'parcel_occupants', 'planned_projects', 'core.permits', 'corporate_holdings'
    evidence_detail     TEXT,
    event_date          DATE,
    valuation           NUMERIC(16, 2),
    vpd                 INT,
    geom                GEOMETRY(Point, 4326),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bl_brand_status ON enrichment.brand_locations (brand_code, status);
CREATE INDEX IF NOT EXISTS idx_bl_sector_status ON enrichment.brand_locations (sector, status);
CREATE INDEX IF NOT EXISTS idx_bl_canonical ON enrichment.brand_locations (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_bl_zip ON enrichment.brand_locations (zip5) WHERE zip5 IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_bl_geom ON enrichment.brand_locations USING GIST (geom) WHERE geom IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 3. Per-Brand Predicted Likely Next NC Locations (`enrichment.brand_whitespace_predictions`)
--    Ranks top white-space NC ZIPs per brand + matches actual candidate parcels
--    (prioritizing Active For-Sale Listings & high-VPD commercial pads!).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.brand_whitespace_predictions (
    prediction_uid              TEXT PRIMARY KEY,       -- '<brand_code>:<zip5>'
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    brand_code                  TEXT NOT NULL REFERENCES enrichment.brand_expansion_profiles(brand_code) ON DELETE CASCADE,
    brand_name                  TEXT NOT NULL,
    sector                      TEXT NOT NULL,
    zip5                        CHAR(5) NOT NULL,
    city                        TEXT,
    county_fips                 CHAR(3),

    likelihood_score            SMALLINT NOT NULL,      -- 0..100
    likelihood_tier             TEXT NOT NULL CHECK (likelihood_tier IN (
                                    'IMMINENT_HIGH_FIT',
                                    'STRONG_WHITESPACE',
                                    'EMERGING_CORRIDOR'
                                )),
    existing_in_zip             INT NOT NULL DEFAULT 0,
    planned_in_zip              INT NOT NULL DEFAULT 0,
    nearest_brand_store_mi      NUMERIC(6, 2),
    peer_brands_present_count   INT NOT NULL DEFAULT 0,
    peer_brands_present         TEXT[] NOT NULL DEFAULT '{}',

    zip_growth_score            SMALLINT NOT NULL DEFAULT 0,
    zip_forecast_tier           TEXT,
    est_new_residents_2_3yr     INT NOT NULL DEFAULT 0,
    net_jobs_2_3yr              INT NOT NULL DEFAULT 0,
    baseline_med_income         INT,
    max_corridor_vpd            INT,

    matching_candidate_parcels  INT NOT NULL DEFAULT 0,
    top_candidate_parcels_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    rationale                   TEXT NOT NULL,
    centroid                    GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bwp_brand_score ON enrichment.brand_whitespace_predictions (brand_code, likelihood_score DESC);
CREATE INDEX IF NOT EXISTS idx_bwp_zip ON enrichment.brand_whitespace_predictions (zip5, likelihood_score DESC);
CREATE INDEX IF NOT EXISTS idx_bwp_sector ON enrichment.brand_whitespace_predictions (sector, likelihood_score DESC);
CREATE INDEX IF NOT EXISTS idx_bwp_geom ON enrichment.brand_whitespace_predictions USING GIST (centroid) WHERE centroid IS NOT NULL;

-- Read grants for web/API role
GRANT SELECT ON enrichment.brand_expansion_profiles TO pzil_app;
GRANT SELECT ON enrichment.brand_locations TO pzil_app;
GRANT SELECT ON enrichment.brand_whitespace_predictions TO pzil_app;
