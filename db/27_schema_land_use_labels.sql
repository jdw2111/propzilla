-- =============================================================================
-- Schema 27: Unified Parcel Land-Use Shading & On-Map Parcel Labels
-- Populates `use_category`, `map_label`, and `map_label_type` directly on
-- `core.parcels` so `/api/parcels/geojson` shades every polygon and renders
-- crisp on-map labels (QSRs, Schools, Gov Buildings, Retail, Banks, Medical,
-- Car Washes, Self-Storage, Parks, Churches) with zero runtime joins.
-- =============================================================================

ALTER TABLE core.parcels
    ADD COLUMN IF NOT EXISTS use_category TEXT,
    ADD COLUMN IF NOT EXISTS map_label TEXT,
    ADD COLUMN IF NOT EXISTS map_label_type TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'parcels_use_category_check'
    ) THEN
        ALTER TABLE core.parcels
            ADD CONSTRAINT parcels_use_category_check CHECK (
                use_category IS NULL OR use_category IN (
                    'residential',
                    'multifamily',
                    'commercial',
                    'industrial',
                    'government',
                    'school_civic',
                    'agricultural',
                    'vacant',
                    'other'
                )
            ) NOT VALID;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_parcels_37_use_category
    ON core.parcels_37 (use_category, county_fips)
    WHERE use_category IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_parcels_37_map_label_type
    ON core.parcels_37 (map_label_type, county_fips)
    WHERE map_label IS NOT NULL;
