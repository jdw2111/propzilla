-- =============================================================================
-- pzil — Schema 23: Live Macro Financing Rates & NC DEQ Brownfields Tax Exclusion
-- =============================================================================

-- 1. Live Macro & Financing Rates (synced read-only from FRED series + MORTGAGE30US)
CREATE TABLE IF NOT EXISTS enrichment.macro_financing_rates (
    series_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    obs_date DATE NOT NULL,
    value_num NUMERIC(10, 4) NOT NULL,
    unit TEXT NOT NULL DEFAULT '%',
    source TEXT NOT NULL DEFAULT 'fred_series',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. Official NC DEQ Brownfields Registry (5-Year Sliding-Scale Property Tax Exclusion: 90/75/50/30/10%)
CREATE TABLE IF NOT EXISTS enrichment.nc_brownfields (
    bf_number TEXT PRIMARY KEY,
    state_fips CHAR(2) NOT NULL DEFAULT '37',
    bf_name TEXT NOT NULL,
    address TEXT,
    city TEXT,
    county TEXT,
    bf_mgr TEXT,
    canonical_id UUID,
    geom geometry(Point, 4326),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_brownfields_geom ON enrichment.nc_brownfields USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_nc_brownfields_canonical
    ON enrichment.nc_brownfields (canonical_id)
    WHERE canonical_id IS NOT NULL;

-- 3. Widen ai.market_events event_type check to include all 6 investing strategies
ALTER TABLE ai.market_events DROP CONSTRAINT IF EXISTS market_events_event_type_check;
ALTER TABLE ai.market_events ADD CONSTRAINT market_events_event_type_check CHECK (
    event_type IN (
        'dark_carwash_high_vpd', 'planned_carwash_permit', 'active_carwash_listed',
        'active_carwash_long_hold', 'carwash_pad_listed', 'qsr_nnn_opportunity',
        'new_listing_below_avm', 'listing_price_drop', 'nearby_rezoning_catalyst',
        'ownership_distress_signal', 'manual_deep_dive',
        'dark_self_serve_target', 'self_storage_independent_target',
        'section8_high_yield_listing', 'tax_credit_stacked_listing',
        'path_of_growth_stip_land'
    )
);

GRANT SELECT ON enrichment.macro_financing_rates, enrichment.nc_brownfields TO pzil_app;
GRANT ALL ON enrichment.macro_financing_rates, enrichment.nc_brownfields TO pzil_etl;
