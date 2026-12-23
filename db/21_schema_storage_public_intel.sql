-- =============================================================================
-- Propzilla (pzil) — Schema 21: Optional Public Sector SEC Intelligence Bridge
--                   & NC Self-Storage Facility Registry (NRSF/Capita)
-- =============================================================================

-- 1. Distilled Public Company Sector Benchmarks & Excerpts synced read-only from an optional SEC EDGAR warehouse
CREATE TABLE IF NOT EXISTS enrichment.public_sector_intel (
    ticker TEXT PRIMARY KEY,
    company_name TEXT NOT NULL,
    re_sector TEXT NOT NULL CHECK (re_sector IN (
        'car_wash_operator',
        'car_wash_net_lease_reit',
        'self_storage_reit',
        'sfr_landlord_reit',
        'multifamily_reit'
    )),
    filings_10k_count INTEGER NOT NULL DEFAULT 0,
    filings_10q_count INTEGER NOT NULL DEFAULT 0,
    transcripts_count INTEGER NOT NULL DEFAULT 0,
    earliest_filing_date DATE,
    latest_filing_date DATE,
    latest_transcript_date DATE,
    latest_tone_score NUMERIC(6, 2),
    guidance_raised_flag BOOLEAN NOT NULL DEFAULT FALSE,
    key_quotes_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    sector_metrics_json JSONB NOT NULL DEFAULT '{}'::jsonb,   -- extracted trend nuggets (same-store, occupancy, cap rate, supply, NC mentions)
    recent_filings_json JSONB NOT NULL DEFAULT '[]'::jsonb,   -- last 10 years summary list (form, date, accession, source_url, excerpt)
    recent_transcripts_json JSONB NOT NULL DEFAULT '[]'::jsonb, -- last 8 quarters (FY/FQ, date, tone, quotes, prepared excerpt)
    synced_from TEXT NOT NULL DEFAULT 'sec_warehouse_read_only',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_public_sector_re_sector
    ON enrichment.public_sector_intel (re_sector);

-- 2. NC Self-Storage Asset Registry (Active, Dark/Closed, Future Planned + NRSF/Capita)
CREATE TABLE IF NOT EXISTS enrichment.self_storage_facilities (
    storage_uid TEXT PRIMARY KEY,
    state_fips CHAR(2) NOT NULL,
    county_fips CHAR(3),
    canonical_id UUID,
    lifecycle_status TEXT NOT NULL DEFAULT 'active'
        CHECK (lifecycle_status IN ('active', 'non_operating', 'future_planned')),
    storage_format TEXT NOT NULL DEFAULT 'unknown'
        CHECK (storage_format IN (
            'climate_controlled_multistory',
            'drive_up_single_story',
            'rv_boat_outdoor',
            'mixed_facility',
            'unknown'
        )),
    name TEXT NOT NULL,
    brand_name TEXT,
    canonical_brand TEXT NOT NULL DEFAULT 'Independent / Local',
    address TEXT,
    city TEXT,
    zip5 CHAR(5),
    phone TEXT,
    website TEXT,
    building_sqft NUMERIC(12, 1),
    est_nrsf NUMERIC(12, 1),                -- Estimated Net Rentable Sq Ft
    lot_acres NUMERIC(10, 4),
    opened_year SMALLINT,
    vintage_cohort TEXT NOT NULL DEFAULT 'unknown',
    permit_number TEXT,
    permit_date DATE,
    permit_valuation NUMERIC(14, 2),
    sources TEXT[] NOT NULL DEFAULT '{}',
    geom geometry(Point, 4326),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_self_storage_geom
    ON enrichment.self_storage_facilities USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_self_storage_state_status
    ON enrichment.self_storage_facilities (state_fips, lifecycle_status, storage_format);
CREATE INDEX IF NOT EXISTS idx_self_storage_canonical
    ON enrichment.self_storage_facilities (canonical_id)
    WHERE canonical_id IS NOT NULL;

GRANT SELECT ON enrichment.public_sector_intel, enrichment.self_storage_facilities TO pzil_app;
GRANT ALL ON enrichment.public_sector_intel, enrichment.self_storage_facilities TO pzil_etl;
