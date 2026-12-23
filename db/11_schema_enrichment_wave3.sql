-- =============================================================================
-- pzil — Schema 11: Wave 3 Enrichment (CDC PLACES/SVI, CMS Healthcare, NFIP Bulk,
--                   NC Amenities, Political/School Districts, Contractors,
--                   Owner Portfolios, Composite AVM & Deal Score)
-- =============================================================================
-- Completes Propzilla 583/620-field parity + §6.12 derived intelligence layers
-- for North Carolina (state_fips='37'), 100% live $0 public sources.

-- ---------------------------------------------------------------------------
-- 1. Extend `enrichment.tract_intel` (+13 CDC SVI & CDC PLACES Health cols)
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.tract_intel
    ADD COLUMN IF NOT EXISTS svi_overall                NUMERIC(6, 4),
    ADD COLUMN IF NOT EXISTS svi_socioeconomic          NUMERIC(6, 4),
    ADD COLUMN IF NOT EXISTS svi_household              NUMERIC(6, 4),
    ADD COLUMN IF NOT EXISTS svi_minority               NUMERIC(6, 4),
    ADD COLUMN IF NOT EXISTS svi_housing_transport      NUMERIC(6, 4),

    ADD COLUMN IF NOT EXISTS places_obesity_pct         NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS places_diabetes_pct        NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS places_smoking_pct         NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS places_depression_pct      NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS places_uninsured_pct       NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS places_inactivity_pct      NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS places_asthma_pct          NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS places_hypertension_pct    NUMERIC(5, 1);

-- ---------------------------------------------------------------------------
-- 2. Extend `enrichment.zip_intel` (+6 CMS Hospitals & Nursing Homes cols)
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.zip_intel
    ADD COLUMN IF NOT EXISTS cms_hospital_count         INT,
    ADD COLUMN IF NOT EXISTS cms_hospital_avg_rating    NUMERIC(4, 2),
    ADD COLUMN IF NOT EXISTS cms_emergency_hospitals    INT,
    ADD COLUMN IF NOT EXISTS cms_nh_count               INT,
    ADD COLUMN IF NOT EXISTS cms_nh_beds_total          INT,
    ADD COLUMN IF NOT EXISTS cms_nh_avg_residents       NUMERIC(10, 1);

-- ---------------------------------------------------------------------------
-- 3. Spatial Reference Tables (Amenities & Political/School Districts)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.amenities (
    amenity_uid             TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL,
    category                TEXT NOT NULL CHECK (category IN ('school', 'college', 'hospital', 'ems', 'library')),
    name                    TEXT NOT NULL,
    city                    TEXT,
    county_name             TEXT,
    source_id               TEXT NOT NULL,
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(Point, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_amenities_state_cat ON enrichment.amenities (state_fips, category);
CREATE INDEX IF NOT EXISTS idx_amenities_geom ON enrichment.amenities USING GIST (geom);

CREATE TABLE IF NOT EXISTS enrichment.districts (
    district_uid            TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL,
    district_kind           TEXT NOT NULL CHECK (district_kind IN ('congressional', 'state_senate', 'state_house', 'school_unified')),
    code                    TEXT NOT NULL,
    name                    TEXT NOT NULL,
    source_id               TEXT NOT NULL DEFAULT 'census_tigerweb',
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(MultiPolygon, 4326) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_districts_state_kind ON enrichment.districts (state_fips, district_kind);
CREATE INDEX IF NOT EXISTS idx_districts_geom ON enrichment.districts USING GIST (geom);

-- ---------------------------------------------------------------------------
-- 4. Propzilla §6.12 Derived Intelligence: Contractor Profiles & Owner Portfolios
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.contractor_profiles (
    state_fips              CHAR(2) NOT NULL,
    contractor_name_norm    TEXT NOT NULL,
    display_name            TEXT NOT NULL,
    permit_count            INT NOT NULL,
    total_valuation         NUMERIC(18, 2),
    avg_valuation           NUMERIC(14, 2),
    counties_count          SMALLINT NOT NULL,
    new_construction_count  INT NOT NULL DEFAULT 0,
    renovation_count        INT NOT NULL DEFAULT 0,
    first_permit_date       DATE,
    latest_permit_date      DATE,
    top_county_fips         CHAR(3),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (state_fips, contractor_name_norm)
);
CREATE INDEX IF NOT EXISTS idx_contractors_permits ON enrichment.contractor_profiles (state_fips, permit_count DESC);
CREATE INDEX IF NOT EXISTS idx_contractors_val ON enrichment.contractor_profiles (state_fips, total_valuation DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_contractors_trgm ON enrichment.contractor_profiles USING GIN (contractor_name_norm gin_trgm_ops);

CREATE TABLE IF NOT EXISTS enrichment.owner_portfolios (
    state_fips              CHAR(2) NOT NULL,
    owner_name_norm         TEXT NOT NULL,
    display_name            TEXT NOT NULL,
    owner_type              TEXT,
    parcel_count            INT NOT NULL,
    counties_count          SMALLINT NOT NULL,
    total_assessed_value    NUMERIC(18, 2),
    total_acres             NUMERIC(14, 2),
    absentee_count          INT NOT NULL DEFAULT 0,
    portfolio_tier          TEXT NOT NULL,              -- 'institutional' (>=50), 'regional' (10-49), 'multi_asset' (2-9), 'single' (1)
    is_institutional        BOOLEAN NOT NULL DEFAULT FALSE,
    top_county_fips         CHAR(3),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (state_fips, owner_name_norm)
);
CREATE INDEX IF NOT EXISTS idx_portfolios_parcels ON enrichment.owner_portfolios (state_fips, parcel_count DESC);
CREATE INDEX IF NOT EXISTS idx_portfolios_assessed ON enrichment.owner_portfolios (state_fips, total_assessed_value DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_portfolios_trgm ON enrichment.owner_portfolios USING GIN (owner_name_norm gin_trgm_ops);

-- ---------------------------------------------------------------------------
-- 5. Extend `enrichment.parcel_intel` (+21 Wave 3 Amenity, District, Portfolio, AVM & Deal Score cols)
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.parcel_intel
    ADD COLUMN IF NOT EXISTS nearest_school_mi              NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_school_name            TEXT,
    ADD COLUMN IF NOT EXISTS nearest_hospital_mi            NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_hospital_name          TEXT,
    ADD COLUMN IF NOT EXISTS nearest_ems_mi                 NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_ems_name               TEXT,
    ADD COLUMN IF NOT EXISTS nearest_college_mi             NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS nearest_college_name           TEXT,

    ADD COLUMN IF NOT EXISTS congressional_district         TEXT,
    ADD COLUMN IF NOT EXISTS state_senate_district          TEXT,
    ADD COLUMN IF NOT EXISTS state_house_district           TEXT,
    ADD COLUMN IF NOT EXISTS school_district_name           TEXT,

    ADD COLUMN IF NOT EXISTS owner_portfolio_parcels        INT,
    ADD COLUMN IF NOT EXISTS owner_portfolio_assessed_total NUMERIC(18, 2),
    ADD COLUMN IF NOT EXISTS owner_portfolio_tier           TEXT,

    ADD COLUMN IF NOT EXISTS avm_value                      NUMERIC(14, 2),
    ADD COLUMN IF NOT EXISTS avm_confidence                 NUMERIC(5, 2),
    ADD COLUMN IF NOT EXISTS avm_method                     TEXT,
    ADD COLUMN IF NOT EXISTS avm_vs_assessed_pct            NUMERIC(8, 2),
    ADD COLUMN IF NOT EXISTS deal_score                     NUMERIC(5, 1),
    ADD COLUMN IF NOT EXISTS deal_tier                      TEXT;

CREATE INDEX IF NOT EXISTS idx_parcel_intel_deal_score ON enrichment.parcel_intel (state_fips, deal_score DESC NULLS LAST) WHERE deal_score IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_parcel_intel_avm ON enrichment.parcel_intel (state_fips, avm_value DESC NULLS LAST) WHERE avm_value IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 6. Rebuild Unified `core.v_parcel_enriched` (Wave 1 + Wave 2 + Wave 3 Full!)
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

    -- Tract-Grain Intelligence (Wave 1)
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

    -- Wave 2 Parcel-Spatial & Commercial Debt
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

    -- Wave 2 Tract Intelligence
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

    -- Wave 2 ZIP5 Intelligence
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
    ci.data_center_count,

    -- Wave 3 Tract Health & Vulnerability (CDC SVI 2022 + CDC PLACES 2024)
    ti.svi_overall,
    ti.svi_socioeconomic,
    ti.svi_household,
    ti.svi_minority,
    ti.svi_housing_transport,
    ti.places_obesity_pct,
    ti.places_diabetes_pct,
    ti.places_smoking_pct,
    ti.places_depression_pct,
    ti.places_uninsured_pct,
    ti.places_inactivity_pct,
    ti.places_asthma_pct,
    ti.places_hypertension_pct,

    -- Wave 3 ZIP5 CMS Healthcare
    zi.cms_hospital_count,
    zi.cms_hospital_avg_rating,
    zi.cms_emergency_hospitals,
    zi.cms_nh_count,
    zi.cms_nh_beds_total,
    zi.cms_nh_avg_residents,

    -- Wave 3 Parcel Amenities, Districts, Owner Portfolio, Composite AVM & Deal Score
    pi.nearest_school_mi,
    pi.nearest_school_name,
    pi.nearest_hospital_mi,
    pi.nearest_hospital_name,
    pi.nearest_ems_mi,
    pi.nearest_ems_name,
    pi.nearest_college_mi,
    pi.nearest_college_name,
    pi.congressional_district,
    pi.state_senate_district,
    pi.state_house_district,
    pi.school_district_name,
    pi.owner_portfolio_parcels,
    pi.owner_portfolio_assessed_total,
    pi.owner_portfolio_tier,
    pi.avm_value,
    pi.avm_confidence,
    pi.avm_method,
    pi.avm_vs_assessed_pct,
    pi.deal_score,
    pi.deal_tier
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
