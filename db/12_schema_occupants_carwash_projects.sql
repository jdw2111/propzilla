-- =============================================================================
-- pzil — Schema 12: Parcel Tenants/Occupants, Car Wash Lifecycle (Active /
--                   Non-Operating / Future), Planned Projects & Resolved Use
-- =============================================================================
-- $0 primary sources:
--   - Overture Maps Places (public S3 Parquet, release 2026-12-16.0+)
--   - OpenStreetMap Overpass (amenity=car_wash, disused/abandoned car_wash)
--   - Municipal Planning ArcGIS (Charlotte Commercial/Rezonings/Subdivisions, Durham Planning)
--   - Live NC Building Permits (`core.permits`) & Assessor Land Use (`core.parcels_37`)

-- ---------------------------------------------------------------------------
-- 1. Parcel Tenants / Occupants (`enrichment.parcel_occupants`)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.parcel_occupants (
    occupant_uid            TEXT PRIMARY KEY,           -- e.g. 'ov:<overture_id>' or 'osm:<id>'
    state_fips              CHAR(2) NOT NULL,
    county_fips             CHAR(3),
    canonical_id            UUID,
    match_method            TEXT,                       -- 'polygon_contains', 'nearest_30m', 'unmatched'
    match_distance_m        NUMERIC(8, 2),

    name                    TEXT NOT NULL,
    name_norm               TEXT NOT NULL,
    brand_name              TEXT,
    brand_norm              TEXT,
    primary_category        TEXT,                       -- Overture taxonomy.primary e.g. 'fast_food_restaurant', 'car_wash'
    basic_category          TEXT,                       -- Overture basic_category e.g. 'automotive_service'
    operating_status        TEXT,                       -- 'open', 'permanently_closed', 'temporarily_closed', 'unknown'
    confidence              NUMERIC(5, 4),

    address                 TEXT,
    city                    TEXT,
    zip5                    CHAR(5),
    phone                   TEXT,
    website                 TEXT,
    source_id               TEXT NOT NULL,
    release_vintage         TEXT,
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(Point, 4326) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_occupants_canonical ON enrichment.parcel_occupants (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_occupants_state_cat ON enrichment.parcel_occupants (state_fips, primary_category);
CREATE INDEX IF NOT EXISTS idx_occupants_state_status ON enrichment.parcel_occupants (state_fips, operating_status);
CREATE INDEX IF NOT EXISTS idx_occupants_brand_trgm ON enrichment.parcel_occupants USING GIN (brand_norm gin_trgm_ops) WHERE brand_norm IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_occupants_name_trgm ON enrichment.parcel_occupants USING GIN (name_norm gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_occupants_geom ON enrichment.parcel_occupants USING GIST (geom);

-- ---------------------------------------------------------------------------
-- 2. Car Wash Lifecycle Registry (`enrichment.car_washes`)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.car_washes (
    carwash_uid             TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL,
    county_fips             CHAR(3),
    canonical_id            UUID,

    lifecycle_status        TEXT NOT NULL CHECK (lifecycle_status IN ('active', 'non_operating', 'future_planned')),
    status_evidence         TEXT NOT NULL,              -- explicit provenance explaining why active/non_operating/future
    confidence_tier         TEXT NOT NULL CHECK (confidence_tier IN ('high', 'medium', 'low')),

    name                    TEXT NOT NULL,
    brand_name              TEXT,
    address                 TEXT,
    city                    TEXT,
    zip5                    CHAR(5),
    phone                   TEXT,
    website                 TEXT,

    permit_number           TEXT,
    permit_date             DATE,
    permit_valuation        NUMERIC(14, 2),
    project_url             TEXT,
    source_count            SMALLINT NOT NULL DEFAULT 1,
    sources                 TEXT[] NOT NULL DEFAULT '{}',
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(Point, 4326)
);

CREATE INDEX IF NOT EXISTS idx_carwashes_state_status ON enrichment.car_washes (state_fips, lifecycle_status);
CREATE INDEX IF NOT EXISTS idx_carwashes_canonical ON enrichment.car_washes (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_carwashes_geom ON enrichment.car_washes USING GIST (geom) WHERE geom IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 3. Planned & Active Development Projects (`enrichment.planned_projects`)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS enrichment.planned_projects (
    project_uid             TEXT PRIMARY KEY,
    state_fips              CHAR(2) NOT NULL,
    county_fips             CHAR(3),
    canonical_id            UUID,

    project_source          TEXT NOT NULL,              -- 'charlotte_commercial', 'charlotte_rezoning', 'charlotte_subdivision', 'durham_planning', 'nc_permit_pipeline'
    project_number          TEXT,
    project_name            TEXT,
    project_category        TEXT NOT NULL,              -- 'car_wash', 'qsr_retail', 'multifamily', 'subdivision', 'industrial_logistics', 'commercial_mixed', 'rezoning', 'other'
    project_status          TEXT,
    submitted_date          DATE,
    status_date             DATE,
    applicant_or_developer  TEXT,
    description             TEXT,
    existing_zoning         TEXT,
    proposed_zoning         TEXT,
    valuation               NUMERIC(16, 2),
    units_or_lots           INT,
    address                 TEXT,
    city                    TEXT,
    project_url             TEXT,
    retrieved_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    geom                    GEOMETRY(Point, 4326)
);

CREATE INDEX IF NOT EXISTS idx_projects_state_cat ON enrichment.planned_projects (state_fips, project_category, submitted_date DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_projects_canonical ON enrichment.planned_projects (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_projects_geom ON enrichment.planned_projects USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_projects_desc_trgm ON enrichment.planned_projects USING GIN (COALESCE(project_name, '') gin_trgm_ops);

-- ---------------------------------------------------------------------------
-- 4. Extend `enrichment.parcel_intel` with Tenant, Car Wash, Planned Project & Resolved Use
-- ---------------------------------------------------------------------------
ALTER TABLE enrichment.parcel_intel
    ADD COLUMN IF NOT EXISTS primary_tenant_name            TEXT,
    ADD COLUMN IF NOT EXISTS primary_tenant_brand           TEXT,
    ADD COLUMN IF NOT EXISTS primary_tenant_category        TEXT,
    ADD COLUMN IF NOT EXISTS active_tenant_count            INT,
    ADD COLUMN IF NOT EXISTS closed_tenant_count            INT,
    ADD COLUMN IF NOT EXISTS carwash_status                 TEXT,
    ADD COLUMN IF NOT EXISTS planned_project_count          INT,
    ADD COLUMN IF NOT EXISTS latest_planned_project         TEXT,
    ADD COLUMN IF NOT EXISTS latest_planned_project_date    DATE,
    ADD COLUMN IF NOT EXISTS resolved_current_use           TEXT,
    ADD COLUMN IF NOT EXISTS resolved_current_use_category  TEXT,
    ADD COLUMN IF NOT EXISTS resolved_use_source            TEXT;

CREATE INDEX IF NOT EXISTS idx_pi_tenant_brand ON enrichment.parcel_intel (state_fips, primary_tenant_brand) WHERE primary_tenant_brand IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_pi_carwash_status ON enrichment.parcel_intel (state_fips, carwash_status) WHERE carwash_status IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_pi_planned_proj ON enrichment.parcel_intel (state_fips) WHERE planned_project_count > 0;
CREATE INDEX IF NOT EXISTS idx_pi_resolved_use ON enrichment.parcel_intel (state_fips, resolved_current_use_category) WHERE resolved_current_use_category IS NOT NULL;

-- ---------------------------------------------------------------------------
-- 5. Append Schema 12 columns cleanly to `core.v_parcel_enriched`
-- ---------------------------------------------------------------------------
CREATE OR REPLACE VIEW core.v_parcel_enriched AS
SELECT
    p.canonical_id, p.state_fips, p.county_fips, (p.state_fips || p.county_fips) AS county_geoid,
    p.parcel_id, p.alt_parcel_id, p.latitude, p.longitude,
    p.situs_address, p.situs_city, p.situs_state, p.situs_zip5, p.normalized_address,
    p.owner_name, p.owner_name_norm, p.owner_type,
    p.mail_address, p.mail_city, p.mail_state, p.mail_zip5, p.is_absentee,
    p.land_value, p.improvement_value, p.assessed_total, p.tax_year,
    p.lot_sqft, p.lot_acres, p.building_sqft, p.year_built, p.bedrooms, p.bathrooms, p.stories,
    p.property_class, p.land_use_code, p.land_use_desc, p.subdivision,
    p.last_transfer_id, p.last_sale_date, p.last_sale_price, p.last_sale_price_basis,
    p.last_transfer_total_price, p.last_transfer_parcel_count,
    p.zoning_code, p.zoning_jurisdiction_id, p.split_zoned,
    p.fema_flood_zone, p.is_sfha, p.census_tract_geoid,
    p.permit_count, p.last_permit_date, p.open_violation_count, p.tax_delinquent_flag,
    p.source_id, p.effective_date, p.retrieved_at, p.built_at, p.served_at,

    -- Wave 1
    pi.direct_vpd, pi.direct_vpd_year, pi.direct_vpd_road, pi.direct_vpd_route_class,
    pi.direct_vpd_distance_ft, pi.direct_vpd_5y_growth_pct,
    pi.nearby_vpd, pi.nearby_vpd_road, pi.nearby_vpd_distance_ft, pi.vpd_visibility_score,
    pi.is_historic_district, pi.is_historic_landmark, pi.historic_site_name, pi.historic_nris_refnum,
    pi.property_age, pi.land_value_pct, pi.improvement_value_pct,
    pi.land_to_building_ratio, pi.land_improvement_ratio, pi.is_redevelopment_candidate,
    pi.price_per_sqft, pi.days_since_sale, pi.hold_years, pi.is_long_hold,
    pi.deed_count, pi.prior_sale_date, pi.prior_sale_price, pi.is_flip, pi.flip_profit, pi.flip_hold_days,
    pi.permit_count_12m, pi.permit_count_24m, pi.permit_count_36m,
    pi.permit_value_12m, pi.permit_value_24m, pi.permit_value_36m,
    pi.permit_velocity_score, pi.permit_new_construction, pi.permit_renovation,
    pi.estimated_monthly_rent, pi.rent_basis, pi.rent_yield_pct, pi.gross_rent_multiplier, pi.rent_to_income_ratio,
    pi.climate_composite_score, pi.climate_risk_tier, pi.flood_score, pi.wildfire_score, pi.storm_score,
    pi.enrichment_completeness,
    acs.acs_vintage, acs.total_population AS tract_population,
    acs.median_household_income AS tract_median_hh_income, acs.median_home_value AS tract_median_home_value,
    acs.median_gross_rent AS tract_median_gross_rent, acs.total_housing_units AS tract_housing_units,
    acs.owner_occupied_units AS tract_owner_occupied_units, acs.renter_occupied_units AS tract_renter_occupied_units,
    acs.vacant_units AS tract_vacant_units, acs.median_age AS tract_median_age,
    ti.tract_name, ti.tract_land_sqmi, ti.tract_water_sqmi,
    ti.nri_risk_score, ti.nri_risk_rating, ti.nri_eal_total,
    ti.nri_sovi_score, ti.nri_sovi_rating, ti.nri_resl_score, ti.nri_resl_rating,
    ti.nri_hurricane_rating, ti.nri_hurricane_score, ti.nri_tornado_rating, ti.nri_tornado_score,
    ti.nri_wildfire_rating, ti.nri_wildfire_score, ti.nri_earthquake_rating, ti.nri_earthquake_score,
    ti.nri_riverine_flood_rating, ti.nri_riverine_flood_score, ti.nri_coastal_flood_rating, ti.nri_coastal_flood_score,
    ti.nri_strong_wind_rating, ti.nri_hail_rating,
    ti.is_opportunity_zone, ti.oz_rural, ti.is_lihtc_qct, ti.qct_vintage,
    COALESCE(zi.hud_area_name, ci.hud_area_name) AS hud_area_name,
    COALESCE(zi.hud_fmr_fy, ci.hud_fmr_fy) AS hud_fmr_fy,
    COALESCE(zi.hud_fmr_0br, ci.hud_fmr_0br) AS hud_fmr_0br,
    COALESCE(zi.hud_fmr_1br, ci.hud_fmr_1br) AS hud_fmr_1br,
    COALESCE(zi.hud_fmr_2br, ci.hud_fmr_2br) AS hud_fmr_2br,
    COALESCE(zi.hud_fmr_3br, ci.hud_fmr_3br) AS hud_fmr_3br,
    COALESCE(zi.hud_fmr_4br, ci.hud_fmr_4br) AS hud_fmr_4br,
    (zi.zip5 IS NOT NULL) AS hud_fmr_is_zip_safmr,
    ci.county_name, ci.county_violent_crime_rate, ci.county_property_crime_rate, ci.county_homicide_rate,
    ci.crime_score, ci.crime_tier, ci.crime_vintage,
    ci.fema_disaster_count, ci.fema_disaster_count_10y, ci.fema_ia_declarations, ci.fema_pa_declarations,
    ci.fema_top_incident_type, ci.fema_latest_declaration_date,
    ci.fema_fire_disasters, ci.fema_flood_disasters, ci.fema_hurricane_disasters,
    ci.fema_tornado_disasters, ci.fema_earthquake_disasters, ci.fema_sev_storm_disasters, ci.fema_biological_disasters,
    ci.chr_unemployment_pct, ci.chr_severe_housing_problems_pct, ci.chr_income_inequality_ratio,
    ci.chr_children_poverty_pct, ci.chr_high_school_pct, ci.chr_some_college_pct, ci.chr_uninsured_pct,
    COALESCE(ti.seismic_sdc, ci.seismic_sdc) AS seismic_sdc,
    COALESCE(ti.seismic_ss, ci.seismic_ss) AS seismic_ss,
    COALESCE(ti.seismic_s1, ci.seismic_s1) AS seismic_s1,
    COALESCE(ti.seismic_sds, ci.seismic_sds) AS seismic_sds,
    COALESCE(ti.seismic_sd1, ci.seismic_sd1) AS seismic_sd1,
    COALESCE(ti.seismic_pgam, ci.seismic_pgam) AS seismic_pgam,

    -- Wave 2
    pi.nearest_airport_mi, pi.nearest_airport_name, pi.nearest_scheduled_airport_mi, pi.nearest_scheduled_airport_name,
    pi.has_superfund_nearby, pi.nearest_superfund_mi, pi.nearest_superfund_name,
    pi.nearest_data_center_mi, pi.nearest_data_center_name, pi.nearest_data_center_stage,
    pi.has_cmbs_loan, pi.cmbs_deal_name, pi.cmbs_loan_balance, pi.cmbs_note_rate, pi.cmbs_maturity_date,
    pi.cmbs_is_watchlist, pi.cmbs_is_specially_serviced, pi.cmbs_borrower_name, pi.cmbs_sponsor_name,
    pi.cmbs_current_noi, pi.cmbs_occupancy,
    ti.acs_bachelors_plus_pct, ti.acs_broadband_pct, ti.acs_age_65plus_pct, ti.acs_median_year_built,
    ti.acs_long_commute_pct, ti.acs_poverty_pct, ti.walkability_index, ti.walkability_tier,
    ti.nfip_claim_count, ti.nfip_total_paid_usd, ti.nfip_avg_paid_usd, ti.nfip_claims_last_5y, ti.nfip_latest_claim_year,
    ti.distress_score, ti.distress_percentile, ti.distress_n_components,
    zi.zbp_establishments, zi.zbp_employment, zi.zbp_annual_payroll_k, zi.zbp_avg_annual_pay,
    zi.zhvi_latest, zi.zhvi_as_of, zi.zhvi_1y_pct, zi.zhvi_5y_pct, zi.zori_latest, zi.zori_as_of, zi.zori_1y_pct,
    ci.pep_population_2024, ci.pep_population_2020, ci.pep_pop_growth_4y_pct,
    ci.pep_natural_change, ci.pep_domestic_mig, ci.pep_intl_mig, ci.pep_net_mig,
    ci.bps_sf_units_2024, ci.bps_sf_value_2024, ci.bps_mf_units_2024, ci.bps_mf_value_2024,
    ci.bps_total_units_2024, ci.bps_total_value_2024, ci.bps_total_units_2023, ci.bps_yoy_unit_growth_pct,
    ci.qcew_establishments, ci.qcew_employment, ci.qcew_avg_annual_pay, ci.qcew_yoy_emp_chg_pct, ci.qcew_yoy_pay_chg_pct,
    ci.irs_returns, ci.irs_avg_agi, ci.irs_avg_salary, ci.irs_avg_re_tax, ci.irs_avg_mortgage_int,
    ci.irs_inflow_returns, ci.irs_inflow_people, ci.irs_inflow_agi_k,
    ci.irs_outflow_returns, ci.irs_outflow_people, ci.irs_outflow_agi_k,
    ci.irs_net_mig_returns, ci.irs_net_mig_people, ci.irs_net_mig_agi_k,
    ci.saipe_poverty_pct_all, ci.saipe_poverty_pct_under18, ci.saipe_median_hh_income,
    ci.cbp_establishments, ci.cbp_employment, ci.cbp_annual_payroll_k,
    ci.fhfa_hpi_latest, ci.fhfa_hpi_year, ci.fhfa_hpi_1y_pct, ci.fhfa_hpi_5y_pct, ci.fhfa_hpi_10y_pct,
    ci.aqi_median, ci.aqi_max, ci.aqi_p90, ci.aqi_unhealthy_days, ci.aqi_pct_good_days,
    ci.fdic_county_branches, ci.fdic_unique_banks, ci.airport_count, ci.scheduled_airport_count, ci.heliport_count, ci.data_center_count,

    -- Wave 3
    ti.svi_overall, ti.svi_socioeconomic, ti.svi_household, ti.svi_minority, ti.svi_housing_transport,
    ti.places_obesity_pct, ti.places_diabetes_pct, ti.places_smoking_pct, ti.places_depression_pct,
    ti.places_uninsured_pct, ti.places_inactivity_pct, ti.places_asthma_pct, ti.places_hypertension_pct,
    zi.cms_hospital_count, zi.cms_hospital_avg_rating, zi.cms_emergency_hospitals,
    zi.cms_nh_count, zi.cms_nh_beds_total, zi.cms_nh_avg_residents,
    pi.nearest_school_mi, pi.nearest_school_name, pi.nearest_hospital_mi, pi.nearest_hospital_name,
    pi.nearest_ems_mi, pi.nearest_ems_name, pi.nearest_college_mi, pi.nearest_college_name,
    pi.congressional_district, pi.state_senate_district, pi.state_house_district, pi.school_district_name,
    pi.owner_portfolio_parcels, pi.owner_portfolio_assessed_total, pi.owner_portfolio_tier,
    pi.avm_value, pi.avm_confidence, pi.avm_method, pi.avm_vs_assessed_pct, pi.deal_score, pi.deal_tier,

    -- Wave 5 / Tenants, Car Wash Lifecycle, Planned Projects & Resolved Use
    pi.primary_tenant_name,
    pi.primary_tenant_brand,
    pi.primary_tenant_category,
    pi.active_tenant_count,
    pi.closed_tenant_count,
    pi.carwash_status,
    pi.planned_project_count,
    pi.latest_planned_project,
    pi.latest_planned_project_date,
    pi.resolved_current_use,
    pi.resolved_current_use_category,
    pi.resolved_use_source
FROM core.parcels AS p
LEFT JOIN enrichment.parcel_intel     AS pi  ON pi.canonical_id = p.canonical_id
LEFT JOIN enrichment.tract_intel      AS ti  ON ti.tract_geoid = p.census_tract_geoid
LEFT JOIN enrichment.census_acs_tract AS acs ON acs.tract_geoid = p.census_tract_geoid
LEFT JOIN enrichment.zip_intel        AS zi  ON zi.zip5 = p.situs_zip5
LEFT JOIN enrichment.county_intel     AS ci  ON ci.county_geoid = (p.state_fips || p.county_fips);

GRANT SELECT ON ALL TABLES IN SCHEMA enrichment TO pzil_app;
GRANT SELECT ON core.v_parcel_enriched TO pzil_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA enrichment TO pzil_etl;
GRANT ALL PRIVILEGES ON core.v_parcel_enriched TO pzil_etl;
