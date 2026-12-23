-- Schema 39: NC Retail Tenant Quality Index & Commercial Rent Correlation Engine ($0 Derived from 609K NC Occupants)
-- Classifies NC retail tenants into 4 institutional tiers (Affluent Anchor, Emerging/Gentrifying,
-- Value/Service Strip, Subprime/Distress), rolls up to Tract & ZIP scores (0..100, A+..D),
-- correlates empirically against live NC commercial NNN lease rates ($/SF/yr), and powers instant
-- 1-mile / 2-mile parcel-level retail quality underwriting on all 5.7M NC parcels.

CREATE TABLE IF NOT EXISTS enrichment.nc_retail_quality_pois (
    poi_uid                     TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    canonical_id                TEXT,
    county_fips                 CHAR(3),
    zip5                        CHAR(5),
    tract_geoid                 TEXT,
    tenant_name                 TEXT NOT NULL,
    tier                        TEXT NOT NULL,      -- affluent_anchor, emerging_gentrifying, service_strip, subprime_distress
    category                    TEXT NOT NULL,      -- pawn_gold, payday_subprime, vape_smoke, bail_bonds, cell_prepaid_repair, rent_to_own, dollar_discount, laundromat, beauty_supply, nail_salon, craft_coffee_brew, boutique_fitness, upscale_grocer, upscale_dining, luxury_retail
    quality_weight              NUMERIC(5, 2) NOT NULL,
    latitude                    DOUBLE PRECISION NOT NULL,
    longitude                   DOUBLE PRECISION NOT NULL,
    geom                        GEOMETRY(Point, 4326) NOT NULL,
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_rq_pois_geom
    ON enrichment.nc_retail_quality_pois USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_nc_rq_pois_tier
    ON enrichment.nc_retail_quality_pois (tier, category);
CREATE INDEX IF NOT EXISTS idx_nc_rq_pois_tract
    ON enrichment.nc_retail_quality_pois (tract_geoid) WHERE tract_geoid IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_rq_pois_zip
    ON enrichment.nc_retail_quality_pois (zip5) WHERE zip5 IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.nc_tract_retail_quality (
    tract_geoid                 TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    county_fips                 CHAR(3),
    tract_name                  TEXT,
    total_classified_pois       INTEGER NOT NULL DEFAULT 0,
    affluent_cnt                INTEGER NOT NULL DEFAULT 0,
    emerging_cnt                INTEGER NOT NULL DEFAULT 0,
    service_strip_cnt           INTEGER NOT NULL DEFAULT 0,
    subprime_distress_cnt       INTEGER NOT NULL DEFAULT 0,
    pawn_cnt                    INTEGER NOT NULL DEFAULT 0,
    payday_cnt                  INTEGER NOT NULL DEFAULT 0,
    vape_smoke_cnt              INTEGER NOT NULL DEFAULT 0,
    cell_prepaid_cnt            INTEGER NOT NULL DEFAULT 0,
    dollar_cnt                  INTEGER NOT NULL DEFAULT 0,
    nail_salon_cnt              INTEGER NOT NULL DEFAULT 0,
    laundromat_cnt              INTEGER NOT NULL DEFAULT 0,
    retail_quality_score        NUMERIC(5, 1) NOT NULL DEFAULT 50.0,  -- 0..100 Bayesian-smoothed
    retail_grade                TEXT NOT NULL DEFAULT 'B',            -- A+, A, B, C, D
    est_retail_nnn_psf          NUMERIC(6, 2),                        -- Empirical implied NNN rent $/SF/yr
    observed_cre_lease_psf      NUMERIC(6, 2),                        -- Observed median CRE lease $/SF/yr in tract/ZIP
    geom                        GEOMETRY(MultiPolygon, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_tract_rq_geom
    ON enrichment.nc_tract_retail_quality USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_tract_rq_score
    ON enrichment.nc_tract_retail_quality (retail_quality_score DESC);

CREATE TABLE IF NOT EXISTS enrichment.nc_retail_quality_calibration (
    run_id                      BIGSERIAL PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    total_pois                  INTEGER NOT NULL,
    tracts_scored               INTEGER NOT NULL,
    cre_lease_sample_n          INTEGER NOT NULL DEFAULT 0,
    corr_cre_nnn_psf            NUMERIC(6, 4),      -- Pearson r(retail_quality_score, cre_lease_psf)
    corr_median_hh_income       NUMERIC(6, 4),      -- Pearson r(retail_quality_score, median_hh_income)
    corr_sfr_rent_mid           NUMERIC(6, 4),      -- Pearson r(retail_quality_score, sfr_rent_mid)
    tier_nnn_stats              JSONB NOT NULL DEFAULT '{}'::jsonb,
    run_at                      TIMESTAMPTZ NOT NULL DEFAULT now()
);

GRANT SELECT ON
    enrichment.nc_retail_quality_pois,
    enrichment.nc_tract_retail_quality,
    enrichment.nc_retail_quality_calibration
TO pzil_app;

GRANT ALL PRIVILEGES ON
    enrichment.nc_retail_quality_pois,
    enrichment.nc_tract_retail_quality,
    enrichment.nc_retail_quality_calibration
TO pzil_etl;

GRANT USAGE, SELECT ON SEQUENCE enrichment.nc_retail_quality_calibration_run_id_seq TO pzil_etl;
