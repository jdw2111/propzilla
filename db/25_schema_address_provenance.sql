-- =============================================================================
-- Schema 25: Authoritative Parcel Address Provenance (NC NG911 AddressNC + Roads)
-- Tracks exact provenance for every parcel's situs_address so users always know
-- whether an address came from County Assessor, Official NC NG911 AddressNC,
-- Permits/Listings/POIs, or NG911 Road Frontage (for unaddressed vacant lots).
-- =============================================================================

ALTER TABLE core.parcels
    ADD COLUMN IF NOT EXISTS address_source TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'parcels_address_source_check'
    ) THEN
        ALTER TABLE core.parcels
            ADD CONSTRAINT parcels_address_source_check CHECK (
                address_source IS NULL OR address_source IN (
                    'county_assessor',
                    'addressnc_e911',
                    'permit_listing_poi',
                    'ng911_road_frontage',
                    'nearest_parcel_fallback'
                )
            );
    END IF;
END $$;

CREATE SCHEMA IF NOT EXISTS staging;
GRANT USAGE, CREATE ON SCHEMA staging TO pzil_etl;
GRANT SELECT ON ALL TABLES IN SCHEMA staging TO pzil_app;
