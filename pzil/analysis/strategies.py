"""Multi-Strategy Real Estate Underwriting, Section 8 SAFMR Yield & Tax-Credit Stack Engine.

Evaluates any parcel AND screens NC opportunities across 6 investing strategies:
  1. `carwash_express`        — Express Tunnels (Turnaround / Operating / Pad)
  2. `carwash_self_serve_tf`  — Self-Serve & Touch-Free Car Wash Niche
  3. `self_storage`           — Self-Storage Acquisition / Expansion (NRSF/capita)
  4. `section8_cashflow`      — Section 8 / Voucher Cash-Flow SFR & Small MF (FY2027 HUD SAFMR)
  5. `tax_credit_dev`         — Tax-Advantaged Redevelopment (OZ + QCT + DDA 30% + Historic 40-45% + Tier 1/2)
  6. `path_of_growth_land`    — Land Banking & Expansion Front-Running (NCDOT STIP + Builders/Wawa/Sheetz)
"""

from __future__ import annotations

from typing import Any

from pzil.db import Database

STRATEGY_CATALOG: list[dict[str, Any]] = [
    {
        "code": "carwash_express",
        "name": "Express Car Wash",
        "short": "Express Tunnel",
        "accent": "#38bdf8",
        "public_tickers": ["MCW", "DRVN", "EPRT", "GTY", "FCPT"],
        "summary": "20k+ VPD corridors, dark tunnel turnarounds, pads with underserved people/tunnel & low PE saturation.",
    },
    {
        "code": "carwash_self_serve_tf",
        "name": "Self-Serve & Touch-Free",
        "short": "Self-Serve / TF",
        "accent": "#fbbf24",
        "public_tickers": ["GTY", "EPRT", "MCW"],
        "summary": "Low-capex bays & touch-free IBAs with aging 1990s rival stock and limited express tunnel cannibalization.",
    },
    {
        "code": "self_storage",
        "name": "Self-Storage",
        "short": "Self-Storage",
        "accent": "#a78bfa",
        "public_tickers": ["PSA", "EXR", "CUBE", "NSA", "UHAL"],
        "summary": "Underserved submarkets (<7 NRSF/capita), expansion-capable sites, and REIT street-rate/supply benchmarks.",
    },
    {
        "code": "section8_cashflow",
        "name": "Section 8 Cash Flow",
        "short": "Section 8 / Rent",
        "accent": "#10b981",
        "public_tickers": ["INVH", "AMH", "MAA", "CPT"],
        "summary": "ZIP-level FY2027 HUD SAFMR (100%–110% PHA voucher) gross yields >= 11%, DSCR, and PE SFR market checks.",
    },
    {
        "code": "tax_credit_dev",
        "name": "Tax-Credit & OZ Dev",
        "short": "Tax Credits / OZ",
        "accent": "#f472b6",
        "public_tickers": ["MAA", "CPT", "NNN"],
        "summary": "Stacked Federal+NC Historic (40%–45%), LIHTC QCT/DDA (30% basis boost), Opportunity Zones & NC Tier 1/2.",
    },
    {
        "code": "path_of_growth_land",
        "name": "Path-of-Growth Land",
        "short": "Growth Land",
        "accent": "#fb923c",
        "public_tickers": ["DHI", "LEN", "PHM", "PLD", "EGP"],
        "summary": "Front-running NCDOT 2026–2035 STIP highway interchanges, national homebuilder land banks & Wawa/Sheetz.",
    },
    {
        "code": "fix_and_flip",
        "name": "Residential Fix & Flip",
        "short": "Fix & Flip",
        "accent": "#f43f5e",
        "public_tickers": ["DHI", "LEN", "PHM", "INVH"],
        "summary": "Below-AVM, pre-1985, stale/price-cut, or code-violation NC homes underwritten on 70%-rule MAO, rehab & net profit.",
    },
    {
        "code": "large_building_cre_rental",
        "name": "Large Building CRE Rentals",
        "short": "Large CRE / Ind",
        "accent": "#22d3ee",
        "public_tickers": ["PLD", "EGP", "STAG", "FR", "O", "KIM"],
        "summary": "Large NC industrial, flex, warehouse, office & retail buildings (>=6k–10k+ sf) on $/sf vs replacement cost, NNN cap rate & SBA 504 DSCR.",
    },
    {
        "code": "multifamily_value_add",
        "name": "Multifamily Value-Add",
        "short": "Multifamily",
        "accent": "#c084fc",
        "public_tickers": ["MAA", "CPT", "AMH", "INVH"],
        "summary": "Small-to-midsize NC multifamily (5–100 units) & BTR value-add with rent upside vs ZORI/SAFMR in high-growth counties.",
    },
    {
        "code": "distressed_off_market",
        "name": "Distressed Special Situations",
        "short": "Distressed / Off-Mkt",
        "accent": "#eab308",
        "public_tickers": ["O", "NNN", "EPRT"],
        "summary": "Off-market NC tax foreclosures, open code violations / demolition orders, SBA charge-offs & high-motivation succession owners.",
    },
]


def compute_parcel_rent_and_incentives(db: Database, canonical_id: str) -> dict[str, Any]:
    """Computes ZIP-level Section 8 SAFMR rental yields, DSCR & full Federal/NC Tax-Credit Stack for any parcel."""
    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT
                p.canonical_id::text AS canonical_id,
                p.state_fips, p.county_fips, p.situs_zip5,
                p.assessed_total::float8 AS assessed_total,
                p.building_sqft::float8 AS building_sqft,
                p.lot_acres::float8 AS lot_acres,
                p.year_built,
                p.property_class,
                ST_X(p.centroid) AS lon, ST_Y(p.centroid) AS lat,
                z.hud_fmr_fy, z.hud_fmr_0br, z.hud_fmr_1br, z.hud_fmr_2br, z.hud_fmr_3br, z.hud_fmr_4br,
                z.zori_latest::float8 AS zori_latest,
                z.zhvi_latest::float8 AS zhvi_latest,
                pi.avm_value::float8 AS avm_value,
                pi.estimated_monthly_rent::float8 AS est_market_rent,
                pi.is_historic_district, pi.is_historic_landmark, pi.historic_site_name,
                ti.is_opportunity_zone, ti.oz_rural, ti.is_lihtc_qct,
                (dda.zip5 IS NOT NULL) AS is_hud_dda,
                dda.dda_name,
                ct.commerce_tier,
                (
                    SELECT bf.bf_number || ' — ' || bf.bf_name
                    FROM enrichment.nc_brownfields AS bf
                    WHERE bf.canonical_id = p.canonical_id
                    LIMIT 1
                ) AS nc_brownfield_site,
                (
                    SELECT value_num::float8
                    FROM enrichment.macro_financing_rates
                    WHERE series_id = 'MORTGAGE30US'
                ) AS live_mortgage_30y_pct,
                (
                    SELECT value_num::float8
                    FROM enrichment.macro_financing_rates
                    WHERE series_id = 'SBA_504_20Y_EST'
                ) AS live_sba_504_pct,
                p.open_violation_count,
                (
                    SELECT MAX(l.building_sqft)::float8
                    FROM market.listings l
                    WHERE l.canonical_id = p.canonical_id AND l.status = 'active' AND l.building_sqft > 0
                ) AS listing_building_sqft,
                (
                    SELECT MAX(l.lease_rate_psf)::float8
                    FROM market.listings l
                    WHERE l.canonical_id = p.canonical_id AND l.status = 'active' AND l.lease_rate_psf > 0
                ) AS listing_lease_psf,
                (
                    SELECT MAX(l.cap_rate)::float8
                    FROM market.listings l
                    WHERE l.canonical_id = p.canonical_id AND l.status = 'active' AND l.cap_rate > 0
                ) AS listing_cap_rate,
                (
                    SELECT MIN(l.asking_price)::float8
                    FROM market.listings l
                    WHERE l.canonical_id = p.canonical_id AND l.status = 'active' AND l.asking_price > 0
                ) AS active_ask
            FROM core.parcels AS p
            LEFT JOIN enrichment.zip_intel AS z ON z.zip5 = p.situs_zip5
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = p.canonical_id
            LEFT JOIN enrichment.tract_intel AS ti ON ti.tract_geoid = p.census_tract_geoid
            LEFT JOIN enrichment.hud_dda_zips AS dda ON dda.zip5 = p.situs_zip5
            LEFT JOIN enrichment.nc_commerce_tiers AS ct
              ON ct.state_fips = p.state_fips AND ct.county_fips = p.county_fips
            WHERE p.canonical_id = %s::uuid
            """,
            (canonical_id,),
        ).fetchone()
        if not row:
            return {}

        lon, lat = row.get("lon"), row.get("lat")
        nearby_lihtc = 0
        nearby_stip: list[dict[str, Any]] = []
        pe_sfr_in_zip = 0
        if lon is not None and lat is not None:
            nearby_lihtc = int(
                conn.execute(
                    """
                    SELECT COUNT(*)::int AS n FROM enrichment.hud_lihtc_projects
                    WHERE state_fips = %s AND geom IS NOT NULL
                      AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 4828)
                    """,
                    (row["state_fips"], lon, lat),
                ).fetchone()["n"]
            )
            nearby_stip = [
                dict(x)
                for x in conn.execute(
                    """
                    SELECT tip_id, route, LEFT(description, 120) AS description,
                           construction_year, project_cost_usd,
                           ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2) AS dist_mi
                    FROM enrichment.ncdot_stip_projects
                    WHERE state_fips = %s AND geom IS NOT NULL
                      AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 4828)
                    ORDER BY dist_mi ASC
                    LIMIT 5
                    """,
                    (lon, lat, row["state_fips"], lon, lat),
                ).fetchall()
            ]
        if row.get("situs_zip5"):
            pe_sfr_in_zip = int(
                conn.execute(
                    f"""
                    SELECT COUNT(*)::int AS n
                    FROM identity.corporate_parcel_links AS cpl
                    JOIN core.parcels_{row['state_fips']} AS p2 ON p2.canonical_id = cpl.canonical_id
                    WHERE cpl.state_fips = %s AND cpl.category = 'sfr_pe_landlord'
                      AND p2.situs_zip5 = %s
                    """,
                    (row["state_fips"], row["situs_zip5"]),
                ).fetchone()["n"]
            )

    basis = row.get("active_ask") or row.get("avm_value") or row.get("assessed_total") or 0.0
    sqft = float(row.get("building_sqft") or 0)
    # Infer bedroom proxy from building sqft for Section 8 yield underwriting
    if sqft >= 1950:
        br_key, br_lbl = "hud_fmr_4br", "4BR"
    elif sqft >= 1300:
        br_key, br_lbl = "hud_fmr_3br", "3BR"
    elif sqft >= 850:
        br_key, br_lbl = "hud_fmr_2br", "2BR"
    else:
        br_key, br_lbl = "hud_fmr_2br", "2BR"

    fmr_100 = float(row.get(br_key) or row.get("hud_fmr_2br") or 0)
    fmr_110 = round(fmr_100 * 1.10, 0) if fmr_100 else None
    market_rent = float(row.get("est_market_rent") or row.get("zori_latest") or 0)
    gross_yield_100 = round(100.0 * (fmr_100 * 12.0) / basis, 2) if (fmr_100 and basis >= 35000) else None
    gross_yield_110 = round(100.0 * (fmr_110 * 12.0) / basis, 2) if (fmr_110 and basis >= 35000) else None
    # 80% LTV 30yr mortgage DSCR using live FRED MORTGAGE30US rate (default 7.0%) & 35% opex ratio
    mtg_rate_pct = float(row.get("live_mortgage_30y_pct") or 7.0)
    dscr_110 = None
    if fmr_110 and basis >= 35000:
        noi_annual = fmr_110 * 12.0 * 0.65
        loan = basis * 0.80
        r_m = (mtg_rate_pct / 100.0) / 12.0
        debt_service_annual = loan * (r_m * (1 + r_m) ** 360) / ((1 + r_m) ** 360 - 1) * 12.0
        dscr_110 = round(noi_annual / debt_service_annual, 2) if debt_service_annual > 0 else None

    s8_vs_mkt_pct = round(100.0 * (fmr_110 - market_rent) / market_rent, 1) if (fmr_110 and market_rent > 0) else None

    # Build stacked tax incentives checklist
    incentives: list[dict[str, Any]] = []
    max_credit_pct = 0
    is_oz = bool(row.get("is_opportunity_zone"))
    is_qct = bool(row.get("is_lihtc_qct"))
    is_dda = bool(row.get("is_hud_dda"))
    is_hist = bool(row.get("is_historic_district") or row.get("is_historic_landmark"))
    bf_site = row.get("nc_brownfield_site")
    tier = row.get("commerce_tier")

    if bf_site:
        incentives.append({
            "program": "NC DEQ Brownfields Tax Exclusion",
            "benefit": "5-year sliding-scale property tax exclusion (90% / 75% / 50% / 30% / 10%) + liability cap",
            "detail": bf_site,
        })
        max_credit_pct += 25

    if is_hist:
        nc_hist = 25 if tier in (1, 2) else 15
        incentives.append({
            "program": "Federal + NC Historic Rehab Tax Credit",
            "benefit": f"20% Federal + {nc_hist}% NC State = {20 + nc_hist}% stacked credit (income-producing)",
            "detail": row.get("historic_site_name") or "NRHP Historic District / Landmark",
        })
        max_credit_pct += 20 + nc_hist
    if is_qct or is_dda:
        why = " + ".join(x for x in ("HUD QCT" if is_qct else "", "2025 HUD DDA" if is_dda else "") if x)
        incentives.append({
            "program": "LIHTC 30% Eligible-Basis Boost",
            "benefit": "30% basis boost on 4% or 9% Federal Low-Income Housing Tax Credits",
            "detail": f"Qualifies via {why} ({nearby_lihtc} active LIHTC properties within 3mi)",
        })
        max_credit_pct = max(max_credit_pct, 30)
    if is_oz:
        incentives.append({
            "program": "Federal Qualified Opportunity Zone (QOZ)",
            "benefit": "Capital-gains tax deferral + 10-year tax-free appreciation step-up",
            "detail": "Rural OZ" if row.get("oz_rural") else "Designated Opportunity Zone Census Tract",
        })
    if tier == 1:
        incentives.append({
            "program": "NC Commerce Tier 1 Distress County",
            "benefit": "Priority NC Building Reuse Grants, Mill Rehab bonus & JDIG incentives",
            "detail": "Top 40 NC distressed county designation (2025)",
        })
    elif tier == 2:
        incentives.append({
            "program": "NC Commerce Tier 2 County",
            "benefit": "Eligible for NC Building Reuse Grants & Historic Mill Rehab bonus",
            "detail": "Middle 40 NC county tier (2025)",
        })

    # Deterministic Fix & Flip (70%-Rule MAO) & Large Building CRE Rental Underwriting
    eff_sqft = float(row.get("listing_building_sqft") or row.get("building_sqft") or 0)
    avm_val = float(row.get("avm_value") or 0)
    yr_b = int(row.get("year_built") or 0)
    open_v = int(row.get("open_violation_count") or 0)
    sba_rate_pct = float(row.get("live_sba_504_pct") or 7.34)

    flip_uw: dict[str, Any] | None = None
    if eff_sqft >= 700 and eff_sqft <= 6500 and (avm_val >= 100000 or basis >= 75000):
        # Guard against multi-unit parent-parcel AVMs (>2.5x asking price or >$2.5M on a <$700k home)
        sane_avm = avm_val if (avm_val > 0 and (basis <= 0 or avm_val <= basis * 2.5) and avm_val <= 2500000) else 0.0
        est_arv = round(max(sane_avm, basis * 1.05)) if sane_avm > 0 else round(basis * 1.25)
        heavy_rehab = (0 < yr_b <= 1978) or (open_v > 0)
        rehab_psf = 68.0 if heavy_rehab else 42.0
        est_rehab = round(min(est_arv * 0.38, max(25000.0, eff_sqft * rehab_psf)))
        carry_sell = round(est_arv * 0.11)  # 6m carry + closing + disposition
        mao_70 = max(0, round(est_arv * 0.70 - est_rehab))
        est_profit = round(est_arv - basis - est_rehab - carry_sell) if basis > 0 else None
        total_cash_in = (basis * 0.25 + est_rehab + est_arv * 0.04) if basis > 0 else 0
        est_roi_pct = round(100.0 * est_profit / total_cash_in, 1) if (est_profit is not None and total_cash_in > 0) else None
        flip_uw = {
            "est_arv_usd": est_arv,
            "rehab_tier": "heavy" if heavy_rehab else "cosmetic_mid",
            "rehab_psf": rehab_psf,
            "est_rehab_usd": est_rehab,
            "est_carry_sell_usd": carry_sell,
            "mao_70_rule_usd": mao_70,
            "spread_vs_mao_usd": round(mao_70 - basis) if basis > 0 else None,
            "est_net_profit_usd": est_profit,
            "est_cash_roi_pct": est_roi_pct,
        }

    cre_uw: dict[str, Any] | None = None
    lot_ac = float(row.get("lot_acres") or 0)
    max_sane_sf = max(60000.0, (lot_ac if lot_ac > 0 else 10.0) * 43560.0 * 3.0)
    if 5000 <= eff_sqft <= min(600000.0, max_sane_sf) and (basis <= 0 or (basis / eff_sqft) >= 25.0):
        basis_psf = round(basis / eff_sqft, 2) if basis > 0 else None
        repl_cost_psf = 155.0 if eff_sqft >= 15000 else 175.0
        disc_vs_repl = round(100.0 * (repl_cost_psf - basis_psf) / repl_cost_psf, 1) if basis_psf else None
        nnn_psf = float(row.get("listing_lease_psf") or (10.5 if eff_sqft >= 20000 else 13.5))
        est_nnn_noi = round(eff_sqft * nnn_psf * 0.92)  # 8% vacancy/mgmt allowance
        est_cap_pct = float(row.get("listing_cap_rate") or (round(100.0 * est_nnn_noi / basis, 2) if basis > 0 else 0)) or None
        sba_dscr = None
        if basis > 0 and est_nnn_noi > 0:
            # 85% LTV SBA 504 20-year amort at live SBA 504 rate
            loan_cre = basis * 0.85
            rm = (sba_rate_pct / 100.0) / 12.0
            ds_ann = loan_cre * (rm * (1 + rm) ** 240) / ((1 + rm) ** 240 - 1) * 12.0
            sba_dscr = round(est_nnn_noi / ds_ann, 2) if ds_ann > 0 else None
        cre_uw = {
            "building_sqft": round(eff_sqft),
            "basis_psf": basis_psf,
            "est_replacement_cost_psf": repl_cost_psf,
            "discount_vs_replacement_pct": disc_vs_repl,
            "est_nnn_rent_psf": nnn_psf,
            "est_annual_nnn_noi_usd": est_nnn_noi,
            "est_cap_rate_pct": est_cap_pct,
            "sba_504_rate_pct": sba_rate_pct,
            "est_sba_504_dscr": sba_dscr,
        }

    return {
        "section8_rental": {
            "zip5": row.get("situs_zip5"),
            "hud_fmr_fy": row.get("hud_fmr_fy"),
            "inferred_bedroom": br_lbl,
            "safmr_0br": row.get("hud_fmr_0br"),
            "safmr_1br": row.get("hud_fmr_1br"),
            "safmr_2br": row.get("hud_fmr_2br"),
            "safmr_3br": row.get("hud_fmr_3br"),
            "safmr_4br": row.get("hud_fmr_4br"),
            "safmr_100_monthly": fmr_100 or None,
            "safmr_110_pha_monthly": fmr_110,
            "market_rent_monthly": round(market_rent) if market_rent else None,
            "section8_vs_market_pct": s8_vs_mkt_pct,
            "basis_used_usd": round(basis) if basis else None,
            "gross_yield_100_pct": gross_yield_100,
            "gross_yield_110_pct": gross_yield_110,
            "est_dscr_at_110_safmr": dscr_110,
            "mortgage_rate_used_pct": mtg_rate_pct,
            "pe_sfr_homes_in_zip": pe_sfr_in_zip,
        },
        "tax_incentives": {
            "is_opportunity_zone": is_oz,
            "is_lihtc_qct": is_qct,
            "is_hud_dda_30pct_boost": is_dda,
            "dda_name": row.get("dda_name"),
            "is_historic_credit_eligible": is_hist,
            "is_nc_brownfield": bool(bf_site),
            "nc_brownfield_site": bf_site,
            "nc_commerce_tier": tier,
            "nearby_lihtc_3mi": nearby_lihtc,
            "estimated_max_credit_pct": max_credit_pct,
            "stacked_programs": incentives,
        },
        "path_of_growth": {
            "nearby_ncdot_stip_3mi": nearby_stip,
        },
        "fix_and_flip": flip_uw,
        "large_cre_rental": cre_uw,
    }


def screen_by_strategy(
    db: Database,
    *,
    strategy_code: str,
    state_fips: str = "37",
    county_fips: str | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """Deterministic multi-strategy opportunity screener across all 6 investing strategies."""
    st = state_fips.strip().zfill(2)
    lim = max(1, min(int(limit), 80))
    cf = county_fips.strip().zfill(3) if county_fips else None
    cf_sql = "AND p.county_fips = %s" if cf else ""

    with db.connection() as conn:
        if strategy_code == "carwash_express":
            params: list[Any] = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT cw.canonical_id::text AS canonical_id, cw.name, cw.brand_name,
                       cw.lifecycle_status, cw.wash_format, cw.opened_year, cw.vintage_cohort,
                       cw.address, cw.city, cw.county_fips,
                       p.owner_name, p.assessed_total::float8 AS assessed_total, p.lot_acres::float8 AS lot_acres,
                       pi.direct_vpd, pi.avm_value::float8 AS avm_value,
                       ST_Y(cw.geom) AS lat, ST_X(cw.geom) AS lon
                FROM enrichment.car_washes AS cw
                JOIN core.parcels_{st} AS p ON p.canonical_id = cw.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
                WHERE cw.state_fips = %s
                  AND cw.wash_format = 'express_tunnel'
                  AND cw.lifecycle_status IN ('non_operating', 'active')
                  {cf_sql}
                ORDER BY (cw.lifecycle_status = 'non_operating') DESC, pi.direct_vpd DESC NULLS LAST
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "carwash_self_serve_tf":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT cw.canonical_id::text AS canonical_id, cw.name, cw.brand_name,
                       cw.lifecycle_status, cw.wash_format, cw.is_touch_free, cw.opened_year,
                       cw.address, cw.city, cw.county_fips,
                       p.owner_name, p.assessed_total::float8 AS assessed_total, p.lot_acres::float8 AS lot_acres,
                       pi.direct_vpd, ST_Y(cw.geom) AS lat, ST_X(cw.geom) AS lon
                FROM enrichment.car_washes AS cw
                JOIN core.parcels_{st} AS p ON p.canonical_id = cw.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
                WHERE cw.state_fips = %s
                  AND (cw.wash_format IN ('self_serve', 'touch_free_iba') OR cw.is_touch_free IS TRUE)
                  {cf_sql}
                ORDER BY (cw.lifecycle_status = 'non_operating') DESC, pi.direct_vpd DESC NULLS LAST
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "self_storage":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT ss.canonical_id::text AS canonical_id, ss.name, ss.canonical_brand,
                       ss.lifecycle_status, ss.storage_format, ss.est_nrsf::float8 AS est_nrsf,
                       ss.opened_year, ss.address, ss.city, ss.county_fips,
                       p.owner_name, p.assessed_total::float8 AS assessed_total, p.lot_acres::float8 AS lot_acres,
                       pi.direct_vpd, ST_Y(ss.geom) AS lat, ST_X(ss.geom) AS lon
                FROM enrichment.self_storage_facilities AS ss
                LEFT JOIN core.parcels_{st} AS p ON p.canonical_id = ss.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = ss.canonical_id
                WHERE ss.state_fips = %s
                  AND ss.canonical_brand = 'Independent / Local'
                  {cf_sql.replace('p.county_fips', 'ss.county_fips')}
                ORDER BY (ss.lifecycle_status = 'non_operating') DESC, ss.lot_acres DESC NULLS LAST, pi.direct_vpd DESC NULLS LAST
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "section8_cashflow":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT
                    l.canonical_id::text AS canonical_id,
                    l.address_raw AS address, l.city, l.zip5, p.county_fips,
                    l.asking_price::float8 AS asking_price, l.bedrooms, l.bathrooms, l.building_sqft,
                    l.agent_name, l.brokerage_name, l.listing_url,
                    z.hud_fmr_2br, z.hud_fmr_3br, z.hud_fmr_4br,
                    ROUND((100.0 * (COALESCE(
                        CASE WHEN COALESCE(l.bedrooms, 3) >= 4 THEN z.hud_fmr_4br
                             WHEN COALESCE(l.bedrooms, 3) = 3 THEN z.hud_fmr_3br
                             ELSE z.hud_fmr_2br END, z.hud_fmr_3br
                    ) * 1.10 * 12.0) / NULLIF(l.asking_price, 0))::numeric, 2)::float8 AS safmr_110_yield_pct,
                    z.zori_latest::float8 AS market_zori,
                    ti.is_lihtc_qct, (dda.zip5 IS NOT NULL) AS is_hud_dda,
                    l.source_name, l.source_listing_id, l.mls_number, l.brokerage_name, l.agent_name,
                    l.listing_url, l.match_method, l.match_confidence::float8 AS match_confidence,
                    l.last_seen_at::date::text AS last_seen_date,
                    ST_Y(p.centroid) AS lat, ST_X(p.centroid) AS lon
                FROM market.listings AS l
                JOIN core.parcels_{st} AS p ON p.canonical_id = l.canonical_id
                JOIN enrichment.zip_intel AS z ON z.zip5 = COALESCE(l.zip5, p.situs_zip5)
                LEFT JOIN enrichment.tract_intel AS ti ON ti.tract_geoid = p.census_tract_geoid
                LEFT JOIN enrichment.hud_dda_zips AS dda ON dda.zip5 = COALESCE(l.zip5, p.situs_zip5)
                WHERE l.state_fips = %s
                  AND l.status = 'active'
                  AND l.asset_class IN ('residential', 'multifamily')
                  AND l.asking_price BETWEEN 75000 AND 380000
                  AND COALESCE(l.bedrooms, 0) >= 2
                  AND COALESCE(l.building_sqft, p.building_sqft, 0) >= 800
                  AND COALESCE(l.address_raw, '') !~* '(dry\\s*slip|boat\\s*slip|marina\\s*slip|lot\\s+only|ships\\s*watch|fractional|timeshare)'
                  AND COALESCE(l.headline, '') !~* '(fractional|timeshare|1/12|1/10|1/8|1/6|1/4\\s*share|co-ownership|boat\\s*slip|dry\\s*slip|mobile\\s*home\\s*only)'
                  AND COALESCE(l.property_type, '') !~* '(timeshare|fractional|mobile|manufactured|condo|co-op|townhouse)'
                  AND z.hud_fmr_3br IS NOT NULL
                  {cf_sql}
                ORDER BY safmr_110_yield_pct DESC NULLS LAST
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "tax_credit_dev":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT
                    l.canonical_id::text AS canonical_id,
                    l.address_raw AS address, l.city, l.zip5, p.county_fips,
                    l.asset_class, l.asking_price::float8 AS asking_price, p.lot_acres::float8 AS lot_acres,
                    ti.is_opportunity_zone, ti.is_lihtc_qct,
                    (dda.zip5 IS NOT NULL) AS is_hud_dda,
                    (pi.is_historic_district OR pi.is_historic_landmark) AS is_historic,
                    ct.commerce_tier,
                    (
                        (CASE WHEN ti.is_opportunity_zone THEN 1 ELSE 0 END) +
                        (CASE WHEN ti.is_lihtc_qct THEN 1 ELSE 0 END) +
                        (CASE WHEN dda.zip5 IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN pi.is_historic_district OR pi.is_historic_landmark THEN 2 ELSE 0 END) +
                        (CASE WHEN ct.commerce_tier = 1 THEN 1 ELSE 0 END)
                    ) AS incentive_stack_score,
                    l.source_name, l.source_listing_id, l.mls_number, l.brokerage_name, l.agent_name,
                    l.listing_url, l.match_method, l.match_confidence::float8 AS match_confidence,
                    l.last_seen_at::date::text AS last_seen_date,
                    ST_Y(p.centroid) AS lat, ST_X(p.centroid) AS lon
                FROM market.listings AS l
                JOIN core.parcels_{st} AS p ON p.canonical_id = l.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
                LEFT JOIN enrichment.tract_intel AS ti ON ti.tract_geoid = p.census_tract_geoid
                LEFT JOIN enrichment.hud_dda_zips AS dda ON dda.zip5 = COALESCE(l.zip5, p.situs_zip5)
                LEFT JOIN enrichment.nc_commerce_tiers AS ct ON ct.state_fips = p.state_fips AND ct.county_fips = p.county_fips
                WHERE l.state_fips = %s
                  AND l.status = 'active'
                  AND (
                      ti.is_opportunity_zone IS TRUE
                      OR ti.is_lihtc_qct IS TRUE
                      OR dda.zip5 IS NOT NULL
                      OR pi.is_historic_district IS TRUE
                      OR pi.is_historic_landmark IS TRUE
                  )
                  {cf_sql}
                ORDER BY incentive_stack_score DESC, p.lot_acres DESC NULLS LAST
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "path_of_growth_land":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT * FROM (
                    SELECT
                        l.canonical_id::text AS canonical_id,
                        l.address_raw AS address, l.city, p.county_fips,
                        l.asking_price::float8 AS asking_price, p.lot_acres::float8 AS lot_acres,
                        pi.direct_vpd,
                        (
                            SELECT s.tip_id || ' (' || COALESCE(s.route, '') || ')'
                            FROM enrichment.ncdot_stip_projects s
                            WHERE s.state_fips = '37' AND s.geom IS NOT NULL
                              AND ST_DWithin(s.geom::geography, p.centroid::geography, 4828)
                            ORDER BY ST_Distance(s.geom::geography, p.centroid::geography) ASC
                            LIMIT 1
                        ) AS nearest_stip_project,
                        (
                            SELECT COUNT(*)::int FROM identity.corporate_parcel_links cpl
                            WHERE cpl.state_fips = '37' AND cpl.county_fips = p.county_fips
                              AND cpl.category IN ('homebuilder_landbank', 'retail_qsr_expansion')
                              AND cpl.last_sale_date >= CURRENT_DATE - INTERVAL '365 days'
                        ) AS county_builder_retail_buys_12m,
                        l.source_name, l.source_listing_id, l.mls_number, l.brokerage_name, l.agent_name,
                        l.listing_url, l.match_method, l.match_confidence::float8 AS match_confidence,
                        l.last_seen_at::date::text AS last_seen_date,
                        ST_Y(p.centroid) AS lat, ST_X(p.centroid) AS lon
                    FROM market.listings AS l
                    JOIN core.parcels_{st} AS p ON p.canonical_id = l.canonical_id
                    LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
                    WHERE l.state_fips = %s
                      AND l.status = 'active'
                      AND l.asset_class IN ('land', 'commercial', 'industrial')
                      AND COALESCE(p.lot_acres, 0) >= 1.5
                      AND p.centroid IS NOT NULL
                      {cf_sql}
                ) AS q
                ORDER BY (q.nearest_stip_project IS NOT NULL) DESC, q.county_builder_retail_buys_12m DESC, q.direct_vpd DESC NULLS LAST
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "fix_and_flip":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT * FROM (
                    SELECT DISTINCT ON (l.canonical_id)
                        l.canonical_id::text AS canonical_id,
                        l.address_raw AS address, l.city, l.zip5, p.county_fips,
                        l.asking_price::float8 AS asking_price, l.original_price::float8 AS original_price,
                        l.days_on_market, l.bedrooms, l.bathrooms,
                        COALESCE(l.building_sqft, p.building_sqft)::float8 AS building_sqft,
                        p.year_built, p.open_violation_count, p.tax_delinquent_flag,
                        pi.avm_value::float8 AS est_arv,
                        ROUND((100.0 * (pi.avm_value - l.asking_price) / NULLIF(pi.avm_value, 0))::numeric, 1)::float8 AS avm_discount_pct,
                        ROUND(GREATEST(25000, COALESCE(l.building_sqft, p.building_sqft, 1400) * (CASE WHEN COALESCE(p.year_built, 1995) <= 1978 OR COALESCE(p.open_violation_count, 0) > 0 THEN 65 ELSE 42 END))::numeric, 0)::float8 AS est_rehab_usd,
                        ROUND((pi.avm_value * 0.70 - GREATEST(25000, COALESCE(l.building_sqft, p.building_sqft, 1400) * (CASE WHEN COALESCE(p.year_built, 1995) <= 1978 OR COALESCE(p.open_violation_count, 0) > 0 THEN 65 ELSE 42 END)))::numeric, 0)::float8 AS mao_70_usd,
                        ROUND((pi.avm_value * 0.89 - l.asking_price - GREATEST(25000, COALESCE(l.building_sqft, p.building_sqft, 1400) * (CASE WHEN COALESCE(p.year_built, 1995) <= 1978 OR COALESCE(p.open_violation_count, 0) > 0 THEN 65 ELSE 42 END)))::numeric, 0)::float8 AS est_net_profit_usd,
                        l.source_name, l.source_listing_id, l.mls_number, l.brokerage_name, l.agent_name,
                        l.listing_url, l.match_method, l.match_confidence::float8 AS match_confidence,
                        l.last_seen_at::date::text AS last_seen_date,
                        ST_Y(p.centroid) AS lat, ST_X(p.centroid) AS lon
                    FROM market.listings AS l
                    JOIN core.parcels_{st} AS p ON p.canonical_id = l.canonical_id
                    JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
                    WHERE l.state_fips = %s
                      AND l.status = 'active'
                      AND l.asset_class = 'residential'
                      AND l.asking_price BETWEEN 75000 AND 650000
                      AND COALESCE(l.bedrooms, 0) >= 2
                      AND COALESCE(l.building_sqft, p.building_sqft, 0) BETWEEN 850 AND 4800
                      AND COALESCE(p.lot_acres, 0.5) <= 5.0
                      AND COALESCE(l.address_raw, '') !~* '(dry\\s*slip|boat\\s*slip|ships\\s*watch|fractional|timeshare)'
                      AND COALESCE(l.headline, '') !~* '(fractional|timeshare|1/12|1/10|1/8|1/6|1/4\\s*share|co-ownership|mobile\\s*home\\s*only)'
                      AND COALESCE(l.property_type, '') !~* '(timeshare|fractional|mobile|manufactured|condo|co-op|townhome|townhouse)'
                      AND pi.avm_value IS NOT NULL
                      AND pi.avm_value BETWEEN l.asking_price * 1.22 AND LEAST(1500000, l.asking_price * 2.5)
                      {cf_sql}
                    ORDER BY l.canonical_id, l.asking_price ASC
                ) AS q
                WHERE q.est_net_profit_usd >= 35000
                ORDER BY q.est_net_profit_usd DESC
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "large_building_cre_rental":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT * FROM (
                    SELECT DISTINCT ON (l.canonical_id)
                        l.canonical_id::text AS canonical_id,
                        l.address_raw AS address, l.city, l.zip5, p.county_fips,
                        l.asset_class, l.property_type, l.listing_type,
                        l.asking_price::float8 AS asking_price,
                        COALESCE(l.building_sqft, p.building_sqft)::float8 AS building_sqft,
                        p.lot_acres::float8 AS lot_acres,
                        ROUND((l.asking_price / NULLIF(COALESCE(l.building_sqft, p.building_sqft), 0))::numeric, 2)::float8 AS price_psf,
                        COALESCE(l.lease_rate_psf, CASE WHEN COALESCE(l.building_sqft, p.building_sqft, 0) >= 20000 THEN 10.5 ELSE 13.5 END)::float8 AS est_nnn_psf,
                        COALESCE(l.cap_rate, ROUND((100.0 * (COALESCE(l.building_sqft, p.building_sqft) * (CASE WHEN COALESCE(l.building_sqft, p.building_sqft, 0) >= 20000 THEN 10.5 ELSE 13.5 END) * 0.92) / NULLIF(l.asking_price, 0))::numeric, 2))::float8 AS est_cap_rate_pct,
                        pi.direct_vpd, pi.nearest_airport_mi::float8 AS nearest_airport_mi,
                        l.source_name, l.source_listing_id, l.mls_number, l.agent_name, l.brokerage_name,
                        l.listing_url, l.match_method, l.match_confidence::float8 AS match_confidence,
                        l.last_seen_at::date::text AS last_seen_date,
                        ST_Y(p.centroid) AS lat, ST_X(p.centroid) AS lon
                    FROM market.listings AS l
                    JOIN core.parcels_{st} AS p ON p.canonical_id = l.canonical_id
                    LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
                    WHERE l.state_fips = %s
                      AND l.status = 'active'
                      AND l.asset_class IN ('industrial', 'commercial', 'office', 'retail', 'mixed_use')
                      AND COALESCE(l.building_sqft, p.building_sqft, 0) BETWEEN 6000 AND 600000
                      AND COALESCE(l.building_sqft, p.building_sqft, 0) <= GREATEST(60000, COALESCE(p.lot_acres, 10) * 43560 * 3.0)
                      AND COALESCE(l.asking_price, 0) >= 250000
                      AND (l.asking_price / NULLIF(COALESCE(l.building_sqft, p.building_sqft), 0)) >= 25
                      {cf_sql}
                    ORDER BY l.canonical_id, l.asking_price ASC
                ) AS q
                ORDER BY (q.building_sqft >= 10000) DESC, q.est_cap_rate_pct DESC NULLS LAST, q.building_sqft DESC
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "multifamily_value_add":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT * FROM (
                    SELECT DISTINCT ON (l.canonical_id)
                        l.canonical_id::text AS canonical_id,
                        l.address_raw AS address, l.city, l.zip5, p.county_fips,
                        l.asking_price::float8 AS asking_price, l.units, l.building_sqft::float8 AS building_sqft,
                        ROUND((l.asking_price / NULLIF(COALESCE(l.units, 4), 0))::numeric, 0)::float8 AS price_per_unit,
                        z.hud_fmr_2br, z.zori_latest::float8 AS market_zori,
                        ci.pep_pop_growth_4y_pct::float8 AS pop_growth_4y,
                        ti.is_opportunity_zone, ti.is_lihtc_qct,
                        l.source_name, l.source_listing_id, l.mls_number, l.agent_name, l.brokerage_name,
                        l.listing_url, l.match_method, l.match_confidence::float8 AS match_confidence,
                        l.last_seen_at::date::text AS last_seen_date,
                        ST_Y(p.centroid) AS lat, ST_X(p.centroid) AS lon
                    FROM market.listings AS l
                    JOIN core.parcels_{st} AS p ON p.canonical_id = l.canonical_id
                    LEFT JOIN enrichment.zip_intel AS z ON z.zip5 = COALESCE(l.zip5, p.situs_zip5)
                    LEFT JOIN enrichment.tract_intel AS ti ON ti.tract_geoid = p.census_tract_geoid
                    LEFT JOIN enrichment.county_intel AS ci ON ci.state_fips = p.state_fips AND ci.county_fips = p.county_fips
                    WHERE l.state_fips = %s
                      AND l.status = 'active'
                      AND l.asset_class = 'multifamily'
                      AND COALESCE(l.asking_price, 0) >= 120000
                      {cf_sql}
                    ORDER BY l.canonical_id, l.asking_price ASC
                ) AS q
                ORDER BY q.pop_growth_4y DESC NULLS LAST, q.asking_price ASC
                LIMIT %s
                """,
                params,
            ).fetchall()
        elif strategy_code == "distressed_off_market":
            params = [st] + ([cf] if cf else []) + [lim]
            rows = conn.execute(
                f"""
                SELECT * FROM (
                    SELECT
                        p.canonical_id::text AS canonical_id,
                        p.situs_address AS address, p.situs_city AS city, p.situs_zip5 AS zip5, p.county_fips,
                        p.owner_name, p.assessed_total::float8 AS assessed_total, p.lot_acres::float8 AS lot_acres,
                        p.open_violation_count,
                        td.status AS tax_status, td.amount_due::float8 AS tax_amount_due,
                        (sba.loan_uid IS NOT NULL) AS has_sba_chargeoff,
                        oc.motivation_score::float8 AS motivation_score,
                        oc.estimated_principal_age, oc.parcel_count AS cluster_parcels,
                        pi.direct_vpd, pi.avm_value::float8 AS avm_value,
                        (
                            (CASE WHEN td.status = 'tax_foreclosure' THEN 45 WHEN td.record_uid IS NOT NULL THEN 25 ELSE 0 END) +
                            (CASE WHEN COALESCE(p.open_violation_count, 0) > 0 THEN LEAST(30, p.open_violation_count * 12) ELSE 0 END) +
                            (CASE WHEN sba.loan_uid IS NOT NULL THEN 35 ELSE 0 END) +
                            COALESCE(oc.motivation_score * 0.4, 0)
                        )::numeric(6,1)::float8 AS distress_score,
                        ST_Y(p.centroid) AS lat, ST_X(p.centroid) AS lon
                    FROM core.parcels_{st} AS p
                    LEFT JOIN LATERAL (
                        SELECT record_uid, status, amount_due FROM core.tax_delinquency
                        WHERE canonical_id = p.canonical_id ORDER BY (status = 'tax_foreclosure') DESC, amount_due DESC NULLS LAST LIMIT 1
                    ) AS td ON TRUE
                    LEFT JOIN LATERAL (
                        SELECT loan_uid FROM identity.sba_loans
                        WHERE matched_canonical_id = p.canonical_id AND is_chargeoff IS TRUE LIMIT 1
                    ) AS sba ON TRUE
                    LEFT JOIN identity.entities AS ent
                      ON ent.state_fips = p.state_fips AND ent.entity_name_norm = p.owner_name_norm
                    LEFT JOIN identity.owner_clusters AS oc ON oc.cluster_id = ent.cluster_id
                    LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = p.canonical_id
                    WHERE p.state_fips = %s
                      AND p.centroid IS NOT NULL
                      AND p.gov_level IS NULL
                      AND COALESCE(p.owner_type, '') <> 'gov'
                      AND COALESCE(p.assessed_total, 0) >= 85000
                      AND (td.record_uid IS NOT NULL OR COALESCE(p.open_violation_count, 0) > 0 OR sba.loan_uid IS NOT NULL)
                      {cf_sql}
                ) AS q
                ORDER BY q.distress_score DESC, q.assessed_total DESC NULLS LAST
                LIMIT %s
                """,
                params,
            ).fetchall()
        else:
            return {"error": f"Unknown strategy_code: {strategy_code}", "available": [x["code"] for x in STRATEGY_CATALOG]}

        # Attach distilled public-company benchmarks for this strategy
        meta = next((s for s in STRATEGY_CATALOG if s["code"] == strategy_code), {})
        pub_tickers = meta.get("public_tickers") or []
        benchmarks = []
        if pub_tickers:
            benchmarks = [
                dict(x)
                for x in conn.execute(
                    """
                    SELECT ticker, company_name, re_sector, filings_10k_count, filings_10q_count,
                           transcripts_count, latest_transcript_date::text AS latest_transcript_date,
                           latest_tone_score::float8 AS latest_tone_score, guidance_raised_flag,
                           sector_metrics_json
                    FROM enrichment.public_sector_intel
                    WHERE ticker = ANY(%s)
                    ORDER BY ticker
                    """,
                    (pub_tickers,),
                ).fetchall()
            ]

    return {
        "strategy": meta,
        "state_fips": st,
        "county_fips": cf,
        "count": len(rows),
        "public_benchmarks": benchmarks,
        "items": [dict(r) for r in rows],
    }
