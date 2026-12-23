-- Schema 13: Political Party / Election Results, County Overlay Geometries & Map Performance Indexes
-- 100% $0 official public data (NCSBE 2024 General Election + Census Tract-dissolved County Polygons)

ALTER TABLE enrichment.county_intel
    ADD COLUMN IF NOT EXISTS geom GEOMETRY(MultiPolygon, 4326),
    ADD COLUMN IF NOT EXISTS election_year SMALLINT,
    ADD COLUMN IF NOT EXISTS pres_dem_votes INTEGER,
    ADD COLUMN IF NOT EXISTS pres_rep_votes INTEGER,
    ADD COLUMN IF NOT EXISTS pres_other_votes INTEGER,
    ADD COLUMN IF NOT EXISTS pres_total_votes INTEGER,
    ADD COLUMN IF NOT EXISTS pres_dem_pct NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS pres_rep_pct NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS pres_margin_r_minus_d NUMERIC(6,2),
    ADD COLUMN IF NOT EXISTS pres_winning_party VARCHAR(4),
    ADD COLUMN IF NOT EXISTS gov_dem_pct NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS gov_rep_pct NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS gov_margin_r_minus_d NUMERIC(6,2),
    ADD COLUMN IF NOT EXISTS reg_total_voters INTEGER,
    ADD COLUMN IF NOT EXISTS reg_dem_pct NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS reg_rep_pct NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS reg_unaffiliated_pct NUMERIC(5,2),
    ADD COLUMN IF NOT EXISTS politics_source TEXT;

CREATE INDEX IF NOT EXISTS idx_county_intel_geom
    ON enrichment.county_intel USING GIST (geom)
    WHERE geom IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_parcels_37_recent_sales
    ON core.parcels_37 (last_sale_date DESC NULLS LAST)
    WHERE last_sale_price IS NOT NULL AND last_sale_price > 0;

CREATE INDEX IF NOT EXISTS idx_permits_state_county_unmatched
    ON core.permits (state_fips, county_fips)
    WHERE canonical_id IS NULL;

CREATE INDEX IF NOT EXISTS idx_transfer_members_state_county_pid
    ON core.parcel_transfer_members (state_fips, county_fips, parcel_id);

-- Grant read permissions to pzil_app role
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pzil_app') THEN
        GRANT SELECT ON enrichment.county_intel TO pzil_app;
    END IF;
END $$;
