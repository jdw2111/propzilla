-- Schema 37: Statewide NC Public Assistance, Subsidized Housing & Social Infrastructure ($0 Public Data)
-- Sources:
--   1. HUD Public Housing Developments (203) & Buildings (8,280) — PHA subsidized housing
--   2. HUD Multifamily Assisted / Project-Based Section 8 (913) — assisted units, REAC score, risk
--   3. HUD Housing Choice Vouchers (Section 8 HCV) by Tract (2,668) + Census ACS5 Public Assistance
--      (SNAP/Food Stamps, Cash TANF, SSI, Medicaid, Severe Rent Burden >50%)
--   4. USDA FNS SNAP / EBT Retailers (8,772) — Supermarket vs. Convenience/Dollar store ratio
--   5. SAMHSA Behavioral Health & Substance/Opioid Treatment / Rescue Missions
--   6. FEMA / HIFLD Correctional Facilities, Prisons & Jails (223)
--   7. IRS Exempt Organizations BMF (eo_nc.csv) — Homeless Shelters (L41), Food Banks/Soup Kitchens (K31),
--      Social-Service Hubs matched onto exact NC parcels + Land-Rich / Revenue-Light Non-Profit & Church Parcels

CREATE TABLE IF NOT EXISTS enrichment.nc_hud_assisted_housing (
    housing_uid                 TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    program_type                TEXT NOT NULL,      -- public_housing_dev, public_housing_bldg, project_based_sec8
    property_name               TEXT NOT NULL,
    pha_or_owner_name           TEXT,
    address                     TEXT,
    city                        TEXT,
    zip5                        CHAR(5),
    county_name                 TEXT,
    total_units                 INTEGER,
    assisted_units              INTEGER,
    pct_occupied                NUMERIC(6, 2),
    reac_score                  NUMERIC(6, 2),
    risk_category               TEXT,
    client_group                TEXT,
    is_sec8                     BOOLEAN NOT NULL DEFAULT FALSE,
    has_use_restriction         BOOLEAN NOT NULL DEFAULT FALSE,
    financing_type              TEXT,
    critical_date_desc          TEXT,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_hud_housing_geom
    ON enrichment.nc_hud_assisted_housing USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_hud_housing_prog
    ON enrichment.nc_hud_assisted_housing (program_type, assisted_units DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS enrichment.nc_tract_public_assistance (
    tract_geoid                 TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    county_fips                 CHAR(3),
    tract_name                  TEXT,
    hcv_voucher_count           INTEGER,            -- HUD Housing Choice Vouchers (Section 8)
    hcv_voucher_pct             NUMERIC(6, 2),      -- % of tract households with Section 8 HCV
    total_households            INTEGER,
    snap_households             INTEGER,
    snap_pct                    NUMERIC(6, 2),      -- ACS B22003 % HH on SNAP/Food Stamps
    cash_assist_pct             NUMERIC(6, 2),      -- ACS B19057 % HH on Cash Public Assistance (TANF)
    ssi_pct                     NUMERIC(6, 2),      -- ACS B19056 % HH on SSI
    medicaid_pct                NUMERIC(6, 2),      -- ACS C27007 % Pop on Medicaid/Means-Tested Public Health
    severe_rent_burden_pct      NUMERIC(6, 2),      -- ACS B25070 % Renters paying >=50% of income
    assistance_index            NUMERIC(6, 2),      -- 0..100 composite public assistance intensity
    acs_vintage                 TEXT DEFAULT 'acs5-2023',
    geom                        GEOMETRY(MultiPolygon, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_tract_pa_geom
    ON enrichment.nc_tract_public_assistance USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_tract_pa_snap
    ON enrichment.nc_tract_public_assistance (snap_pct DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS enrichment.nc_snap_retailers (
    retailer_uid                TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    store_name                  TEXT NOT NULL,
    store_type                  TEXT,               -- Supermarket, Super Store, Convenience Store, Combination Grocery/Other, etc.
    retailer_bucket             TEXT,               -- supermarket, convenience_dollar, small_grocery, farmers_other
    street_address              TEXT,
    city                        TEXT,
    county_name                 TEXT,
    zip5                        CHAR(5),
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_snap_ret_geom
    ON enrichment.nc_snap_retailers USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_snap_ret_bucket
    ON enrichment.nc_snap_retailers (retailer_bucket);

CREATE TABLE IF NOT EXISTS enrichment.nc_social_facilities (
    facility_uid                TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    facility_category           TEXT NOT NULL,      -- homeless_shelter, food_bank_kitchen, behavioral_opioid_clinic, correctional_facility, social_hub
    facility_name               TEXT NOT NULL,
    subtype                     TEXT,
    street_address              TEXT,
    city                        TEXT,
    county_name                 TEXT,
    zip5                        CHAR(5),
    phone                       TEXT,
    capacity_or_pop             INTEGER,
    status                      TEXT,
    source_name                 TEXT NOT NULL,
    canonical_id                TEXT,               -- optional parcel link (for IRS 990 matched orgs)
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_soc_fac_geom
    ON enrichment.nc_social_facilities USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_soc_fac_cat
    ON enrichment.nc_social_facilities (facility_category);

CREATE TABLE IF NOT EXISTS enrichment.nc_nonprofit_land_targets (
    ein                         TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    org_name                    TEXT NOT NULL,
    ntee_cd                     TEXT,
    org_category                TEXT NOT NULL,      -- church_religious, housing_charity, civic_fraternal, foundation_other
    street_address              TEXT,
    city                        TEXT,
    zip5                        CHAR(5),
    asset_amt                   BIGINT,
    income_amt                  BIGINT,
    revenue_amt                 BIGINT,
    canonical_id                TEXT,
    county_fips                 CHAR(3),
    assessed_total              NUMERIC(14, 2),
    lot_sqft                    NUMERIC(14, 2),
    land_to_revenue_ratio       NUMERIC(10, 2),
    is_land_rich_rev_light      BOOLEAN NOT NULL DEFAULT FALSE,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_np_land_geom
    ON enrichment.nc_nonprofit_land_targets USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_np_land_cid
    ON enrichment.nc_nonprofit_land_targets (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_np_land_flag
    ON enrichment.nc_nonprofit_land_targets (is_land_rich_rev_light, assessed_total DESC NULLS LAST);

GRANT SELECT ON
    enrichment.nc_hud_assisted_housing,
    enrichment.nc_tract_public_assistance,
    enrichment.nc_snap_retailers,
    enrichment.nc_social_facilities,
    enrichment.nc_nonprofit_land_targets
TO pzil_app;

GRANT ALL PRIVILEGES ON
    enrichment.nc_hud_assisted_housing,
    enrichment.nc_tract_public_assistance,
    enrichment.nc_snap_retailers,
    enrichment.nc_social_facilities,
    enrichment.nc_nonprofit_land_targets
TO pzil_etl;
