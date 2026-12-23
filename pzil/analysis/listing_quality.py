"""Cross-Asset-Class Property Quality Grader (Top-Tier vs Mediocre across every RE asset class).

Grades every active NC listing in `market.listings` (Commercial, Industrial,
Multifamily, Residential, Land) on a transparent 0-100 institutional rubric:
  - Location, Traffic & 2-3yr Growth Forecast (0..25)
  - Valuation, Cap Rate / Rent Yield & Pricing Discipline (0..25)
  - Physical Utility, Excess Land / Teardown / Mixed-Use Edge (0..15)
  - Passive Rent Infrastructure Bonus: Cell Towers, Billboards & HV Power (0..15)
  - Tax Incentives & Infrastructure Catalysts: OZ, QCT, STIP, Brownfields (0..10)
  - Risk & Headwind Deductions: FEMA Flood, DEQ Hazmat/UST, WARN Layoffs, Crime (-25..0)

Outputs A+ (TROPHY_TOP_TIER) | A (TOP_TIER) | B (SOLID) | C (MEDIOCRE) | D (PASS_RISK)
with explicit strengths & red-flag evidence arrays.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from pzil.db import Database

log = logging.getLogger(__name__)


def _asset_bucket(asset_class: str | None) -> str:
    ac = (asset_class or "residential").strip().lower()
    if ac in ("commercial", "retail", "office", "mixed_use"):
        return "commercial"
    if ac == "industrial":
        return "industrial"
    if ac == "multifamily":
        return "multifamily"
    if ac == "land":
        return "land"
    return "residential"


def score_single_listing(row: dict[str, Any]) -> dict[str, Any]:
    """Deterministically scores one active listing across all 6 institutional pillars."""
    bucket = _asset_bucket(row.get("asset_class"))
    strengths: list[str] = []
    red_flags: list[str] = []

    ask = float(row.get("asking_price") or 0)
    lease_psf = float(row.get("lease_rate_psf") or 0)
    cap_rate = float(row.get("cap_rate") or 0)
    sqft = float(row.get("building_sqft") or row.get("parcel_building_sqft") or 0)
    acres = float(row.get("lot_acres") or 0)
    if acres == 0 and row.get("lot_sqft"):
        acres = float(row["lot_sqft"]) / 43560.0
    avm = float(row.get("avm_value") or 0)
    assessed = float(row.get("assessed_total") or 0)
    vpd = int(row.get("direct_vpd") or row.get("nearby_vpd") or 0)
    dom = int(row.get("days_on_market") or 0)
    yr_built = int(row.get("year_built") or 0)

    # ------------------------------------------------------------------
    # Pillar 1: Location, Traffic & 2-3yr Submarket Growth (0..25)
    # ------------------------------------------------------------------
    loc_pts = 5  # neutral baseline
    zf_score = int(row.get("growth_forecast_score") or 0)
    zf_tier = str(row.get("forecast_tier") or "")
    if zf_tier == "BOOM_AFFLUENT":
        loc_pts += 11
        strengths.append(f"2–3yr Boom + Affluent Wealth Shift ZIP ({zf_score}/100)")
    elif zf_tier == "BOOM_VOLUME":
        loc_pts += 9
        strengths.append(f"2–3yr High-Growth Surge ZIP ({zf_score}/100)")
    elif zf_tier == "JOB_CATALYST":
        loc_pts += 8
        strengths.append(f"2–3yr Job Catalyst Submarket ({zf_score}/100)")
    elif zf_tier == "STEADY_GROWTH":
        loc_pts += 4
    elif zf_tier == "HEADWIND_WARN":
        loc_pts -= 3
        red_flags.append("ZIP facing 2026 WARN layoff headwinds")

    if bucket in ("commercial", "industrial", "land"):
        if vpd >= 30_000:
            loc_pts += 9
            strengths.append(f"Prime Highway Visibility ({vpd:,} VPD)")
        elif vpd >= 15_000:
            loc_pts += 6
            strengths.append(f"Strong Corridor Traffic ({vpd:,} VPD)")
        elif vpd >= 8_000:
            loc_pts += 3
    else:
        hh_inc = float(row.get("median_household_income") or row.get("baseline_med_income") or 0)
        pop_g = float(row.get("pep_pop_growth_4y_pct") or 0)
        if hh_inc >= 90_000:
            loc_pts += 5
            strengths.append(f"Affluent Trade Area (${int(hh_inc):,} Med. HH Inc)")
        elif hh_inc >= 65_000:
            loc_pts += 3
        if pop_g >= 6.0:
            loc_pts += 4
            strengths.append(f"Rapid 4y Pop Growth (+{pop_g:.1f}%)")
        elif pop_g >= 2.5:
            loc_pts += 2

    crime_tier = str(row.get("crime_tier") or "").lower()
    if crime_tier in ("very_low", "low"):
        loc_pts += 2
    loc_pts = max(0, min(25, loc_pts))

    # ------------------------------------------------------------------
    # Pillar 2: Valuation, Yield & Pricing Discipline (0..25)
    # ------------------------------------------------------------------
    val_pts = 10  # baseline if unpriced / for lease
    ref_val = avm if (avm > 25_000 and (assessed == 0 or avm <= assessed * 2.5)) else assessed
    if ask > 0 and ref_val > 25_000:
        ratio = ask / ref_val
        if ratio <= 0.80:
            val_pts = 23
            strengths.append(f"Priced {int(round((1 - ratio) * 100))}% Below AVM/Assessed Value")
        elif ratio <= 0.92:
            val_pts = 19
            strengths.append(f"Discounted {int(round((1 - ratio) * 100))}% vs Valuation")
        elif ratio <= 1.05:
            val_pts = 15
        elif ratio <= 1.25:
            val_pts = 10
        elif ratio <= 1.50:
            val_pts = 6
            red_flags.append(f"Asking {int(round((ratio - 1) * 100))}% above valuation benchmark")
        else:
            val_pts = 2
            red_flags.append(f"Heavily Overpriced ({ratio:.1f}x AVM/assessed)")

    if cap_rate >= 7.5:
        val_pts = min(25, val_pts + 6)
        strengths.append(f"High In-Place Cap Rate ({cap_rate:.2f}%)")
    elif cap_rate >= 6.2:
        val_pts = min(25, val_pts + 3)
        strengths.append(f"Solid Cap Rate ({cap_rate:.2f}%)")

    rent_yield = float(row.get("rent_yield_pct") or 0)
    if bucket in ("residential", "multifamily") and rent_yield >= 9.0:
        val_pts = min(25, val_pts + 5)
        strengths.append(f"Strong Gross Rent Yield ({rent_yield:.1f}%)")
    elif bucket in ("residential", "multifamily") and rent_yield >= 7.0:
        val_pts = min(25, val_pts + 3)

    if ask > 0 and sqft >= 2000 and bucket in ("industrial", "commercial"):
        psf = ask / sqft
        if bucket == "industrial" and 25 <= psf <= 115:
            val_pts = min(25, val_pts + 4)
            strengths.append(f"Attractive Industrial Basis (${int(round(psf))}/sf)")
        elif bucket == "commercial" and 30 <= psf <= 175:
            val_pts = min(25, val_pts + 3)
            strengths.append(f"Attractive CRE Basis (${int(round(psf))}/sf)")

    if lease_psf > 0 and ask == 0:
        val_pts = max(val_pts, 13)
    val_pts = max(0, min(25, val_pts))

    # ------------------------------------------------------------------
    # Pillar 3: Physical Utility, Scale & Value-Add Edge (0..15)
    # ------------------------------------------------------------------
    phys_pts = 6
    if bucket == "industrial" and sqft >= 10_000:
        phys_pts += 4
        strengths.append(f"Institutional Industrial Scale ({int(sqft):,} sf)")
    elif bucket == "commercial" and sqft >= 5_000:
        phys_pts += 3
    elif bucket == "land" and acres >= 2.0:
        phys_pts += 4
        strengths.append(f"Developable Tract ({acres:.1f} ac)")
    elif bucket in ("residential", "multifamily") and sqft >= 1_600:
        phys_pts += 2

    if yr_built >= 2010:
        phys_pts += 2
    elif 0 < yr_built < 1965 and bucket in ("residential", "commercial"):
        phys_pts -= 1

    if row.get("is_mixed_use"):
        phys_pts += 3
        strengths.append("Verified Multi-Use / Mixed-Use Asset")
    if row.get("is_excess_land_ios"):
        phys_pts += 4
        strengths.append("Excess Land / IOS Expansion Upside")
    if row.get("is_covered_land_teardown"):
        phys_pts += 4
        strengths.append("Covered-Land Redevelopment Play")
    if row.get("is_heir_estate") or row.get("is_out_of_state_long_hold"):
        phys_pts += 2
        strengths.append("Motivated Seller Profile (Estate / 10y+ Absentee)")
    phys_pts = max(0, min(15, phys_pts))

    # ------------------------------------------------------------------
    # Pillar 4: Passive Rent Infrastructure Bonus (0..15)
    #   Cell Towers + Billboards + New-Billboard Eligibility + HV Power
    # ------------------------------------------------------------------
    infra_pts = 0
    has_tower = bool(row.get("has_cell_tower"))
    has_bb = bool(row.get("has_billboard"))
    bb_elig = bool(row.get("billboard_eligible_new"))
    tower_rent = int(row.get("tower_rent_mid") or 0)
    bb_rent = int(row.get("billboard_rent_mid") or 0)
    est_passive_mo = tower_rent + bb_rent
    bb_jstat = row.get("billboard_jurisdiction_status")

    if has_tower:
        infra_pts += 12 if tower_rent > 0 else 7
        strengths.append(
            f"Existing Cell Tower on Parcel (~${tower_rent:,}/mo est. passive lease)"
            if tower_rent > 0
            else "Existing FCC Registered Cell Tower on Parcel"
        )
    if has_bb:
        is_scarce = bb_jstat in ("PROHIBITED_MORATORIUM", "CAP_AND_REPLACE_DIGITAL") or bool(row.get("billboard_is_digital"))
        infra_pts += 12 if is_scarce else 8
        tag = "Grandfathered/Digital Scarce" if is_scarce else "NCDOT Permitted"
        strengths.append(f"{tag} Billboard on Parcel (~${bb_rent:,}/mo est. passive rent)")
    elif bb_elig and bucket in ("commercial", "industrial", "land"):
        infra_pts += 7
        est_passive_mo += 650
        strengths.append("New Billboard Permit Eligible (Allowed Corridor + >=10k VPD + >500ft Spacing)")

    sub_mi = row.get("nearest_substation_mi")
    sub_kv = float(row.get("nearest_substation_kv") or 0)
    if bucket in ("industrial", "land", "commercial") and sub_mi is not None and float(sub_mi) <= 2.0 and sub_kv >= 100:
        infra_pts += 5
        strengths.append(f"High-Voltage Power Advantage ({float(sub_mi):.1f}mi to {int(sub_kv)}kV Substation)")

    infra_pts = max(0, min(15, infra_pts))

    # ------------------------------------------------------------------
    # Pillar 5: Tax Credits & Development Catalysts (0..10)
    # ------------------------------------------------------------------
    cat_pts = 0
    if row.get("is_opportunity_zone"):
        cat_pts += 4
        strengths.append("Federal Opportunity Zone Tax Deferral")
    if row.get("is_lihtc_qct"):
        cat_pts += 3
        strengths.append("HUD LIHTC QCT (30% Basis Boost)")
    if row.get("stip_highway_projects") and int(row["stip_highway_projects"]) >= 3:
        cat_pts += 3
        strengths.append(f"NCDOT STIP Highway Widening Corridor ({int(row['stip_highway_projects'])} projects)")
    if row.get("planned_use_mix_summary"):
        cat_pts += 3
        strengths.append("Active Planned Redevelopment Pipeline")
    cat_pts = max(0, min(10, cat_pts))

    # ------------------------------------------------------------------
    # Pillar 6: Risk & Headwind Deductions (-25..0)
    # ------------------------------------------------------------------
    risk_pts = 0
    if row.get("is_sfha"):
        risk_pts -= 10
        red_flags.append(f"FEMA SFHA Flood Zone ({row.get('fema_flood_zone') or 'AE/A'})")
    if row.get("has_deq_dsca_or_hazmat"):
        risk_pts -= 12
        red_flags.append("NC DEQ Dry-Cleaner / Inactive Hazmat Site")
    elif row.get("has_deq_ust") and bucket in ("residential", "multifamily"):
        risk_pts -= 6
        red_flags.append("NC DEQ Underground Storage Tank on parcel")
    if row.get("near_warn_closure_3mi"):
        risk_pts -= 5
        red_flags.append("Near 2026 NC WARN Facility Closing")
    if crime_tier in ("very_high", "high"):
        risk_pts -= 5
        red_flags.append(f"Elevated Crime Tier ({crime_tier.replace('_', ' ')})")
    if dom >= 180 and val_pts <= 10:
        risk_pts -= 6
        red_flags.append(f"Stale Listing ({dom} DOM) without price discount")
    risk_pts = max(-25, min(0, risk_pts))

    total = max(0, min(100, loc_pts + val_pts + phys_pts + infra_pts + cat_pts + risk_pts))
    if total >= 60:
        grade, tier = "A+", "TROPHY_TOP_TIER"
    elif total >= 50:
        grade, tier = "A", "TOP_TIER"
    elif total >= 38:
        grade, tier = "B", "SOLID"
    elif total >= 26:
        grade, tier = "C", "MEDIOCRE"
    else:
        grade, tier = "D", "PASS_RISK"

    top_str = strengths[0] if strengths else "Standard market fundamentals"
    top_rf = f" · Watch: {red_flags[0]}" if red_flags else ""
    verdict = f"{grade} ({total}/100) — {top_str}{top_rf}"

    return {
        "listing_uid": row["listing_uid"],
        "state_fips": row.get("state_fips") or "37",
        "county_fips": row.get("county_fips"),
        "canonical_id": row.get("canonical_id"),
        "asset_bucket": bucket,
        "quality_score": total,
        "quality_grade": grade,
        "quality_tier": tier,
        "location_growth_pts": loc_pts,
        "valuation_pricing_pts": val_pts,
        "physical_utility_pts": phys_pts,
        "passive_infra_pts": infra_pts,
        "catalyst_incentive_pts": cat_pts,
        "risk_penalty_pts": risk_pts,
        "has_cell_tower": has_tower,
        "has_billboard": has_bb,
        "billboard_eligible_new": bb_elig,
        "est_passive_rent_mo": est_passive_mo,
        "billboard_jurisdiction_status": bb_jstat,
        "strengths_json": strengths[:6],
        "red_flags_json": red_flags[:5],
        "verdict_summary": verdict[:280],
    }


def grade_nc_active_listings(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Scores every active NC listing into `enrichment.listing_quality_scores`."""
    t0 = time.time()
    st = state_fips.strip().zfill(2)

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        rows = conn.execute(
            """
            WITH bb_agg AS (
                SELECT
                    canonical_id,
                    BOOL_OR(is_digital) AS billboard_is_digital,
                    MAX(jurisdiction_status) AS billboard_jurisdiction_status,
                    SUM((COALESCE(est_monthly_rent_low, 0) + COALESCE(est_monthly_rent_high, 0)) / 2)::int AS billboard_rent_mid
                FROM enrichment.billboards
                WHERE state_fips = %s AND canonical_id IS NOT NULL
                GROUP BY canonical_id
            ),
            ct_agg AS (
                SELECT
                    canonical_id,
                    SUM((COALESCE(est_monthly_rent_low, 0) + COALESCE(est_monthly_rent_high, 0)) / 2)::int AS tower_rent_mid
                FROM enrichment.cell_towers
                WHERE state_fips = %s AND canonical_id IS NOT NULL
                GROUP BY canonical_id
            )
            SELECT
                l.listing_uid,
                l.state_fips,
                COALESCE(l.county_fips, p.county_fips) AS county_fips,
                l.canonical_id::text AS canonical_id,
                l.asset_class,
                l.asking_price::float8 AS asking_price,
                l.lease_rate_psf::float8 AS lease_rate_psf,
                l.cap_rate::float8 AS cap_rate,
                l.building_sqft::float8 AS building_sqft,
                l.lot_sqft::float8 AS lot_sqft,
                l.days_on_market,
                COALESCE(l.year_built, p.year_built) AS year_built,
                p.building_sqft::float8 AS parcel_building_sqft,
                p.lot_acres::float8 AS lot_acres,
                p.assessed_total::float8 AS assessed_total,
                p.is_sfha,
                p.fema_flood_zone,
                p.is_mixed_use,
                p.planned_use_mix_summary,
                p.has_billboard,
                p.has_cell_tower,
                p.billboard_eligible_new,
                pi.avm_value::float8 AS avm_value,
                pi.direct_vpd,
                pi.nearby_vpd,
                pi.is_opportunity_zone,
                pi.is_lihtc_qct,
                pi.crime_tier,
                pi.pep_pop_growth_4y_pct::float8 AS pep_pop_growth_4y_pct,
                pi.rent_yield_pct::float8 AS rent_yield_pct,
                zf.growth_forecast_score,
                zf.forecast_tier,
                zf.baseline_med_income::float8 AS baseline_med_income,
                zf.stip_highway_projects,
                ofg.is_heir_estate,
                ofg.is_out_of_state_long_hold,
                ofg.is_excess_land_ios,
                ofg.is_covered_land_teardown,
                ofg.has_deq_ust,
                ofg.has_deq_dsca_or_hazmat,
                ofg.near_warn_closure_3mi,
                ofg.nearest_substation_mi::float8 AS nearest_substation_mi,
                ofg.nearest_substation_kv::float8 AS nearest_substation_kv,
                bb.billboard_is_digital,
                bb.billboard_jurisdiction_status,
                bb.billboard_rent_mid,
                ct.tower_rent_mid
            FROM market.listings l
            LEFT JOIN core.parcels_37 p ON p.canonical_id = l.canonical_id
            LEFT JOIN core.v_parcel_enriched pi ON pi.canonical_id = l.canonical_id
            LEFT JOIN enrichment.zip_growth_forecast_2_3yr zf ON zf.zip5 = COALESCE(l.zip5, p.situs_zip5) AND zf.state_fips = %s
            LEFT JOIN enrichment.parcel_opportunity_flags ofg ON ofg.canonical_id = l.canonical_id
            LEFT JOIN bb_agg bb ON bb.canonical_id = l.canonical_id
            LEFT JOIN ct_agg ct ON ct.canonical_id = l.canonical_id
            WHERE l.state_fips = %s AND l.status = 'active'
            """,
            (st, st, st, st),
        ).fetchall()

        scored_tuples: list[tuple[Any, ...]] = []
        tier_counts: dict[str, int] = {}
        bucket_top: dict[str, int] = {}
        infra_hits = {"cell_tower": 0, "billboard": 0, "billboard_eligible_new": 0}

        for r in rows:
            s = score_single_listing(dict(r))
            tier_counts[s["quality_tier"]] = tier_counts.get(s["quality_tier"], 0) + 1
            if s["quality_tier"] in ("TROPHY_TOP_TIER", "TOP_TIER"):
                bucket_top[s["asset_bucket"]] = bucket_top.get(s["asset_bucket"], 0) + 1
            if s["has_cell_tower"]:
                infra_hits["cell_tower"] += 1
            if s["has_billboard"]:
                infra_hits["billboard"] += 1
            if s["billboard_eligible_new"]:
                infra_hits["billboard_eligible_new"] += 1
            scored_tuples.append(
                (
                    s["listing_uid"], s["state_fips"], s["county_fips"], s["canonical_id"],
                    s["asset_bucket"], s["quality_score"], s["quality_grade"], s["quality_tier"],
                    s["location_growth_pts"], s["valuation_pricing_pts"], s["physical_utility_pts"],
                    s["passive_infra_pts"], s["catalyst_incentive_pts"], s["risk_penalty_pts"],
                    s["has_cell_tower"], s["has_billboard"], s["billboard_eligible_new"],
                    s["est_passive_rent_mo"], s["billboard_jurisdiction_status"],
                    json.dumps(s["strengths_json"]), json.dumps(s["red_flags_json"]),
                    s["verdict_summary"],
                )
            )

        with conn.cursor() as cur:
            cur.execute("DELETE FROM enrichment.listing_quality_scores WHERE state_fips = %s", (st,))
            sql = """
                INSERT INTO enrichment.listing_quality_scores (
                    listing_uid, state_fips, county_fips, canonical_id,
                    asset_bucket, quality_score, quality_grade, quality_tier,
                    location_growth_pts, valuation_pricing_pts, physical_utility_pts,
                    passive_infra_pts, catalyst_incentive_pts, risk_penalty_pts,
                    has_cell_tower, has_billboard, billboard_eligible_new,
                    est_passive_rent_mo, billboard_jurisdiction_status,
                    strengths_json, red_flags_json, verdict_summary
                ) VALUES (
                    %s, %s, %s, %s::uuid,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    %s::jsonb, %s::jsonb, %s
                )
            """
            for i in range(0, len(scored_tuples), 2000):
                cur.executemany(sql, scored_tuples[i : i + 2000])
        conn.commit()

    return {
        "state_fips": st,
        "listings_graded": len(scored_tuples),
        "by_tier": tier_counts,
        "top_tier_by_asset_bucket": bucket_top,
        "active_listings_with_infra": infra_hits,
        "elapsed_sec": round(time.time() - t0, 1),
    }
