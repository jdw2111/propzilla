-- Schema 36: Statewide NC Power, Grid & Electrification Intelligence ($0 Public Data)
-- Sources:
--   1. HIFLD / Esri Living Atlas Electric Retail Service Territories + EIA Form 861 (2025 Rates & Reliability SAIDI/SAIFI)
--   2. HIFLD U.S. Electric Power Transmission Lines (69kV-500kV NC corridors & easement risk)
--   3. EIA Form 860M Monthly Electric Generator Inventory (Operating, Planned & Retired Solar/BESS/Gas/Nuclear/Hydro)
--   4. USDOT BTS / NREL AFDC Alternative Fueling Stations (NC Public EV DC Fast & Level 2 Chargers + NEVI)
--   5. HIFLD Natural Gas Interstate & Intrastate Pipelines (NC transmission gas availability & ROW risk)

CREATE TABLE IF NOT EXISTS enrichment.nc_electric_utilities (
    utility_uid                 TEXT PRIMARY KEY,
    eia_utility_id              INTEGER,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    utility_name                TEXT NOT NULL,
    ownership_type              TEXT,               -- Investor Owned, Cooperative, Municipal, Political Subdivision
    holding_co                  TEXT,
    control_area                TEXT,
    regulated                   TEXT,
    website                     TEXT,
    rate_year                   SMALLINT,
    res_rate_cents_kwh          NUMERIC(7, 3),
    com_rate_cents_kwh          NUMERIC(7, 3),
    ind_rate_cents_kwh          NUMERIC(7, 3),
    res_customers               INTEGER,
    com_customers               INTEGER,
    ind_customers               INTEGER,
    res_sales_mwh               NUMERIC(14, 2),
    com_sales_mwh               NUMERIC(14, 2),
    ind_sales_mwh               NUMERIC(14, 2),
    reliability_year            SMALLINT,
    saidi_all_min               NUMERIC(10, 2),     -- IEEE All Events (incl. Major Event Days) minutes/yr
    saifi_all_cnt               NUMERIC(8, 3),      -- IEEE All Events interruptions/yr
    saidi_no_med_min            NUMERIC(10, 2),     -- IEEE Excluding Major Event Days minutes/yr
    saifi_no_med_cnt            NUMERIC(8, 3),
    caidi_no_med_min            NUMERIC(10, 2),
    highest_dist_kv             NUMERIC(8, 2),
    geom                        GEOMETRY(MultiPolygon, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_elec_util_geom
    ON enrichment.nc_electric_utilities USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_elec_util_eia
    ON enrichment.nc_electric_utilities (eia_utility_id);

CREATE TABLE IF NOT EXISTS enrichment.nc_transmission_lines (
    line_uid                    TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    owner                       TEXT,
    line_type                   TEXT,               -- OVERHEAD / UNDERGROUND
    status                      TEXT,
    voltage_kv                  NUMERIC(8, 1),
    volt_class                  TEXT,
    sub_1                       TEXT,
    sub_2                       TEXT,
    geom                        GEOMETRY(MultiLineString, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_tx_lines_geom
    ON enrichment.nc_transmission_lines USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_tx_lines_kv
    ON enrichment.nc_transmission_lines (voltage_kv DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS enrichment.nc_power_generators (
    gen_uid                     TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    plant_id                    INTEGER NOT NULL,
    generator_id                TEXT NOT NULL,
    plant_name                  TEXT NOT NULL,
    entity_name                 TEXT,
    county_name                 TEXT,
    balancing_authority         TEXT,
    sector                      TEXT,
    lifecycle_stage             TEXT NOT NULL,      -- operating, planned, retired
    status_code                 TEXT,
    technology                  TEXT,
    energy_source               TEXT,
    prime_mover                 TEXT,
    nameplate_mw                NUMERIC(10, 2),
    summer_mw                   NUMERIC(10, 2),
    energy_capacity_mwh         NUMERIC(12, 2),     -- Battery storage MWh
    operating_year              SMALLINT,
    planned_op_year             SMALLINT,
    planned_retire_year         SMALLINT,
    retired_year                SMALLINT,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_power_gen_geom
    ON enrichment.nc_power_generators USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_power_gen_stage
    ON enrichment.nc_power_generators (lifecycle_stage, nameplate_mw DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS enrichment.nc_ev_charging_stations (
    station_uid                 TEXT PRIMARY KEY,
    afdc_id                     INTEGER,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    station_name                TEXT NOT NULL,
    street_address              TEXT,
    city                        TEXT,
    zip5                        CHAR(5),
    access_code                 TEXT,
    status_code                 TEXT,
    ev_network                  TEXT,
    dc_fast_count               INTEGER NOT NULL DEFAULT 0,
    level2_count                INTEGER NOT NULL DEFAULT 0,
    level1_count                INTEGER NOT NULL DEFAULT 0,
    connector_types             TEXT,
    funding_sources             TEXT,
    open_date                   DATE,
    latitude                    DOUBLE PRECISION,
    longitude                   DOUBLE PRECISION,
    geom                        GEOMETRY(Point, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_ev_geom
    ON enrichment.nc_ev_charging_stations USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_ev_dcfc
    ON enrichment.nc_ev_charging_stations (dc_fast_count DESC) WHERE dc_fast_count > 0;

CREATE TABLE IF NOT EXISTS enrichment.nc_natgas_pipelines (
    pipeline_uid                TEXT PRIMARY KEY,
    state_fips                  CHAR(2) NOT NULL DEFAULT '37',
    operator                    TEXT,
    pipe_type                   TEXT,               -- Interstate / Intrastate
    status                      TEXT,
    geom                        GEOMETRY(MultiLineString, 4326),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_natgas_geom
    ON enrichment.nc_natgas_pipelines USING GIST (geom) WHERE geom IS NOT NULL;

GRANT SELECT ON
    enrichment.nc_electric_utilities,
    enrichment.nc_transmission_lines,
    enrichment.nc_power_generators,
    enrichment.nc_ev_charging_stations,
    enrichment.nc_natgas_pipelines
TO pzil_app;

GRANT ALL PRIVILEGES ON
    enrichment.nc_electric_utilities,
    enrichment.nc_transmission_lines,
    enrichment.nc_power_generators,
    enrichment.nc_ev_charging_stations,
    enrichment.nc_natgas_pipelines
TO pzil_etl;
