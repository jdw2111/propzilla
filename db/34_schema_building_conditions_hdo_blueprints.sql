-- Schema 34: CAMA Building Conditions, Local Historic Districts (HDO), Community Floodplain & New-Build Blueprints

CREATE TABLE IF NOT EXISTS enrichment.parcel_building_conditions (
    canonical_id            UUID PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL DEFAULT '37',
    county_fips             CHAR(3) NOT NULL,
    parcel_id               TEXT NOT NULL,
    building_count          SMALLINT NOT NULL DEFAULT 1,
    finished_sqft           INTEGER,
    total_sqft              INTEGER,
    base_area_sqft          INTEGER,
    garage_sqft             INTEGER,
    carport_sqft            INTEGER,
    bedrooms                SMALLINT,
    full_baths              SMALLINT,
    half_baths              SMALLINT,
    story_height            TEXT,
    building_type           TEXT,
    building_category       TEXT,
    exterior_wall           TEXT,
    interior_wall           TEXT,
    roof_cover              TEXT,
    foundation_type         TEXT,
    frame_type              TEXT,
    heat_type               TEXT,
    heat_fuel               TEXT,
    ac_type                 TEXT,
    grade                   TEXT,
    year_built              SMALLINT,
    effective_year_built    SMALLINT,
    fireplaces              SMALLINT,
    residential_units       SMALLINT,
    commercial_units        SMALLINT,
    asbestos_era_risk       TEXT CHECK (asbestos_era_risk IN ('high', 'moderate', 'low')),
    lead_paint_era_flag     BOOLEAN NOT NULL DEFAULT FALSE,
    crawlspace_flag         BOOLEAN NOT NULL DEFAULT FALSE,
    condition_summary       TEXT,
    source_id               TEXT NOT NULL DEFAULT 'meckgis_cama_buildings',
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_pbc_state_county
    ON enrichment.parcel_building_conditions (state_fips, county_fips);
CREATE INDEX IF NOT EXISTS idx_pbc_parcel
    ON enrichment.parcel_building_conditions (county_fips, parcel_id);

CREATE TABLE IF NOT EXISTS enrichment.local_historic_districts (
    district_uid            TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL DEFAULT '37',
    county_fips             CHAR(3),
    municipality            TEXT NOT NULL,
    district_name           TEXT NOT NULL,
    overlay_code            TEXT NOT NULL DEFAULT 'HDO',
    demo_delay_days         SMALLINT NOT NULL DEFAULT 365,
    coa_required            BOOLEAN NOT NULL DEFAULT TRUE,
    design_standards_url    TEXT,
    agendas_url             TEXT,
    source_id               TEXT NOT NULL,
    geom                    GEOMETRY(MultiPolygon, 4326),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_lhd_geom
    ON enrichment.local_historic_districts USING GIST (geom) WHERE geom IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.local_historic_parcels (
    canonical_id            UUID PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL DEFAULT '37',
    county_fips             CHAR(3),
    municipality            TEXT,
    district_name           TEXT NOT NULL,
    overlay_code            TEXT NOT NULL DEFAULT 'HDO',
    zoning_raw_code         TEXT,
    is_surveyed_contributing BOOLEAN NOT NULL DEFAULT FALSE,
    is_local_landmark       BOOLEAN NOT NULL DEFAULT FALSE,
    survey_code             TEXT,
    survey_height_ft        NUMERIC(6, 1),
    demo_stay_risk          TEXT NOT NULL DEFAULT 'hdo_design_review'
                            CHECK (demo_stay_risk IN ('local_landmark', '365d_contributing_stay', 'hdo_design_review')),
    demo_delay_days         SMALLINT NOT NULL DEFAULT 365,
    design_standards_url    TEXT,
    agendas_url             TEXT,
    guidance_summary        TEXT,
    source_id               TEXT NOT NULL,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_lhp_state_district
    ON enrichment.local_historic_parcels (state_fips, district_name);

CREATE TABLE IF NOT EXISTS enrichment.community_floodplain_flags (
    canonical_id            UUID PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL DEFAULT '37',
    county_fips             CHAR(3) NOT NULL DEFAULT '119',
    in_community_floodplain BOOLEAN NOT NULL DEFAULT FALSE,
    in_community_floodway   BOOLEAN NOT NULL DEFAULT FALSE,
    zone_label              TEXT,
    source_id               TEXT NOT NULL DEFAULT 'meckgis_community_floodplain',
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS enrichment.new_build_blueprints (
    permit_uid              TEXT PRIMARY KEY,
    canonical_id            UUID,
    state_fips              CHAR(2) NOT NULL DEFAULT '37',
    county_fips             CHAR(3) NOT NULL DEFAULT '119',
    parcel_id               TEXT,
    address                 TEXT,
    zip5                    CHAR(5),
    permit_number           TEXT NOT NULL,
    parent_record_number    TEXT,
    project_number          TEXT,
    project_name            TEXT,
    work_category           TEXT NOT NULL CHECK (work_category IN ('new_build', 'demolition', 'addition', 'major_alteration')),
    permit_type             TEXT,
    type_of_work            TEXT,
    permit_status           TEXT,
    issue_date              DATE,
    completion_date         DATE,
    heated_sqft             INTEGER,
    unheated_sqft           INTEGER,
    total_sqft              INTEGER,
    declared_cost_usd       NUMERIC(14, 2),
    cost_per_sqft           NUMERIC(10, 2),
    units                   INTEGER,
    zoning_code             TEXT,
    construction_type       TEXT,
    description_of_work     TEXT,
    owner_name              TEXT,
    accela_lookup_url       TEXT,
    latitude                DOUBLE PRECISION,
    longitude               DOUBLE PRECISION,
    geom                    GEOMETRY(Point, 4326),
    source_id               TEXT NOT NULL DEFAULT 'meckgis_accela_permits',
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nbb_geom
    ON enrichment.new_build_blueprints USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nbb_canonical
    ON enrichment.new_build_blueprints (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nbb_cat_date
    ON enrichment.new_build_blueprints (state_fips, work_category, issue_date DESC NULLS LAST);

GRANT SELECT ON
    enrichment.parcel_building_conditions,
    enrichment.local_historic_districts,
    enrichment.local_historic_parcels,
    enrichment.community_floodplain_flags,
    enrichment.new_build_blueprints
TO pzil_app;

GRANT ALL PRIVILEGES ON
    enrichment.parcel_building_conditions,
    enrichment.local_historic_districts,
    enrichment.local_historic_parcels,
    enrichment.community_floodplain_flags,
    enrichment.new_build_blueprints
TO pzil_etl;
