-- Schema 35: Statewide NC Internet Access, ISP Providers, Max Speeds & Funded Fiber Buildouts (FCC BDC v8 + NC DIT)

CREATE TABLE IF NOT EXISTS enrichment.nc_broadband_hex8 (
    hex_id                   TEXT PRIMARY KEY,
    state_fips               CHAR(2) NOT NULL DEFAULT '37',
    county                   TEXT,
    total_bsl                INTEGER NOT NULL DEFAULT 0,
    served_bsl               INTEGER NOT NULL DEFAULT 0,
    pct_served               NUMERIC(6, 2) NOT NULL DEFAULT 0,
    unserved_bsl             INTEGER NOT NULL DEFAULT 0,
    pct_unserved             NUMERIC(6, 2) NOT NULL DEFAULT 0,
    underserved_bsl          INTEGER NOT NULL DEFAULT 0,
    pct_underserved          NUMERIC(6, 2) NOT NULL DEFAULT 0,
    fiber_bsl                INTEGER NOT NULL DEFAULT 0,
    pct_fiber                NUMERIC(6, 2) NOT NULL DEFAULT 0,
    cable_bsl                INTEGER NOT NULL DEFAULT 0,
    pct_cable                NUMERIC(6, 2) NOT NULL DEFAULT 0,
    dsl_bsl                  INTEGER NOT NULL DEFAULT 0,
    pct_dsl                  NUMERIC(6, 2) NOT NULL DEFAULT 0,
    lfw_bsl                  INTEGER NOT NULL DEFAULT 0,
    pct_lfw                  NUMERIC(6, 2) NOT NULL DEFAULT 0,
    lbrfw_bsl                INTEGER NOT NULL DEFAULT 0,
    pct_lbrfw                NUMERIC(6, 2) NOT NULL DEFAULT 0,
    fcc_version              TEXT NOT NULL DEFAULT 'v8',
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS enrichment.nc_broadband_hex_providers (
    hex_id                   TEXT NOT NULL,
    provider                 TEXT NOT NULL,
    tech_family              TEXT NOT NULL,
    provider_id              INTEGER,
    tech_code                SMALLINT,
    county                   TEXT,
    total_bsl                INTEGER NOT NULL DEFAULT 0,
    served_loc               INTEGER NOT NULL DEFAULT 0,
    pct_served               NUMERIC(6, 2) NOT NULL DEFAULT 0,
    est_max_down_mbps        INTEGER NOT NULL DEFAULT 100,
    est_max_up_mbps          INTEGER NOT NULL DEFAULT 20,
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (hex_id, provider, tech_family)
);

CREATE INDEX IF NOT EXISTS idx_nc_bb_prov_hex
    ON enrichment.nc_broadband_hex_providers (hex_id, est_max_down_mbps DESC);

CREATE TABLE IF NOT EXISTS enrichment.nc_broadband_hex6_map (
    hex_id                   TEXT PRIMARY KEY,
    state_fips               CHAR(2) NOT NULL DEFAULT '37',
    county                   TEXT,
    total_bsl                INTEGER NOT NULL DEFAULT 0,
    pct_served               NUMERIC(6, 2) NOT NULL DEFAULT 0,
    pct_unserved             NUMERIC(6, 2) NOT NULL DEFAULT 0,
    pct_fiber                NUMERIC(6, 2) NOT NULL DEFAULT 0,
    pct_cable                NUMERIC(6, 2) NOT NULL DEFAULT 0,
    pct_lfw                  NUMERIC(6, 2) NOT NULL DEFAULT 0,
    geom                     GEOMETRY(MultiPolygon, 4326),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_bb_hex6_geom
    ON enrichment.nc_broadband_hex6_map USING GIST (geom) WHERE geom IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.nc_broadband_grant_projects (
    project_uid              TEXT PRIMARY KEY,
    state_fips               CHAR(2) NOT NULL DEFAULT '37',
    county                   TEXT,
    provider_name            TEXT,
    marketing_name           TEXT,
    program                  TEXT,
    grant_status             TEXT,
    project_status           TEXT,
    completion_date_text     TEXT,
    technology               TEXT,
    avg_download_mbps        INTEGER,
    avg_upload_mbps          INTEGER,
    proposed_households      INTEGER,
    proposed_businesses      INTEGER,
    ncdit_grant_amount       NUMERIC(14, 2),
    geom                     GEOMETRY(MultiPolygon, 4326),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_bb_grant_geom
    ON enrichment.nc_broadband_grant_projects USING GIST (geom) WHERE geom IS NOT NULL;

GRANT SELECT ON
    enrichment.nc_broadband_hex8,
    enrichment.nc_broadband_hex_providers,
    enrichment.nc_broadband_hex6_map,
    enrichment.nc_broadband_grant_projects
TO pzil_app;

GRANT ALL PRIVILEGES ON
    enrichment.nc_broadband_hex8,
    enrichment.nc_broadband_hex_providers,
    enrichment.nc_broadband_hex6_map,
    enrichment.nc_broadband_grant_projects
TO pzil_etl;
