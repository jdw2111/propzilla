"""NC Retail Tenant Quality Index & Commercial Rent Correlation Engine (Schema 39).

Classifies NC retail occupants (from 609K+ parcel-linked businesses in enrichment.parcel_occupants)
into 4 institutional real-estate quality tiers:
  - affluent_anchor      (+2.8 to +3.5): Whole Foods, Trader Joe's, Fresh Market, Sweetgreen, CAVA,
                                          Lululemon, Sephora, Apple, REI, West Elm, Restoration Hardware
  - emerging_gentrifying (+2.2 to +2.5): Boutique fitness (Pilates, Orangetheory, Solidcore, Yoga),
                                          craft breweries, taprooms, wine bars, specialty coffee roasters
  - service_strip        (-0.5 to -1.4): Nail salons, beauty supply/wig/braiding, laundromats
  - subprime_distress    (-1.5 to -3.0): Pawn shops/cash-for-gold, payday/check-cashing/title loans,
                                          bail bonds, rent-to-own, vape/smoke/kratom, cell phone repair
                                          & prepaid wireless (Boost/Cricket/MetroPCS), dollar stores

Then rolls up to Tract-level Bayesian-smoothed 0..100 scores (Grades A+..D), empirically correlates
against observed NC commercial NNN lease rates ($/SF/yr), Census Median HH Income, and live rental
listings, and provides an instant (<10ms) 1-mile & 2-mile parcel-level lookup for all 5.7M NC parcels.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any

from pzil.db import Database


def score_to_retail_grade(score: float) -> str:
    if score >= 80.0:
        return "A+"
    if score >= 65.0:
        return "A"
    if score >= 45.0:
        return "B"
    if score >= 28.0:
        return "C"
    return "D"


def compute_bayesian_retail_score(weighted_sum: float, poi_count: int, *, prior_mean: float = 50.0, prior_k: float = 4.0) -> float:
    """Convert raw weighted tenant sum & count into a bounded 0..100 Bayesian-shrunk retail quality score."""
    if poi_count <= 0:
        return prior_mean
    # Average weight per classified tenant is roughly in [-3.0, +3.5]; map 0 -> 50, +2.5 -> 92, -2.5 -> 8
    raw_avg = weighted_sum / float(poi_count)
    raw_score = max(4.0, min(98.0, 50.0 + raw_avg * 18.0))
    shrunk = (poi_count * raw_score + prior_k * prior_mean) / (poi_count + prior_k)
    return round(max(4.0, min(98.0, shrunk)), 1)


def _pearson_r(pairs: list[tuple[float, float]]) -> float | None:
    n = len(pairs)
    if n < 5:
        return None
    mx = sum(x for x, _ in pairs) / n
    my = sum(y for _, y in pairs) / n
    num = sum((x - mx) * (y - my) for x, y in pairs)
    dx = math.sqrt(sum((x - mx) ** 2 for x, _ in pairs))
    dy = math.sqrt(sum((y - my) ** 2 for _, y in pairs))
    if dx == 0 or dy == 0:
        return None
    return round(num / (dx * dy), 4)


def build_nc_retail_quality_index(db: Database) -> dict[str, Any]:
    """Classify NC retail occupants, score all NC tracts, and calibrate empirical NNN rent correlations."""
    t0 = time.time()
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '240s'")
        conn.execute("DELETE FROM enrichment.nc_retail_quality_pois WHERE state_fips = '37'")

        # 1. Single-pass SQL classification of all 609K NC occupants joined with core.parcels_37 coordinates & tract
        inserted_pois = conn.execute(
            """
            WITH classified AS (
                SELECT
                    o.occupant_uid,
                    o.canonical_id,
                    o.name AS tenant_name,
                    p.county_fips,
                    p.situs_zip5 AS zip5,
                    NULL::text AS tract_geoid,
                    p.latitude,
                    p.longitude,
                    CASE
                        WHEN o.name ~* '(lululemon|sephora|apple\\s*store|\\brei\\b|warby\\s*parker|anthropologie|west\\s*elm|pottery\\s*barn|williams\\s*sonoma|crate\\s*&\\s*barrel|restoration\\s*hardware|rh\\s+charlotte|hermes|louis\\s*vuitton|tiffany\\s*&\\s*co)'
                            THEN 'luxury_retail'
                        WHEN o.name ~* '(sweetgreen|cava\\b|flower\\s*child|mendocino|true\\s*food|shake\\s*shack|north\\s*italia|postino|barcelona\\s*wine|foxcroft\\s*wine|capital\\s*grille|del\\s*frisco|ruth.?s\\s*chris|fleming.?s|o-?ku\\s*sushi)'
                            THEN 'upscale_dining'
                        WHEN o.name ~* '(whole\\s*foods|trader\\s*joe|fresh\\s*market|sprouts\\s*farmers|wegmans|harris\\s*teeter|publix|earth\\s*fare)'
                            THEN 'upscale_grocer'
                        WHEN o.name ~* '(pilates|orangetheory|barry.?s|solidcore|pure\\s*barre|corepower|equinox|lifetime\\s*fitness|club\\s*pilates|\\bf45\\b|hotworx|cyclebar|yoga\\s*studio|yoga\\s*six)'
                            THEN 'boutique_fitness'
                        WHEN o.name ~* '(brewery|brewing\\s*co|taproom|wine\\s*bar|coffee\\s*roaster|specialty\\s*coffee|summit\\s*coffee|not\\s*just\\s*coffee|hex\\s*coffee|counter\\s*culture|night\\s*swim\\s*coffee|smelly\\s*cat\\s*coffee|black\\s*hawk\\s*coffee)'
                            THEN 'craft_coffee_brew'
                        WHEN o.name ~* '(pawn|cash\\s*for\\s*gold|gold\\s*buyer|cash\\s*america)'
                            THEN 'pawn_gold'
                        WHEN o.name ~* '(payday|check\\s*cash|title\\s*loan|check\\s*into\\s*cash|advance\\s*america|amscot|cash\\s*advance|lendmark|mariner\\s*finance|regional\\s*finance|world\\s*finance|onemain\\s*financial|ace\\s*cash\\s*express|money\\s*tree|loanmax)'
                            THEN 'payday_subprime'
                        WHEN o.name ~* '(bail\\s*bond)'
                            THEN 'bail_bonds'
                        WHEN o.name ~* '(rent-?a-?center|aaron.?s\\s*(sales|lease|rent)|buddy.?s\\s*home|conns\\s*home)'
                            THEN 'rent_to_own'
                        WHEN o.name ~* '(vape|vapor|smoke\\s*shop|tobacco\\s*(outlet|hut|shop|barn|zone|king|world|plus|express)|head\\s*shop|kratom|cbd\\s*shop|hookah\\s*lounge)'
                            THEN 'vape_smoke'
                        WHEN o.name ~* '(phone\\s*repair|cell\\s*phone|ubreakifix|cricket\\s*wireless|metro\\s*by\\s*t-?mobile|metropcs|boost\\s*mobile|total\\s*wireless|simple\\s*mobile|wireless\\s*zone)'
                            THEN 'cell_prepaid_repair'
                        WHEN o.name ~* '(dollar\\s*general|family\\s*dollar|dollar\\s*tree|roses\\s*discount|ollie.?s\\s*bargain|five\\s*below|big\\s*lots)'
                            THEN 'dollar_discount'
                        WHEN o.name ~* '(laundromat|coin\\s*laundry|wash\\s*house|washateria|speed\\s*queen\\s*laundry)'
                            THEN 'laundromat'
                        WHEN o.name ~* '(beauty\\s*supply|wig\\s*shop|hair\\s*braiding|braid\\s*studio)'
                            THEN 'beauty_supply'
                        WHEN o.name ~* '(nail\\s*salon|nails\\s*&\\s*spa|nail\\s*bar|nails\\s*spa|\\bnails\\b|manicure|pedicure)'
                            THEN 'nail_salon'
                        ELSE NULL
                    END AS category
                FROM enrichment.parcel_occupants o
                JOIN core.parcels_37 p ON p.canonical_id = o.canonical_id
                WHERE o.state_fips = '37'
                  AND p.latitude IS NOT NULL AND p.longitude IS NOT NULL
            )
            INSERT INTO enrichment.nc_retail_quality_pois (
                poi_uid, state_fips, canonical_id, county_fips, zip5, tract_geoid,
                tenant_name, tier, category, quality_weight, latitude, longitude, geom, updated_at
            )
            SELECT
                'rq_' || occupant_uid,
                '37',
                canonical_id,
                county_fips,
                zip5,
                tract_geoid,
                tenant_name,
                CASE
                    WHEN category IN ('luxury_retail', 'upscale_dining', 'upscale_grocer') THEN 'affluent_anchor'
                    WHEN category IN ('boutique_fitness', 'craft_coffee_brew') THEN 'emerging_gentrifying'
                    WHEN category IN ('laundromat', 'beauty_supply', 'nail_salon') THEN 'service_strip'
                    ELSE 'subprime_distress'
                END AS tier,
                category,
                CASE category
                    WHEN 'luxury_retail'       THEN  3.50
                    WHEN 'upscale_dining'      THEN  3.00
                    WHEN 'upscale_grocer'      THEN  2.80
                    WHEN 'boutique_fitness'    THEN  2.50
                    WHEN 'craft_coffee_brew'   THEN  2.20
                    WHEN 'nail_salon'          THEN -0.50
                    WHEN 'beauty_supply'       THEN -1.20
                    WHEN 'laundromat'          THEN -1.40
                    WHEN 'dollar_discount'     THEN -1.50
                    WHEN 'cell_prepaid_repair' THEN -1.80
                    WHEN 'vape_smoke'          THEN -2.00
                    WHEN 'rent_to_own'         THEN -2.50
                    WHEN 'bail_bonds'          THEN -2.80
                    WHEN 'payday_subprime'     THEN -3.00
                    WHEN 'pawn_gold'           THEN -3.00
                    ELSE 0.0
                END AS quality_weight,
                latitude,
                longitude,
                ST_SetSRID(ST_MakePoint(longitude, latitude), 4326),
                now()
            FROM classified
            WHERE category IS NOT NULL
            ON CONFLICT (poi_uid) DO NOTHING
            """
        ).rowcount

        # Backfill tract_geoid for any POI where parcel tract_geoid was null
        conn.execute(
            """
            UPDATE enrichment.nc_retail_quality_pois r
            SET tract_geoid = t.tract_geoid
            FROM enrichment.tract_intel t
            WHERE r.tract_geoid IS NULL
              AND t.state_fips = '37' AND t.geom IS NOT NULL
              AND t.geom && r.geom AND ST_Intersects(t.geom, r.geom)
            """
        )

        # 2. Roll up into enrichment.nc_tract_retail_quality across all NC tracts
        conn.execute("DELETE FROM enrichment.nc_tract_retail_quality WHERE state_fips = '37'")
        tracts_inserted = conn.execute(
            """
            WITH agg AS (
                SELECT
                    tract_geoid,
                    COUNT(*)::int AS total_pois,
                    COUNT(*) FILTER (WHERE tier = 'affluent_anchor')::int AS affluent_cnt,
                    COUNT(*) FILTER (WHERE tier = 'emerging_gentrifying')::int AS emerging_cnt,
                    COUNT(*) FILTER (WHERE tier = 'service_strip')::int AS service_strip_cnt,
                    COUNT(*) FILTER (WHERE tier = 'subprime_distress')::int AS subprime_distress_cnt,
                    COUNT(*) FILTER (WHERE category = 'pawn_gold')::int AS pawn_cnt,
                    COUNT(*) FILTER (WHERE category = 'payday_subprime')::int AS payday_cnt,
                    COUNT(*) FILTER (WHERE category = 'vape_smoke')::int AS vape_smoke_cnt,
                    COUNT(*) FILTER (WHERE category = 'cell_prepaid_repair')::int AS cell_prepaid_cnt,
                    COUNT(*) FILTER (WHERE category = 'dollar_discount')::int AS dollar_cnt,
                    COUNT(*) FILTER (WHERE category = 'nail_salon')::int AS nail_salon_cnt,
                    COUNT(*) FILTER (WHERE category = 'laundromat')::int AS laundromat_cnt,
                    COALESCE(SUM(quality_weight), 0)::float8 AS wsum
                FROM enrichment.nc_retail_quality_pois
                WHERE tract_geoid IS NOT NULL
                GROUP BY tract_geoid
            ),
            scored AS (
                SELECT
                    t.tract_geoid,
                    t.county_fips,
                    t.tract_name,
                    t.geom,
                    COALESCE(a.total_pois, 0) AS total_pois,
                    COALESCE(a.affluent_cnt, 0) AS affluent_cnt,
                    COALESCE(a.emerging_cnt, 0) AS emerging_cnt,
                    COALESCE(a.service_strip_cnt, 0) AS service_strip_cnt,
                    COALESCE(a.subprime_distress_cnt, 0) AS subprime_distress_cnt,
                    COALESCE(a.pawn_cnt, 0) AS pawn_cnt,
                    COALESCE(a.payday_cnt, 0) AS payday_cnt,
                    COALESCE(a.vape_smoke_cnt, 0) AS vape_smoke_cnt,
                    COALESCE(a.cell_prepaid_cnt, 0) AS cell_prepaid_cnt,
                    COALESCE(a.dollar_cnt, 0) AS dollar_cnt,
                    COALESCE(a.nail_salon_cnt, 0) AS nail_salon_cnt,
                    COALESCE(a.laundromat_cnt, 0) AS laundromat_cnt,
                    CASE
                        WHEN COALESCE(a.total_pois, 0) = 0 THEN 50.0
                        ELSE ROUND(
                            GREATEST(4.0, LEAST(98.0,
                                (a.total_pois * GREATEST(4.0, LEAST(98.0, 50.0 + (a.wsum / a.total_pois) * 18.0)) + 4.0 * 50.0)
                                / (a.total_pois + 4.0)
                            ))::numeric, 1
                        )::float8
                    END AS score
                FROM enrichment.tract_intel t
                LEFT JOIN agg a ON a.tract_geoid = t.tract_geoid
                WHERE t.state_fips = '37'
            )
            INSERT INTO enrichment.nc_tract_retail_quality (
                tract_geoid, state_fips, county_fips, tract_name,
                total_classified_pois, affluent_cnt, emerging_cnt, service_strip_cnt, subprime_distress_cnt,
                pawn_cnt, payday_cnt, vape_smoke_cnt, cell_prepaid_cnt, dollar_cnt, nail_salon_cnt, laundromat_cnt,
                retail_quality_score, retail_grade, geom, updated_at
            )
            SELECT
                tract_geoid, '37', county_fips, tract_name,
                total_pois, affluent_cnt, emerging_cnt, service_strip_cnt, subprime_distress_cnt,
                pawn_cnt, payday_cnt, vape_smoke_cnt, cell_prepaid_cnt, dollar_cnt, nail_salon_cnt, laundromat_cnt,
                score,
                CASE
                    WHEN score >= 80.0 THEN 'A+'
                    WHEN score >= 65.0 THEN 'A'
                    WHEN score >= 45.0 THEN 'B'
                    WHEN score >= 28.0 THEN 'C'
                    ELSE 'D'
                END,
                ST_Multi(geom),
                now()
            FROM scored
            """
        ).rowcount

        # 3. Empirical correlation against observed NC commercial NNN lease rates ($/SF/yr) in market.listings
        #    using a 1.5-mile Retail Quality Score around each commercial lease listing!
        cre_rows = conn.execute(
            """
            SELECT
                l.listing_uid,
                l.lease_rate_psf::float8 AS nnn_psf,
                l.asset_class,
                (
                    SELECT
                        CASE WHEN COUNT(*) = 0 THEN NULL
                        ELSE ROUND(GREATEST(4.0, LEAST(98.0,
                            (COUNT(*) * GREATEST(4.0, LEAST(98.0, 50.0 + (SUM(r.quality_weight) / COUNT(*)) * 18.0)) + 4.0 * 50.0)
                            / (COUNT(*) + 4.0)
                        ))::numeric, 1)::float8 END
                    FROM enrichment.nc_retail_quality_pois r
                    WHERE r.geom && ST_Expand(l.geom, 0.03)
                      AND ST_DWithin(r.geom::geography, l.geom::geography, 2414.0)
                ) AS rq_score_1_5mi
            FROM market.listings l
            WHERE l.state_fips = '37'
              AND l.geom IS NOT NULL
              AND l.lease_rate_psf IS NOT NULL
              AND l.lease_rate_psf BETWEEN 6.0 AND 75.0
              AND l.asset_class IN ('commercial', 'retail', 'office', 'mixed_use', 'industrial')
            """
        ).fetchall()

        cre_pairs = [(float(r["rq_score_1_5mi"]), float(r["nnn_psf"])) for r in cre_rows if r["rq_score_1_5mi"] is not None]
        corr_nnn = _pearson_r(cre_pairs)

        # Fit simple linear regression y = a + b*x for implied retail NNN $/SF/yr, plus tier medians
        tier_buckets: dict[str, list[float]] = {"A+": [], "A": [], "B": [], "C": [], "D": []}
        for sc, psf in cre_pairs:
            tier_buckets[score_to_retail_grade(sc)].append(psf)
        tier_stats = {
            k: {
                "n": len(v),
                "median_nnn_psf": round(sorted(v)[len(v) // 2], 2) if v else None,
                "avg_nnn_psf": round(sum(v) / len(v), 2) if v else None,
            }
            for k, v in tier_buckets.items()
        }

        slope = 0.28
        intercept = 8.5
        if len(cre_pairs) >= 15:
            mx = sum(x for x, _ in cre_pairs) / len(cre_pairs)
            my = sum(y for _, y in cre_pairs) / len(cre_pairs)
            var_x = sum((x - mx) ** 2 for x, _ in cre_pairs)
            if var_x > 1.0:
                b_est = sum((x - mx) * (y - my) for x, y in cre_pairs) / var_x
                if 0.05 <= b_est <= 0.80:
                    slope = b_est
                    intercept = my - slope * mx

        # Stamp estimated retail NNN $/SF/yr onto every tract
        conn.execute(
            """
            UPDATE enrichment.nc_tract_retail_quality
            SET est_retail_nnn_psf = ROUND(GREATEST(10.0, LEAST(58.0, (%s + %s * retail_quality_score)))::numeric, 2)
            """,
            (intercept, slope),
        )

        # Empirical correlation against Tract Median HH Income & Live SFR Rental Mid
        inc_rows = conn.execute(
            """
            SELECT rq.retail_quality_score::float8 AS sc, c.median_household_income::float8 AS inc
            FROM enrichment.nc_tract_retail_quality rq
            JOIN enrichment.census_acs_tract c ON c.tract_geoid = rq.tract_geoid
            WHERE rq.total_classified_pois >= 3 AND c.median_household_income > 10000
            """
        ).fetchall()
        corr_inc = _pearson_r([(r["sc"], r["inc"]) for r in inc_rows])

        rent_rows = conn.execute(
            """
            SELECT rq.retail_quality_score::float8 AS sc, AVG(rl.rent_mid)::float8 AS avg_rent
            FROM enrichment.nc_tract_retail_quality rq
            JOIN market.rental_listings rl
              ON rq.geom IS NOT NULL AND rl.geom IS NOT NULL
             AND rq.geom && rl.geom AND ST_Intersects(rq.geom, rl.geom)
            WHERE rq.total_classified_pois >= 3
              AND rl.status = 'active' AND rl.property_type = 'sfr' AND rl.rent_mid BETWEEN 500 AND 8000
            GROUP BY rq.tract_geoid, rq.retail_quality_score
            HAVING COUNT(*) >= 2
            """
        ).fetchall()
        corr_rent = _pearson_r([(r["sc"], r["avg_rent"]) for r in rent_rows])

        tier_counts = conn.execute(
            """
            SELECT tier, COUNT(*)::int AS n FROM enrichment.nc_retail_quality_pois GROUP BY 1 ORDER BY 2 DESC
            """
        ).fetchall()

        grade_counts = conn.execute(
            """
            SELECT retail_grade, COUNT(*)::int AS n FROM enrichment.nc_tract_retail_quality WHERE total_classified_pois > 0 GROUP BY 1 ORDER BY 1
            """
        ).fetchall()

        conn.execute(
            """
            INSERT INTO enrichment.nc_retail_quality_calibration (
                state_fips, total_pois, tracts_scored, cre_lease_sample_n,
                corr_cre_nnn_psf, corr_median_hh_income, corr_sfr_rent_mid, tier_nnn_stats
            )
            VALUES ('37', %s, %s, %s, %s, %s, %s, %s::jsonb)
            """,
            (
                inserted_pois,
                tracts_inserted,
                len(cre_pairs),
                corr_nnn,
                corr_inc,
                corr_rent,
                json.dumps({"tiers": tier_stats, "slope": round(slope, 4), "intercept": round(intercept, 2)}),
            ),
        )

    return {
        "total_classified_pois": inserted_pois,
        "by_tier": {r["tier"]: r["n"] for r in tier_counts},
        "tracts_scored": tracts_inserted,
        "scored_tracts_by_grade": {r["retail_grade"]: r["n"] for r in grade_counts},
        "empirical_correlations": {
            "cre_lease_sample_n": len(cre_pairs),
            "pearson_r_cre_nnn_psf": corr_nnn,
            "pearson_r_median_hh_income": corr_inc,
            "pearson_r_sfr_rent": corr_rent,
            "tier_nnn_psf": tier_stats,
            "nnn_model": f"${intercept:.2f} + ${slope:.3f} * score",
        },
        "elapsed_sec": round(time.time() - t0, 1),
    }


# ---------------------------------------------------------------------------
# Instant (<10ms) 1-Mile & 2-Mile Parcel-Level Retail Quality Lookup
# ---------------------------------------------------------------------------

def lookup_parcel_retail_quality(
    conn: Any,
    lat: float,
    lon: float,
    *,
    tract_geoid: str | None = None,
) -> dict[str, Any] | None:
    """Return 1-mi/2-mi retail tenant quality score (0..100, A+..D), implied NNN rent, and nearest positive/negative signals."""
    agg = conn.execute(
        """
        SELECT
            COUNT(*)::int AS total_2mi,
            COUNT(*) FILTER (WHERE dist_m <= 1609.344)::int AS total_1mi,
            COALESCE(SUM(quality_weight) FILTER (WHERE dist_m <= 1609.344), 0)::float8 AS wsum_1mi,
            COALESCE(SUM(quality_weight), 0)::float8 AS wsum_2mi,
            COUNT(*) FILTER (WHERE tier = 'affluent_anchor' AND dist_m <= 3218.7)::int AS affluent_2mi,
            COUNT(*) FILTER (WHERE tier = 'emerging_gentrifying' AND dist_m <= 3218.7)::int AS emerging_2mi,
            COUNT(*) FILTER (WHERE tier = 'service_strip' AND dist_m <= 1609.344)::int AS service_strip_1mi,
            COUNT(*) FILTER (WHERE tier = 'subprime_distress' AND dist_m <= 1609.344)::int AS subprime_1mi,
            COUNT(*) FILTER (WHERE category = 'pawn_gold' AND dist_m <= 3218.7)::int AS pawn_2mi,
            COUNT(*) FILTER (WHERE category = 'payday_subprime' AND dist_m <= 3218.7)::int AS payday_2mi,
            COUNT(*) FILTER (WHERE category = 'vape_smoke' AND dist_m <= 1609.344)::int AS vape_1mi,
            COUNT(*) FILTER (WHERE category = 'cell_prepaid_repair' AND dist_m <= 1609.344)::int AS cell_repair_1mi,
            COUNT(*) FILTER (WHERE category = 'dollar_discount' AND dist_m <= 1609.344)::int AS dollar_1mi,
            COUNT(*) FILTER (WHERE category = 'nail_salon' AND dist_m <= 1609.344)::int AS nail_1mi,
            COUNT(*) FILTER (WHERE category = 'laundromat' AND dist_m <= 1609.344)::int AS laundromat_1mi
        FROM (
            SELECT tier, category, quality_weight,
                   ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) AS dist_m
            FROM enrichment.nc_retail_quality_pois
            WHERE state_fips = '37'
              AND geom && ST_Expand(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.04)
              AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 3218.7)
        ) sub
        """,
        (lon, lat, lon, lat, lon, lat),
    ).fetchone()

    if not agg or (agg.get("total_2mi") or 0) == 0:
        return None

    # Use 1-mi score if >=3 classified tenants nearby, otherwise blend with 2-mi trade area
    n1 = int(agg["total_1mi"] or 0)
    n2 = int(agg["total_2mi"] or 0)
    if n1 >= 3:
        score = compute_bayesian_retail_score(float(agg["wsum_1mi"] or 0.0), n1)
        radius_used = "1 mi"
    else:
        score = compute_bayesian_retail_score(float(agg["wsum_2mi"] or 0.0), n2)
        radius_used = "2 mi"
    grade = score_to_retail_grade(score)

    # Pull latest calibration slope/intercept to compute implied retail NNN $/SF/yr
    cal = conn.execute(
        """
        SELECT tier_nnn_stats, corr_cre_nnn_psf::float8 AS corr_cre_nnn_psf
        FROM enrichment.nc_retail_quality_calibration
        ORDER BY run_id DESC LIMIT 1
        """
    ).fetchone()
    slope, intercept = 0.28, 8.5
    corr_nnn = None
    if cal:
        corr_nnn = cal.get("corr_cre_nnn_psf")
        st = cal.get("tier_nnn_stats") or {}
        if isinstance(st, dict) and st.get("slope") is not None and st.get("intercept") is not None:
            slope = float(st["slope"])
            intercept = float(st["intercept"])
    est_nnn_psf = round(max(10.0, min(58.0, intercept + slope * score)), 2)

    # Nearest 3 affluent/emerging anchors & nearest 3 subprime/distress indicators within 2 mi
    examples = conn.execute(
        """
        (
            SELECT tenant_name, tier, category,
                   ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
            FROM enrichment.nc_retail_quality_pois
            WHERE state_fips = '37' AND tier IN ('affluent_anchor', 'emerging_gentrifying')
              AND geom && ST_Expand(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.04)
              AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 3218.7)
            ORDER BY dist_mi ASC LIMIT 4
        )
        UNION ALL
        (
            SELECT tenant_name, tier, category,
                   ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
            FROM enrichment.nc_retail_quality_pois
            WHERE state_fips = '37' AND tier = 'subprime_distress'
              AND geom && ST_Expand(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.04)
              AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 3218.7)
            ORDER BY dist_mi ASC LIMIT 4
        )
        """,
        (lon, lat, lon, lat, lon, lat, lon, lat, lon, lat, lon, lat),
    ).fetchall()

    return {
        "score": score,
        "grade": grade,
        "radius_used": radius_used,
        "est_retail_nnn_psf": est_nnn_psf,
        "model_corr_nnn_r": corr_nnn,
        "counts": {
            "total_1mi": n1,
            "total_2mi": n2,
            "affluent_2mi": agg["affluent_2mi"],
            "emerging_2mi": agg["emerging_2mi"],
            "service_strip_1mi": agg["service_strip_1mi"],
            "subprime_1mi": agg["subprime_1mi"],
            "pawn_2mi": agg["pawn_2mi"],
            "payday_2mi": agg["payday_2mi"],
            "vape_1mi": agg["vape_1mi"],
            "cell_repair_1mi": agg["cell_repair_1mi"],
            "dollar_1mi": agg["dollar_1mi"],
            "nail_1mi": agg["nail_1mi"],
            "laundromat_1mi": agg["laundromat_1mi"],
        },
        "nearest_positive": [dict(r) for r in examples if r["tier"] in ("affluent_anchor", "emerging_gentrifying")],
        "nearest_distress": [dict(r) for r in examples if r["tier"] == "subprime_distress"],
    }
