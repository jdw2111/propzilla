-- =============================================================================
-- pzil — Schema 19: Car Wash Opening Dates, Vintage Cohorts & Market Dynamics
-- =============================================================================
-- Tracks when each car wash opened for business (via permits, assessor year_built,
-- operator deeds, SBA loans, and ESRI Wayback historical satellite imagery 2014-2026)
-- to power entry-wave analysis, rival age profiles, and local brand market shares.
-- =============================================================================

ALTER TABLE enrichment.car_washes
    ADD COLUMN IF NOT EXISTS opened_year SMALLINT,
    ADD COLUMN IF NOT EXISTS opened_date DATE,
    ADD COLUMN IF NOT EXISTS opened_is_pre_2014 BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS opened_source TEXT,
    ADD COLUMN IF NOT EXISTS opened_confidence NUMERIC(4, 3),
    ADD COLUMN IF NOT EXISTS opened_evidence TEXT,
    ADD COLUMN IF NOT EXISTS vintage_cohort TEXT NOT NULL DEFAULT 'unknown'
        CHECK (vintage_cohort IN (
            'planned',
            'new_wave_2022_plus',
            'boom_2017_2021',
            'modern_2010_2016',
            'established_pre_2014',
            'legacy_pre_2010',
            'unknown'
        ));

CREATE INDEX IF NOT EXISTS idx_car_washes_opened_year
    ON enrichment.car_washes (state_fips, opened_year)
    WHERE opened_year IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_car_washes_vintage
    ON enrichment.car_washes (state_fips, vintage_cohort, wash_format);

GRANT SELECT ON enrichment.car_washes TO pzil_app;
GRANT ALL ON enrichment.car_washes TO pzil_etl;
