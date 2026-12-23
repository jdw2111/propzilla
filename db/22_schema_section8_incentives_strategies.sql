-- =============================================================================
-- pzil — Schema 22: Section 8 SAFMR, Tax Incentives (HUD DDA + LIHTC + NC Tiers),
--                   NCDOT 2026-2035 STIP Projects & Multi-Strategy AI Mandates
-- =============================================================================

-- 1. HUD Difficult Development Areas (DDA) — 30% LIHTC Federal Eligible-Basis Boost
CREATE TABLE IF NOT EXISTS enrichment.hud_dda_zips (
    zip5 CHAR(5) PRIMARY KEY,
    state_fips CHAR(2) NOT NULL DEFAULT '37',
    dda_code TEXT,
    dda_type TEXT,
    dda_name TEXT,
    vintage SMALLINT NOT NULL DEFAULT 2025,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. HUD Active LIHTC Tax-Credit Multifamily Properties (NC = 2,682 properties)
CREATE TABLE IF NOT EXISTS enrichment.hud_lihtc_projects (
    hud_id TEXT PRIMARY KEY,
    state_fips CHAR(2) NOT NULL,
    project_name TEXT NOT NULL,
    address TEXT,
    city TEXT,
    zip5 CHAR(5),
    developer_company TEXT,
    total_units INTEGER,
    low_income_units INTEGER,
    alloc_amount_usd BIGINT,
    credit_type TEXT,                   -- '9%' vs '4%' vs 'both'
    year_placed_in_service SMALLINT,
    year_allocated SMALLINT,
    is_qct BOOLEAN DEFAULT FALSE,
    is_dda BOOLEAN DEFAULT FALSE,
    canonical_id UUID,
    geom geometry(Point, 4326),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_hud_lihtc_geom ON enrichment.hud_lihtc_projects USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_hud_lihtc_state_zip ON enrichment.hud_lihtc_projects (state_fips, zip5);

-- 3. NCDOT 2026-2035 STIP Funded Highway & Interchange Projects (1,120+ NC projects)
CREATE TABLE IF NOT EXISTS enrichment.ncdot_stip_projects (
    stip_uid TEXT PRIMARY KEY,
    tip_id TEXT NOT NULL,
    state_fips CHAR(2) NOT NULL DEFAULT '37',
    route TEXT,
    description TEXT,
    category TEXT,
    mode TEXT,
    counties TEXT,
    row_year TEXT,
    construction_year TEXT,
    project_cost_usd BIGINT,
    comment TEXT,
    geom geometry(Point, 4326),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ncdot_stip_geom ON enrichment.ncdot_stip_projects USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_ncdot_stip_mode ON enrichment.ncdot_stip_projects (state_fips, mode);

-- 4. NC Commerce County Development Tiers (Tier 1 = Most Distressed -> Max State Tax Incentives)
CREATE TABLE IF NOT EXISTS enrichment.nc_commerce_tiers (
    state_fips CHAR(2) NOT NULL DEFAULT '37',
    county_fips CHAR(3) NOT NULL,
    county_name TEXT NOT NULL,
    commerce_tier SMALLINT NOT NULL CHECK (commerce_tier IN (1, 2, 3)),
    tier_year SMALLINT NOT NULL DEFAULT 2025,
    PRIMARY KEY (state_fips, county_fips)
);

-- 5. Seed the 6 Institutional Investing Strategies into `ai.mandates`
INSERT INTO ai.mandates (code, name, description, enabled, min_consensus_score, min_desks_reporting, require_bear_critic, criteria)
VALUES
    (
        'carwash_express',
        'Express Car Wash (Tunnel / Turnaround / Pad)',
        '20k+ VPD corridors, dark express tunnels & pads with underserved people/tunnel & low PE saturation',
        true,
        0.35, 5, true,
        '{"min_vpd": 18000, "min_lot_acres": 0.65, "max_lot_acres": 3.5, "max_price": 3500000, "target_formats": ["express_tunnel"], "public_benchmarks": ["MCW","DRVN","EPRT","GTY"]}'::jsonb
    ),
    (
        'carwash_self_serve_tf',
        'Self-Serve & Touch-Free Car Wash Niche',
        'Low-capex self-serve bays & touch-free IBAs with aging 1990s rival stock and limited tunnel overlap',
        true,
        0.32, 5, true,
        '{"min_vpd": 8000, "max_price": 1500000, "target_formats": ["self_serve","touch_free_iba"], "prefer_low_tunnel_density": true}'::jsonb
    ),
    (
        'self_storage',
        'Self-Storage (Acquisition / Expansion / Conversion)',
        'Underserved NC submarkets (<7.5 NRSF/capita), independent facilities & expansion pads vs PSA/EXR/CUBE benchmarks',
        true,
        0.35, 5, true,
        '{"max_nrsf_per_capita": 7.5, "min_lot_acres": 1.5, "min_pop_3mi": 25000, "public_benchmarks": ["PSA","EXR","CUBE","UHAL"]}'::jsonb
    ),
    (
        'section8_cashflow',
        'Section 8 / Voucher Cash-Flow SFR & Small MF',
        'High-yield SFR & small multifamily anchored to ZIP-level FY2027 HUD SAFMR (100-110% PHA voucher) & DSCR',
        true,
        0.30, 5, true,
        '{"min_safmr_gross_yield_pct": 10.5, "pha_payment_std_pct": 110, "max_price": 325000, "public_benchmarks": ["INVH","AMH","MAA"]}'::jsonb
    ),
    (
        'tax_credit_dev',
        'Tax-Credit Redevelopment (LIHTC / OZ / Historic / Tier 1-2)',
        'Stacked Federal+NC Historic (40-45%), LIHTC QCT/DDA 30% basis boost, Opportunity Zones & NC Commerce Tier 1/2',
        true,
        0.35, 5, true,
        '{"require_any_incentive": ["opportunity_zone","lihtc_qct","hud_dda","historic_tax_credit","commerce_tier_1"], "min_stacked_credit_pct": 20}'::jsonb
    ),
    (
        'path_of_growth_land',
        'Path-of-Growth Land & Expansion Front-Running',
        'Front-running NCDOT 2026-2035 STIP highway interchanges, national homebuilder land banks & Wawa/Sheetz expansion',
        true,
        0.35, 5, true,
        '{"min_lot_acres": 2.0, "require_stip_or_builder_activity": true, "track_expanders": ["dr_horton","lennar","pulte","wawa","sheetz","quiktrip","amazon"]}'::jsonb
    )
ON CONFLICT (code) DO UPDATE SET
    name = EXCLUDED.name,
    description = EXCLUDED.description,
    criteria = EXCLUDED.criteria,
    updated_at = now();

GRANT SELECT ON enrichment.hud_dda_zips, enrichment.hud_lihtc_projects,
    enrichment.ncdot_stip_projects, enrichment.nc_commerce_tiers TO pzil_app;
GRANT ALL ON enrichment.hud_dda_zips, enrichment.hud_lihtc_projects,
    enrichment.ncdot_stip_projects, enrichment.nc_commerce_tiers TO pzil_etl;
