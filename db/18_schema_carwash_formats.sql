-- =============================================================================
-- pzil — Schema 18: Car Wash Format Taxonomy & Format-Aware Competition
-- =============================================================================
-- Distinguishes Express/Conveyor Tunnels from Self-Serve bays, Touch-Free IBAs,
-- Gas Station / C-Store washes, Full-Service/Hand washes, and Mobile Detailers
-- so trade-area competition & AI underwriting compare apples-to-apples formats.
-- =============================================================================

ALTER TABLE enrichment.car_washes
    ADD COLUMN IF NOT EXISTS wash_format TEXT NOT NULL DEFAULT 'unknown'
        CHECK (wash_format IN (
            'express_tunnel',
            'touch_free_iba',
            'self_serve',
            'gas_station_wash',
            'full_service_hand',
            'mobile_detail',
            'unknown'
        )),
    ADD COLUMN IF NOT EXISTS is_touch_free BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS has_fuel_ust BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS format_confidence NUMERIC(4, 3),
    ADD COLUMN IF NOT EXISTS format_evidence TEXT;

CREATE INDEX IF NOT EXISTS idx_car_washes_format
    ON enrichment.car_washes (state_fips, wash_format, lifecycle_status);

CREATE INDEX IF NOT EXISTS idx_car_washes_touch_free
    ON enrichment.car_washes (state_fips, is_touch_free)
    WHERE is_touch_free IS TRUE;

-- Update parcel_intel view/columns if helpful (keep view clean; car_washes joined directly)
GRANT SELECT ON enrichment.car_washes TO pzil_app;
GRANT ALL ON enrichment.car_washes TO pzil_etl;
