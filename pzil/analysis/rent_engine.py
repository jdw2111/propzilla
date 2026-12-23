"""Self-Calibrating Parcel Rent AVM & Local Rental Comps Engine.

Produces granular, provenance-backed rent estimates for any parcel by blending:
1. Live & recently leased nearby rental listings (`market.rental_listings`, distance/type/size weighted)
2. Zillow Observed Rent Index (`enrichment.zip_intel.zori_latest` + 1-yr growth)
3. HUD FY2027 Small Area Fair Market Rents (`enrichment.zip_intel.hud_fmr_0br..4br` + 110% Section 8 ceiling)
4. Census Tract ACS Median Gross Rent (`enrichment.census_acs_tract.median_gross_rent`)
5. Learned out-of-sample ZIP calibration multipliers (`enrichment.rental_zip_calibration`)
"""

from __future__ import annotations

import math
import statistics
from typing import Any

from pzil.db import Database

BED_MULT_FROM_2BR = {0: 0.78, 1: 0.87, 2: 1.00, 3: 1.24, 4: 1.48, 5: 1.68}
TYPE_MULT = {
    "sfr": 1.06,
    "townhouse": 1.00,
    "condo": 0.96,
    "duplex_mf": 0.94,
    "apartment": 0.92,
}


def _infer_rental_type(use_category: str | None, property_class: str | None) -> str:
    uc = (use_category or "").lower()
    pc = (property_class or "").upper()
    if "TOWN" in pc:
        return "townhouse"
    if "CONDO" in pc:
        return "condo"
    if "DUPLEX" in pc or "TRIPLEX" in pc or "QUAD" in pc or "2-4" in pc:
        return "duplex_mf"
    if uc == "multifamily" or "APART" in pc:
        return "apartment"
    if uc in ("commercial", "industrial"):
        return "commercial_nnn"
    return "sfr"


def _infer_bedrooms(
    *,
    building_sqft: float | None,
    assessed_total: float | None,
    rental_type: str,
    beds_override: int | None = None,
) -> tuple[int, str]:
    if beds_override is not None:
        return max(0, min(5, int(beds_override))), "user_selected"
    if rental_type == "apartment":
        return 2, "multifamily_2br_unit_basis"
    if building_sqft and building_sqft > 200:
        if building_sqft < 850:
            return 1, "building_sqft"
        if building_sqft < 1300:
            return 2, "building_sqft"
        if building_sqft < 2150:
            return 3, "building_sqft"
        if building_sqft < 3100:
            return 4, "building_sqft"
        return 5, "building_sqft"
    if assessed_total and assessed_total > 0:
        if assessed_total < 240000:
            return 2, "assessed_tier_fallback"
        if assessed_total < 750000:
            return 3, "assessed_tier_fallback"
        return 4, "assessed_tier_fallback"
    return 3, "sfr_default"


def _hud_fmr_for_beds(zrow: dict[str, Any] | None, beds: int) -> tuple[float | None, float | None]:
    if not zrow:
        return None, None
    b = max(0, min(5, beds))
    if b == 0:
        fmr = zrow.get("hud_fmr_0br")
        ps110 = round(float(fmr) * 1.10) if fmr else None
    elif b == 1:
        fmr = zrow.get("hud_fmr_1br")
        ps110 = zrow.get("hud_ps110_1br") or (round(float(fmr) * 1.10) if fmr else None)
    elif b == 2:
        fmr = zrow.get("hud_fmr_2br")
        ps110 = zrow.get("hud_ps110_2br") or (round(float(fmr) * 1.10) if fmr else None)
    elif b == 3:
        fmr = zrow.get("hud_fmr_3br")
        ps110 = zrow.get("hud_ps110_3br") or (round(float(fmr) * 1.10) if fmr else None)
    elif b == 4:
        fmr = zrow.get("hud_fmr_4br")
        ps110 = round(float(fmr) * 1.10) if fmr else None
    else:
        fmr4 = zrow.get("hud_fmr_4br")
        fmr = round(float(fmr4) * 1.15) if fmr4 else None
        ps110 = round(float(fmr) * 1.10) if fmr else None
    return (float(fmr) if fmr else None), (float(ps110) if ps110 else None)


def estimate_parcel_rent(
    db: Database,
    canonical_id: str,
    *,
    beds_override: int | None = None,
    radius_miles: float = 2.5,
) -> dict[str, Any]:
    """Compute calibrated parcel rent estimate, yield metrics, Section 8 ceiling, and live rental comps."""
    with db.connection() as conn:
        subj = conn.execute(
            """
            SELECT
                p.canonical_id::text AS canonical_id,
                p.state_fips, p.county_fips, p.situs_address, p.situs_city, p.situs_zip5,
                p.census_tract_geoid, p.use_category, p.property_class, p.zoning_code,
                p.building_sqft::float8 AS building_sqft,
                p.lot_sqft::float8 AS lot_sqft,
                p.year_built,
                p.assessed_total::float8 AS assessed_total,
                p.last_sale_price::float8 AS last_sale_price,
                ST_X(p.centroid) AS lon,
                ST_Y(p.centroid) AS lat,
                (
                    SELECT l.asking_price::float8
                    FROM market.listings l
                    WHERE l.canonical_id = p.canonical_id AND l.status = 'active' AND l.listing_type = 'for_sale'
                    ORDER BY l.last_seen_at DESC
                    LIMIT 1
                ) AS active_asking_price
            FROM core.parcels p
            WHERE p.canonical_id = %s::uuid
            """,
            (canonical_id,),
        ).fetchone()
        if not subj or subj["lon"] is None or subj["lat"] is None:
            return {"error": "Parcel not found or missing coordinates"}

        lon = float(subj["lon"])
        lat = float(subj["lat"])
        zip5 = subj["situs_zip5"]
        tract = subj["census_tract_geoid"]
        rental_type = _infer_rental_type(subj["use_category"], subj["property_class"])

        # Commercial / Industrial: pull nearby for-lease commercial listings for NNN rate benchmark
        if rental_type == "commercial_nnn":
            lat_buf = 5.0 / 69.0
            lon_buf = 5.0 / max(20.0, 69.0 * math.cos(math.radians(lat)))
            comm_rows = conn.execute(
                """
                SELECT
                    l.listing_uid, l.address, l.city, l.property_type, l.asking_price::float8 AS asking_price,
                    l.building_sqft::float8 AS building_sqft, l.listing_url, l.source_name,
                    ROUND((ST_Distance(l.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2) AS distance_miles
                FROM market.listings l
                WHERE l.state_fips = %s
                  AND l.listing_type = 'for_lease'
                  AND l.status = 'active'
                  AND l.geom IS NOT NULL
                  AND l.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
                ORDER BY distance_miles ASC
                LIMIT 10
                """,
                (lon, lat, subj["state_fips"], lon - lon_buf, lat - lat_buf, lon + lon_buf, lat + lat_buf),
            ).fetchall()
            return {
                "canonical_id": canonical_id,
                "mode": "commercial_nnn",
                "rental_type": "commercial_nnn",
                "comps_count": len(comm_rows),
                "commercial_lease_comps": comm_rows,
            }

        est_beds, beds_basis = _infer_bedrooms(
            building_sqft=subj["building_sqft"],
            assessed_total=subj["assessed_total"],
            rental_type=rental_type,
            beds_override=beds_override,
        )

        # Fetch ZIP intel (HUD SAFMR + ZORI), Tract ACS gross rent, ZIP calibration, and latest model backtest
        zrow = (
            conn.execute(
                """
                SELECT zip5, hud_area_name, hud_fmr_fy,
                       hud_fmr_0br, hud_fmr_1br, hud_fmr_2br, hud_fmr_3br, hud_fmr_4br,
                       hud_ps110_1br, hud_ps110_2br, hud_ps110_3br,
                       zori_latest::float8 AS zori_latest,
                       zori_as_of,
                       zori_1y_pct::float8 AS zori_1y_pct
                FROM enrichment.zip_intel
                WHERE zip5 = %s
                """,
                (zip5,),
            ).fetchone()
            if zip5
            else None
        )
        trow = (
            conn.execute(
                """
                SELECT median_gross_rent::float8 AS acs_rent,
                       median_household_income::float8 AS acs_income
                FROM enrichment.census_acs_tract
                WHERE tract_geoid = %s
                """,
                (tract,),
            ).fetchone()
            if tract
            else None
        )
        cal_zip = (
            conn.execute(
                """
                SELECT sample_size, learned_multiplier::float8 AS learned_multiplier,
                       calibrated_mape_pct::float8 AS calibrated_mape_pct
                FROM enrichment.rental_zip_calibration
                WHERE zip5 = %s AND property_type = %s
                """,
                (zip5, rental_type),
            ).fetchone()
            if zip5
            else None
        )
        zip_stats = (
            conn.execute(
                """
                SELECT active_count, leased_90d_count, median_rent::float8 AS median_rent,
                       median_rent_psf::float8 AS median_rent_psf, median_dom::float8 AS median_dom,
                       price_cut_share_pct::float8 AS price_cut_share_pct
                FROM enrichment.rental_market_stats
                WHERE scope_type = 'zip' AND scope_key = %s
                  AND property_type IN (%s, 'all') AND beds_bucket IN (%s, -1)
                ORDER BY (property_type = %s) DESC, (beds_bucket = %s) DESC
                LIMIT 1
                """,
                (zip5, rental_type, est_beds, rental_type, est_beds),
            ).fetchone()
            if zip5
            else None
        )
        model_cal = conn.execute(
            """
            SELECT run_at, active_listings_count, leased_history_count, snapshot_rows_count,
                   sample_size, raw_mape_pct::float8 AS raw_mape_pct,
                   calibrated_mape_pct::float8 AS calibrated_mape_pct,
                   sfr_mape_pct::float8 AS sfr_mape_pct,
                   median_abs_error_usd::float8 AS median_abs_error_usd,
                   within_10pct_rate::float8 AS within_10pct_rate,
                   within_15pct_rate::float8 AS within_15pct_rate
            FROM enrichment.rental_model_calibration
            WHERE state_fips = %s
            ORDER BY run_at DESC
            LIMIT 1
            """,
            (subj["state_fips"],),
        ).fetchone()

        # Pull nearby live + recently leased rental comps using GiST bounding box
        rad = max(0.5, min(float(radius_miles), 10.0))
        lat_buf = (rad / 69.0) * 1.08
        lon_buf = (rad / max(20.0, 69.0 * math.cos(math.radians(lat)))) * 1.08
        raw_comps = conn.execute(
            """
            SELECT
                r.rental_uid, r.canonical_id::text AS canonical_id,
                r.property_type, r.property_name, r.address, r.city, r.zip5,
                r.census_tract_geoid, r.feed_source, r.listing_url,
                r.rent_min::float8 AS rent_min, r.rent_max::float8 AS rent_max,
                r.rent_mid::float8 AS rent_mid, r.initial_rent_mid::float8 AS initial_rent_mid,
                r.beds_min::float8 AS beds_min, r.beds_max::float8 AS beds_max,
                r.baths_min::float8 AS baths_min, r.sqft_min, r.sqft_max,
                r.rent_psf_monthly::float8 AS rent_psf_monthly,
                r.available_units, r.status, r.days_on_market,
                r.price_cut_count, r.price_change_pct::float8 AS price_change_pct,
                r.first_seen_at, r.last_seen_at, r.delisted_at,
                r.latitude, r.longitude,
                ROUND((ST_Distance(r.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 3) AS distance_miles
            FROM market.rental_listings r
            WHERE r.state_fips = %s
              AND r.geom IS NOT NULL
              AND r.geom && ST_MakeEnvelope(%s, %s, %s, %s, 4326)
              AND r.rent_mid IS NOT NULL
              AND r.is_income_restricted = FALSE
              AND r.is_student_housing = FALSE
              AND (r.status = 'active' OR r.delisted_at >= now() - INTERVAL '90 days')
              AND ST_DWithin(r.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)
            ORDER BY distance_miles ASC
            LIMIT 250
            """,
            (
                lon, lat, subj["state_fips"],
                lon - lon_buf, lat - lat_buf, lon + lon_buf, lat + lat_buf,
                lon, lat, rad * 1609.344,
            ),
        ).fetchall()

    # Check if the subject parcel ITSELF has a live/recent rental listing!
    subject_listing = None
    for rc in raw_comps:
        if rc["canonical_id"] == canonical_id:
            subject_listing = rc
            break

    # Score & adjust rental comps
    subj_sqft = float(subj["building_sqft"]) if subj["building_sqft"] else None
    scored_comps: list[dict[str, Any]] = []
    for rc in raw_comps:
        dist = float(rc["distance_miles"] or 0.0)
        ptype = rc["property_type"]
        same_type = ptype == rental_type
        # Avoid scoring huge multi-floorplan apartment complexes as SFR comps unless SFR comps are scarce
        is_multi_range = (rc["rent_max"] > rc["rent_min"] * 1.18) or (
            rc["beds_min"] is not None and rc["beds_max"] is not None and rc["beds_max"] > rc["beds_min"]
        )
        if rental_type in ("sfr", "townhouse", "condo") and ptype == "apartment" and is_multi_range:
            type_pts = 2.0
        elif same_type:
            type_pts = 22.0
        elif rental_type in ("sfr", "townhouse", "condo") and ptype in ("sfr", "townhouse", "condo", "duplex_mf"):
            type_pts = 14.0
        else:
            type_pts = 6.0

        # Proximity (up to 43 pts)
        prox_pts = 35.0 * math.exp(-dist / 0.70)
        same_tract = bool(tract and rc["census_tract_geoid"] == tract)
        if same_tract:
            prox_pts += 8.0
        elif zip5 and rc["zip5"] == zip5:
            prox_pts += 4.0
        prox_pts = min(43.0, prox_pts)

        # Size / bedroom similarity (up to 22 pts)
        c_beds = rc["beds_min"]
        c_sqft = rc["sqft_min"]
        bed_pts = 11.0
        if c_beds is not None:
            bed_diff = abs(float(c_beds) - est_beds)
            bed_pts = max(0.0, 14.0 - 5.5 * bed_diff)
        sqft_pts = 5.0
        if subj_sqft and c_sqft and c_sqft > 200:
            sqft_pts = 8.0 * (min(subj_sqft, c_sqft) / max(subj_sqft, c_sqft))
        size_pts = bed_pts + sqft_pts

        # Status & recency (up to 13 pts — recently leased counts as high-signal market-clearing rent!)
        status_pts = 13.0 if rc["status"] == "leased_or_delisted" else 11.0
        if is_multi_range:
            status_pts -= 4.0

        score = round(min(100.0, prox_pts + type_pts + size_pts + status_pts), 1)

        # Adjusted implied rent for subject from this comp
        adj_rent = float(rc["rent_mid"])
        if subj_sqft and c_sqft and 0.45 <= (subj_sqft / c_sqft) <= 2.2:
            adj_rent = adj_rent * (0.60 * (subj_sqft / c_sqft) + 0.40)
        elif c_beds is not None and int(round(c_beds)) != est_beds:
            m_t = BED_MULT_FROM_2BR.get(est_beds, 1.0)
            m_c = BED_MULT_FROM_2BR.get(min(5, max(0, int(round(c_beds)))), 1.0)
            adj_rent = adj_rent * (m_t / m_c)

        item = dict(rc)
        item["match_score"] = score
        item["same_neighborhood"] = same_tract or dist <= 0.65
        item["adjusted_rent_est"] = round(adj_rent, 0)
        item["is_subject_listing"] = rc["canonical_id"] == canonical_id
        scored_comps.append(item)

    scored_comps.sort(key=lambda x: (-x["match_score"], float(x["distance_miles"] or 99.0)))
    top_comps = scored_comps[:12]

    # Build multi-signal rent estimate
    signals: list[dict[str, Any]] = []
    # Signal 1: Local live & recently leased rental comps (excluding multi-range apartment complexes for SFR)
    clean_comps = [
        c for c in top_comps
        if not (rental_type in ("sfr", "townhouse", "condo") and c["property_type"] == "apartment" and c["rent_max"] > c["rent_min"] * 1.18)
    ]
    comp_est = None
    comp_spread_pct = 0.10
    if clean_comps:
        w_sum = 0.0
        val_sum = 0.0
        for c in clean_comps[:8]:
            w = max(0.05, (c["match_score"] / 100.0) ** 2) * (1.25 if c["status"] == "leased_or_delisted" else 1.0)
            val_sum += c["adjusted_rent_est"] * w
            w_sum += w
        if w_sum > 0:
            comp_est = round(val_sum / w_sum, 0)
            comp_weight = 0.68 if len(clean_comps) >= 5 else (0.55 if len(clean_comps) >= 3 else 0.38)
            if len(clean_comps) >= 3:
                vals = [c["adjusted_rent_est"] for c in clean_comps[:8]]
                comp_spread_pct = max(0.06, min(0.16, statistics.pstdev(vals) / max(comp_est, 1.0)))
            local_n = sum(1 for c in clean_comps[:8] if c["same_neighborhood"])
            signals.append({
                "name": "Local Rental Comps",
                "estimate_monthly": comp_est,
                "weight": comp_weight,
                "detail": f"n={min(len(clean_comps), 8)} ({local_n} local, top {clean_comps[0]['distance_miles']}mi)",
            })

    # Signal 2: Zillow ZORI ZIP Index
    zori_est = None
    if zrow and zrow.get("zori_latest"):
        zori_est = round(
            float(zrow["zori_latest"]) * BED_MULT_FROM_2BR.get(est_beds, 1.0) * TYPE_MULT.get(rental_type, 1.0),
            0,
        )
        signals.append({
            "name": f"Zillow ZORI ({zip5})",
            "estimate_monthly": zori_est,
            "weight": 0.24 if comp_est else 0.50,
            "detail": f"Index ${zrow['zori_latest']:,.0f}/mo" + (f" ({zrow['zori_1y_pct']:+.1f}% YoY)" if zrow.get("zori_1y_pct") is not None else ""),
        })

    # Signal 3: HUD FY2027 SAFMR (Section 8)
    hud_fmr, hud_ps110 = _hud_fmr_for_beds(zrow, est_beds)
    if hud_fmr:
        hud_mkt_equiv = round(hud_fmr * 0.90, 0)
        signals.append({
            "name": f"HUD FY{zrow.get('hud_fmr_fy') or 27} SAFMR ({est_beds}BR)",
            "estimate_monthly": hud_mkt_equiv,
            "weight": 0.14 if comp_est else 0.35,
            "detail": f"SAFMR ${hud_fmr:,.0f} · Sec 8 110% cap ${hud_ps110:,.0f}" if hud_ps110 else f"SAFMR ${hud_fmr:,.0f}",
        })

    # Signal 4: Census Tract ACS Median Gross Rent
    if trow and trow.get("acs_rent") and float(trow["acs_rent"]) > 300:
        acs_scaled = round(float(trow["acs_rent"]) * 1.12 * (BED_MULT_FROM_2BR.get(est_beds, 1.0) / 1.0), 0)
        signals.append({
            "name": "Tract ACS Gross Rent",
            "estimate_monthly": acs_scaled,
            "weight": 0.10 if comp_est else 0.20,
            "detail": f"ACS base ${trow['acs_rent']:,.0f}/mo (tract {tract})",
        })

    # Combine weighted signals
    if signals:
        tot_w = sum(s["weight"] for s in signals)
        raw_mid = sum(s["estimate_monthly"] * s["weight"] for s in signals) / tot_w
    else:
        raw_mid = None

    # Apply learned ZIP calibration multiplier when available
    learned_mult = 1.0
    if cal_zip and (cal_zip["sample_size"] or 0) >= 4:
        learned_mult = float(cal_zip["learned_multiplier"])

    est_mid = round(raw_mid * learned_mult / 10.0) * 10.0 if raw_mid else None
    # If the exact subject parcel is currently listed for rent, anchor tightly near actual asking rent
    if subject_listing and subject_listing.get("rent_mid"):
        actual_ask = float(subject_listing["rent_mid"])
        est_mid = round(((actual_ask * 0.75) + ((est_mid or actual_ask) * 0.25)) / 10.0) * 10.0

    band = comp_spread_pct if comp_est else 0.14
    est_low = round((est_mid * (1.0 - band)) / 10.0) * 10.0 if est_mid else None
    est_high = round((est_mid * (1.0 + band)) / 10.0) * 10.0 if est_mid else None

    # Confidence 0..100
    conf = 35
    if clean_comps:
        conf += min(40, len(clean_comps) * 6)
        if any(c["same_neighborhood"] for c in clean_comps[:5]):
            conf += 10
    if zrow and zrow.get("zori_latest"):
        conf += 8
    if cal_zip and (cal_zip["sample_size"] or 0) >= 4:
        conf += 5
    if subject_listing:
        conf = max(conf, 94)
    conf = min(98, conf)

    # Investment yield & Section 8 comparison
    basis_price = subj["active_asking_price"] or subj["assessed_total"] or subj["last_sale_price"]
    basis_label = (
        "Asking" if subj["active_asking_price"]
        else ("Assessed" if subj["assessed_total"] else ("Last Sale" if subj["last_sale_price"] else None))
    )
    annual_gross = round(est_mid * 12.0, 0) if est_mid else None
    gross_yield_pct = round((annual_gross / basis_price) * 100.0, 2) if (annual_gross and basis_price and basis_price > 0) else None
    expense_ratio = 0.42 if rental_type in ("apartment", "duplex_mf") else 0.35
    est_noi = round(annual_gross * (1.0 - expense_ratio), 0) if annual_gross else None
    est_cap_rate_pct = round((est_noi / basis_price) * 100.0, 2) if (est_noi and basis_price and basis_price > 0) else None
    rent_to_price_pct = round((est_mid / basis_price) * 100.0, 2) if (est_mid and basis_price and basis_price > 0) else None
    rent_psf = round(est_mid / subj_sqft, 2) if (est_mid and subj_sqft and subj_sqft >= 250) else None
    sec8_spread = round(hud_ps110 - est_mid, 0) if (hud_ps110 and est_mid) else None

    return {
        "canonical_id": canonical_id,
        "mode": "residential_rent_avm",
        "rental_type": rental_type,
        "estimated_bedrooms": est_beds,
        "bedrooms_basis": beds_basis,
        "rent_low_monthly": est_low,
        "rent_mid_monthly": est_mid,
        "rent_high_monthly": est_high,
        "rent_psf_monthly": rent_psf,
        "confidence_score": conf,
        "learned_zip_multiplier": learned_mult,
        "annual_gross_rent": annual_gross,
        "est_annual_noi": est_noi,
        "expense_ratio_assumed": expense_ratio,
        "valuation_basis_price": basis_price,
        "valuation_basis_label": basis_label,
        "gross_yield_pct": gross_yield_pct,
        "est_cap_rate_pct": est_cap_rate_pct,
        "rent_to_price_pct": rent_to_price_pct,
        "hud_safmr_monthly": hud_fmr,
        "section8_110_ceiling_monthly": hud_ps110,
        "section8_vs_market_spread": sec8_spread,
        "zori_zip_index": zrow["zori_latest"] if zrow else None,
        "zori_1y_growth_pct": zrow["zori_1y_pct"] if zrow else None,
        "zip_market_stats": dict(zip_stats) if zip_stats else None,
        "subject_active_rental": {
            "rent_mid": subject_listing["rent_mid"],
            "days_on_market": subject_listing["days_on_market"],
            "status": subject_listing["status"],
            "listing_url": subject_listing["listing_url"],
        } if subject_listing else None,
        "signals": signals,
        "comps_count": len(top_comps),
        "rental_comps": top_comps,
        "model_calibration": dict(model_cal) if model_cal else None,
    }
