-- Schema 38: Statewide NC Alternative Micro-Location Alpha ($0 Public Data)
-- Sources:
--   1. HIFLD Fire Stations (1,947 NC stations) — ISO insurance distance underwriting (<5mi vs >5mi rural surcharge)
--   2. HIFLD Hospitals (157 NC hospitals) — healthcare anchor proximity & bed capacity
--   3. Charlotte CATS Transit (LYNX Blue Line 26 stations, Gold Line 17 stops, 2,812 Bus Stops w/ daily boardings)
--   4. EPA Envirofacts Toxic Release Inventory (TRI — 2,528 NC industrial chemical facilities)
--   5. Charlotte 311 Neighborhood Blight & Nuisance Signals (illegal dumping, encampments, abandoned vehicles,
--      overgrown lots, trash/nuisance requests aggregated into fast spatial cells + recent points)

CREATE TABLE IF NOT EXISTS enrichment.nc_emergency_medical (
    facility_uid                TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    facility_type               TEXT NOT NULL,      -- fire_station, hospital
    facility_name               TEXT NOT NULL,
    subtype                     TEXT,               -- GENERAL ACUTE CARE, PSYCHIATRIC, FIRE, etc.
    address                     TEXT,
    city                        TEXT,
    county_name                 TEXT,
    zip5                        CHAR(5),
    beds_or_pop                 INTEGER,
    status                      TEXT,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_emerg_geom
    ON enrichment.nc_emergency_medical USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_emerg_type
    ON enrichment.nc_emergency_medical (facility_type);

CREATE TABLE IF NOT EXISTS enrichment.nc_transit_stops (
    stop_uid                    TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    mode                        TEXT NOT NULL,      -- light_rail, streetcar, bus
    stop_name                   TEXT NOT NULL,
    line_or_routes              TEXT,
    avg_daily_boardings         NUMERIC(10, 2),
    has_shelter                 BOOLEAN NOT NULL DEFAULT FALSE,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_transit_geom
    ON enrichment.nc_transit_stops USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_transit_mode
    ON enrichment.nc_transit_stops (mode);

CREATE TABLE IF NOT EXISTS enrichment.nc_epa_tri_facilities (
    tri_facility_id             TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    facility_name               TEXT NOT NULL,
    parent_company              TEXT,
    street_address              TEXT,
    city                        TEXT,
    county_name                 TEXT,
    zip5                        CHAR(5),
    is_closed                   BOOLEAN NOT NULL DEFAULT FALSE,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_tri_geom
    ON enrichment.nc_epa_tri_facilities USING GIST (geom) WHERE geom IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.nc_311_blight_signals (
    request_uid                 TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    city_source                 TEXT NOT NULL DEFAULT 'charlotte',
    signal_category             TEXT NOT NULL,      -- illegal_dumping, encampment_homeless, abandoned_vehicle, overgrown_blight, nuisance_noise, infrastructure
    request_type                TEXT,
    department                  TEXT,
    received_date               DATE,
    full_address                TEXT,
    zip5                        CHAR(5),
    neighborhood_area           TEXT,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_311_geom
    ON enrichment.nc_311_blight_signals USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_311_cat_dt
    ON enrichment.nc_311_blight_signals (signal_category, received_date DESC NULLS LAST);

GRANT SELECT ON
    enrichment.nc_emergency_medical,
    enrichment.nc_transit_stops,
    enrichment.nc_epa_tri_facilities,
    enrichment.nc_311_blight_signals
TO pzil_app;

GRANT ALL PRIVILEGES ON
    enrichment.nc_emergency_medical,
    enrichment.nc_transit_stops,
    enrichment.nc_epa_tri_facilities,
    enrichment.nc_311_blight_signals
TO pzil_etl;
