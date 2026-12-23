-- =============================================================================
-- Schema 31: NC Rent-Producing Infrastructure Assets (Billboards & Cell Towers),
--            NC Billboard Moratorium / Ordinance Rules & Process Matrix, and
--            Cross-Asset-Class Property Quality Grading (Top-Tier vs Mediocre)
-- =============================================================================

SET statement_timeout = 0;

-- ---------------------------------------------------------------------------
-- 1. NC Permitted Billboards (`enrichment.billboards`)
--    Primary $0 source: Official NCDOT Outdoor Advertising Public View (8,736+)
--    + NC billboard building permits & OOH-owned parcels.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.billboards (
    billboard_uid       TEXT PRIMARY KEY,               -- e.g. 'ncdot:<CurrentTag>' or 'permit:<uid>'
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    county_fips         CHAR(3),
    county_name         TEXT,
    canonical_id        UUID,
    match_method        TEXT,                           -- 'polygon_contains', 'nearest_60m', 'unmatched'
    match_distance_m    NUMERIC(8, 2),

    permit_tag          TEXT,                           -- NCDOT CurrentTag e.g. 'NC011 074001'
    route_name          TEXT,                           -- e.g. 'I-85', 'US-74', 'NC011'
    route_id            TEXT,
    milepost            NUMERIC(10, 4),
    milepost_side       TEXT,                           -- 'Left' / 'Right'
    ncdot_division      SMALLINT,
    in_city_limits      BOOLEAN,
    city_name           TEXT,

    operator_name       TEXT,                           -- e.g. 'LAMAR ADVERTISING', 'OUTFRONT MEDIA', 'ADAMS OUTDOOR'
    operator_group      TEXT,                           -- normalized: 'Lamar', 'Outfront', 'Clear Channel', 'Adams', 'Fairway', 'Independent'
    structure_type      TEXT,                           -- 'Monopole', 'Steel Pole', 'Wooden Pole'
    sign_type           TEXT,                           -- 'Back to Back', 'V-Type', 'Single Face', 'Double Stack'
    face_type           TEXT NOT NULL DEFAULT 'Static', -- 'Digital', 'Trivision', 'Static', 'Other'
    is_digital          BOOLEAN NOT NULL DEFAULT FALSE,
    is_lighted          BOOLEAN,
    total_height_ft     NUMERIC(8, 2),
    sign_height_ft      NUMERIC(8, 2),
    sign_width_ft       NUMERIC(8, 2),
    sign_area_sqft      NUMERIC(10, 2),

    nearby_vpd          INT,                            -- nearest NCDOT AADT traffic count
    jurisdiction_status TEXT,                           -- 'PROHIBITED_MORATORIUM', 'CAP_AND_REPLACE_DIGITAL', 'ALLOWED_RESTRICTED', 'ALLOWED_STATE_BASELINE'
    est_monthly_rent_low  INT,                          -- estimated landowner ground-lease monthly rent (USD)
    est_monthly_rent_high INT,
    scarcity_tier       TEXT,                           -- 'TROPHY_SCARCE' (digital or banned-city grandfathered), 'HIGH_VALUE', 'STANDARD'

    source_id           TEXT NOT NULL DEFAULT 'ncdot_oac',
    retrieved_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                GEOMETRY(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_billboards_canonical ON enrichment.billboards (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_billboards_state_county ON enrichment.billboards (state_fips, county_fips);
CREATE INDEX IF NOT EXISTS idx_billboards_face ON enrichment.billboards (state_fips, face_type, is_digital);
CREATE INDEX IF NOT EXISTS idx_billboards_geom ON enrichment.billboards USING GIST (geom);

-- ---------------------------------------------------------------------------
-- 2. NC Cellular & Wireless Towers (`enrichment.cell_towers`)
--    Primary $0 source: Official FCC ASR Public Database (RA.dat + CO.dat + EN.dat)
--    + NC cell tower building permits & TowerCo-owned parcels.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.cell_towers (
    tower_uid           TEXT PRIMARY KEY,               -- e.g. 'fcc_asr:<reg_num>'
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    county_fips         CHAR(3),
    canonical_id        UUID,
    match_method        TEXT,
    match_distance_m    NUMERIC(8, 2),

    fcc_reg_num         TEXT,                           -- FCC Antenna Structure Registration #
    status_code         TEXT,                           -- 'C' (Constructed), 'G' (Granted/Planned)
    lifecycle_status    TEXT NOT NULL DEFAULT 'active', -- 'active', 'planned', 'dismantled'
    structure_type      TEXT,                           -- 'Monopole', 'Lattice Tower', 'Guyed Tower', 'Building Rooftop', 'Pole/Mast'
    structure_code      TEXT,                           -- raw FCC code e.g. 'MPOLE', 'LTOWER', 'GTOWER'
    height_agl_ft       NUMERIC(8, 1),                  -- overall structure height above ground (feet)
    height_amsl_ft      NUMERIC(8, 1),
    constructed_date    DATE,

    owner_name          TEXT,                           -- FCC entity owner (American Tower, Crown Castle, SBA, Vertical Bridge, etc.)
    towerco_group       TEXT,                           -- normalized: 'American Tower', 'Crown Castle', 'SBA', 'Vertical Bridge', 'Verizon', 'AT&T', 'T-Mobile', 'UScellular', 'Independent / Other'
    owner_phone         TEXT,
    owner_email         TEXT,
    owner_city          TEXT,
    owner_state         TEXT,
    site_address        TEXT,
    site_city           TEXT,
    site_zip5           CHAR(5),

    parcel_owner_is_towerco BOOLEAN NOT NULL DEFAULT FALSE,  -- TRUE = TowerCo owns fee simple; FALSE = landowner likely collects ground lease rent!
    est_monthly_rent_low    INT,
    est_monthly_rent_high   INT,

    source_id           TEXT NOT NULL DEFAULT 'fcc_asr',
    retrieved_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                GEOMETRY(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cell_towers_canonical ON enrichment.cell_towers (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cell_towers_state_county ON enrichment.cell_towers (state_fips, county_fips);
CREATE INDEX IF NOT EXISTS idx_cell_towers_towerco ON enrichment.cell_towers (state_fips, towerco_group);
CREATE INDEX IF NOT EXISTS idx_cell_towers_geom ON enrichment.cell_towers USING GIST (geom);

-- ---------------------------------------------------------------------------
-- 3. NC Billboard Ordinances, Moratoriums, Rules & Permitting Process Matrix
--    Tracks where new billboards are PROHIBITED vs CAP-AND-REPLACE vs ALLOWED,
--    exact spacing/height/zoning rules, statutory citations & approval workflow.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.nc_billboard_ordinances (
    jurisdiction_key        TEXT PRIMARY KEY,           -- e.g. 'city:charlotte', 'city:raleigh', 'county:37101', 'state:37'
    state_fips              CHAR(2) NOT NULL DEFAULT '37',
    jurisdiction_level      TEXT NOT NULL CHECK (jurisdiction_level IN ('state', 'county', 'municipality')),
    jurisdiction_name       TEXT NOT NULL,
    county_fips             CHAR(3),
    county_name             TEXT,

    ordinance_status        TEXT NOT NULL CHECK (ordinance_status IN (
                                'PROHIBITED_MORATORIUM',
                                'CAP_AND_REPLACE_DIGITAL',
                                'ALLOWED_RESTRICTED',
                                'ALLOWED_STATE_BASELINE'
                            )),
    new_static_allowed      BOOLEAN NOT NULL,
    digital_allowed         BOOLEAN NOT NULL,
    cap_and_replace_credits BOOLEAN NOT NULL DEFAULT FALSE,
    moratorium_since_year   INT,

    min_spacing_interstate_ft INT,
    min_spacing_primary_ft    INT,
    max_height_ft             INT,
    max_area_sqft             INT,
    eligible_zoning_summary   TEXT NOT NULL,
    location_rules_summary    TEXT NOT NULL,
    permitting_process_steps  JSONB NOT NULL DEFAULT '[]'::jsonb,
    ordinance_citation        TEXT NOT NULL,
    scarcity_investment_thesis TEXT NOT NULL,

    existing_ncdot_billboards INT NOT NULL DEFAULT 0,
    existing_digital_count    INT NOT NULL DEFAULT 0,
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bb_ord_status ON enrichment.nc_billboard_ordinances (state_fips, ordinance_status);
CREATE INDEX IF NOT EXISTS idx_bb_ord_county ON enrichment.nc_billboard_ordinances (county_fips) WHERE county_fips IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 4. Cross-Asset-Class Active Listing Quality Grading (`enrichment.listing_quality_scores`)
--    Grades every active NC listing (Commercial, Industrial, Multifamily,
--    Residential, Land) into A+ TROPHY / A TOP-TIER / B SOLID / C MEDIOCRE / D PASS
--    including passive-rent bonuses from Billboards & Cell Towers!
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.listing_quality_scores (
    listing_uid             TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL DEFAULT '37',
    county_fips             CHAR(3),
    canonical_id            UUID,
    asset_bucket            TEXT NOT NULL,              -- 'commercial', 'industrial', 'multifamily', 'residential', 'land'

    quality_score           SMALLINT NOT NULL,          -- 0..100
    quality_grade           TEXT NOT NULL CHECK (quality_grade IN ('A+', 'A', 'B', 'C', 'D')),
    quality_tier            TEXT NOT NULL CHECK (quality_tier IN (
                                'TROPHY_TOP_TIER',
                                'TOP_TIER',
                                'SOLID',
                                'MEDIOCRE',
                                'PASS_RISK'
                            )),

    -- Pillar sub-scores
    location_growth_pts     SMALLINT NOT NULL DEFAULT 0,   -- 0..25
    valuation_pricing_pts   SMALLINT NOT NULL DEFAULT 0,   -- 0..25
    physical_utility_pts    SMALLINT NOT NULL DEFAULT 0,   -- 0..15
    passive_infra_pts       SMALLINT NOT NULL DEFAULT 0,   -- 0..15 (Cell Tower / Billboard / Eligible Corridor / HV Power)
    catalyst_incentive_pts  SMALLINT NOT NULL DEFAULT 0,   -- 0..10 (OZ / QCT / STIP / Brownfields)
    risk_penalty_pts        SMALLINT NOT NULL DEFAULT 0,   -- -25..0 (SFHA / DEQ Hazmat / WARN / Stale Overpriced)

    -- Passive infrastructure signals directly attached to this listing
    has_cell_tower          BOOLEAN NOT NULL DEFAULT FALSE,
    has_billboard           BOOLEAN NOT NULL DEFAULT FALSE,
    billboard_eligible_new  BOOLEAN NOT NULL DEFAULT FALSE,
    est_passive_rent_mo     INT NOT NULL DEFAULT 0,
    billboard_jurisdiction_status TEXT,

    strengths_json          JSONB NOT NULL DEFAULT '[]'::jsonb,
    red_flags_json          JSONB NOT NULL DEFAULT '[]'::jsonb,
    verdict_summary         TEXT NOT NULL,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_lqs_state_bucket_score
    ON enrichment.listing_quality_scores (state_fips, asset_bucket, quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_lqs_state_tier
    ON enrichment.listing_quality_scores (state_fips, quality_tier, quality_score DESC);
CREATE INDEX IF NOT EXISTS idx_lqs_canonical
    ON enrichment.listing_quality_scores (canonical_id) WHERE canonical_id IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 5. Fast Parcel-Level Infrastructure Rollup Flags (`core.parcels`)
-- ---------------------------------------------------------------------------
ALTER TABLE core.parcels
    ADD COLUMN IF NOT EXISTS has_billboard          BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS has_cell_tower         BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS billboard_eligible_new BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_parcels_37_billboard
    ON core.parcels_37 (county_fips) WHERE has_billboard = TRUE;
CREATE INDEX IF NOT EXISTS idx_parcels_37_cell_tower
    ON core.parcels_37 (county_fips) WHERE has_cell_tower = TRUE;
CREATE INDEX IF NOT EXISTS idx_parcels_37_bb_elig
    ON core.parcels_37 (county_fips) WHERE billboard_eligible_new = TRUE;

-- Read grants for web/API role
GRANT SELECT ON enrichment.billboards TO pzil_app;
GRANT SELECT ON enrichment.cell_towers TO pzil_app;
GRANT SELECT ON enrichment.nc_billboard_ordinances TO pzil_app;
GRANT SELECT ON enrichment.listing_quality_scores TO pzil_app;
