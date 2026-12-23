-- =============================================================================
-- pzil — Schema 10: Wave 2 Multi-Grain Enrichment (Macro, Econ, Debt, Climate,
--                   Infrastructure, Zillow, Distress Index, Data Centers, CMBS)
-- =============================================================================
-- Extends Schema 09 (`enrichment.{county,tract,zip,parcel}_intel`) with live $0
-- federal/public datasets + verified local R2 archive layers (zero Snowflake).

-- ---------------------------------------------------------------------------
-- 1. Extend `enrichment.county_intel` (+56 typed macro/econ/climate/infra cols)
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.county_intel
    -- Census PEP 2024 Population & Migration
    ADD COLUMN IF NOT EXISTS pep_population_2024        INT,
    ADD COLUMN IF NOT EXISTS pep_population_2020        INT,
    ADD COLUMN IF NOT EXISTS pep_pop_growth_4y_pct      NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS pep_natural_change         INT,
    ADD COLUMN IF NOT EXISTS pep_domestic_mig           INT,
    ADD COLUMN IF NOT EXISTS pep_intl_mig               INT,
    ADD COLUMN IF NOT EXISTS pep_net_mig                INT,

    -- Census Building Permits Survey (BPS 2024 + 2023 YoY)
    ADD COLUMN IF NOT EXISTS bps_sf_units_2024          INT,
    ADD COLUMN IF NOT EXISTS bps_sf_value_2024          BIGINT,
    ADD COLUMN IF NOT EXISTS bps_mf_units_2024          INT,
    ADD COLUMN IF NOT EXISTS bps_mf_value_2024          BIGINT,
    ADD COLUMN IF NOT EXISTS bps_total_units_2024       INT,
    ADD COLUMN IF NOT EXISTS bps_total_value_2024       BIGINT,
    ADD COLUMN IF NOT EXISTS bps_total_units_2023       INT,
    ADD COLUMN IF NOT EXISTS bps_yoy_unit_growth_pct    NUMERIC(8, 2),

    -- BLS QCEW 2024 Annual Employment & Wages
    ADD COLUMN IF NOT EXISTS qcew_establishments        INT,
    ADD COLUMN IF NOT EXISTS qcew_employment            INT,
    ADD COLUMN IF NOT EXISTS qcew_avg_annual_pay        INT,
    ADD COLUMN IF NOT EXISTS qcew_yoy_emp_chg_pct       NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS qcew_yoy_pay_chg_pct       NUMERIC(8, 2),

    -- IRS SOI Income (TY2022) & County-to-County Migration (2021-2022)
    ADD COLUMN IF NOT EXISTS irs_returns                INT,
    ADD COLUMN IF NOT EXISTS irs_avg_agi                NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS irs_avg_salary             NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS irs_avg_re_tax             NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS irs_avg_mortgage_int       NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS irs_inflow_returns         INT,
    ADD COLUMN IF NOT EXISTS irs_inflow_people          INT,
    ADD COLUMN IF NOT EXISTS irs_inflow_agi_k           BIGINT,
    ADD COLUMN IF NOT EXISTS irs_outflow_returns        INT,
    ADD COLUMN IF NOT EXISTS irs_outflow_people         INT,
    ADD COLUMN IF NOT EXISTS irs_outflow_agi_k          BIGINT,
    ADD COLUMN IF NOT EXISTS irs_net_mig_returns        INT,
    ADD COLUMN IF NOT EXISTS irs_net_mig_people         INT,
    ADD COLUMN IF NOT EXISTS irs_net_mig_agi_k          BIGINT,

    -- Census SAIPE (Poverty/Income) & CBP (County Business Patterns)
    ADD COLUMN IF NOT EXISTS saipe_poverty_pct_all      NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS saipe_poverty_pct_under18  NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS saipe_median_hh_income     INT,
    ADD COLUMN IF NOT EXISTS cbp_establishments         INT,
    ADD COLUMN IF NOT EXISTS cbp_employment             INT,
    ADD COLUMN IF NOT EXISTS cbp_annual_payroll_k       BIGINT,

    -- FHFA House Price Index (Annual County/State HPI)
    ADD COLUMN IF NOT EXISTS fhfa_hpi_latest            NUMERIC(10, 2),
    ADD COLUMN IF NOT EXISTS fhfa_hpi_year              SMALLINT,
    ADD COLUMN IF NOT EXISTS fhfa_hpi_1y_pct            NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS fhfa_hpi_5y_pct            NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS fhfa_hpi_10y_pct           NUMERIC(8, 2),

    -- EPA Air Quality Index (AQI 2024)
    ADD COLUMN IF NOT EXISTS aqi_median                 INT,
    ADD COLUMN IF NOT EXISTS aqi_max                    INT,
    ADD COLUMN IF NOT EXISTS aqi_p90                    INT,
    ADD COLUMN IF NOT EXISTS aqi_unhealthy_days         INT,
    ADD COLUMN IF NOT EXISTS aqi_pct_good_days          NUMERIC(6, 2),

    -- FDIC Bank Branches, FAA Airports & Data Centers
    ADD COLUMN IF NOT EXISTS fdic_county_branches       INT,
    ADD COLUMN IF NOT EXISTS fdic_unique_banks          INT,
    ADD COLUMN IF NOT EXISTS airport_count              INT,
    ADD COLUMN IF NOT EXISTS scheduled_airport_count    INT,
    ADD COLUMN IF NOT EXISTS heliport_count             INT,
    ADD COLUMN IF NOT EXISTS data_center_count          INT;

-- ---------------------------------------------------------------------------
-- 2. Extend `enrichment.tract_intel` (+16 typed ACS/Walkability/NFIP/Distress cols)
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.tract_intel
    ADD COLUMN IF NOT EXISTS acs_bachelors_plus_pct     NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS acs_broadband_pct          NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS acs_age_65plus_pct         NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS acs_median_year_built      SMALLINT,
    ADD COLUMN IF NOT EXISTS acs_long_commute_pct       NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS acs_poverty_pct            NUMERIC(6, 2),

    ADD COLUMN IF NOT EXISTS walkability_index          NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS walkability_tier           TEXT,

    ADD COLUMN IF NOT EXISTS nfip_claim_count           INT,
    ADD COLUMN IF NOT EXISTS nfip_total_paid_usd        NUMERIC(16, 2),
    ADD COLUMN IF NOT EXISTS nfip_avg_paid_usd          NUMERIC(14, 2),
    ADD COLUMN IF NOT EXISTS nfip_claims_last_5y        INT,
    ADD COLUMN IF NOT EXISTS nfip_latest_claim_year     SMALLINT,

    ADD COLUMN IF NOT EXISTS distress_score             NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS distress_percentile        NUMERIC(6, 2),
    ADD COLUMN IF NOT EXISTS distress_n_components      SMALLINT;

-- ---------------------------------------------------------------------------
-- 3. Extend `enrichment.zip_intel` (+11 typed ZBP + Zillow ZHVI/ZORI cols)
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.zip_intel
    ADD COLUMN IF NOT EXISTS zbp_establishments         INT,
    ADD COLUMN IF NOT EXISTS zbp_employment             INT,
    ADD COLUMN IF NOT EXISTS zbp_annual_payroll_k       BIGINT,
    ADD COLUMN IF NOT EXISTS zbp_avg_annual_pay         INT,

    ADD COLUMN IF NOT EXISTS zhvi_latest                NUMERIC(14, 2),
    ADD COLUMN IF NOT EXISTS zhvi_as_of                 DATE,
    ADD COLUMN IF NOT EXISTS zhvi_1y_pct                NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS zhvi_5y_pct                NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS zori_latest                NUMERIC(10, 2),
    ADD COLUMN IF NOT EXISTS zori_as_of                 DATE,
    ADD COLUMN IF NOT EXISTS zori_1y_pct                NUMERIC(8, 2);

-- ---------------------------------------------------------------------------
-- 4. Spatial Reference & Commercial Debt Tables (Airports, Superfund, DC, CMBS)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.airports (
    airport_uid             TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL,
    state_abbr              CHAR(2),
    ident                   TEXT,
    name                    TEXT,
    facility_type           TEXT,
    county_name             TEXT,
    has_scheduled_service   BOOLEAN,
    elevation_ft            INT,
    source_id               TEXT NOT NULL DEFAULT 'faa_us_airports',
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(Point, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_airports_state ON enrichment.airports (state_fips);
CREATE INDEX IF NOT EXISTS idx_airports_geom ON enrichment.airports USING GIST (geom);

CREATE TABLE IF NOT EXISTS enrichment.env_sites (
    site_uid                TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL,
    program                 TEXT NOT NULL,              -- 'superfund_npl', 'echo', etc.
    site_name               TEXT,
    status                  TEXT,
    county_name             TEXT,
    city                    TEXT,
    epa_id                  TEXT,
    source_id               TEXT NOT NULL,
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(Point, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_env_sites_state ON enrichment.env_sites (state_fips, program);
CREATE INDEX IF NOT EXISTS idx_env_sites_geom ON enrichment.env_sites USING GIST (geom);

CREATE TABLE IF NOT EXISTS enrichment.data_center_sites (
    site_id                 TEXT PRIMARY KEY,
    state_fips              CHAR(2),
    state_abbr              CHAR(2),
    county_fips             CHAR(3),
    name                    TEXT,
    operator                TEXT,
    site_kind               TEXT,
    stage_bucket            TEXT,
    highest_kind            TEXT,
    acres                   NUMERIC(10, 2),
    operating_date          TEXT,
    construction_date       TEXT,
    n_records               INT,
    source_id               TEXT NOT NULL DEFAULT 'propzilla_data_center_v1',
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(Point, 4326)
);
CREATE INDEX IF NOT EXISTS idx_dc_sites_state ON enrichment.data_center_sites (state_fips, county_fips);
CREATE INDEX IF NOT EXISTS idx_dc_sites_geom ON enrichment.data_center_sites USING GIST (geom) WHERE geom IS NOT NULL;

CREATE TABLE IF NOT EXISTS enrichment.cmbs_properties (
    cmbs_prop_uid           TEXT PRIMARY KEY,           -- sha256(cik|loan_id|address|name)
    cik                     TEXT,
    loan_id                 TEXT,
    deal_name               TEXT,
    loan_name               TEXT,
    property_name           TEXT,
    property_address        TEXT,
    normalized_address      TEXT,
    property_city           TEXT,
    property_state          CHAR(2),
    state_fips              CHAR(2),
    property_zip5           CHAR(5),
    property_type           TEXT,
    year_built              SMALLINT,
    net_rentable_sf         NUMERIC(14, 2),
    number_of_units         INT,
    appraised_value         NUMERIC(16, 2),
    allocated_loan_amount   NUMERIC(16, 2),
    original_balance        NUMERIC(16, 2),
    current_balance         NUMERIC(16, 2),
    note_rate               NUMERIC(8, 4),
    maturity_date           DATE,
    origination_date        DATE,
    is_interest_only        BOOLEAN,
    payment_status          TEXT,
    is_on_watchlist         BOOLEAN,
    is_specially_serviced   BOOLEAN,
    borrower_name           TEXT,
    sponsor_name            TEXT,
    current_noi             NUMERIC(16, 2),
    current_occupancy       NUMERIC(6, 2),
    canonical_id            UUID,
    match_method            TEXT,
    vintage                 TEXT NOT NULL DEFAULT '2026-05-26',
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cmbs_state_zip ON enrichment.cmbs_properties (state_fips, property_zip5);
CREATE INDEX IF NOT EXISTS idx_cmbs_canonical ON enrichment.cmbs_properties (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cmbs_norm_addr ON enrichment.cmbs_properties (state_fips, normalized_address) WHERE normalized_address IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 5. Extend `enrichment.parcel_intel` (+20 Wave 2 spatial & CMBS cols)
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.parcel_intel
    ADD COLUMN IF NOT EXISTS nearest_airport_mi             NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_airport_name           TEXT,
    ADD COLUMN IF NOT EXISTS nearest_scheduled_airport_mi   NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_scheduled_airport_name TEXT,
    ADD COLUMN IF NOT EXISTS has_superfund_nearby           BOOLEAN,
    ADD COLUMN IF NOT EXISTS nearest_superfund_mi           NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_superfund_name         TEXT,
    ADD COLUMN IF NOT EXISTS nearest_data_center_mi         NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_data_center_name       TEXT,
    ADD COLUMN IF NOT EXISTS nearest_data_center_stage      TEXT,
    ADD COLUMN IF NOT EXISTS has_cmbs_loan                  BOOLEAN,
    ADD COLUMN IF NOT EXISTS cmbs_deal_name                 TEXT,
    ADD COLUMN IF NOT EXISTS cmbs_loan_balance              NUMERIC(16, 2),
    ADD COLUMN IF NOT EXISTS cmbs_note_rate                 NUMERIC(8, 4),
    ADD COLUMN IF NOT EXISTS cmbs_maturity_date             DATE,
    ADD COLUMN IF NOT EXISTS cmbs_is_watchlist              BOOLEAN,
    ADD COLUMN IF NOT EXISTS cmbs_is_specially_serviced     BOOLEAN,
    ADD COLUMN IF NOT EXISTS cmbs_borrower_name             TEXT,
    ADD COLUMN IF NOT EXISTS cmbs_sponsor_name              TEXT,
    ADD COLUMN IF NOT EXISTS cmbs_current_noi               NUMERIC(16, 2),
    ADD COLUMN IF NOT EXISTS cmbs_occupancy                 NUMERIC(6, 2);

-- ---------------------------------------------------------------------------
-- 6. Rebuild Unified `core.v_parcel_enriched` View (Wave 1 + Wave 2 Full!)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW core.v_parcel_enriched AS
SELECT
    -- Core Parcel Identity, Location, Building, Assessment & Zoning
    p.canonical_id,
    p.state_fips,
    p.county_fips,
    (p.state_fips || p.county_fips) AS county_geoid,
    p.parcel_id,
    p.alt_parcel_id,
    p.latitude,
    p.longitude,
    p.situs_address,
    p.situs_city,
    p.situs_state,
    p.situs_zip5,
    p.normalized_address,
    p.owner_name,
    p.owner_name_norm,
    p.owner_type,
    p.mail_address,
    p.mail_city,
    p.mail_state,
    p.mail_zip5,
    p.is_absentee,
    p.land_value,
    p.improvement_value,
    p.assessed_total,
    p.tax_year,
    p.lot_sqft,
    p.lot_acres,
    p.building_sqft,
    p.year_built,
    p.bedrooms,
    p.bathrooms,
    p.stories,
    p.property_class,
    p.land_use_code,
    p.land_use_desc,
    p.subdivision,
    p.last_transfer_id,
    p.last_sale_date,
    p.last_sale_price,
    p.last_sale_price_basis,
    p.last_transfer_total_price,
    p.last_transfer_parcel_count,
    p.zoning_code,
    p.zoning_jurisdiction_id,
    p.split_zoned,
    p.fema_flood_zone,
    p.is_sfha,
    p.census_tract_geoid,
    p.permit_count,
    p.last_permit_date,
    p.open_violation_count,
    p.tax_delinquent_flag,
    p.source_id,
    p.effective_date,
    p.retrieved_at,
    p.built_at,
    p.served_at,

    -- Wave 1 Parcel-Spatial & Derived Intelligence
    pi.direct_vpd,
    pi.direct_vpd_year,
    pi.direct_vpd_road,
    pi.direct_vpd_route_class,
    pi.direct_vpd_distance_ft,
    pi.direct_vpd_5y_growth_pct,
    pi.nearby_vpd,
    pi.nearby_vpd_road,
    pi.nearby_vpd_distance_ft,
    pi.vpd_visibility_score,
    pi.is_historic_district,
    pi.is_historic_landmark,
    pi.historic_site_name,
    pi.historic_nris_refnum,
    pi.property_age,
    pi.land_value_pct,
    pi.improvement_value_pct,
    pi.land_to_building_ratio,
    pi.land_improvement_ratio,
    pi.is_redevelopment_candidate,
    pi.price_per_sqft,
    pi.days_since_sale,
    pi.hold_years,
    pi.is_long_hold,
    pi.deed_count,
    pi.prior_sale_date,
    pi.prior_sale_price,
    pi.is_flip,
    pi.flip_profit,
    pi.flip_hold_days,
    pi.permit_count_12m,
    pi.permit_count_24m,
    pi.permit_count_36m,
    pi.permit_value_12m,
    pi.permit_value_24m,
    pi.permit_value_36m,
    pi.permit_velocity_score,
    pi.permit_new_construction,
    pi.permit_renovation,
    pi.estimated_monthly_rent,
    pi.rent_basis,
    pi.rent_yield_pct,
    pi.gross_rent_multiplier,
    pi.rent_to_income_ratio,
    pi.climate_composite_score,
    pi.climate_risk_tier,
    pi.flood_score,
    pi.wildfire_score,
    pi.storm_score,
    pi.enrichment_completeness,

    -- Census ACS 5-Year Tract Demographics
    acs.acs_vintage,
    acs.total_population            AS tract_population,
    acs.median_household_income     AS tract_median_hh_income,
    acs.median_home_value           AS tract_median_home_value,
    acs.median_gross_rent           AS tract_median_gross_rent,
    acs.total_housing_units         AS tract_housing_units,
    acs.owner_occupied_units        AS tract_owner_occupied_units,
    acs.renter_occupied_units       AS tract_renter_occupied_units,
    acs.vacant_units                AS tract_vacant_units,
    acs.median_age                  AS tract_median_age,

    -- Tract-Grain Intelligence (Wave 1 + Wave 2)
    ti.tract_name,
    ti.tract_land_sqmi,
    ti.tract_water_sqmi,
    ti.nri_risk_score,
    ti.nri_risk_rating,
    ti.nri_eal_total,
    ti.nri_sovi_score,
    ti.nri_sovi_rating,
    ti.nri_resl_score,
    ti.nri_resl_rating,
    ti.nri_hurricane_rating,
    ti.nri_hurricane_score,
    ti.nri_tornado_rating,
    ti.nri_tornado_score,
    ti.nri_wildfire_rating,
    ti.nri_wildfire_score,
    ti.nri_earthquake_rating,
    ti.nri_earthquake_score,
    ti.nri_riverine_flood_rating,
    ti.nri_riverine_flood_score,
    ti.nri_coastal_flood_rating,
    ti.nri_coastal_flood_score,
    ti.nri_strong_wind_rating,
    ti.nri_hail_rating,
    ti.is_opportunity_zone,
    ti.oz_rural,
    ti.is_lihtc_qct,
    ti.qct_vintage,

    -- ZIP5 + County HUD Fair Market Rents (Wave 1)
    COALESCE(zi.hud_area_name, ci.hud_area_name) AS hud_area_name,
    COALESCE(zi.hud_fmr_fy, ci.hud_fmr_fy)       AS hud_fmr_fy,
    COALESCE(zi.hud_fmr_0br, ci.hud_fmr_0br)     AS hud_fmr_0br,
    COALESCE(zi.hud_fmr_1br, ci.hud_fmr_1br)     AS hud_fmr_1br,
    COALESCE(zi.hud_fmr_2br, ci.hud_fmr_2br)     AS hud_fmr_2br,
    COALESCE(zi.hud_fmr_3br, ci.hud_fmr_3br)     AS hud_fmr_3br,
    COALESCE(zi.hud_fmr_4br, ci.hud_fmr_4br)     AS hud_fmr_4br,
    (zi.zip5 IS NOT NULL)                        AS hud_fmr_is_zip_safmr,

    -- County-Grain Intelligence (Wave 1)
    ci.county_name,
    ci.county_violent_crime_rate,
    ci.county_property_crime_rate,
    ci.county_homicide_rate,
    ci.crime_score,
    ci.crime_tier,
    ci.crime_vintage,
    ci.fema_disaster_count,
    ci.fema_disaster_count_10y,
    ci.fema_ia_declarations,
    ci.fema_pa_declarations,
    ci.fema_top_incident_type,
    ci.fema_latest_declaration_date,
    ci.fema_fire_disasters,
    ci.fema_flood_disasters,
    ci.fema_hurricane_disasters,
    ci.fema_tornado_disasters,
    ci.fema_earthquake_disasters,
    ci.fema_sev_storm_disasters,
    ci.fema_biological_disasters,
    ci.chr_unemployment_pct,
    ci.chr_severe_housing_problems_pct,
    ci.chr_income_inequality_ratio,
    ci.chr_children_poverty_pct,
    ci.chr_high_school_pct,
    ci.chr_some_college_pct,
    ci.chr_uninsured_pct,
    COALESCE(ti.seismic_sdc, ci.seismic_sdc)     AS seismic_sdc,
    COALESCE(ti.seismic_ss, ci.seismic_ss)       AS seismic_ss,
    COALESCE(ti.seismic_s1, ci.seismic_s1)       AS seismic_s1,
    COALESCE(ti.seismic_sds, ci.seismic_sds)     AS seismic_sds,
    COALESCE(ti.seismic_sd1, ci.seismic_sd1)     AS seismic_sd1,
    COALESCE(ti.seismic_pgam, ci.seismic_pgam)   AS seismic_pgam,

    -- Wave 2 Parcel-Spatial & Commercial Debt (Airports, Superfund, Data Centers, CMBS)
    pi.nearest_airport_mi,
    pi.nearest_airport_name,
    pi.nearest_scheduled_airport_mi,
    pi.nearest_scheduled_airport_name,
    pi.has_superfund_nearby,
    pi.nearest_superfund_mi,
    pi.nearest_superfund_name,
    pi.nearest_data_center_mi,
    pi.nearest_data_center_name,
    pi.nearest_data_center_stage,
    pi.has_cmbs_loan,
    pi.cmbs_deal_name,
    pi.cmbs_loan_balance,
    pi.cmbs_note_rate,
    pi.cmbs_maturity_date,
    pi.cmbs_is_watchlist,
    pi.cmbs_is_specially_serviced,
    pi.cmbs_borrower_name,
    pi.cmbs_sponsor_name,
    pi.cmbs_current_noi,
    pi.cmbs_occupancy,

    -- Wave 2 Tract Intelligence (Expanded ACS, Walkability, NFIP, Distress Index)
    ti.acs_bachelors_plus_pct,
    ti.acs_broadband_pct,
    ti.acs_age_65plus_pct,
    ti.acs_median_year_built,
    ti.acs_long_commute_pct,
    ti.acs_poverty_pct,
    ti.walkability_index,
    ti.walkability_tier,
    ti.nfip_claim_count,
    ti.nfip_total_paid_usd,
    ti.nfip_avg_paid_usd,
    ti.nfip_claims_last_5y,
    ti.nfip_latest_claim_year,
    ti.distress_score,
    ti.distress_percentile,
    ti.distress_n_components,

    -- Wave 2 ZIP5 Intelligence (Census ZBP + Zillow ZHVI/ZORI)
    zi.zbp_establishments,
    zi.zbp_employment,
    zi.zbp_annual_payroll_k,
    zi.zbp_avg_annual_pay,
    zi.zhvi_latest,
    zi.zhvi_as_of,
    zi.zhvi_1y_pct,
    zi.zhvi_5y_pct,
    zi.zori_latest,
    zi.zori_as_of,
    zi.zori_1y_pct,

    -- Wave 2 County Macro, Econ, Migration, Housing, Air Quality & Infra
    ci.pep_population_2024,
    ci.pep_population_2020,
    ci.pep_pop_growth_4y_pct,
    ci.pep_natural_change,
    ci.pep_domestic_mig,
    ci.pep_intl_mig,
    ci.pep_net_mig,
    ci.bps_sf_units_2024,
    ci.bps_sf_value_2024,
    ci.bps_mf_units_2024,
    ci.bps_mf_value_2024,
    ci.bps_total_units_2024,
    ci.bps_total_value_2024,
    ci.bps_total_units_2023,
    ci.bps_yoy_unit_growth_pct,
    ci.qcew_establishments,
    ci.qcew_employment,
    ci.qcew_avg_annual_pay,
    ci.qcew_yoy_emp_chg_pct,
    ci.qcew_yoy_pay_chg_pct,
    ci.irs_returns,
    ci.irs_avg_agi,
    ci.irs_avg_salary,
    ci.irs_avg_re_tax,
    ci.irs_avg_mortgage_int,
    ci.irs_inflow_returns,
    ci.irs_inflow_people,
    ci.irs_inflow_agi_k,
    ci.irs_outflow_returns,
    ci.irs_outflow_people,
    ci.irs_outflow_agi_k,
    ci.irs_net_mig_returns,
    ci.irs_net_mig_people,
    ci.irs_net_mig_agi_k,
    ci.saipe_poverty_pct_all,
    ci.saipe_poverty_pct_under18,
    ci.saipe_median_hh_income,
    ci.cbp_establishments,
    ci.cbp_employment,
    ci.cbp_annual_payroll_k,
    ci.fhfa_hpi_latest,
    ci.fhfa_hpi_year,
    ci.fhfa_hpi_1y_pct,
    ci.fhfa_hpi_5y_pct,
    ci.fhfa_hpi_10y_pct,
    ci.aqi_median,
    ci.aqi_max,
    ci.aqi_p90,
    ci.aqi_unhealthy_days,
    ci.aqi_pct_good_days,
    ci.fdic_county_branches,
    ci.fdic_unique_banks,
    ci.airport_count,
    ci.scheduled_airport_count,
    ci.heliport_count,
    ci.data_center_count
FROM core.parcels AS p
LEFT JOIN enrichment.parcel_intel     AS pi  ON pi.canonical_id = p.canonical_id
LEFT JOIN enrichment.tract_intel      AS ti  ON ti.tract_geoid = p.census_tract_geoid
LEFT JOIN enrichment.census_acs_tract AS acs ON acs.tract_geoid = p.census_tract_geoid
LEFT JOIN enrichment.zip_intel        AS zi  ON zi.zip5 = p.situs_zip5
LEFT JOIN enrichment.county_intel     AS ci  ON ci.county_geoid = (p.state_fips || p.county_fips);

-- Least-privilege role grants
GRANT SELECT ON ALL TABLES IN SCHEMA enrichment TO pzil_app;
GRANT SELECT ON core.v_parcel_enriched TO pzil_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA enrichment TO pzil_etl;
GRANT ALL PRIVILEGES ON core.v_parcel_enriched TO pzil_etl;
