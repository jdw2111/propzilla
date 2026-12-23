-- =============================================================================
-- Schema 29: Wave 5 NC 2–3 Year Predictive Growth, Wealth Shift & Job Pipeline
-- Extends `enrichment.planned_projects` with growth pillar, incoming wealth
-- tier, estimated jobs/residents, and delivery window; adds precomputed
-- ZIP-level 2–3 year forecast scorecard (`enrichment.zip_growth_forecast_2_3yr`).
-- =============================================================================

ALTER TABLE enrichment.planned_projects
    ADD COLUMN IF NOT EXISTS growth_pillar TEXT,
    ADD COLUMN IF NOT EXISTS wealth_tier TEXT,
    ADD COLUMN IF NOT EXISTS est_jobs_created INTEGER,
    ADD COLUMN IF NOT EXISTS est_new_residents INTEGER,
    ADD COLUMN IF NOT EXISTS est_delivery_window TEXT,
    ADD COLUMN IF NOT EXISTS zip5 CHAR(5);

CREATE INDEX IF NOT EXISTS idx_planned_projects_pillar
    ON enrichment.planned_projects (state_fips, growth_pillar)
    WHERE growth_pillar IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_planned_projects_zip5
    ON enrichment.planned_projects (zip5)
    WHERE zip5 IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.zip_growth_forecast_2_3yr (
    zip5                        CHAR(5) PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    county_fips                 CHAR(3),
    city                        TEXT,
    baseline_med_income         NUMERIC(12, 0),
    baseline_med_home_val       NUMERIC(12, 0),
    -- 1. Residential Neighborhood Pipeline (Population & Wealth Shift)
    incoming_res_projects       INTEGER NOT NULL DEFAULT 0,
    incoming_res_units          INTEGER NOT NULL DEFAULT 0,
    builder_landbank_lots       INTEGER NOT NULL DEFAULT 0,
    new_sfr_permits_24m         INTEGER NOT NULL DEFAULT 0,
    avg_new_sfr_permit_val      NUMERIC(12, 0),
    est_new_residents_2_3yr     INTEGER NOT NULL DEFAULT 0,
    incoming_wealth_tier        TEXT NOT NULL DEFAULT 'stable',
    wealth_shift_label          TEXT,
    -- 2. Commercial & Industrial Job Pipeline (Net Jobs)
    incoming_job_projects       INTEGER NOT NULL DEFAULT 0,
    incoming_job_val_usd        NUMERIC(16, 0) NOT NULL DEFAULT 0,
    est_new_jobs_2_3yr          INTEGER NOT NULL DEFAULT 0,
    warn_jobs_lost_2026         INTEGER NOT NULL DEFAULT 0,
    net_jobs_2_3yr              INTEGER NOT NULL DEFAULT 0,
    -- 3. Retail & QSR Gravity Pipeline
    incoming_retail_projects    INTEGER NOT NULL DEFAULT 0,
    incoming_retail_val_usd     NUMERIC(16, 0) NOT NULL DEFAULT 0,
    retail_expander_buys_12m    INTEGER NOT NULL DEFAULT 0,
    stip_highway_projects       INTEGER NOT NULL DEFAULT 0,
    -- 4. Composite 2–3 Year Forecast
    growth_forecast_score       SMALLINT NOT NULL DEFAULT 0,
    forecast_tier               TEXT NOT NULL DEFAULT 'STABLE',
    top_catalysts_json          JSONB NOT NULL DEFAULT '[]'::jsonb,
    centroid                    GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_zip_forecast_score
    ON enrichment.zip_growth_forecast_2_3yr (growth_forecast_score DESC);
CREATE INDEX IF NOT EXISTS idx_zip_forecast_county
    ON enrichment.zip_growth_forecast_2_3yr (county_fips, growth_forecast_score DESC);
CREATE INDEX IF NOT EXISTS idx_zip_forecast_geom
    ON enrichment.zip_growth_forecast_2_3yr USING gist (centroid) WHERE centroid IS NOT NULL;

GRANT SELECT ON enrichment.zip_growth_forecast_2_3yr TO pzil_app;
GRANT ALL ON enrichment.zip_growth_forecast_2_3yr TO pzil_etl;
