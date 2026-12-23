-- =============================================================================
-- pzil — Schema 20: FDIC Branch Locations & Market Share + Corporate/PE Buyer Tracker
-- =============================================================================

-- 1. FDIC Summary of Deposits (SOD) Branch-Level Registry
CREATE TABLE IF NOT EXISTS enrichment.fdic_branches (
    branch_uid TEXT PRIMARY KEY,              -- e.g. '37_7078' (state_fips + UNINUMBR)
    state_fips CHAR(2) NOT NULL,
    county_fips CHAR(3) NOT NULL,
    county_name TEXT,
    sod_year SMALLINT NOT NULL,
    cert INTEGER NOT NULL,
    uninumbr BIGINT NOT NULL,
    institution_name TEXT NOT NULL,
    branch_name TEXT,
    address TEXT,
    city TEXT,
    zip5 CHAR(5),
    is_main_office BOOLEAN NOT NULL DEFAULT FALSE,
    deposits_usd BIGINT NOT NULL DEFAULT 0,
    deposits_3y_ago_usd BIGINT,
    deposits_3y_cagr_pct NUMERIC(8, 2),
    bank_total_assets_usd BIGINT,
    county_bank_market_share_pct NUMERIC(6, 2),
    county_branch_market_share_pct NUMERIC(6, 2),
    state_bank_market_share_pct NUMERIC(6, 2),
    bank_rank_in_county SMALLINT,
    canonical_id UUID,
    geom geometry(Point, 4326),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_fdic_branches_geom
    ON enrichment.fdic_branches USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_fdic_branches_state_county
    ON enrichment.fdic_branches (state_fips, county_fips, deposits_usd DESC);
CREATE INDEX IF NOT EXISTS idx_fdic_branches_cert
    ON enrichment.fdic_branches (state_fips, cert);

-- 2. FDIC County & Statewide Bank Market Share Rollup (county_fips = '000' for statewide)
CREATE TABLE IF NOT EXISTS enrichment.fdic_bank_market_share (
    state_fips CHAR(2) NOT NULL,
    county_fips CHAR(3) NOT NULL,
    sod_year SMALLINT NOT NULL,
    cert INTEGER NOT NULL,
    institution_name TEXT NOT NULL,
    branch_count INTEGER NOT NULL DEFAULT 0,
    total_deposits_usd BIGINT NOT NULL DEFAULT 0,
    market_share_pct NUMERIC(6, 2) NOT NULL DEFAULT 0,
    county_total_deposits_usd BIGINT NOT NULL DEFAULT 0,
    county_hhi INTEGER,
    deposits_3y_cagr_pct NUMERIC(8, 2),
    rank_in_county SMALLINT,
    PRIMARY KEY (state_fips, county_fips, cert)
);

CREATE INDEX IF NOT EXISTS idx_fdic_ms_county_rank
    ON enrichment.fdic_bank_market_share (state_fips, county_fips, rank_in_county);

-- 3. Institutional, Private Equity & Corporate Expansion Parent Registry
CREATE TABLE IF NOT EXISTS identity.corporate_parents (
    parent_code TEXT PRIMARY KEY,
    parent_name TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN (
        'sfr_pe_landlord',
        'homebuilder_landbank',
        'carwash_rollup',
        'self_storage_reit',
        'retail_qsr_expansion',
        'industrial_hyperscale',
        'multifamily_reit'
    )),
    ticker TEXT,
    headquarters TEXT,
    description TEXT,
    regex_pattern TEXT NOT NULL,
    parcel_count INTEGER NOT NULL DEFAULT 0,
    entity_variant_count INTEGER NOT NULL DEFAULT 0,
    counties_count INTEGER NOT NULL DEFAULT 0,
    total_assessed_usd BIGINT NOT NULL DEFAULT 0,
    total_acres NUMERIC(12, 2) NOT NULL DEFAULT 0,
    acquisitions_12m INTEGER NOT NULL DEFAULT 0,
    acquisitions_12m_usd BIGINT NOT NULL DEFAULT 0,
    top_counties_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    sample_entities_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 4. Parcel -> Corporate/PE Parent Link Table (fast lookup for Workbench, Map & AI)
CREATE TABLE IF NOT EXISTS identity.corporate_parcel_links (
    canonical_id UUID NOT NULL,
    state_fips CHAR(2) NOT NULL,
    county_fips CHAR(3) NOT NULL,
    parent_code TEXT NOT NULL REFERENCES identity.corporate_parents(parent_code) ON DELETE CASCADE,
    category TEXT NOT NULL,
    matched_owner_name TEXT NOT NULL,
    assessed_total BIGINT,
    lot_acres NUMERIC(12, 4),
    last_sale_date DATE,
    last_sale_price BIGINT,
    PRIMARY KEY (canonical_id, parent_code)
);

CREATE INDEX IF NOT EXISTS idx_corp_links_parent_county
    ON identity.corporate_parcel_links (state_fips, parent_code, county_fips);
CREATE INDEX IF NOT EXISTS idx_corp_links_cat_county
    ON identity.corporate_parcel_links (state_fips, category, county_fips);
CREATE INDEX IF NOT EXISTS idx_corp_links_sale_date
    ON identity.corporate_parcel_links (state_fips, last_sale_date DESC)
    WHERE last_sale_date IS NOT NULL;

GRANT SELECT ON enrichment.fdic_branches, enrichment.fdic_bank_market_share,
    identity.corporate_parents, identity.corporate_parcel_links TO pzil_app;
GRANT ALL ON enrichment.fdic_branches, enrichment.fdic_bank_market_share,
    identity.corporate_parents, identity.corporate_parcel_links TO pzil_etl;
