-- =============================================================================
-- Schema 26: Granular Government Ownership Classification
-- Identifies Federal, State, County, Municipal, Public School, Special District,
-- and Tribal parcels + agency sub-categories across all NC parcels.
-- =============================================================================

ALTER TABLE core.parcels
    ADD COLUMN IF NOT EXISTS gov_level TEXT,
    ADD COLUMN IF NOT EXISTS gov_agency_type TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'parcels_gov_level_check'
    ) THEN
        ALTER TABLE core.parcels
            ADD CONSTRAINT parcels_gov_level_check CHECK (
                gov_level IS NULL OR gov_level IN (
                    'federal',
                    'state',
                    'county',
                    'municipal',
                    'school_district',
                    'special_district',
                    'tribal'
                )
            );
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_parcels_37_gov_level
    ON core.parcels_37 (gov_level, county_fips)
    WHERE gov_level IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.gov_ownership_summary (
    state_fips        CHAR(2) NOT NULL,
    county_fips       CHAR(3) NOT NULL,   -- '000' = statewide rollup
    gov_level         TEXT NOT NULL,
    gov_agency_type   TEXT NOT NULL,
    parcel_count      INTEGER NOT NULL DEFAULT 0,
    total_acres       NUMERIC(14, 2),
    total_assessed    NUMERIC(16, 2),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (state_fips, county_fips, gov_level, gov_agency_type)
);

GRANT SELECT ON enrichment.gov_ownership_summary TO pzil_app;
GRANT ALL ON enrichment.gov_ownership_summary TO pzil_etl;
