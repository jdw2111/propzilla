"""Shared read-only property query layer used by both FastAPI (`pzil.web`) and MCP (`pzil.mcp`)."""

from __future__ import annotations

import json
import re
from typing import Any

from pzil.db import Database
from pzil.identity import normalize_address, normalize_owner_name
from pzil.rule_atlas.evaluator import evaluate_bundle


def search_parcels(
    db: Database,
    *,
    state_fips: str = "ALL",
    county_fips: str | None = None,
    address: str | None = None,
    owner: str | None = None,
    zip5: str | None = None,
    zoning_code: str | None = None,
    min_value: float | None = None,
    max_value: float | None = None,
    min_lot_sqft: float | None = None,
    absentee_only: bool = False,
    sfha_only: bool = False,
    gov_level: str | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Searches `core.parcels` using composite-keyed, index-friendly filters across NC/GA/SC/TN/VA."""
    clauses: list[str] = []
    params: list[Any] = []

    if state_fips and state_fips.upper() != "ALL":
        clauses.append("state_fips = %s")
        params.append(state_fips.strip().zfill(2))

    if county_fips:
        clauses.append("county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    if zip5:
        clauses.append("situs_zip5 = %s")
        params.append(zip5.strip()[:5])
    if zoning_code:
        clauses.append("upper(zoning_code) = %s")
        params.append(zoning_code.strip().upper())
    if address:
        norm = normalize_address(address)
        if norm:
            clauses.append("normalized_address ILIKE %s")
            params.append(f"%{norm}%")
    if owner:
        norm_o = normalize_owner_name(owner)
        if norm_o:
            clauses.append("owner_name_norm ILIKE %s")
            params.append(f"%{norm_o}%")
    if min_value is not None:
        clauses.append("assessed_total >= %s")
        params.append(min_value)
    if max_value is not None:
        clauses.append("assessed_total <= %s")
        params.append(max_value)
    if min_lot_sqft is not None:
        clauses.append("lot_sqft >= %s")
        params.append(min_lot_sqft)
    if absentee_only:
        clauses.append("is_absentee IS TRUE")
    if sfha_only:
        clauses.append("is_sfha IS TRUE")
    if gov_level:
        gl = gov_level.strip().lower()
        if gl == "any":
            clauses.append("gov_level IS NOT NULL")
        elif gl == "non_gov":
            clauses.append("gov_level IS NULL")
        else:
            clauses.append("gov_level = %s")
            params.append(gl)
    if bbox:
        min_lon, min_lat, max_lon, max_lat = bbox
        clauses.append("centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)")
        params.extend([min_lon, min_lat, max_lon, max_lat])

    lim = max(1, min(int(limit), 200))
    params.append(lim)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT
            canonical_id::text AS canonical_id,
            state_fips, county_fips, parcel_id,
            situs_address, situs_city, situs_state, situs_zip5, address_source,
            owner_name, owner_type, gov_level, gov_agency_type, use_category, is_mixed_use, use_mix_summary, planned_use_mix_summary, map_label, map_label_type, is_absentee,
            assessed_total, lot_sqft, lot_acres, building_sqft, year_built,
            zoning_code, fema_flood_zone, is_sfha,
            last_sale_date, last_sale_price, last_sale_price_basis,
            latitude, longitude,
            effective_date, retrieved_at, served_at
        FROM core.parcels
        {where_sql}
        ORDER BY assessed_total DESC NULLS LAST
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_parcel_dossier(db: Database, canonical_id: str) -> dict[str, Any] | None:
    """Returns full parcel dossier with transfers, permits, violations, zoning, ACS, and identity links."""
    with db.connection() as conn:
        parcel = conn.execute(
            """
            SELECT
                p.canonical_id::text AS canonical_id,
                p.state_fips, p.county_fips, p.parcel_id, p.alt_parcel_id,
                p.latitude, p.longitude,
                p.situs_address, p.situs_city, p.situs_state, p.situs_zip5, p.address_source,
                p.owner_name, p.owner_name_norm, p.owner_type, p.gov_level, p.gov_agency_type,
                p.use_category, p.is_mixed_use, p.use_mix_summary, p.planned_use_mix_summary, p.component_count,
                p.has_billboard, p.has_cell_tower, p.billboard_eligible_new,
                p.map_label, p.map_label_type,
                p.mail_address, p.mail_city, p.mail_state, p.mail_zip5, p.is_absentee,
                p.land_value, p.improvement_value, p.assessed_total, p.tax_year,
                p.lot_sqft, p.lot_acres, p.building_sqft, p.year_built,
                p.bedrooms, p.bathrooms, p.stories,
                p.property_class, p.land_use_code, p.land_use_desc, p.subdivision,
                p.last_transfer_id::text AS last_transfer_id,
                p.last_sale_date, p.last_sale_price, p.last_sale_price_basis,
                p.last_transfer_total_price, p.last_transfer_parcel_count,
                p.zoning_code, p.zoning_jurisdiction_id, p.split_zoned,
                p.fema_flood_zone, p.is_sfha, p.census_tract_geoid,
                p.permit_count, p.last_permit_date, p.open_violation_count, p.tax_delinquent_flag,
                p.source_id, p.effective_date, p.retrieved_at, p.built_at, p.served_at, p.build_id,
                p.withheld_fields,
                ST_AsGeoJSON(p.geom, 6) AS geom_geojson
            FROM core.parcels AS p
            WHERE p.canonical_id = %s::uuid
            LIMIT 1
            """,
            (canonical_id,),
        ).fetchone()
        if not parcel:
            return None

        transfers = conn.execute(
            """
            SELECT
                t.transfer_id::text AS transfer_id, t.instrument_number,
                t.deed_book, t.deed_page,
                t.recording_date, t.sale_date, t.total_consideration,
                t.parcel_count, t.is_multi_parcel, t.is_arms_length,
                t.deed_type, t.grantor_name, t.grantee_name, t.source_id,
                m.allocated_price, m.price_basis, m.match_lane
            FROM core.parcel_transfer_members AS m
            JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
            WHERE m.canonical_id = %s::uuid
            ORDER BY COALESCE(t.sale_date, t.recording_date) DESC NULLS LAST, t.total_consideration DESC NULLS LAST
            LIMIT 50
            """,
            (canonical_id,),
        ).fetchall()

        # Build chronological ownership history chain (hold durations + price appreciation)
        ownership_history: list[dict[str, Any]] = []
        ordered_asc = list(reversed(transfers))
        for idx, tr in enumerate(ordered_asc):
            dt = tr.get("sale_date") or tr.get("recording_date")
            nxt_dt = (ordered_asc[idx + 1].get("sale_date") or ordered_asc[idx + 1].get("recording_date")) if idx + 1 < len(ordered_asc) else None
            hold_yrs = None
            if dt is not None:
                from datetime import date as _date
                ref_end = nxt_dt if nxt_dt is not None else _date.today()
                try:
                    delta_days = (ref_end - dt).days
                    if delta_days >= 0:
                        hold_yrs = round(delta_days / 365.25, 1)
                except Exception:
                    hold_yrs = None
            prior_price = ordered_asc[idx - 1].get("allocated_price") if idx > 0 else None
            cur_price = tr.get("allocated_price")
            chg_pct = None
            if prior_price and cur_price and float(prior_price) > 0 and float(cur_price) > 0:
                chg_pct = round(100.0 * (float(cur_price) - float(prior_price)) / float(prior_price), 1)
            ownership_history.append(
                {
                    "sequence_no": idx + 1,
                    "sale_date": dt,
                    "grantor_name": tr.get("grantor_name"),
                    "grantee_name": tr.get("grantee_name"),
                    "allocated_price": cur_price,
                    "total_consideration": tr.get("total_consideration"),
                    "parcel_count": tr.get("parcel_count"),
                    "price_basis": tr.get("price_basis"),
                    "deed_book": tr.get("deed_book"),
                    "deed_page": tr.get("deed_page"),
                    "instrument_number": tr.get("instrument_number"),
                    "deed_type": tr.get("deed_type"),
                    "is_arms_length": tr.get("is_arms_length"),
                    "hold_years": hold_yrs,
                    "price_change_pct": chg_pct,
                    "source_id": tr.get("source_id"),
                }
            )
        ownership_history.reverse()

        permits = conn.execute(
            """
            SELECT
                permit_number, permit_type, work_class, status, description,
                issued_date, applied_date, completed_date, valuation,
                contractor_name, match_lane, source_id
            FROM core.permits
            WHERE canonical_id = %s::uuid
            ORDER BY issued_date DESC NULLS LAST
            LIMIT 50
            """,
            (canonical_id,),
        ).fetchall()

        violations = conn.execute(
            """
            SELECT case_number, violation_type, status, opened_date, closed_date, description, source_id
            FROM core.code_violations
            WHERE canonical_id = %s::uuid
            ORDER BY opened_date DESC NULLS LAST
            LIMIT 25
            """,
            (canonical_id,),
        ).fetchall()

        zoning_rows = conn.execute(
            """
            SELECT
                pz.jurisdiction_id, j.name AS jurisdiction_name,
                pz.raw_code, pz.base_code, pz.overlay_codes,
                pz.split_zoned, pz.alt_codes, pz.match_method, pz.harvested_at
            FROM zoning.parcel_zoning AS pz
            JOIN zoning.jurisdictions AS j ON j.jurisdiction_id = pz.jurisdiction_id
            WHERE pz.canonical_id = %s::uuid
            """,
            (canonical_id,),
        ).fetchall()

        census = None
        if parcel.get("census_tract_geoid"):
            census = conn.execute(
                """
                SELECT
                    tract_geoid, acs_vintage, total_population,
                    median_household_income, median_home_value, median_gross_rent,
                    total_housing_units, owner_occupied_units, renter_occupied_units, vacant_units
                FROM enrichment.census_acs_tract
                WHERE tract_geoid = %s
                """,
                (parcel["census_tract_geoid"],),
            ).fetchone()

        identity_links = []
        if parcel.get("owner_name_norm"):
            identity_links = conn.execute(
                """
                SELECT
                    e.entity_name, e.entity_kind, e.parcel_count, e.sos_id,
                    l.person_name, l.link_kind, l.confidence, l.evidence_source, l.evidence_detail
                FROM identity.entities AS e
                LEFT JOIN identity.links AS l ON l.entity_id = e.entity_id
                WHERE e.state_fips = %s AND e.entity_name_norm = %s
                ORDER BY l.confidence DESC NULLS LAST
                LIMIT 20
                """,
                (parcel["state_fips"], parcel["owner_name_norm"]),
            ).fetchall()

        listings: list[dict[str, Any]] = []
        try:
            listings = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT
                        listing_uid, source_name, source_listing_id, mls_number, asset_class, property_type,
                        listing_type, status, asking_price, original_price, price_per_sqft,
                        lease_rate_psf, lease_type, cap_rate, noi,
                        address_raw, city, zip5, building_sqft, lot_sqft,
                        bedrooms, bathrooms, units, year_built,
                        agent_name, agent_email, agent_phone, agent_license_no,
                        brokerage_name, brokerage_phone, co_agent_name,
                        listing_url, headline, listed_date, days_on_market,
                        match_method, match_confidence::float8 AS match_confidence,
                        first_seen_at, last_seen_at, source_updated_at
                    FROM market.listings
                    WHERE canonical_id = %s::uuid
                    ORDER BY (status = 'active') DESC, last_seen_at DESC
                    LIMIT 10
                    """,
                    (canonical_id,),
                ).fetchall()
            ]
            if listings:
                try:
                    uids = [l["listing_uid"] for l in listings]
                    ev_rows = conn.execute(
                        """
                        SELECT
                            listing_uid,
                            event_type,
                            COALESCE(old_status, CASE WHEN old_price IS NOT NULL THEN '$' || to_char(old_price, 'FM999,999,999') END) AS old_value,
                            COALESCE(new_status, CASE WHEN new_price IS NOT NULL THEN '$' || to_char(new_price, 'FM999,999,999') END) AS new_value,
                            event_at AS observed_at
                        FROM market.listing_events
                        WHERE listing_uid = ANY(%s)
                        ORDER BY event_at DESC
                        LIMIT 40
                        """,
                        (uids,),
                    ).fetchall()
                    by_uid: dict[str, list[dict[str, Any]]] = {}
                    for ev in ev_rows:
                        by_uid.setdefault(ev["listing_uid"], []).append(dict(ev))
                    for l in listings:
                        l["events"] = by_uid.get(l["listing_uid"], [])
                except Exception:
                    conn.rollback()
                    for l in listings:
                        l["events"] = []
        except Exception:
            conn.rollback()
            listings = []

        enrichment_intel: dict[str, Any] = {}
        try:
            enr = conn.execute(
                """
                SELECT
                    direct_vpd, direct_vpd_year, direct_vpd_road, direct_vpd_route_class,
                    direct_vpd_distance_ft, direct_vpd_5y_growth_pct,
                    nearby_vpd, nearby_vpd_road, nearby_vpd_distance_ft, vpd_visibility_score,
                    is_historic_district, is_historic_landmark, historic_site_name, historic_nris_refnum,
                    property_age, land_value_pct, improvement_value_pct,
                    land_to_building_ratio, land_improvement_ratio, is_redevelopment_candidate,
                    price_per_sqft, days_since_sale, hold_years, is_long_hold,
                    deed_count, prior_sale_date, prior_sale_price, is_flip, flip_profit, flip_hold_days,
                    permit_count_12m, permit_count_24m, permit_count_36m,
                    permit_value_12m, permit_value_24m, permit_value_36m,
                    permit_velocity_score, permit_new_construction, permit_renovation,
                    estimated_monthly_rent, rent_basis, rent_yield_pct, gross_rent_multiplier, rent_to_income_ratio,
                    climate_composite_score, climate_risk_tier, flood_score, wildfire_score, storm_score,
                    enrichment_completeness,
                    tract_name, tract_land_sqmi,
                    nri_risk_score, nri_risk_rating, nri_eal_total,
                    nri_sovi_score, nri_sovi_rating, nri_resl_score, nri_resl_rating,
                    nri_hurricane_rating, nri_tornado_rating, nri_wildfire_rating,
                    nri_earthquake_rating, nri_riverine_flood_rating, nri_coastal_flood_rating,
                    nri_strong_wind_rating, nri_hail_rating,
                    is_opportunity_zone, oz_rural, is_lihtc_qct, qct_vintage,
                    hud_area_name, hud_fmr_fy, hud_fmr_0br, hud_fmr_1br, hud_fmr_2br, hud_fmr_3br, hud_fmr_4br,
                    hud_fmr_is_zip_safmr,
                    county_name, county_violent_crime_rate, county_property_crime_rate, county_homicide_rate,
                    crime_score, crime_tier, crime_vintage,
                    fema_disaster_count, fema_disaster_count_10y, fema_ia_declarations, fema_pa_declarations,
                    fema_top_incident_type, fema_latest_declaration_date,
                    fema_fire_disasters, fema_flood_disasters, fema_hurricane_disasters,
                    fema_tornado_disasters, fema_sev_storm_disasters,
                    chr_unemployment_pct, chr_severe_housing_problems_pct, chr_income_inequality_ratio,
                    chr_children_poverty_pct, chr_high_school_pct, chr_some_college_pct, chr_uninsured_pct,
                    seismic_sdc, seismic_ss, seismic_s1, seismic_sds, seismic_sd1, seismic_pgam,
                    -- Wave 2 columns
                    nearest_airport_mi, nearest_airport_name, nearest_scheduled_airport_mi, nearest_scheduled_airport_name,
                    has_superfund_nearby, nearest_superfund_mi, nearest_superfund_name,
                    nearest_data_center_mi, nearest_data_center_name, nearest_data_center_stage,
                    has_cmbs_loan, cmbs_deal_name, cmbs_loan_balance, cmbs_note_rate, cmbs_maturity_date,
                    cmbs_is_watchlist, cmbs_is_specially_serviced, cmbs_borrower_name, cmbs_sponsor_name,
                    cmbs_current_noi, cmbs_occupancy,
                    acs_bachelors_plus_pct, acs_broadband_pct, acs_age_65plus_pct, acs_median_year_built,
                    acs_long_commute_pct, acs_poverty_pct, walkability_index, walkability_tier,
                    nfip_claim_count, nfip_total_paid_usd, nfip_claims_last_5y,
                    distress_score, distress_percentile,
                    zbp_establishments, zbp_employment, zbp_avg_annual_pay,
                    zhvi_latest, zhvi_as_of, zhvi_1y_pct, zhvi_5y_pct, zori_latest, zori_as_of, zori_1y_pct,
                    pep_population_2024, pep_pop_growth_4y_pct, pep_net_mig, pep_domestic_mig,
                    bps_sf_units_2024, bps_mf_units_2024, bps_total_units_2024, bps_yoy_unit_growth_pct,
                    qcew_establishments, qcew_employment, qcew_avg_annual_pay, qcew_yoy_emp_chg_pct,
                    irs_avg_agi, irs_avg_salary, irs_net_mig_people, irs_net_mig_agi_k,
                    saipe_poverty_pct_all, saipe_median_hh_income,
                    fhfa_hpi_latest, fhfa_hpi_year, fhfa_hpi_1y_pct, fhfa_hpi_5y_pct, fhfa_hpi_10y_pct,
                    aqi_median, aqi_unhealthy_days, aqi_pct_good_days,
                    fdic_county_branches, fdic_unique_banks, airport_count, data_center_count,
                    -- Wave 3 columns
                    svi_overall, svi_socioeconomic, svi_housing_transport,
                    places_obesity_pct, places_diabetes_pct, places_uninsured_pct, places_depression_pct,
                    cms_hospital_count, cms_hospital_avg_rating, cms_emergency_hospitals,
                    cms_nh_count, cms_nh_beds_total,
                    nearest_school_mi, nearest_school_name, nearest_hospital_mi, nearest_hospital_name,
                    nearest_ems_mi, nearest_ems_name, nearest_college_mi, nearest_college_name,
                    congressional_district, state_senate_district, state_house_district, school_district_name,
                    owner_portfolio_parcels, owner_portfolio_assessed_total, owner_portfolio_tier,
                    avm_value, avm_confidence, avm_method, avm_vs_assessed_pct, deal_score, deal_tier,
                    -- Tenants, Car Wash Lifecycle, Planned Projects & Resolved Use
                    primary_tenant_name, primary_tenant_brand, primary_tenant_category,
                    active_tenant_count, closed_tenant_count, carwash_status,
                    planned_project_count, latest_planned_project, latest_planned_project_date,
                    resolved_current_use, resolved_current_use_category, resolved_use_source
                FROM core.v_parcel_enriched
                WHERE canonical_id = %s::uuid
                LIMIT 1
                """,
                (canonical_id,),
            ).fetchone()
            if enr:
                enrichment_intel = {
                    "completeness_pct": enr.get("enrichment_completeness"),
                    "traffic": {
                        "direct_vpd": enr.get("direct_vpd"),
                        "direct_vpd_year": enr.get("direct_vpd_year"),
                        "direct_vpd_road": enr.get("direct_vpd_road"),
                        "direct_vpd_distance_ft": enr.get("direct_vpd_distance_ft"),
                        "direct_vpd_5y_growth_pct": enr.get("direct_vpd_5y_growth_pct"),
                        "nearby_vpd": enr.get("nearby_vpd"),
                        "nearby_vpd_road": enr.get("nearby_vpd_road"),
                        "nearby_vpd_distance_ft": enr.get("nearby_vpd_distance_ft"),
                        "vpd_visibility_score": enr.get("vpd_visibility_score"),
                    },
                    "historic": {
                        "is_historic_district": enr.get("is_historic_district"),
                        "is_historic_landmark": enr.get("is_historic_landmark"),
                        "historic_site_name": enr.get("historic_site_name"),
                        "historic_nris_refnum": enr.get("historic_nris_refnum"),
                    },
                    "seismic": {
                        "seismic_sdc": enr.get("seismic_sdc"),
                        "seismic_ss": enr.get("seismic_ss"),
                        "seismic_s1": enr.get("seismic_s1"),
                        "seismic_sds": enr.get("seismic_sds"),
                        "seismic_sd1": enr.get("seismic_sd1"),
                        "seismic_pgam": enr.get("seismic_pgam"),
                    },
                    "risk_hazards": {
                        "climate_composite_score": enr.get("climate_composite_score"),
                        "climate_risk_tier": enr.get("climate_risk_tier"),
                        "flood_score": enr.get("flood_score"),
                        "wildfire_score": enr.get("wildfire_score"),
                        "storm_score": enr.get("storm_score"),
                        "nri_risk_score": enr.get("nri_risk_score"),
                        "nri_risk_rating": enr.get("nri_risk_rating"),
                        "nri_eal_total": enr.get("nri_eal_total"),
                        "nri_sovi_rating": enr.get("nri_sovi_rating"),
                        "nri_resl_rating": enr.get("nri_resl_rating"),
                        "nri_hurricane_rating": enr.get("nri_hurricane_rating"),
                        "nri_tornado_rating": enr.get("nri_tornado_rating"),
                        "nri_wildfire_rating": enr.get("nri_wildfire_rating"),
                        "nri_earthquake_rating": enr.get("nri_earthquake_rating"),
                        "nri_riverine_flood_rating": enr.get("nri_riverine_flood_rating"),
                        "nri_coastal_flood_rating": enr.get("nri_coastal_flood_rating"),
                        "fema_disaster_count": enr.get("fema_disaster_count"),
                        "fema_disaster_count_10y": enr.get("fema_disaster_count_10y"),
                        "fema_top_incident_type": enr.get("fema_top_incident_type"),
                        "fema_latest_declaration_date": enr.get("fema_latest_declaration_date"),
                        "fema_flood_disasters": enr.get("fema_flood_disasters"),
                        "fema_hurricane_disasters": enr.get("fema_hurricane_disasters"),
                    },
                    "crime_safety": {
                        "county_name": enr.get("county_name"),
                        "county_violent_crime_rate": enr.get("county_violent_crime_rate"),
                        "county_property_crime_rate": enr.get("county_property_crime_rate"),
                        "county_homicide_rate": enr.get("county_homicide_rate"),
                        "crime_score": enr.get("crime_score"),
                        "crime_tier": enr.get("crime_tier"),
                        "crime_vintage": enr.get("crime_vintage"),
                        "chr_unemployment_pct": enr.get("chr_unemployment_pct"),
                        "chr_severe_housing_problems_pct": enr.get("chr_severe_housing_problems_pct"),
                    },
                    "rent_investment": {
                        "hud_area_name": enr.get("hud_area_name"),
                        "hud_fmr_fy": enr.get("hud_fmr_fy"),
                        "hud_fmr_is_zip_safmr": enr.get("hud_fmr_is_zip_safmr"),
                        "hud_fmr_1br": enr.get("hud_fmr_1br"),
                        "hud_fmr_2br": enr.get("hud_fmr_2br"),
                        "hud_fmr_3br": enr.get("hud_fmr_3br"),
                        "hud_fmr_4br": enr.get("hud_fmr_4br"),
                        "estimated_monthly_rent": enr.get("estimated_monthly_rent"),
                        "rent_basis": enr.get("rent_basis"),
                        "rent_yield_pct": enr.get("rent_yield_pct"),
                        "gross_rent_multiplier": enr.get("gross_rent_multiplier"),
                        "rent_to_income_ratio": enr.get("rent_to_income_ratio"),
                    },
                    "incentives": {
                        "is_opportunity_zone": enr.get("is_opportunity_zone"),
                        "oz_rural": enr.get("oz_rural"),
                        "is_lihtc_qct": enr.get("is_lihtc_qct"),
                        "qct_vintage": enr.get("qct_vintage"),
                    },
                    "derived_metrics": {
                        "property_age": enr.get("property_age"),
                        "land_value_pct": enr.get("land_value_pct"),
                        "improvement_value_pct": enr.get("improvement_value_pct"),
                        "land_to_building_ratio": enr.get("land_to_building_ratio"),
                        "land_improvement_ratio": enr.get("land_improvement_ratio"),
                        "is_redevelopment_candidate": enr.get("is_redevelopment_candidate"),
                        "price_per_sqft": enr.get("price_per_sqft"),
                        "hold_years": enr.get("hold_years"),
                        "is_long_hold": enr.get("is_long_hold"),
                        "deed_count": enr.get("deed_count"),
                        "prior_sale_date": enr.get("prior_sale_date"),
                        "prior_sale_price": enr.get("prior_sale_price"),
                        "is_flip": enr.get("is_flip"),
                        "flip_profit": enr.get("flip_profit"),
                        "flip_hold_days": enr.get("flip_hold_days"),
                        "permit_count_12m": enr.get("permit_count_12m"),
                        "permit_count_24m": enr.get("permit_count_24m"),
                        "permit_count_36m": enr.get("permit_count_36m"),
                        "permit_value_12m": enr.get("permit_value_12m"),
                        "permit_value_36m": enr.get("permit_value_36m"),
                        "permit_velocity_score": enr.get("permit_velocity_score"),
                        "permit_new_construction": enr.get("permit_new_construction"),
                        "permit_renovation": enr.get("permit_renovation"),
                    },
                    "macro_market": {
                        "pep_population_2024": enr.get("pep_population_2024"),
                        "pep_pop_growth_4y_pct": enr.get("pep_pop_growth_4y_pct"),
                        "pep_net_mig": enr.get("pep_net_mig"),
                        "pep_domestic_mig": enr.get("pep_domestic_mig"),
                        "bps_total_units_2024": enr.get("bps_total_units_2024"),
                        "bps_sf_units_2024": enr.get("bps_sf_units_2024"),
                        "bps_mf_units_2024": enr.get("bps_mf_units_2024"),
                        "bps_yoy_unit_growth_pct": enr.get("bps_yoy_unit_growth_pct"),
                        "qcew_employment": enr.get("qcew_employment"),
                        "qcew_avg_annual_pay": enr.get("qcew_avg_annual_pay"),
                        "qcew_yoy_emp_chg_pct": enr.get("qcew_yoy_emp_chg_pct"),
                        "irs_avg_agi": enr.get("irs_avg_agi"),
                        "irs_net_mig_people": enr.get("irs_net_mig_people"),
                        "irs_net_mig_agi_k": enr.get("irs_net_mig_agi_k"),
                        "saipe_poverty_pct_all": enr.get("saipe_poverty_pct_all"),
                        "saipe_median_hh_income": enr.get("saipe_median_hh_income"),
                        "fdic_county_branches": enr.get("fdic_county_branches"),
                        "zbp_establishments": enr.get("zbp_establishments"),
                        "zbp_avg_annual_pay": enr.get("zbp_avg_annual_pay"),
                    },
                    "market_pricing": {
                        "zhvi_latest": enr.get("zhvi_latest"),
                        "zhvi_as_of": enr.get("zhvi_as_of"),
                        "zhvi_1y_pct": enr.get("zhvi_1y_pct"),
                        "zhvi_5y_pct": enr.get("zhvi_5y_pct"),
                        "zori_latest": enr.get("zori_latest"),
                        "zori_as_of": enr.get("zori_as_of"),
                        "zori_1y_pct": enr.get("zori_1y_pct"),
                        "fhfa_hpi_latest": enr.get("fhfa_hpi_latest"),
                        "fhfa_hpi_year": enr.get("fhfa_hpi_year"),
                        "fhfa_hpi_1y_pct": enr.get("fhfa_hpi_1y_pct"),
                        "fhfa_hpi_5y_pct": enr.get("fhfa_hpi_5y_pct"),
                        "fhfa_hpi_10y_pct": enr.get("fhfa_hpi_10y_pct"),
                    },
                    "infrastructure_env": {
                        "walkability_index": enr.get("walkability_index"),
                        "walkability_tier": enr.get("walkability_tier"),
                        "distress_score": enr.get("distress_score"),
                        "distress_percentile": enr.get("distress_percentile"),
                        "acs_bachelors_plus_pct": enr.get("acs_bachelors_plus_pct"),
                        "acs_broadband_pct": enr.get("acs_broadband_pct"),
                        "acs_poverty_pct": enr.get("acs_poverty_pct"),
                        "nfip_claim_count": enr.get("nfip_claim_count"),
                        "nfip_total_paid_usd": enr.get("nfip_total_paid_usd"),
                        "aqi_median": enr.get("aqi_median"),
                        "aqi_unhealthy_days": enr.get("aqi_unhealthy_days"),
                        "nearest_airport_mi": enr.get("nearest_airport_mi"),
                        "nearest_airport_name": enr.get("nearest_airport_name"),
                        "nearest_scheduled_airport_mi": enr.get("nearest_scheduled_airport_mi"),
                        "nearest_scheduled_airport_name": enr.get("nearest_scheduled_airport_name"),
                        "has_superfund_nearby": enr.get("has_superfund_nearby"),
                        "nearest_superfund_mi": enr.get("nearest_superfund_mi"),
                        "nearest_superfund_name": enr.get("nearest_superfund_name"),
                        "nearest_data_center_mi": enr.get("nearest_data_center_mi"),
                        "nearest_data_center_name": enr.get("nearest_data_center_name"),
                        "nearest_data_center_stage": enr.get("nearest_data_center_stage"),
                        "data_center_count": enr.get("data_center_count"),
                    },
                    "cmbs_debt": (
                        {
                            "has_cmbs_loan": True,
                            "deal_name": enr.get("cmbs_deal_name"),
                            "loan_balance": enr.get("cmbs_loan_balance"),
                            "note_rate": enr.get("cmbs_note_rate"),
                            "maturity_date": enr.get("cmbs_maturity_date"),
                            "is_watchlist": enr.get("cmbs_is_watchlist"),
                            "is_specially_serviced": enr.get("cmbs_is_specially_serviced"),
                            "borrower_name": enr.get("cmbs_borrower_name"),
                            "sponsor_name": enr.get("cmbs_sponsor_name"),
                            "current_noi": enr.get("cmbs_current_noi"),
                            "occupancy": enr.get("cmbs_occupancy"),
                        }
                        if enr.get("has_cmbs_loan")
                        else None
                    ),
                    "valuation_deal": {
                        "avm_value": enr.get("avm_value"),
                        "avm_confidence": enr.get("avm_confidence"),
                        "avm_method": enr.get("avm_method"),
                        "avm_vs_assessed_pct": enr.get("avm_vs_assessed_pct"),
                        "deal_score": enr.get("deal_score"),
                        "deal_tier": enr.get("deal_tier"),
                    },
                    "owner_portfolio": {
                        "parcel_count": enr.get("owner_portfolio_parcels"),
                        "total_assessed_value": enr.get("owner_portfolio_assessed_total"),
                        "portfolio_tier": enr.get("owner_portfolio_tier"),
                    },
                    "amenities_districts": {
                        "nearest_school_mi": enr.get("nearest_school_mi"),
                        "nearest_school_name": enr.get("nearest_school_name"),
                        "nearest_hospital_mi": enr.get("nearest_hospital_mi"),
                        "nearest_hospital_name": enr.get("nearest_hospital_name"),
                        "nearest_ems_mi": enr.get("nearest_ems_mi"),
                        "nearest_ems_name": enr.get("nearest_ems_name"),
                        "nearest_college_mi": enr.get("nearest_college_mi"),
                        "nearest_college_name": enr.get("nearest_college_name"),
                        "congressional_district": enr.get("congressional_district"),
                        "state_senate_district": enr.get("state_senate_district"),
                        "state_house_district": enr.get("state_house_district"),
                        "school_district_name": enr.get("school_district_name"),
                    },
                    "health_vulnerability": {
                        "svi_overall": enr.get("svi_overall"),
                        "svi_socioeconomic": enr.get("svi_socioeconomic"),
                        "svi_housing_transport": enr.get("svi_housing_transport"),
                        "places_obesity_pct": enr.get("places_obesity_pct"),
                        "places_diabetes_pct": enr.get("places_diabetes_pct"),
                        "places_uninsured_pct": enr.get("places_uninsured_pct"),
                        "places_depression_pct": enr.get("places_depression_pct"),
                        "cms_hospital_count": enr.get("cms_hospital_count"),
                        "cms_hospital_avg_rating": enr.get("cms_hospital_avg_rating"),
                        "cms_nh_count": enr.get("cms_nh_count"),
                        "cms_nh_beds_total": enr.get("cms_nh_beds_total"),
                    },
                    "current_use_and_tenants": {
                        "resolved_current_use": enr.get("resolved_current_use"),
                        "resolved_current_use_category": enr.get("resolved_current_use_category"),
                        "resolved_use_source": enr.get("resolved_use_source"),
                        "primary_tenant_name": enr.get("primary_tenant_name"),
                        "primary_tenant_brand": enr.get("primary_tenant_brand"),
                        "primary_tenant_category": enr.get("primary_tenant_category"),
                        "active_tenant_count": enr.get("active_tenant_count"),
                        "closed_tenant_count": enr.get("closed_tenant_count"),
                        "carwash_status": enr.get("carwash_status"),
                        "planned_project_count": enr.get("planned_project_count"),
                        "latest_planned_project": enr.get("latest_planned_project"),
                        "latest_planned_project_date": enr.get("latest_planned_project_date"),
                    },
                }
        except Exception:
            conn.rollback()
            enrichment_intel = {}

        occupants: list[dict[str, Any]] = []
        try:
            occupants = conn.execute(
                """
                SELECT
                    name, brand_name, primary_category, operating_status,
                    confidence, address, phone, website, match_method, source_id
                FROM enrichment.parcel_occupants
                WHERE canonical_id = %s::uuid
                ORDER BY
                    (operating_status = 'open') DESC,
                    CASE
                        WHEN COALESCE(primary_category, '') IN (
                            'atm', 'money_transfer_service', 'vending_machine', 'kiosk', 'rental_kiosk',
                            'propane_supplier', 'dropbox', 'mailbox', 'ev_charging_station'
                        )
                          OR COALESCE(brand_name, name, '') ~* '(^|\\y)(atm|bitcoin|coinme|coinstar|ecoatm|redbox|western union|moneygram|blue rhino|vinted go)(\\y|$)'
                        THEN 3
                        WHEN COALESCE(primary_category, '') IN ('grocery_store', 'supermarket', 'department_store', 'shopping_mall', 'shopping_center', 'hardware_store', 'home_improvement_store', 'hospital')
                          OR COALESCE(brand_name, name, '') ~* '(harris teeter|wal-?mart|target|publix|food lion|costco|lowe.?s|home depot|whole foods|kroger|ingles|aldi|lidl|wegmans|trader joe)'
                        THEN 0
                        ELSE 1
                    END ASC,
                    (brand_name IS NOT NULL) DESC,
                    confidence DESC NULLS LAST
                LIMIT 40
                """,
                (canonical_id,),
            ).fetchall()
        except Exception:
            conn.rollback()
            occupants = []

        planned_projects: list[dict[str, Any]] = []
        try:
            planned_projects = conn.execute(
                """
                SELECT
                    project_source, project_number, project_name, project_category,
                    project_status, submitted_date, status_date, applicant_or_developer,
                    existing_zoning, proposed_zoning, valuation, units_or_lots, project_url
                FROM enrichment.planned_projects
                WHERE canonical_id = %s::uuid
                ORDER BY COALESCE(submitted_date, status_date) DESC NULLS LAST
                LIMIT 15
                """,
                (canonical_id,),
            ).fetchall()
        except Exception:
            conn.rollback()
            planned_projects = []

        try:
            pol = conn.execute(
                """
                SELECT
                    election_year, pres_dem_pct, pres_rep_pct, pres_margin_r_minus_d, pres_winning_party,
                    gov_dem_pct, gov_rep_pct, gov_margin_r_minus_d,
                    reg_total_voters, reg_dem_pct, reg_rep_pct, reg_unaffiliated_pct, politics_source
                FROM enrichment.county_intel
                WHERE state_fips = %s AND county_fips = %s
                LIMIT 1
                """,
                (parcel["state_fips"], parcel["county_fips"]),
            ).fetchone()
            if pol and pol.get("election_year"):
                enrichment_intel["politics"] = dict(pol)
        except Exception:
            conn.rollback()

        carwash_profile = None
        try:
            cw_rec = conn.execute(
                """
                SELECT
                    carwash_uid, lifecycle_status, wash_format, is_touch_free, has_fuel_ust,
                    format_confidence::float8 AS format_confidence, format_evidence,
                    opened_year, opened_date::text AS opened_date, opened_is_pre_2014,
                    opened_source, opened_confidence::float8 AS opened_confidence,
                    opened_evidence, vintage_cohort,
                    name, brand_name, status_evidence, permit_number, permit_date::text AS permit_date
                FROM enrichment.car_washes
                WHERE canonical_id = %s::uuid
                ORDER BY CASE lifecycle_status WHEN 'active' THEN 1 WHEN 'future_planned' THEN 2 ELSE 3 END
                LIMIT 1
                """,
                (canonical_id,),
            ).fetchone()
            if cw_rec:
                carwash_profile = dict(cw_rec)
                if "current_use_and_tenants" in enrichment_intel:
                    enrichment_intel["current_use_and_tenants"]["carwash_format"] = cw_rec.get("wash_format")
                    enrichment_intel["current_use_and_tenants"]["carwash_is_touch_free"] = cw_rec.get("is_touch_free")
                    enrichment_intel["current_use_and_tenants"]["carwash_has_fuel_ust"] = cw_rec.get("has_fuel_ust")
                    enrichment_intel["current_use_and_tenants"]["carwash_opened_year"] = cw_rec.get("opened_year")
                    enrichment_intel["current_use_and_tenants"]["carwash_vintage_cohort"] = cw_rec.get("vintage_cohort")
        except Exception:
            conn.rollback()

        corporate_parent = None
        try:
            cp_rec = conn.execute(
                """
                SELECT cp.parent_code, cp.parent_name, cp.category, cp.ticker,
                       cp.parcel_count, cp.total_assessed_usd, cp.acquisitions_12m,
                       cpl.matched_owner_name
                FROM identity.corporate_parcel_links AS cpl
                JOIN identity.corporate_parents AS cp ON cp.parent_code = cpl.parent_code
                WHERE cpl.canonical_id = %s::uuid
                LIMIT 1
                """,
                (canonical_id,),
            ).fetchone()
            if cp_rec:
                corporate_parent = dict(cp_rec)
        except Exception:
            conn.rollback()

        county_top_banks: list[dict[str, Any]] = []
        try:
            county_top_banks = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT institution_name, cert, branch_count, total_deposits_usd,
                           market_share_pct::float8 AS market_share_pct,
                           county_total_deposits_usd, county_hhi,
                           deposits_3y_cagr_pct::float8 AS deposits_3y_cagr_pct,
                           rank_in_county, sod_year
                    FROM enrichment.fdic_bank_market_share
                    WHERE state_fips = %s AND county_fips = %s
                    ORDER BY rank_in_county ASC
                    LIMIT 6
                    """,
                    (parcel["state_fips"], parcel["county_fips"]),
                ).fetchall()
            ]
        except Exception:
            conn.rollback()

        opportunity_flags: dict[str, Any] | None = None
        try:
            of_row = conn.execute(
                """
                SELECT
                    is_heir_estate, is_out_of_state_long_hold,
                    is_excess_land_ios, excess_land_coverage_pct::float8 AS excess_land_coverage_pct,
                    is_covered_land_teardown,
                    has_deq_ust, has_deq_dsca_or_hazmat, env_site_label,
                    near_warn_closure_3mi, warn_company_label,
                    nearest_substation_mi::float8 AS nearest_substation_mi,
                    nearest_substation_kv::float8 AS nearest_substation_kv,
                    opportunity_tags, opportunity_score
                FROM enrichment.parcel_opportunity_flags
                WHERE canonical_id = %s::uuid
                LIMIT 1
                """,
                (canonical_id,),
            ).fetchone()
            if of_row:
                opportunity_flags = dict(of_row)
        except Exception:
            conn.rollback()

        growth_forecast_2_3yr: dict[str, Any] | None = None
        try:
            zf_row = None
            if parcel.get("situs_zip5"):
                zf_row = conn.execute(
                    """
                    SELECT
                        zip5, city, baseline_med_income::float8 AS baseline_med_income,
                        baseline_med_home_val::float8 AS baseline_med_home_val,
                        incoming_res_projects, incoming_res_units, builder_landbank_lots,
                        new_sfr_permits_24m, avg_new_sfr_permit_val::float8 AS avg_new_sfr_permit_val,
                        est_new_residents_2_3yr, incoming_wealth_tier, wealth_shift_label,
                        incoming_job_projects, incoming_job_val_usd::float8 AS incoming_job_val_usd,
                        est_new_jobs_2_3yr, warn_jobs_lost_2026, net_jobs_2_3yr,
                        incoming_retail_projects, incoming_retail_val_usd::float8 AS incoming_retail_val_usd,
                        retail_expander_buys_12m, stip_highway_projects,
                        growth_forecast_score, forecast_tier, top_catalysts_json
                    FROM enrichment.zip_growth_forecast_2_3yr
                    WHERE zip5 = %s
                    LIMIT 1
                    """,
                    (parcel["situs_zip5"],),
                ).fetchone()
            nearby_pipeline = []
            if parcel.get("longitude") is not None and parcel.get("latitude") is not None:
                nearby_pipeline = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT
                            project_name, growth_pillar, wealth_tier, project_status,
                            units_or_lots, est_jobs_created, est_new_residents,
                            valuation::float8 AS valuation, est_delivery_window,
                            applicant_or_developer, project_source,
                            ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
                        FROM enrichment.planned_projects
                        WHERE state_fips = '37' AND geom IS NOT NULL AND growth_pillar IS NOT NULL
                          AND COALESCE(submitted_date, status_date, CURRENT_DATE) >= '2023-01-01'
                          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 4828)
                        ORDER BY
                            COALESCE(valuation, 0) DESC,
                            COALESCE(units_or_lots, 0) DESC,
                            dist_mi ASC
                        LIMIT 8
                        """,
                        (parcel["longitude"], parcel["latitude"], parcel["longitude"], parcel["latitude"]),
                    ).fetchall()
                ]
            if zf_row or nearby_pipeline:
                growth_forecast_2_3yr = {
                    "zip_scorecard": dict(zf_row) if zf_row else None,
                    "nearby_pipeline_3mi": nearby_pipeline,
                }
        except Exception:
            conn.rollback()

        use_components: dict[str, Any] | None = None
        try:
            comp_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT
                        component_id, project_uid, horizon, lifecycle_stage,
                        component_use, sub_use, units_or_spaces, unit_label,
                        area_sqft::float8 AS area_sqft, area_acres::float8 AS area_acres,
                        floor_range, access_type, affordability_notes, delivery_window,
                        effective_from::text AS effective_from,
                        source_kind, source_ref, evidence_text,
                        confidence::float8 AS confidence
                    FROM core.parcel_use_components
                    WHERE canonical_id = %s::uuid
                    ORDER BY
                        CASE horizon WHEN 'planned' THEN 1 WHEN 'existing' THEN 2 ELSE 3 END,
                        COALESCE(units_or_spaces, 0) DESC,
                        COALESCE(area_sqft, 0) DESC,
                        component_use ASC
                    LIMIT 30
                    """,
                    (canonical_id,),
                ).fetchall()
            ]
            if comp_rows:
                use_components = {
                    "existing": [c for c in comp_rows if c["horizon"] == "existing"],
                    "planned": [c for c in comp_rows if c["horizon"] == "planned"],
                    "archived": [c for c in comp_rows if c["horizon"] == "archived"],
                    "use_mix_summary": parcel.get("use_mix_summary"),
                    "planned_use_mix_summary": parcel.get("planned_use_mix_summary"),
                }
        except Exception:
            conn.rollback()

        parcel_lineage: list[dict[str, Any]] = []
        try:
            parcel_lineage = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT
                        l.lineage_id,
                        l.event_type,
                        l.event_date::text AS event_date,
                        l.group_key,
                        l.from_use,
                        l.to_use,
                        l.summary,
                        l.source_ref,
                        l.parent_canonical_id::text AS parent_canonical_id,
                        l.child_canonical_id::text AS child_canonical_id,
                        l.project_uid,
                        l.confidence::float8 AS confidence,
                        CASE
                            WHEN l.parent_canonical_id = %s::uuid THEN l.child_canonical_id::text
                            ELSE l.parent_canonical_id::text
                        END AS related_canonical_id,
                        rp.situs_address AS related_address,
                        rp.use_category AS related_use_category
                    FROM core.parcel_lineage l
                    LEFT JOIN core.parcels rp
                      ON rp.canonical_id = CASE
                            WHEN l.parent_canonical_id = %s::uuid THEN l.child_canonical_id
                            ELSE l.parent_canonical_id
                         END
                    WHERE l.parent_canonical_id = %s::uuid OR l.child_canonical_id = %s::uuid
                    ORDER BY
                        CASE l.event_type WHEN 'redevelopment_transition' THEN 1 WHEN 'assembly' THEN 2 WHEN 'vertical_condo_split' THEN 3 ELSE 4 END,
                        l.event_date DESC NULLS LAST
                    LIMIT 15
                    """,
                    (canonical_id, canonical_id, canonical_id, canonical_id),
                ).fetchall()
            ]
        except Exception:
            conn.rollback()

        infrastructure_assets: dict[str, Any] | None = None
        try:
            bb_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT
                        billboard_uid, permit_tag, route_name, milepost::float8 AS milepost,
                        milepost_side, in_city_limits, operator_name, operator_group,
                        structure_type, sign_type, face_type, is_digital, is_lighted,
                        total_height_ft::float8 AS total_height_ft,
                        sign_area_sqft::float8 AS sign_area_sqft,
                        nearby_vpd, jurisdiction_status,
                        est_monthly_rent_low, est_monthly_rent_high, scarcity_tier
                    FROM enrichment.billboards
                    WHERE canonical_id = %s::uuid
                    ORDER BY is_digital DESC, est_monthly_rent_high DESC NULLS LAST
                    LIMIT 10
                    """,
                    (canonical_id,),
                ).fetchall()
            ]
            ct_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT
                        tower_uid, fcc_reg_num, lifecycle_status, structure_type,
                        height_agl_ft::float8 AS height_agl_ft,
                        constructed_date::text AS constructed_date,
                        owner_name, towerco_group, owner_phone, owner_email,
                        parcel_owner_is_towerco,
                        est_monthly_rent_low, est_monthly_rent_high
                    FROM enrichment.cell_towers
                    WHERE canonical_id = %s::uuid
                    ORDER BY height_agl_ft DESC NULLS LAST
                    LIMIT 10
                    """,
                    (canonical_id,),
                ).fetchall()
            ]
            ord_row = None
            scity = (parcel.get("situs_city") or "").strip()
            cfips = (parcel.get("county_fips") or "").strip().zfill(3) if parcel.get("county_fips") else None
            if scity:
                ord_row = conn.execute(
                    """
                    SELECT jurisdiction_key, jurisdiction_level, jurisdiction_name,
                           ordinance_status, new_static_allowed, digital_allowed,
                           cap_and_replace_credits, moratorium_since_year,
                           min_spacing_interstate_ft, min_spacing_primary_ft,
                           max_height_ft, max_area_sqft,
                           eligible_zoning_summary, location_rules_summary,
                           permitting_process_steps, ordinance_citation,
                           scarcity_investment_thesis,
                           existing_ncdot_billboards, existing_digital_count
                    FROM enrichment.nc_billboard_ordinances
                    WHERE jurisdiction_level = 'municipality' AND UPPER(jurisdiction_name) = UPPER(%s)
                    LIMIT 1
                    """,
                    (scity,),
                ).fetchone()
            if not ord_row and cfips:
                ord_row = conn.execute(
                    """
                    SELECT jurisdiction_key, jurisdiction_level, jurisdiction_name,
                           ordinance_status, new_static_allowed, digital_allowed,
                           cap_and_replace_credits, moratorium_since_year,
                           min_spacing_interstate_ft, min_spacing_primary_ft,
                           max_height_ft, max_area_sqft,
                           eligible_zoning_summary, location_rules_summary,
                           permitting_process_steps, ordinance_citation,
                           scarcity_investment_thesis,
                           existing_ncdot_billboards, existing_digital_count
                    FROM enrichment.nc_billboard_ordinances
                    WHERE jurisdiction_level = 'county' AND county_fips = %s
                    LIMIT 1
                    """,
                    (cfips,),
                ).fetchone()
            lq_row = conn.execute(
                """
                SELECT quality_score, quality_grade, quality_tier, asset_bucket,
                       location_growth_pts, valuation_pricing_pts, physical_utility_pts,
                       passive_infra_pts, catalyst_incentive_pts, risk_penalty_pts,
                       est_passive_rent_mo, strengths_json, red_flags_json, verdict_summary
                FROM enrichment.listing_quality_scores
                WHERE canonical_id = %s::uuid
                ORDER BY quality_score DESC
                LIMIT 1
                """,
                (canonical_id,),
            ).fetchone()
            if bb_rows or ct_rows or ord_row or lq_row:
                infrastructure_assets = {
                    "billboards": bb_rows,
                    "cell_towers": ct_rows,
                    "billboard_ordinance": dict(ord_row) if ord_row else None,
                    "billboard_eligible_new": bool(parcel.get("billboard_eligible_new")),
                    "listing_quality": dict(lq_row) if lq_row else None,
                }
        except Exception:
            conn.rollback()

        brand_expansion_demand: dict[str, Any] | None = None
        try:
            z5 = parcel.get("situs_zip5")
            if z5:
                ws_brands = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT brand_code, brand_name, sector, likelihood_score, likelihood_tier,
                               nearest_brand_store_mi::float8 AS nearest_brand_store_mi,
                               peer_brands_present_count, rationale
                        FROM enrichment.brand_whitespace_predictions
                        WHERE state_fips = '37' AND zip5 = %s
                        ORDER BY likelihood_score DESC
                        LIMIT 10
                        """,
                        (z5,),
                    ).fetchall()
                ]
                pl_brands = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT brand_code, brand_name, sector, status, location_name, address,
                               evidence_source, event_date::text AS event_date, valuation::float8 AS valuation
                        FROM enrichment.brand_locations
                        WHERE state_fips = '37' AND zip5 = %s AND status IN ('planned_announced', 'recent_opening')
                        ORDER BY event_date DESC NULLS LAST
                        LIMIT 10
                        """,
                        (z5,),
                    ).fetchall()
                ]
                if ws_brands or pl_brands:
                    brand_expansion_demand = {
                        "zip5": z5,
                        "predicted_whitespace_brands": ws_brands,
                        "planned_announced_in_zip": pl_brands,
                    }
        except Exception:
            conn.rollback()

        # Enrich parcel dict with full raw zoning code & overlays (e.g. N1-C(HDO) + ['HDO'])
        if zoning_rows:
            parcel["zoning_raw_code"] = zoning_rows[0].get("raw_code") or parcel.get("zoning_code")
            parcel["zoning_overlays"] = zoning_rows[0].get("overlay_codes") or []

        # Local Historic District (HDO / Landmark), CAMA Building Conditions, Community Floodplain & Nearby New-Build Blueprints
        local_historic: dict[str, Any] | None = None
        building_conditions: dict[str, Any] | None = None
        community_floodplain: dict[str, Any] | None = None
        nearby_new_build_blueprints: dict[str, Any] | None = None
        try:
            lh_row = conn.execute(
                """
                SELECT district_name, municipality, overlay_code, zoning_raw_code,
                       is_surveyed_contributing, is_local_landmark, survey_code,
                       survey_height_ft::float8 AS survey_height_ft,
                       demo_stay_risk, demo_delay_days, design_standards_url,
                       agendas_url, guidance_summary, source_id
                FROM enrichment.local_historic_parcels
                WHERE canonical_id = %s::uuid
                """,
                (canonical_id,),
            ).fetchone()
            if lh_row:
                local_historic = dict(lh_row)
            elif zoning_rows:
                ovs = [str(o) for o in (zoning_rows[0].get("overlay_codes") or [])]
                hdo_ovs = [o for o in ovs if "HDO" in o.upper() or "HISTORIC" in o.upper() or o.upper().startswith("HOD")]
                if hdo_ovs:
                    local_historic = {
                        "district_name": hdo_ovs[0],
                        "overlay_code": hdo_ovs[0],
                        "zoning_raw_code": zoning_rows[0].get("raw_code"),
                        "is_surveyed_contributing": False,
                        "is_local_landmark": False,
                        "demo_stay_risk": "hdo_design_review",
                        "demo_delay_days": 365,
                        "guidance_summary": f"Parcel carries local historic zoning overlay {zoning_rows[0].get('raw_code')}. Exterior changes, new builds, and demolitions require Historic District Commission review.",
                    }
        except Exception:
            conn.rollback()

        try:
            bc_row = conn.execute(
                """
                SELECT building_count, finished_sqft, total_sqft, base_area_sqft,
                       garage_sqft, carport_sqft, bedrooms, full_baths, half_baths,
                       story_height, building_type, building_category,
                       exterior_wall, interior_wall, roof_cover, foundation_type,
                       frame_type, heat_type, heat_fuel, ac_type, grade,
                       year_built, effective_year_built, fireplaces,
                       residential_units, commercial_units,
                       asbestos_era_risk, lead_paint_era_flag, crawlspace_flag,
                       condition_summary, source_id
                FROM enrichment.parcel_building_conditions
                WHERE canonical_id = %s::uuid
                """,
                (canonical_id,),
            ).fetchone()
            if bc_row:
                building_conditions = dict(bc_row)
                if not parcel.get("building_sqft") and bc_row.get("finished_sqft"):
                    parcel["building_sqft"] = bc_row["finished_sqft"]
        except Exception:
            conn.rollback()

        try:
            cf_row = conn.execute(
                """
                SELECT in_community_floodplain, in_community_floodway, zone_label, source_id
                FROM enrichment.community_floodplain_flags
                WHERE canonical_id = %s::uuid
                """,
                (canonical_id,),
            ).fetchone()
            if cf_row:
                community_floodplain = dict(cf_row)
        except Exception:
            conn.rollback()

        try:
            lon = parcel.get("longitude")
            lat = parcel.get("latitude")
            if lon is not None and lat is not None:
                lon_f, lat_f = float(lon), float(lat)
                nb_permits = conn.execute(
                    """
                    SELECT
                        nb.canonical_id::text AS canonical_id, nb.address, nb.permit_number,
                        nb.work_category, nb.type_of_work, nb.permit_status,
                        nb.issue_date, nb.completion_date,
                        nb.heated_sqft, nb.total_sqft,
                        nb.declared_cost_usd::float8 AS declared_cost_usd,
                        nb.cost_per_sqft::float8 AS cost_per_sqft,
                        nb.units, nb.zoning_code, nb.description_of_work,
                        nb.accela_lookup_url,
                        ROUND((ST_Distance(nb.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 3) AS distance_miles
                    FROM enrichment.new_build_blueprints nb
                    WHERE nb.state_fips = %s
                      AND nb.geom IS NOT NULL
                      AND nb.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                      AND ST_DWithin(nb.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 650)
                    ORDER BY (nb.work_category IN ('new_build', 'demolition')) DESC, distance_miles ASC, nb.issue_date DESC NULLS LAST
                    LIMIT 10
                    """,
                    (lon_f, lat_f, parcel["state_fips"], lon_f - 0.008, lat_f - 0.007, lon_f + 0.008, lat_f + 0.007, lon_f, lat_f),
                ).fetchall()

                completed_nb = conn.execute(
                    """
                    SELECT
                        p.canonical_id::text AS canonical_id, p.situs_address, p.year_built,
                        p.lot_sqft::float8 AS lot_sqft,
                        COALESCE(bc.finished_sqft, p.building_sqft::int) AS finished_sqft,
                        bc.story_height, bc.bedrooms, bc.full_baths, bc.exterior_wall,
                        bc.roof_cover, bc.grade,
                        p.assessed_total::float8 AS assessed_total,
                        p.last_sale_price::float8 AS last_sale_price,
                        p.last_sale_date,
                        ROUND((ST_Distance(p.centroid::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 3) AS distance_miles
                    FROM core.parcels p
                    LEFT JOIN enrichment.parcel_building_conditions bc ON bc.canonical_id = p.canonical_id
                    WHERE p.state_fips = %s
                      AND p.canonical_id <> %s::uuid
                      AND p.year_built >= 2016
                      AND p.use_category IN ('residential', 'multifamily')
                      AND p.centroid IS NOT NULL
                      AND p.centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                      AND ST_DWithin(p.centroid::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 450)
                    ORDER BY distance_miles ASC, p.year_built DESC
                    LIMIT 8
                    """,
                    (lon_f, lat_f, parcel["state_fips"], canonical_id, lon_f - 0.006, lat_f - 0.005, lon_f + 0.006, lat_f + 0.005, lon_f, lat_f),
                ).fetchall()

                if nb_permits or completed_nb:
                    nearby_new_build_blueprints = {
                        "recent_permits": nb_permits,
                        "completed_new_builds": completed_nb,
                    }
        except Exception:
            conn.rollback()

        # Statewide NC Internet Access, ISPs & Speeds (instant O(1) H3 Level-8 lookup!)
        internet_broadband: dict[str, Any] | None = None
        try:
            if parcel.get("state_fips") == "37" and parcel.get("latitude") is not None and parcel.get("longitude") is not None:
                from pzil.collect.nc_broadband import lookup_parcel_broadband

                internet_broadband = lookup_parcel_broadband(
                    conn, float(parcel["latitude"]), float(parcel["longitude"])
                )
        except Exception:
            conn.rollback()

        # Statewide NC Power, Grid & Electrification Profile (Utility, EIA-861 Rates/SAIDI, HV Tx, Planned Solar/BESS, EV DCFC, NatGas)
        power_grid: dict[str, Any] | None = None
        try:
            if parcel.get("state_fips") == "37" and parcel.get("latitude") is not None and parcel.get("longitude") is not None:
                from pzil.collect.nc_power_grid import lookup_parcel_power_grid

                power_grid = lookup_parcel_power_grid(
                    conn,
                    float(parcel["latitude"]),
                    float(parcel["longitude"]),
                    canonical_id=parcel.get("canonical_id"),
                )
        except Exception:
            conn.rollback()

        # Schema 37: Statewide NC Public Assistance, Subsidized Housing, SNAP Ratio, Shelters & Non-Profit Land
        public_assistance: dict[str, Any] | None = None
        try:
            if parcel.get("state_fips") == "37" and parcel.get("latitude") is not None and parcel.get("longitude") is not None:
                from pzil.collect.nc_public_assistance import lookup_parcel_public_assistance

                public_assistance = lookup_parcel_public_assistance(
                    conn,
                    float(parcel["latitude"]),
                    float(parcel["longitude"]),
                    canonical_id=parcel.get("canonical_id"),
                    tract_geoid=parcel.get("tract_geoid"),
                )
        except Exception:
            conn.rollback()

        # Schema 38: Alternative Micro-Location Alpha (ISO Fire Distance, Hospitals, CATS Transit, EPA TRI, 311 Pulse)
        alt_microlocation: dict[str, Any] | None = None
        try:
            if parcel.get("state_fips") == "37" and parcel.get("latitude") is not None and parcel.get("longitude") is not None:
                from pzil.collect.nc_alt_microlocation import lookup_parcel_alt_microlocation

                alt_microlocation = lookup_parcel_alt_microlocation(
                    conn,
                    float(parcel["latitude"]),
                    float(parcel["longitude"]),
                )
        except Exception:
            conn.rollback()

        # Schema 39: Retail Tenant Quality Index & Commercial NNN Rent Correlation (1-mi / 2-mi Pawn/Vape vs Prime Anchors)
        retail_quality: dict[str, Any] | None = None
        try:
            if parcel.get("state_fips") == "37" and parcel.get("latitude") is not None and parcel.get("longitude") is not None:
                from pzil.analysis.retail_quality import lookup_parcel_retail_quality

                retail_quality = lookup_parcel_retail_quality(
                    conn,
                    float(parcel["latitude"]),
                    float(parcel["longitude"]),
                    tract_geoid=parcel.get("tract_geoid"),
                )
        except Exception:
            conn.rollback()

    return {
        "parcel": parcel,
        "enrichment": enrichment_intel,
        "local_historic": local_historic,
        "building_conditions": building_conditions,
        "community_floodplain": community_floodplain,
        "nearby_new_build_blueprints": nearby_new_build_blueprints,
        "internet_broadband": internet_broadband,
        "power_grid": power_grid,
        "public_assistance": public_assistance,
        "alt_microlocation": alt_microlocation,
        "retail_quality": retail_quality,
        "carwash_profile": carwash_profile,
        "corporate_parent": corporate_parent,
        "county_top_banks": county_top_banks,
        "opportunity_flags": opportunity_flags,
        "growth_forecast_2_3yr": growth_forecast_2_3yr,
        "use_components": use_components,
        "parcel_lineage": parcel_lineage,
        "infrastructure_assets": infrastructure_assets,
        "brand_expansion_demand": brand_expansion_demand,
        "occupants": occupants,
        "planned_projects": planned_projects,
        "listings": listings,
        "ownership_history": ownership_history,
        "provenance": {
            "source_id": parcel["source_id"],
            "effective_date": parcel["effective_date"],
            "retrieved_at": parcel["retrieved_at"],
            "built_at": parcel["built_at"],
            "served_at": parcel["served_at"],
            "build_id": parcel["build_id"],
        },
        "zoning": zoning_rows,
        "transfers": transfers,
        "permits": permits,
        "code_violations": violations,
        "census_tract_context": census,
        "identity_links": identity_links,
    }


def find_comps(
    db: Database,
    canonical_id: str,
    *,
    radius_miles: float = 1.0,
    days: int = 365,
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Finds comparable single-parcel sales prioritized by neighborhood proximity, same asset class, physical scale, and recency."""
    import math

    rad = max(0.1, min(float(radius_miles), 25.0))
    meters = rad * 1609.344
    lim = max(1, min(int(limit), 50))
    lookback_days = max(30, min(int(days), 3650))

    with db.connection() as conn:
        subj = conn.execute(
            """
            SELECT
                state_fips, county_fips, centroid,
                ST_X(centroid) AS lon, ST_Y(centroid) AS lat,
                use_category, property_class, zoning_code,
                census_tract_geoid, situs_zip5,
                lot_sqft::float8 AS lot_sqft,
                building_sqft::float8 AS building_sqft,
                year_built,
                assessed_total::float8 AS assessed_total
            FROM core.parcels
            WHERE canonical_id = %s::uuid
            """,
            (canonical_id,),
        ).fetchone()
        if not subj or not subj["centroid"] or subj["lon"] is None or subj["lat"] is None:
            return []

        lat = float(subj["lat"])
        lon = float(subj["lon"])
        lat_buf = (rad / 69.0) * 1.08
        lon_buf = (rad / max(20.0, 69.0 * math.cos(math.radians(lat)))) * 1.08
        min_price = 10000 if subj["use_category"] in ("vacant", "agricultural") else 25000

        def _fetch_candidates(use_cats: list[str] | None) -> list[dict[str, Any]]:
            use_clause = "AND p.use_category = ANY(%s)" if use_cats else ""
            params: list[Any] = [
                lon, lat,
                subj["state_fips"],
                canonical_id,
                lon - lon_buf, lat - lat_buf, lon + lon_buf, lat + lat_buf,
                min_price,
                lookback_days,
                lon, lat, meters,
            ]
            if use_cats:
                params.append(use_cats)
            return conn.execute(
                f"""
                SELECT
                    p.canonical_id::text AS canonical_id,
                    p.county_fips, p.parcel_id, p.situs_address, p.situs_city,
                    p.last_sale_date, p.last_sale_price, p.last_sale_price_basis,
                    p.lot_sqft, p.building_sqft, p.year_built, p.zoning_code, p.assessed_total,
                    p.use_category, p.property_class, p.census_tract_geoid, p.situs_zip5,
                    p.latitude, p.longitude,
                    (CURRENT_DATE - p.last_sale_date) AS sale_age_days,
                    ROUND((ST_Distance(p.centroid::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 3) AS distance_miles
                FROM core.parcels AS p
                WHERE p.state_fips = %s
                  AND p.canonical_id <> %s::uuid
                  AND p.centroid IS NOT NULL
                  AND p.centroid && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                  AND p.last_sale_price IS NOT NULL
                  AND p.last_sale_price >= %s
                  AND (p.assessed_total IS NULL OR p.assessed_total < 100000 OR p.last_sale_price >= p.assessed_total * 0.25)
                  AND COALESCE(p.last_transfer_parcel_count, 1) = 1
                  AND p.last_sale_date >= (CURRENT_DATE - (%s || ' days')::interval)
                  AND ST_DWithin(p.centroid::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)
                  {use_clause}
                ORDER BY distance_miles ASC, p.last_sale_date DESC
                LIMIT 400
                """,
                params,
            ).fetchall()

        subj_use = subj["use_category"]
        rows = _fetch_candidates([subj_use]) if subj_use else _fetch_candidates(None)
        if subj_use and len(rows) < min(lim, 5):
            compat_map = {
                "mixed_use": ["mixed_use", "commercial", "multifamily"],
                "commercial": ["commercial", "mixed_use"],
                "multifamily": ["multifamily", "mixed_use", "residential"],
                "industrial": ["industrial", "commercial"],
                "residential": ["residential", "multifamily"],
                "vacant": ["vacant", "agricultural"],
            }
            compat = compat_map.get(subj_use)
            if compat:
                rows = _fetch_candidates(compat)
            if len(rows) < min(lim, 3):
                rows = _fetch_candidates(None)

    subj_lot = float(subj["lot_sqft"]) if subj["lot_sqft"] else None
    subj_bldg = float(subj["building_sqft"]) if subj["building_sqft"] else None
    subj_val = float(subj["assessed_total"]) if subj["assessed_total"] else None
    subj_cls = (subj["property_class"] or "").strip().upper()
    subj_zone = (subj["zoning_code"] or "").strip().upper()
    subj_tract = subj["census_tract_geoid"]

    def _ratio_sim(a: float | None, b: float | None) -> float:
        if not a or not b or a <= 0 or b <= 0:
            return 0.5
        return min(a, b) / max(a, b)

    scored: list[dict[str, Any]] = []
    for r in rows:
        dist = float(r["distance_miles"] or 0.0)
        same_tract = bool(subj_tract and r["census_tract_geoid"] == subj_tract)
        same_neighborhood = same_tract or dist <= 0.50

        # 1. Proximity & neighborhood (up to 48 pts)
        prox_pts = 40.0 * math.exp(-dist / 0.55)
        if same_tract:
            prox_pts += 8.0
        if subj_zone and (r["zoning_code"] or "").strip().upper() == subj_zone:
            prox_pts += 4.0
        prox_pts = min(48.0, prox_pts)

        # 2. Asset class & physical scale similarity (up to 34 pts)
        cls_pts = 0.0
        cand_cls = (r["property_class"] or "").strip().upper()
        if subj_use and r["use_category"] == subj_use:
            cls_pts += 6.0
        if subj_cls and cand_cls == subj_cls:
            cls_pts += 6.0
        elif not subj_cls:
            cls_pts += 3.0

        cand_lot = float(r["lot_sqft"]) if r["lot_sqft"] else None
        cand_bldg = float(r["building_sqft"]) if r["building_sqft"] else None
        cand_val = float(r["assessed_total"]) if r["assessed_total"] else None
        lot_pts = 10.0 * _ratio_sim(subj_lot, cand_lot)
        scale_pts = (
            12.0 * _ratio_sim(subj_bldg, cand_bldg)
            if (subj_bldg and cand_bldg)
            else 12.0 * _ratio_sim(subj_val, cand_val)
        )
        phys_pts = cls_pts + lot_pts + scale_pts

        # 3. Recency (up to 18 pts)
        age = max(0, int(r["sale_age_days"] or 0))
        rec_pts = 18.0 * max(0.0, 1.0 - (age / max(float(lookback_days), 365.0)))

        total_score = round(min(100.0, prox_pts + phys_pts + rec_pts), 1)
        out = dict(r)
        out.pop("sale_age_days", None)
        out["comp_score"] = total_score
        out["same_neighborhood"] = same_neighborhood
        scored.append(out)

    # Sort primarily by appraisal similarity score, preferring same-neighborhood & closer comps on ties
    scored.sort(key=lambda c: (-c["comp_score"], float(c["distance_miles"] or 99.0)))
    return scored[:lim]


def evaluate_rule_atlas_from_db(
    db: Database,
    *,
    jurisdiction_id: str,
    project_type: str,
    district: str | None,
    inputs: dict[str, Any],
    split_zoned: bool | None = None,
    overlays: list[str] | None = None,
    canonical_id: str | None = None,
    save_receipt: bool = False,
) -> dict[str, Any]:
    """Loads the active Rule Atlas bundle from Postgres and runs deterministic evaluation."""
    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT b.bundle_json, r.release_state
            FROM rule_atlas.bundle_releases AS r
            JOIN rule_atlas.bundles AS b ON b.digest = r.bundle_digest
            WHERE r.jurisdiction_id = %s
              AND r.project_type = %s
              AND r.release_state IN ('served', 'shadow')
            ORDER BY (r.release_state = 'served') DESC, r.released_at DESC
            LIMIT 1
            """,
            (jurisdiction_id, project_type),
        ).fetchone()
        if not row:
            return {
                "error": f"No active Rule Atlas bundle for jurisdiction={jurisdiction_id!r}, project_type={project_type!r}"
            }
        bundle = row["bundle_json"]
        if isinstance(bundle, str):
            bundle = json.loads(bundle)

        result = evaluate_bundle(
            bundle,
            project_type=project_type,
            district=district,
            inputs=inputs,
            split_zoned=split_zoned,
            overlays=overlays,
        ).to_dict()
        result["release_state"] = row["release_state"]

        if save_receipt:
            conn.execute(
                """
                INSERT INTO rule_atlas.evaluations (
                    canonical_id, jurisdiction_id, project_type, bundle_digest,
                    verdict, scope_reason, inputs_json, results_json, receipt_sha256
                )
                VALUES (%s::uuid, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s)
                """,
                (
                    canonical_id,
                    jurisdiction_id,
                    project_type,
                    result["bundle_digest"],
                    result["verdict"],
                    result["scope_reason"],
                    json.dumps(inputs, default=str),
                    json.dumps(result, default=str),
                    result["receipt_sha256"],
                ),
            )
            conn.commit()
    return result


def resolve_owner_portfolio(db: Database, owner_query: str, *, state_fips: str = "37", limit: int = 50) -> dict[str, Any]:
    """Returns parcels and identity-graph person links matching an owner name or mailing entity."""
    norm = normalize_owner_name(owner_query)
    if not norm:
        return {"entities": [], "parcels": []}
    st = state_fips.zfill(2)
    with db.connection() as conn:
        entities = conn.execute(
            """
            SELECT
                e.entity_id::text AS entity_id, e.entity_name, e.entity_kind,
                e.primary_addr_norm, e.sos_id, e.parcel_count, e.total_assessed_usd,
                COALESCE(
                    json_agg(
                        json_build_object(
                            'person_name', l.person_name,
                            'link_kind', l.link_kind,
                            'confidence', l.confidence,
                            'evidence_source', l.evidence_source
                        )
                    ) FILTER (WHERE l.link_id IS NOT NULL),
                    '[]'::json
                ) AS linked_persons
            FROM identity.entities AS e
            LEFT JOIN identity.links AS l ON l.entity_id = e.entity_id
            WHERE e.state_fips = %s AND e.entity_name_norm ILIKE %s
            GROUP BY e.entity_id
            ORDER BY e.parcel_count DESC
            LIMIT 20
            """,
            (st, f"%{norm}%"),
        ).fetchall()

        parcels = conn.execute(
            """
            SELECT
                canonical_id::text AS canonical_id, county_fips, parcel_id,
                situs_address, situs_city, owner_name, assessed_total,
                lot_acres, zoning_code, last_sale_date, last_sale_price
            FROM core.parcels
            WHERE state_fips = %s AND owner_name_norm ILIKE %s
            ORDER BY assessed_total DESC NULLS LAST
            LIMIT %s
            """,
            (st, f"%{norm}%", max(1, min(limit, 100))),
        ).fetchall()

    return {"query": owner_query, "state_fips": st, "entities": entities, "parcels": parcels}


def get_data_freshness(db: Database) -> dict[str, Any]:
    """Returns serving build versions, source health breakdown, and recent pull counts."""
    with db.connection() as conn:
        builds = conn.execute(
            """
            SELECT build_id, state_fips, status, parcel_count, started_at, finished_at
            FROM ops.build_runs
            ORDER BY started_at DESC
            LIMIT 10
            """
        ).fetchall()
        sources = conn.execute(
            """
            SELECT state_fips, feature_type, enabled, status, COUNT(*)::int AS count,
                   MAX(last_success_at) AS newest_pull
            FROM ops.sources
            GROUP BY state_fips, feature_type, enabled, status
            ORDER BY state_fips, feature_type
            """
        ).fetchall()
        ra = conn.execute(
            """
            SELECT jurisdiction_id, project_type, release_state, bundle_digest, released_at
            FROM rule_atlas.bundle_releases
            WHERE release_state IN ('served', 'shadow')
            ORDER BY jurisdiction_id, project_type
            """
        ).fetchall()
    return {"builds": builds, "sources_summary": sources, "rule_atlas_releases": ra}


def list_building_code_docs(db: Database, *, state_fips: str = "37") -> list[dict[str, Any]]:
    """Lists all ingested state building code volumes & statutes with hashes and section counts."""
    with db.connection() as conn:
        return conn.execute(
            """
            SELECT
                doc_id, state_fips, code_family, edition, title, authority,
                source_url, content_type, sha256, byte_size, page_count, section_count, retrieved_at
            FROM codes.documents
            WHERE state_fips = %s
            ORDER BY code_family, doc_id
            """,
            (state_fips.strip().zfill(2),),
        ).fetchall()


def search_building_codes(
    db: Database,
    query: str,
    *,
    state_fips: str = "37",
    code_family: str | None = None,
    limit: int = 15,
) -> list[dict[str, Any]]:
    """Full-text & section-reference search over official NC (or regional) building codes & statutes."""
    q = (query or "").strip()
    if not q:
        return []
    st = state_fips.strip().zfill(2)
    lim = max(1, min(int(limit), 50))
    clauses = ["s.state_fips = %s", "(s.tsv @@ websearch_to_tsquery('english', %s) OR s.section_ref ILIKE %s)"]
    params: list[Any] = [q, st, q, f"%{q}%"]
    if code_family and code_family.lower() != "all":
        clauses.append("s.code_family = %s")
        params.append(code_family.strip().lower())
    params.append(lim)

    sql = f"""
        SELECT
            s.section_uid,
            s.doc_id,
            s.state_fips,
            s.code_family,
            s.section_ref,
            s.heading,
            s.page_start,
            left(s.body_text, 1200) AS excerpt,
            d.title AS doc_title,
            d.edition,
            d.authority,
            d.source_url,
            d.sha256 AS doc_sha256,
            ts_rank_cd(s.tsv, websearch_to_tsquery('english', %s)) AS rank
        FROM codes.sections AS s
        JOIN codes.documents AS d ON d.doc_id = s.doc_id
        WHERE {' AND '.join(clauses)}
        ORDER BY rank DESC, s.ordinal ASC
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


COMMERCIAL_ASSET_CLASSES = ("commercial", "industrial", "retail", "office", "mixed_use", "multifamily", "land", "special_purpose")


def search_listings(
    db: Database,
    *,
    state_fips: str = "37",
    asset_class: str | None = None,
    listing_type: str | None = None,
    quality_tier: str | None = None,
    infra_only: bool = False,
    sort_by: str = "recent",
    status: str | None = "active",
    q: str | None = None,
    address: str | None = None,
    city: str | None = None,
    agent: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Search active & historical residential, commercial, and industrial listings with quality grade, passive infra, agent, price, URL, and parcel link."""
    clauses = ["1=1"]
    params: list[Any] = []
    if state_fips and state_fips.upper() != "ALL":
        clauses.append("l.state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if status and status.lower() != "all":
        clauses.append("l.status = %s")
        params.append(status.strip().lower())
    if asset_class and asset_class.lower() != "all":
        ac = asset_class.strip().lower()
        if ac in ("commercial_all", "commercial"):
            clauses.append("l.asset_class = ANY(%s)")
            params.append(["commercial", "retail", "office", "mixed_use"])
        elif ac in ("cre", "commercial_industrial"):
            clauses.append("l.asset_class = ANY(%s)")
            params.append(["commercial", "retail", "office", "mixed_use", "industrial", "multifamily", "land"])
        else:
            clauses.append("l.asset_class = %s")
            params.append(ac)
    if listing_type and listing_type.lower() != "all":
        lt = listing_type.strip().lower()
        if lt == "for_sale":
            clauses.append("l.listing_type IN ('for_sale', 'for_sale_or_lease')")
        elif lt == "for_lease":
            clauses.append("l.listing_type IN ('for_lease', 'for_sale_or_lease', 'sublease')")
        else:
            clauses.append("l.listing_type = %s")
            params.append(lt)
    if quality_tier and quality_tier.lower() != "all":
        qt = quality_tier.strip().lower()
        if qt == "top_tier":
            clauses.append("lq.quality_tier IN ('TROPHY_TOP_TIER', 'TOP_TIER')")
        elif qt == "trophy":
            clauses.append("lq.quality_tier = 'TROPHY_TOP_TIER'")
        elif qt == "solid":
            clauses.append("lq.quality_tier = 'SOLID'")
        elif qt == "mediocre":
            clauses.append("lq.quality_tier IN ('MEDIOCRE', 'PASS_RISK')")
        elif qt == "passive_infra":
            clauses.append("(lq.has_cell_tower = TRUE OR lq.has_billboard = TRUE OR lq.billboard_eligible_new = TRUE)")
    if infra_only:
        clauses.append("(lq.has_cell_tower = TRUE OR lq.has_billboard = TRUE OR lq.billboard_eligible_new = TRUE)")
    if q and q.strip():
        pat = f"%{q.strip()}%"
        clauses.append(
            "(l.address_raw ILIKE %s OR l.city ILIKE %s OR l.zip5 ILIKE %s OR l.headline ILIKE %s "
            "OR l.property_type ILIKE %s OR l.brokerage_name ILIKE %s OR l.agent_name ILIKE %s)"
        )
        params.extend([pat, pat, pat, pat, pat, pat, pat])
    if address:
        clauses.append("(l.address_raw ILIKE %s OR l.address_norm ILIKE %s)")
        pat = f"%{address.strip()}%"
        params.extend([pat, pat])
    if city:
        clauses.append("l.city ILIKE %s")
        params.append(f"%{city.strip()}%")
    if agent:
        clauses.append("(l.agent_name ILIKE %s OR l.brokerage_name ILIKE %s)")
        pat = f"%{agent.strip()}%"
        params.extend([pat, pat])
    if min_price is not None:
        clauses.append("l.asking_price >= %s")
        params.append(min_price)
    if max_price is not None:
        clauses.append("l.asking_price <= %s")
        params.append(max_price)
    if bbox:
        clauses.append("l.geom IS NOT NULL AND l.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)")
        params.extend(list(bbox))

    order_sql = (
        "lq.quality_score DESC NULLS LAST, l.asking_price DESC NULLS LAST"
        if sort_by == "quality" or (quality_tier and quality_tier.lower() != "all") or infra_only
        else "l.last_seen_at DESC, lq.quality_score DESC NULLS LAST, l.asking_price DESC NULLS LAST"
    )
    lim = max(1, min(int(limit), 800))
    params.append(lim)
    sql = f"""
        SELECT
            l.listing_uid, l.source_name, l.source_listing_id, l.mls_number, l.asset_class, l.property_type,
            l.listing_type, l.status, l.asking_price, l.original_price, l.price_per_sqft,
            l.lease_rate_psf, l.lease_type, l.cap_rate, l.noi,
            l.address_raw, l.city, l.state_fips, l.county_fips, l.zip5,
            l.lat, l.lon, l.canonical_id::text AS canonical_id, l.match_method,
            l.match_confidence::float8 AS match_confidence,
            l.building_sqft, l.lot_sqft, l.bedrooms, l.bathrooms, l.units, l.year_built,
            l.zoning_raw, l.agent_name, l.agent_email, l.agent_phone,
            l.brokerage_name, l.brokerage_phone, l.listing_url, l.headline,
            l.listed_date, l.days_on_market, l.first_seen_at, l.last_seen_at, l.source_updated_at,
            p.zoning_code AS parcel_zoning_code, p.owner_name AS parcel_owner_name,
            p.fema_flood_zone AS parcel_flood_zone, p.assessed_total AS parcel_assessed_total,
            lq.quality_score, lq.quality_grade, lq.quality_tier,
            lq.has_cell_tower, lq.has_billboard, lq.billboard_eligible_new,
            lq.est_passive_rent_mo, lq.strengths_json, lq.red_flags_json, lq.verdict_summary
        FROM market.listings AS l
        LEFT JOIN core.parcels AS p ON p.canonical_id = l.canonical_id AND p.state_fips = l.state_fips
        LEFT JOIN enrichment.listing_quality_scores AS lq ON lq.listing_uid = l.listing_uid
        WHERE {' AND '.join(clauses)}
        ORDER BY {order_sql}
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def search_sales(
    db: Database,
    *,
    state_fips: str = "37",
    county_fips: str | None = None,
    address: str | None = None,
    party: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    since_date: str | None = None,
    single_parcel_only: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Search official recorded sales & transfers with multi-parcel safety."""
    clauses = ["1=1"]
    params: list[Any] = []
    if state_fips and state_fips.upper() != "ALL":
        clauses.append("t.state_fips = %s")
        params.append(state_fips.strip().zfill(2))
    if county_fips:
        clauses.append("t.county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    if party:
        clauses.append("(t.grantor_name ILIKE %s OR t.grantee_name ILIKE %s)")
        pat = f"%{party.strip()}%"
        params.extend([pat, pat])
    if address:
        clauses.append("p.situs_address ILIKE %s")
        params.append(f"%{address.strip()}%")
    if min_price is not None:
        clauses.append("t.total_consideration >= %s")
        params.append(min_price)
    if max_price is not None:
        clauses.append("t.total_consideration <= %s")
        params.append(max_price)
    if since_date:
        clauses.append("t.sale_date >= %s::date")
        params.append(since_date.strip())
    if single_parcel_only:
        clauses.append("t.parcel_count = 1")

    lim = max(1, min(int(limit), 200))
    params.append(lim)
    sql = f"""
        SELECT
            t.transfer_id::text AS transfer_id,
            t.state_fips,
            t.county_fips,
            t.instrument_number,
            t.deed_book,
            t.deed_page,
            t.sale_date,
            t.recording_date,
            t.total_consideration,
            t.parcel_count,
            (t.parcel_count > 1) AS is_multi_parcel,
            m.allocated_price,
            m.price_basis,
            t.deed_type,
            t.grantor_name,
            t.grantee_name,
            t.is_arms_length,
            t.source_id,
            m.parcel_id,
            m.canonical_id::text AS canonical_id,
            p.situs_address,
            p.situs_city,
            p.zoning_code,
            p.lot_sqft,
            p.building_sqft,
            p.latitude,
            p.longitude
        FROM core.parcel_transfers AS t
        JOIN core.parcel_transfer_members AS m ON m.transfer_id = t.transfer_id
        LEFT JOIN core.parcels AS p
          ON p.state_fips = m.state_fips
         AND p.county_fips = m.county_fips
         AND (p.parcel_id = m.parcel_id OR p.canonical_id = m.canonical_id)
        WHERE {' AND '.join(clauses)}
        ORDER BY t.sale_date DESC NULLS LAST, t.total_consideration DESC NULLS LAST
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def search_contractors(
    db: Database,
    *,
    state_fips: str = "37",
    query: str | None = None,
    county_fips: str | None = None,
    min_permits: int = 2,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Search derived NC/SE contractor profiles built from live building permits."""
    clauses = ["state_fips = %s", "permit_count >= %s"]
    params: list[Any] = [state_fips.strip().zfill(2), max(1, int(min_permits))]
    if query:
        clauses.append("contractor_name_norm ILIKE %s")
        params.append(f"%{query.strip().upper()}%")
    if county_fips:
        clauses.append("top_county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    params.append(max(1, min(int(limit), 100)))
    sql = f"""
        SELECT
            state_fips, display_name, contractor_name_norm, permit_count,
            total_valuation, avg_valuation, counties_count,
            new_construction_count, renovation_count,
            first_permit_date, latest_permit_date, top_county_fips
        FROM enrichment.contractor_profiles
        WHERE {' AND '.join(clauses)}
        ORDER BY permit_count DESC, total_valuation DESC NULLS LAST
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def search_owner_portfolios(
    db: Database,
    *,
    state_fips: str = "37",
    query: str | None = None,
    owner_type: str | None = None,
    tier: str | None = None,
    min_parcels: int = 2,
    limit: int = 25,
) -> list[dict[str, Any]]:
    """Search multi-asset & institutional owner portfolios across NC/SE parcels."""
    clauses = ["state_fips = %s", "parcel_count >= %s"]
    params: list[Any] = [state_fips.strip().zfill(2), max(2, int(min_parcels))]
    if query:
        clauses.append("owner_name_norm ILIKE %s")
        params.append(f"%{normalize_owner_name(query)}%")
    if owner_type:
        clauses.append("owner_type = %s")
        params.append(owner_type.strip().lower())
    if tier:
        clauses.append("portfolio_tier = %s")
        params.append(tier.strip().lower())
    params.append(max(1, min(int(limit), 100)))
    sql = f"""
        SELECT
            state_fips, display_name, owner_name_norm, owner_type,
            parcel_count, counties_count, total_assessed_value, total_acres,
            absentee_count, portfolio_tier, is_institutional, top_county_fips
        FROM enrichment.owner_portfolios
        WHERE {' AND '.join(clauses)}
        ORDER BY total_assessed_value DESC NULLS LAST, parcel_count DESC
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def search_tenants(
    db: Database,
    *,
    state_fips: str = "37",
    query: str | None = None,
    category: str | None = None,
    operating_status: str | None = "open",
    county_fips: str | None = None,
    city: str | None = None,
    matched_only: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Search parcel tenants/occupants by brand, business name, category, or operating status (e.g. McDonald's, Burger King)."""
    clauses = ["o.state_fips = %s"]
    params: list[Any] = [state_fips.strip().zfill(2)]
    if query:
        raw_q = query.strip()
        norm_q = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 ]+", " ", raw_q.upper())).strip()
        if norm_q:
            clauses.append("(o.brand_norm ILIKE %s OR o.name_norm ILIKE %s OR o.name ILIKE %s)")
            params.extend([f"%{norm_q}%", f"%{norm_q}%", f"%{raw_q}%"])
        else:
            clauses.append("o.name ILIKE %s")
            params.append(f"%{raw_q}%")
    if category:
        clauses.append("(o.primary_category ILIKE %s OR o.basic_category ILIKE %s)")
        cat_pat = f"%{category.strip()}%"
        params.extend([cat_pat, cat_pat])
    if operating_status and operating_status.lower() != "all":
        clauses.append("o.operating_status = %s")
        params.append(operating_status.strip().lower())
    if county_fips:
        clauses.append("o.county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    if city:
        clauses.append("o.city ILIKE %s")
        params.append(f"%{city.strip()}%")
    if matched_only:
        clauses.append("o.canonical_id IS NOT NULL")
    params.append(max(1, min(int(limit), 200)))
    sql = f"""
        SELECT
            o.occupant_uid, o.state_fips, o.county_fips,
            o.canonical_id::text AS canonical_id, o.match_method,
            o.name, o.brand_name, o.primary_category, o.operating_status, o.confidence,
            o.address, o.city, o.zip5, o.phone, o.website,
            p.situs_address AS parcel_address, p.owner_name AS landlord_owner_name,
            p.zoning_code, p.assessed_total, p.lot_acres,
            ST_Y(o.geom) AS lat, ST_X(o.geom) AS lon
        FROM enrichment.parcel_occupants AS o
        LEFT JOIN core.parcels AS p ON p.canonical_id = o.canonical_id
        WHERE {' AND '.join(clauses)}
        ORDER BY o.confidence DESC NULLS LAST, p.assessed_total DESC NULLS LAST
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def search_car_washes(
    db: Database,
    *,
    state_fips: str = "37",
    lifecycle_status: str | None = None,
    wash_format: str | None = None,
    vintage_cohort: str | None = None,
    touch_free_only: bool = False,
    query: str | None = None,
    county_fips: str | None = None,
    city: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Search unified NC car wash lifecycle registry by status, format, and opening vintage cohort."""
    clauses = ["cw.state_fips = %s"]
    params: list[Any] = [state_fips.strip().zfill(2)]
    if lifecycle_status and lifecycle_status.lower() != "all":
        clauses.append("cw.lifecycle_status = %s")
        params.append(lifecycle_status.strip().lower())
    if wash_format and wash_format.lower() != "all":
        wf = wash_format.strip().lower()
        if wf == "touch_free":
            clauses.append("(cw.wash_format = 'touch_free_iba' OR cw.is_touch_free IS TRUE)")
        elif wf == "hand_mobile":
            clauses.append("cw.wash_format IN ('full_service_hand', 'mobile_detail')")
        else:
            clauses.append("cw.wash_format = %s")
            params.append(wf)
    if vintage_cohort and vintage_cohort.lower() != "all":
        vc = vintage_cohort.strip().lower()
        if vc == "legacy":
            clauses.append("cw.vintage_cohort IN ('legacy_pre_2010', 'established_pre_2014')")
        else:
            clauses.append("cw.vintage_cohort = %s")
            params.append(vc)
    if touch_free_only:
        clauses.append("(cw.wash_format = 'touch_free_iba' OR cw.is_touch_free IS TRUE)")
    if query:
        q = f"%{query.strip()}%"
        clauses.append("(cw.name ILIKE %s OR COALESCE(cw.brand_name, '') ILIKE %s OR COALESCE(cw.address, '') ILIKE %s)")
        params.extend([q, q, q])
    if county_fips:
        clauses.append("cw.county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    if city:
        clauses.append("cw.city ILIKE %s")
        params.append(f"%{city.strip()}%")
    params.append(max(1, min(int(limit), 200)))
    sql = f"""
        SELECT
            cw.carwash_uid, cw.state_fips, cw.county_fips,
            cw.canonical_id::text AS canonical_id,
            cw.lifecycle_status, cw.status_evidence, cw.confidence_tier,
            cw.wash_format, cw.is_touch_free, cw.has_fuel_ust,
            cw.format_confidence::float8 AS format_confidence, cw.format_evidence,
            cw.opened_year, cw.opened_date::text AS opened_date, cw.opened_is_pre_2014,
            cw.opened_source, cw.opened_confidence::float8 AS opened_confidence,
            cw.opened_evidence, cw.vintage_cohort,
            cw.name, cw.brand_name, cw.address, cw.city, cw.zip5,
            cw.phone, cw.website, cw.permit_number, cw.permit_date,
            cw.permit_valuation, cw.project_url, cw.source_count, cw.sources,
            p.owner_name, p.assessed_total, p.zoning_code, p.lot_acres,
            pi.direct_vpd, pi.deal_score, pi.avm_value,
            ST_Y(cw.geom) AS lat, ST_X(cw.geom) AS lon
        FROM enrichment.car_washes AS cw
        LEFT JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id
        LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
        WHERE {' AND '.join(clauses)}
        ORDER BY
            CASE cw.confidence_tier WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
            cw.permit_date DESC NULLS LAST,
            pi.direct_vpd DESC NULLS LAST
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def search_planned_projects(
    db: Database,
    *,
    state_fips: str = "37",
    category: str | None = None,
    query: str | None = None,
    county_fips: str | None = None,
    since_date: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Search planned & active commercial, car wash, QSR, multifamily, rezoning & subdivision projects."""
    clauses = ["pr.state_fips = %s"]
    params: list[Any] = [state_fips.strip().zfill(2)]
    if category and category.lower() != "all":
        clauses.append("pr.project_category = %s")
        params.append(category.strip().lower())
    if query:
        q = f"%{query.strip()}%"
        clauses.append("(COALESCE(pr.project_name, '') ILIKE %s OR COALESCE(pr.description, '') ILIKE %s OR COALESCE(pr.applicant_or_developer, '') ILIKE %s)")
        params.extend([q, q, q])
    if county_fips:
        clauses.append("pr.county_fips = %s")
        params.append(county_fips.strip().zfill(3))
    if since_date:
        clauses.append("COALESCE(pr.submitted_date, pr.status_date) >= %s::date")
        params.append(since_date.strip())
    params.append(max(1, min(int(limit), 200)))
    sql = f"""
        SELECT
            pr.project_uid, pr.state_fips, pr.county_fips,
            pr.canonical_id::text AS canonical_id,
            pr.project_source, pr.project_number, pr.project_name, pr.project_category,
            pr.project_status, pr.submitted_date, pr.status_date,
            pr.applicant_or_developer, pr.description, pr.existing_zoning, pr.proposed_zoning,
            pr.valuation, pr.units_or_lots, pr.address, pr.city, pr.project_url,
            p.owner_name, p.zoning_code, p.assessed_total,
            ST_Y(pr.geom) AS lat, ST_X(pr.geom) AS lon
        FROM enrichment.planned_projects AS pr
        LEFT JOIN core.parcels AS p ON p.canonical_id = pr.canonical_id
        WHERE {' AND '.join(clauses)}
        ORDER BY COALESCE(pr.submitted_date, pr.status_date) DESC NULLS LAST, pr.valuation DESC NULLS LAST
        LIMIT %s
    """
    with db.connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_owner_network(db: Database, canonical_id: str) -> dict[str, Any]:
    """Returns the evidence-backed Owner Identity & Knowledge Graph network for any parcel.

    Combines canonical entity, reversible beneficial-network cluster, sister LLCs,
    veil-pierced principals (with voter age & status), SBA 504/7(a) + CMBS + SEC Form D
    financing/syndication, 24-month portfolio buy/sell velocity, and active sister listings.
    """
    with db.connection() as conn:
        p = conn.execute(
            """
            SELECT canonical_id::text AS canonical_id, state_fips, owner_name, owner_name_norm,
                   owner_type, mail_address, mail_city, mail_state, mail_zip5, is_absentee,
                   assessed_total::float8 AS assessed_total
            FROM core.parcels
            WHERE canonical_id = %s::uuid
            LIMIT 1
            """,
            (canonical_id,),
        ).fetchone()
        if not p:
            return {"found": False}

        ent = None
        if p.get("owner_name_norm"):
            ent = conn.execute(
                """
                SELECT entity_id::text AS entity_id, entity_name, entity_name_norm, entity_kind,
                       canonical_key, primary_addr_norm, primary_city, primary_state, primary_zip5,
                       sos_id, parcel_count, total_assessed_usd::float8 AS total_assessed_usd,
                       cluster_id::text AS cluster_id
                FROM identity.entities
                WHERE state_fips = %s AND entity_name_norm = %s
                LIMIT 1
                """,
                (p["state_fips"], p["owner_name_norm"]),
            ).fetchone()

        if not ent:
            return {
                "found": True,
                "canonical_id": canonical_id,
                "owner_name": p["owner_name"],
                "owner_type": p["owner_type"],
                "entity": None,
                "cluster": None,
                "principals": [],
                "sister_entities": [],
                "sister_parcels": [],
                "sba_loans": [],
                "sec_form_d": [],
                "cmbs_loans": [],
                "weak_clues": [],
            }

        eid = ent["entity_id"]
        cid = ent.get("cluster_id")
        st = p["state_fips"]

        cluster = None
        sister_entities: list[dict[str, Any]] = []
        cluster_eids = [eid]
        if cid:
            cluster = conn.execute(
                """
                SELECT cluster_id::text AS cluster_id, cluster_label, cluster_kind,
                       entity_count, person_count, parcel_count, carwash_count,
                       total_assessed_usd::float8 AS total_assessed_usd,
                       active_listings_count, price_cuts_count,
                       sales_last_24m, acquisitions_last_24m,
                       estimated_principal_age, has_inactive_voter_flag,
                       sba_loan_count, sba_total_usd::float8 AS sba_total_usd, sba_chargeoff_flag,
                       cmbs_loan_count, cmbs_total_usd::float8 AS cmbs_total_usd, cmbs_distress_flag,
                       form_d_filing_count, form_d_total_raised_usd::float8 AS form_d_total_raised_usd,
                       tax_delinquent_parcel_count, tax_delinquent_total_usd::float8 AS tax_delinquent_total_usd,
                       has_tax_foreclosure_flag, top_principal_occupation, top_principal_employer,
                       principal_giving_usd::float8 AS principal_giving_usd, license_count,
                       motivation_score::float8 AS motivation_score, motivation_drivers
                FROM identity.owner_clusters
                WHERE cluster_id = %s::uuid
                """,
                (cid,),
            ).fetchone()
            sister_entities = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT e.entity_id::text AS entity_id, e.entity_name, e.entity_kind,
                           e.parcel_count, e.total_assessed_usd::float8 AS total_assessed_usd,
                           e.primary_city, e.primary_state,
                           cm.membership_basis, cm.evidence_tier, cm.confidence::float8 AS confidence
                    FROM identity.cluster_members AS cm
                    JOIN identity.entities AS e ON e.entity_id = cm.entity_id
                    WHERE cm.cluster_id = %s::uuid
                    ORDER BY (e.entity_id = %s::uuid) DESC, e.total_assessed_usd DESC NULLS LAST
                    LIMIT 25
                    """,
                    (cid, eid),
                ).fetchall()
            ]
            cluster_eids = [r["entity_id"] for r in sister_entities] or [eid]

        principals = [
            dict(r)
            for r in conn.execute(
                """
                SELECT DISTINCT ON (per.person_id)
                    per.person_id::text AS person_id,
                    per.full_name,
                    per.birth_year,
                    per.estimated_age,
                    per.voter_status,
                    per.occupation,
                    per.employer,
                    per.political_giving_usd::float8 AS political_giving_usd,
                    per.donor_wealth_tier,
                    per.primary_city,
                    per.primary_state,
                    per.primary_zip5,
                    ed.edge_id::text AS edge_id,
                    ed.rel_type,
                    ed.evidence_tier,
                    ed.confidence::float8 AS confidence,
                    ed.effective_from::text AS effective_from,
                    ed.source_id,
                    ed.redistribution_policy,
                    ed.evidence_json,
                    (ed.dst_id = %s) AS direct_to_parcel_entity
                FROM identity.edges AS ed
                JOIN identity.persons AS per ON per.person_id::text = ed.src_id
                WHERE ed.state_fips = %s
                  AND ed.src_type = 'person'
                  AND ed.dst_type = 'entity'
                  AND ed.dst_id = ANY(%s)
                  AND ed.contradicted_by IS NULL
                ORDER BY per.person_id, (ed.dst_id = %s) DESC, ed.confidence DESC
                LIMIT 15
                """,
                (eid, st, cluster_eids, eid),
            ).fetchall()
        ]

        weak_clues = [
            dict(r)
            for r in conn.execute(
                """
                SELECT ed.edge_id::text AS edge_id, ed.rel_type, ed.evidence_tier,
                       ed.confidence::float8 AS confidence, ed.evidence_json,
                       CASE WHEN ed.src_id = %s THEN ed.dst_id ELSE ed.src_id END AS other_entity_id,
                       e2.entity_name AS other_entity_name,
                       e2.parcel_count AS other_parcel_count
                FROM identity.edges AS ed
                LEFT JOIN identity.entities AS e2
                  ON e2.entity_id::text = (CASE WHEN ed.src_id = %s THEN ed.dst_id ELSE ed.src_id END)
                WHERE ed.state_fips = %s
                  AND ed.evidence_tier = 'weak_clue'
                  AND ed.contradicted_by IS NULL
                  AND (ed.src_id = %s OR ed.dst_id = %s)
                ORDER BY ed.confidence DESC
                LIMIT 10
                """,
                (eid, eid, st, eid, eid),
            ).fetchall()
        ]

        sba_loans = [
            dict(r)
            for r in conn.execute(
                """
                SELECT loan_uid, program, borrower_name, bank_or_cdc_name,
                       gross_approval_usd::float8 AS gross_approval_usd,
                       approval_date::text AS approval_date, term_in_months,
                       naics_code, naics_description, loan_status,
                       is_chargeoff, chargeoff_date::text AS chargeoff_date,
                       chargeoff_usd::float8 AS chargeoff_usd, jobs_supported,
                       match_method, match_confidence::float8 AS match_confidence
                FROM identity.sba_loans
                WHERE state_fips = %s
                  AND (matched_entity_id::text = ANY(%s) OR matched_canonical_id = %s::uuid)
                ORDER BY is_chargeoff DESC, approval_date DESC NULLS LAST, gross_approval_usd DESC NULLS LAST
                LIMIT 12
                """,
                (st, cluster_eids, canonical_id),
            ).fetchall()
        ]

        sec_form_d = [
            dict(r)
            for r in conn.execute(
                """
                SELECT accession_number, entity_name, filing_date::text AS filing_date,
                       industry_group, total_offering_usd::float8 AS total_offering_usd,
                       total_sold_usd::float8 AS total_sold_usd,
                       minimum_investment::float8 AS minimum_investment,
                       investor_count, phone, related_persons_json,
                       match_method, match_confidence::float8 AS match_confidence
                FROM identity.sec_form_d
                WHERE state_fips = %s AND matched_entity_id::text = ANY(%s)
                ORDER BY filing_date DESC NULLS LAST
                LIMIT 10
                """,
                (st, cluster_eids),
            ).fetchall()
        ]

        cmbs_loans = [
            dict(r)
            for r in conn.execute(
                """
                SELECT src_id AS loan_key, effective_from::text AS maturity_date,
                       confidence::float8 AS confidence, evidence_json
                FROM identity.edges
                WHERE state_fips = %s AND rel_type = 'CMBS_SPONSOR'
                  AND dst_id = ANY(%s) AND contradicted_by IS NULL
                ORDER BY effective_from ASC NULLS LAST
                LIMIT 10
                """,
                (st, cluster_eids),
            ).fetchall()
        ]

        tax_delinquency = [
            dict(r)
            for r in conn.execute(
                """
                WITH norms AS (
                    SELECT entity_name_norm FROM identity.entities WHERE entity_id::text = ANY(%s)
                )
                SELECT td.record_uid, td.source_id, td.county_fips, td.tax_year,
                       td.amount_due::float8 AS amount_due, td.status, td.owner_name, td.site_address,
                       td.canonical_id::text AS canonical_id
                FROM core.tax_delinquency AS td
                LEFT JOIN core.parcels AS p ON p.canonical_id = td.canonical_id AND p.state_fips = %s
                WHERE td.state_fips = %s
                  AND (
                      td.canonical_id = %s::uuid
                      OR p.owner_name_norm IN (SELECT entity_name_norm FROM norms)
                  )
                ORDER BY (td.status = 'tax_foreclosure') DESC, td.amount_due DESC NULLS LAST
                LIMIT 10
                """,
                (cluster_eids, st, st, canonical_id),
            ).fetchall()
        ]

        nc_licenses = [
            dict(r)
            for r in conn.execute(
                """
                SELECT license_uid, source_id, license_number, business_name, dba_name,
                       license_type, status, street_address, city,
                       raw_attributes, match_method, match_confidence::float8 AS match_confidence
                FROM identity.nc_licenses
                WHERE state_fips = %s
                  AND (matched_entity_id::text = ANY(%s) OR matched_canonical_id = %s::uuid)
                ORDER BY retrieved_at DESC
                LIMIT 12
                """,
                (st, cluster_eids, canonical_id),
            ).fetchall()
        ]

        sister_parcels = [
            dict(r)
            for r in conn.execute(
                """
                WITH norms AS (
                    SELECT entity_name_norm FROM identity.entities WHERE entity_id::text = ANY(%s)
                )
                SELECT
                    p.canonical_id::text AS canonical_id,
                    p.situs_address, p.situs_city, p.owner_name,
                    p.latitude, p.longitude,
                    p.assessed_total::float8 AS assessed_total,
                    p.last_sale_date::text AS last_sale_date,
                    p.last_sale_price::float8 AS last_sale_price,
                    cw.lifecycle_status AS carwash_status,
                    ml.asking_price::float8 AS active_asking_price
                FROM core.parcels AS p
                JOIN norms AS n ON n.entity_name_norm = p.owner_name_norm
                LEFT JOIN enrichment.car_washes AS cw ON cw.canonical_id = p.canonical_id AND cw.state_fips = %s
                LEFT JOIN market.listings AS ml ON ml.canonical_id = p.canonical_id AND ml.status = 'active'
                WHERE p.state_fips = %s AND p.canonical_id <> %s::uuid
                ORDER BY (cw.carwash_uid IS NOT NULL) DESC, (ml.listing_uid IS NOT NULL) DESC, p.assessed_total DESC NULLS LAST
                LIMIT 12
                """,
                (cluster_eids, st, st, canonical_id),
            ).fetchall()
        ]

    return {
        "found": True,
        "canonical_id": canonical_id,
        "owner_name": p["owner_name"],
        "owner_type": p["owner_type"],
        "entity": dict(ent),
        "cluster": dict(cluster) if cluster else None,
        "principals": principals,
        "sister_entities": sister_entities,
        "sister_parcels": sister_parcels,
        "sba_loans": sba_loans,
        "sec_form_d": sec_form_d,
        "cmbs_loans": cmbs_loans,
        "tax_delinquency": tax_delinquency,
        "nc_licenses": nc_licenses,
        "weak_clues": weak_clues,
    }


def record_identity_override(
    db: Database,
    *,
    action: str,
    entity_id: str | None = None,
    target_entity_id: str | None = None,
    edge_id: str | None = None,
    actor: str = "user",
    reason: str | None = None,
) -> dict[str, Any]:
    """Records a reversible human-in-the-loop confirm / split / merge / reject override."""
    act = action.strip().lower()
    if act not in ("confirm_edge", "split_entity", "merge_entities", "reject_edge"):
        raise ValueError("action must be confirm_edge, split_entity, merge_entities, or reject_edge")
    with db.connection() as conn:
        row = conn.execute(
            """
            INSERT INTO identity.cluster_overrides (action, entity_id, target_entity_id, edge_id, actor, reason)
            VALUES (%s, %s::uuid, %s::uuid, %s::uuid, %s, %s)
            RETURNING override_id, action, created_at
            """,
            (act, entity_id, target_entity_id, edge_id, actor, reason),
        ).fetchone()
        if act == "reject_edge" and edge_id:
            conn.execute(
                "UPDATE identity.edges SET contradicted_by = edge_id WHERE edge_id = %s::uuid",
                (edge_id,),
            )
        elif act == "split_entity" and entity_id:
            conn.execute("DELETE FROM identity.cluster_members WHERE entity_id = %s::uuid", (entity_id,))
            conn.execute("UPDATE identity.entities SET cluster_id = NULL WHERE entity_id = %s::uuid", (entity_id,))
        conn.commit()
    return dict(row)
