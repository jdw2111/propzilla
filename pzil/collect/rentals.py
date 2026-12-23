"""Statewide NC Live Rental Listing Sweeper, Snapshot Ledger & Self-Calibration Engine.

Collects live single-family, townhome, condo, duplex, and apartment rental listings across
North Carolina from Redfin's public rental search feed (which aggregates Redfin DIY, MLS,
Zillow, and RentPath feeds), tracks daily asking-rent snapshots, price cuts, days on market,
and lease-ups, links listings to parcels/tracts, rolls up submarket benchmarks, and runs an
out-of-sample leave-one-out backtest to calibrate per-ZIP rent multipliers over time.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
import math
import statistics
import time
from typing import Any
import urllib.parse

import httpx

from pzil.db import Database

REDFIN_RENTAL_URL = "https://www.redfin.com/stingray/api/v1/search/rentals"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# 23 NC metro & Piedmont growth corridors (min_lon, min_lat, max_lon, max_lat)
NC_RENTAL_CORRIDORS: list[tuple[str, tuple[float, float, float, float]]] = [
    ("Charlotte Core", (-81.08, 35.02, -80.62, 35.42)),
    ("Charlotte Outer / Lake Norman / Union", (-81.25, 34.88, -80.42, 35.68)),
    ("Gaston / Lincoln", (-81.48, 35.12, -80.92, 35.62)),
    ("Rowan / Davidson / Salisbury / Lexington", (-80.72, 35.50, -79.88, 36.02)),
    ("Winston-Salem", (-80.48, 35.93, -80.02, 36.28)),
    ("Greensboro / High Point", (-80.12, 35.86, -79.52, 36.28)),
    ("Randolph / Asheboro", (-80.10, 35.52, -79.48, 35.94)),
    ("Montgomery / Uwharrie / Lake Tillery", (-80.22, 35.10, -79.64, 35.58)),
    ("Stanly / Anson / Richmond", (-80.44, 34.80, -79.58, 35.44)),
    ("Raleigh / Wake", (-78.92, 35.58, -78.32, 36.04)),
    ("Durham / Chapel Hill", (-79.16, 35.80, -78.74, 36.12)),
    ("Asheville / Hendersonville", (-82.74, 35.24, -82.34, 35.72)),
    ("Wilmington / Brunswick", (-78.14, 34.04, -77.74, 34.42)),
    ("Fayetteville / Fort Liberty", (-79.14, 34.92, -78.72, 35.22)),
    ("Greenville / Pitt", (-77.52, 35.48, -77.24, 35.70)),
    ("Hickory / Catawba", (-81.50, 35.62, -81.16, 35.84)),
    ("Burlington / Mebane", (-79.56, 36.00, -79.22, 36.18)),
    ("Jacksonville / Onslow", (-77.54, 34.62, -77.26, 34.86)),
    ("Pinehurst / Southern Pines", (-79.66, 35.04, -79.20, 35.42)),
    ("Boone / High Country", (-81.80, 36.14, -81.56, 36.30)),
    ("New Bern / Morehead City", (-77.18, 34.68, -76.64, 35.20)),
    ("Rocky Mount / Wilson / Goldsboro", (-78.10, 35.30, -77.70, 36.04)),
    ("Outer Banks / Currituck", (-75.88, 35.85, -75.52, 36.42)),
]

# Query passes by Redfin uipt so SFR/townhomes don't get crowded out by large apartment complexes
RENTAL_UIPT_PASSES: list[tuple[str, str]] = [
    ("sfr", "1"),
    ("th_condo", "2,3"),
    ("apt_mf", "4,5"),
]


def _poly_str(box: tuple[float, float, float, float]) -> str:
    w, s, e, n = box
    return f"{w:.5f} {s:.5f},{e:.5f} {s:.5f},{e:.5f} {n:.5f},{w:.5f} {n:.5f},{w:.5f} {s:.5f}"


def _subdivide_box(box: tuple[float, float, float, float]) -> list[tuple[float, float, float, float]]:
    w, s, e, n = box
    mx = (w + e) / 2.0
    my = (s + n) / 2.0
    return [
        (w, s, mx, my),
        (mx, s, e, my),
        (w, my, mx, n),
        (mx, my, e, n),
    ]


def _classify_property_type(pt_code: int | None, url: str | None, pass_name: str) -> str:
    if pt_code == 6:
        return "sfr"
    if pt_code == 13:
        return "townhouse"
    if pt_code == 3:
        return "condo"
    if pt_code == 4:
        return "duplex_mf"
    if pt_code == 5:
        return "apartment"
    u = (url or "").lower()
    if "/apartment/" in u:
        return "apartment"
    if pass_name == "sfr":
        return "sfr"
    if pass_name == "th_condo":
        return "townhouse"
    return "apartment"


def _parse_redfin_rental(item: dict[str, Any], pass_name: str) -> dict[str, Any] | None:
    hd = item.get("homeData") or {}
    re = item.get("rentalExtension") or {}
    addr_info = hd.get("addressInfo") or {}

    st = str(addr_info.get("state") or "").strip().upper()
    if st and st != "NC":
        return None

    centroid = ((addr_info.get("centroid") or {}).get("centroid")) or {}
    lat = centroid.get("latitude")
    lon = centroid.get("longitude")
    if lat is None or lon is None:
        return None
    lat_f = float(lat)
    lon_f = float(lon)
    # Strict NC geographic bounds guard
    if not (33.75 <= lat_f <= 36.65 and -84.40 <= lon_f <= -75.40):
        return None

    price_rng = re.get("rentPriceRange") or {}
    r_min = price_rng.get("min")
    r_max = price_rng.get("max")
    if r_min is None and r_max is None:
        return None
    r_min_f = float(r_min if r_min is not None else r_max)
    r_max_f = float(r_max if r_max is not None else r_min)
    if r_min_f < 350 or r_max_f > 30000 or r_min_f > r_max_f * 1.05:
        return None
    r_mid = round((r_min_f + r_max_f) / 2.0, 2)

    bed_rng = re.get("bedRange") or {}
    bath_rng = re.get("bathRange") or {}
    sqft_rng = re.get("sqftRange") or {}

    beds_min = float(bed_rng["min"]) if bed_rng.get("min") is not None else None
    beds_max = float(bed_rng["max"]) if bed_rng.get("max") is not None else beds_min
    baths_min = float(bath_rng["min"]) if bath_rng.get("min") is not None else None
    baths_max = float(bath_rng["max"]) if bath_rng.get("max") is not None else baths_min
    sqft_min = int(sqft_rng["min"]) if sqft_rng.get("min") else None
    sqft_max = int(sqft_rng["max"]) if sqft_rng.get("max") else sqft_min
    if sqft_min and (sqft_min < 150 or sqft_min > 25000):
        sqft_min = None
    if sqft_max and (sqft_max < 150 or sqft_max > 25000):
        sqft_max = None

    rent_psf = None
    if sqft_min and sqft_max:
        sqft_mid = (sqft_min + sqft_max) / 2.0
        if sqft_mid >= 200:
            psf = r_mid / sqft_mid
            if 0.35 <= psf <= 12.0:
                rent_psf = round(psf, 3)

    ext_id = str(re.get("rentalId") or hd.get("propertyId") or "").strip()
    if not ext_id:
        return None

    rel_url = str(hd.get("url") or "").strip()
    full_url = f"https://www.redfin.com{rel_url}" if rel_url.startswith("/") else (rel_url or None)
    zip5 = str(addr_info.get("zip") or "").strip()[:5]
    if len(zip5) != 5 or not zip5.isdigit():
        zip5 = None

    street = str(addr_info.get("formattedStreetLine") or "").strip()
    city = str(addr_info.get("city") or "").strip()
    prop_name = str(re.get("propertyName") or "").strip() or None
    if street and city:
        full_addr = f"{street}, {city}, NC" + (f" {zip5}" if zip5 else "")
    else:
        full_addr = street or prop_name or None

    prop_type = _classify_property_type(hd.get("propertyType"), rel_url, pass_name)
    avail = re.get("numAvailableUnits")
    avail_i = int(avail) if isinstance(avail, (int, float)) and avail > 0 else 1

    return {
        "rental_uid": f"redfin_rentals:{ext_id}",
        "source_id": "redfin_rentals",
        "external_id": ext_id,
        "feed_source": str(re.get("feedSource") or "REDFIN")[:64],
        "state_fips": "37",
        "zip5": zip5,
        "property_type": prop_type,
        "property_name": prop_name[:200] if prop_name else None,
        "address": full_addr[:240] if full_addr else None,
        "city": city[:80] if city else None,
        "latitude": lat_f,
        "longitude": lon_f,
        "rent_min": round(r_min_f, 2),
        "rent_max": round(r_max_f, 2),
        "rent_mid": r_mid,
        "beds_min": beds_min,
        "beds_max": beds_max,
        "baths_min": baths_min,
        "baths_max": baths_max,
        "sqft_min": sqft_min,
        "sqft_max": sqft_max,
        "rent_psf_monthly": rent_psf,
        "available_units": avail_i,
        "is_income_restricted": bool(re.get("isIncomeRestricted")),
        "is_senior_living": bool(re.get("isSeniorLiving")),
        "is_student_housing": bool(re.get("isStudent")),
        "listing_url": full_url,
        "raw_json": {
            "propertyId": hd.get("propertyId"),
            "propertyType": hd.get("propertyType"),
            "lastUpdated": re.get("lastUpdated"),
            "feedSource": re.get("feedSource"),
        },
    }


def _fetch_box_recursive(
    client: httpx.Client,
    box: tuple[float, float, float, float],
    pass_name: str,
    uipt: str,
    out: dict[str, dict[str, Any]],
    *,
    depth: int = 0,
    max_depth: int = 2,
) -> int:
    """Fetch rentals in a bounding box, subdividing cleanly if capped at 350."""
    params = urllib.parse.urlencode({"poly": _poly_str(box), "num_homes": "350", "uipt": uipt})
    url = f"{REDFIN_RENTAL_URL}?{params}"
    try:
        r = client.get(url, timeout=18.0)
        if r.status_code != 200:
            return 0
        payload = r.json()
    except Exception:
        return 0

    homes = payload.get("homes") or []
    matched = int(payload.get("numMatchedHomes") or len(homes))
    calls = 1
    for item in homes:
        rec = _parse_redfin_rental(item, pass_name)
        if rec:
            out[rec["rental_uid"]] = rec

    if matched >= 340 and depth < max_depth:
        for sub in _subdivide_box(box):
            time.sleep(0.12)
            calls += _fetch_box_recursive(
                client, sub, pass_name, uipt, out, depth=depth + 1, max_depth=max_depth
            )
    return calls


def sweep_nc_rentals(
    db: Database,
    *,
    corridors: list[tuple[str, tuple[float, float, float, float]]] | None = None,
    max_depth: int = 2,
) -> dict[str, Any]:
    """Full NC rental sweep -> upsert ledger -> daily snapshots -> parcel link -> stats -> calibration."""
    targets = corridors or NC_RENTAL_CORRIDORS
    collected: dict[str, dict[str, Any]] = {}
    api_calls = 0

    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        for _name, box in targets:
            for pass_name, uipt in RENTAL_UIPT_PASSES:
                api_calls += _fetch_box_recursive(
                    client, box, pass_name, uipt, collected, depth=0, max_depth=max_depth
                )
                time.sleep(0.12)

    if not collected:
        return {"status": "empty", "api_calls": api_calls, "collected": 0}

    records = list(collected.values())
    upserted = 0
    snapshots_written = 0
    delisted_count = 0

    with db.connection() as conn:
        for rec in records:
            conn.execute(
                """
                INSERT INTO market.rental_listings (
                    rental_uid, source_id, external_id, feed_source, state_fips, zip5,
                    property_type, property_name, address, city, latitude, longitude, geom,
                    rent_min, rent_max, rent_mid, initial_rent_mid,
                    beds_min, beds_max, baths_min, baths_max, sqft_min, sqft_max,
                    rent_psf_monthly, available_units,
                    is_income_restricted, is_senior_living, is_student_housing,
                    listing_url, status, first_seen_at, last_seen_at, delisted_at,
                    days_on_market, price_cut_count, price_change_pct, raw_json, updated_at
                )
                VALUES (
                    %(rental_uid)s, %(source_id)s, %(external_id)s, %(feed_source)s, %(state_fips)s, %(zip5)s,
                    %(property_type)s, %(property_name)s, %(address)s, %(city)s, %(latitude)s, %(longitude)s,
                    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326),
                    %(rent_min)s, %(rent_max)s, %(rent_mid)s, %(rent_mid)s,
                    %(beds_min)s, %(beds_max)s, %(baths_min)s, %(baths_max)s, %(sqft_min)s, %(sqft_max)s,
                    %(rent_psf_monthly)s, %(available_units)s,
                    %(is_income_restricted)s, %(is_senior_living)s, %(is_student_housing)s,
                    %(listing_url)s, 'active', now(), now(), NULL,
                    0, 0, 0.0, %(raw_json)s::jsonb, now()
                )
                ON CONFLICT (rental_uid) DO UPDATE SET
                    feed_source = EXCLUDED.feed_source,
                    zip5 = COALESCE(EXCLUDED.zip5, market.rental_listings.zip5),
                    property_type = EXCLUDED.property_type,
                    property_name = COALESCE(EXCLUDED.property_name, market.rental_listings.property_name),
                    address = COALESCE(EXCLUDED.address, market.rental_listings.address),
                    city = COALESCE(EXCLUDED.city, market.rental_listings.city),
                    latitude = EXCLUDED.latitude,
                    longitude = EXCLUDED.longitude,
                    geom = EXCLUDED.geom,
                    price_cut_count = market.rental_listings.price_cut_count + CASE
                        WHEN market.rental_listings.rent_mid IS NOT NULL
                         AND EXCLUDED.rent_mid < market.rental_listings.rent_mid * 0.99
                        THEN 1 ELSE 0 END,
                    price_change_pct = CASE
                        WHEN COALESCE(market.rental_listings.initial_rent_mid, 0) > 0
                        THEN ROUND(((EXCLUDED.rent_mid - market.rental_listings.initial_rent_mid)
                                   / market.rental_listings.initial_rent_mid * 100.0)::numeric, 2)
                        ELSE 0.0 END,
                    rent_min = EXCLUDED.rent_min,
                    rent_max = EXCLUDED.rent_max,
                    rent_mid = EXCLUDED.rent_mid,
                    beds_min = COALESCE(EXCLUDED.beds_min, market.rental_listings.beds_min),
                    beds_max = COALESCE(EXCLUDED.beds_max, market.rental_listings.beds_max),
                    baths_min = COALESCE(EXCLUDED.baths_min, market.rental_listings.baths_min),
                    baths_max = COALESCE(EXCLUDED.baths_max, market.rental_listings.baths_max),
                    sqft_min = COALESCE(EXCLUDED.sqft_min, market.rental_listings.sqft_min),
                    sqft_max = COALESCE(EXCLUDED.sqft_max, market.rental_listings.sqft_max),
                    rent_psf_monthly = COALESCE(EXCLUDED.rent_psf_monthly, market.rental_listings.rent_psf_monthly),
                    available_units = EXCLUDED.available_units,
                    listing_url = COALESCE(EXCLUDED.listing_url, market.rental_listings.listing_url),
                    status = 'active',
                    last_seen_at = now(),
                    delisted_at = NULL,
                    days_on_market = GREATEST(0, EXTRACT(DAY FROM (now() - market.rental_listings.first_seen_at))::int),
                    raw_json = EXCLUDED.raw_json,
                    updated_at = now()
                """,
                {**rec, "raw_json": json.dumps(rec["raw_json"])},
            )
            upserted += 1

            conn.execute(
                """
                INSERT INTO market.rental_listing_snapshots (
                    rental_uid, snapshot_date, rent_min, rent_max, rent_mid, available_units, status
                )
                VALUES (%s, CURRENT_DATE, %s, %s, %s, %s, 'active')
                ON CONFLICT (rental_uid, snapshot_date) DO UPDATE SET
                    rent_min = EXCLUDED.rent_min,
                    rent_max = EXCLUDED.rent_max,
                    rent_mid = EXCLUDED.rent_mid,
                    available_units = EXCLUDED.available_units,
                    status = 'active',
                    captured_at = now()
                """,
                (rec["rental_uid"], rec["rent_min"], rec["rent_max"], rec["rent_mid"], rec["available_units"]),
            )
            snapshots_written += 1

        # Mark listings unseen for >= 36 hours as leased_or_delisted (only on full statewide sweeps!)
        if corridors is None and upserted >= 500:
            res_del = conn.execute(
                """
                UPDATE market.rental_listings
                SET status = 'leased_or_delisted',
                    delisted_at = COALESCE(delisted_at, now()),
                    days_on_market = GREATEST(days_on_market, EXTRACT(DAY FROM (now() - first_seen_at))::int),
                    updated_at = now()
                WHERE state_fips = '37'
                  AND status = 'active'
                  AND last_seen_at < now() - INTERVAL '36 hours'
                """
            )
            delisted_count = res_del.rowcount or 0

        # Spatial parcel & tract matching for newly added / unmatched listings
        conn.execute(
            """
            UPDATE market.rental_listings r
            SET canonical_id = m.canonical_id,
                county_fips = COALESCE(r.county_fips, m.county_fips),
                census_tract_geoid = COALESCE(r.census_tract_geoid, m.census_tract_geoid),
                zip5 = COALESCE(r.zip5, m.situs_zip5)
            FROM (
                SELECT DISTINCT ON (r2.rental_uid)
                    r2.rental_uid,
                    p.canonical_id,
                    p.county_fips,
                    p.census_tract_geoid,
                    p.situs_zip5
                FROM market.rental_listings r2
                JOIN core.parcels_37 p
                  ON p.geom IS NOT NULL
                 AND p.geom && ST_Expand(r2.geom, 0.00045)
                 AND ST_DWithin(p.geom::geography, r2.geom::geography, 35)
                WHERE r2.state_fips = '37'
                  AND r2.geom IS NOT NULL
                  AND r2.canonical_id IS NULL
                ORDER BY r2.rental_uid, ST_Covers(p.geom, r2.geom) DESC, ST_Distance(p.geom, r2.geom) ASC
            ) m
            WHERE r.rental_uid = m.rental_uid
            """
        )

        # Backfill census_tract_geoid from enrichment.tract_intel for any listing still missing a tract
        conn.execute(
            """
            UPDATE market.rental_listings r
            SET census_tract_geoid = t.tract_geoid,
                county_fips = COALESCE(r.county_fips, t.county_fips)
            FROM enrichment.tract_intel t
            WHERE r.state_fips = '37'
              AND r.census_tract_geoid IS NULL
              AND r.geom IS NOT NULL
              AND t.state_fips = '37'
              AND t.geom IS NOT NULL
              AND t.geom && r.geom
              AND ST_Covers(t.geom, r.geom)
            """
        )
        conn.commit()

    stats_summary = rebuild_rental_market_stats(db)
    cal_summary = run_rental_calibration_backtest(db)
    return {
        "status": "ok",
        "api_calls": api_calls,
        "collected": len(records),
        "upserted": upserted,
        "snapshots_written": snapshots_written,
        "marked_leased_or_delisted": delisted_count,
        "stats": stats_summary,
        "calibration": cal_summary,
    }


def rebuild_rental_market_stats(db: Database) -> dict[str, Any]:
    """Roll up live & historical rental listings into ZIP, Tract, and County submarket benchmarks."""
    with db.connection() as conn:
        conn.execute("DELETE FROM enrichment.rental_market_stats WHERE state_fips = '37'")

        # 1. ZIP-level rollups (per property_type + 'all', and per bedroom bucket + -1)
        conn.execute(
            """
            WITH base AS (
                SELECT
                    zip5,
                    property_type,
                    CASE
                        WHEN beds_min IS NOT NULL AND beds_max IS NOT NULL AND beds_min = beds_max
                        THEN LEAST(5, GREATEST(0, ROUND(beds_min)::int))
                        ELSE NULL
                    END AS beds_exact,
                    rent_mid,
                    rent_psf_monthly,
                    days_on_market,
                    price_cut_count,
                    status,
                    delisted_at
                FROM market.rental_listings
                WHERE state_fips = '37'
                  AND zip5 IS NOT NULL
                  AND rent_mid IS NOT NULL
                  AND (status = 'active' OR delisted_at >= now() - INTERVAL '90 days')
            ),
            grouped AS (
                SELECT
                    zip5 AS scope_key,
                    COALESCE(property_type, 'all') AS property_type,
                    COALESCE(beds_exact, -1)::smallint AS beds_bucket,
                    COUNT(*) FILTER (WHERE status = 'active') AS active_count,
                    COUNT(*) FILTER (WHERE status = 'leased_or_delisted') AS leased_90d_count,
                    ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY rent_mid)::numeric, 2) AS median_rent,
                    ROUND(PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY rent_mid)::numeric, 2) AS p25_rent,
                    ROUND(PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY rent_mid)::numeric, 2) AS p75_rent,
                    ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY rent_psf_monthly)::numeric, 3) AS median_rent_psf,
                    ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY days_on_market)::numeric, 1) AS median_dom,
                    ROUND((COUNT(*) FILTER (WHERE price_cut_count > 0)::numeric / GREATEST(COUNT(*), 1) * 100.0), 2) AS price_cut_share_pct
                FROM base
                GROUP BY GROUPING SETS (
                    (zip5, property_type, beds_exact),
                    (zip5, property_type),
                    (zip5)
                )
                HAVING NOT (GROUPING(beds_exact) = 0 AND beds_exact IS NULL)
            )
            INSERT INTO enrichment.rental_market_stats (
                scope_type, scope_key, state_fips, property_type, beds_bucket,
                active_count, leased_90d_count, median_rent, p25_rent, p75_rent,
                median_rent_psf, median_dom, price_cut_share_pct,
                zori_latest, zori_1y_pct, hud_safmr_rent, updated_at
            )
            SELECT
                'zip', g.scope_key, '37', g.property_type, g.beds_bucket,
                g.active_count, g.leased_90d_count, g.median_rent, g.p25_rent, g.p75_rent,
                g.median_rent_psf, g.median_dom, g.price_cut_share_pct,
                z.zori_latest, z.zori_1y_pct,
                CASE g.beds_bucket
                    WHEN 0 THEN z.hud_fmr_0br
                    WHEN 1 THEN z.hud_fmr_1br
                    WHEN 2 THEN z.hud_fmr_2br
                    WHEN 3 THEN z.hud_fmr_3br
                    WHEN 4 THEN z.hud_fmr_4br
                    WHEN 5 THEN ROUND(z.hud_fmr_4br * 1.15)
                    ELSE z.hud_fmr_2br
                END,
                now()
            FROM grouped g
            LEFT JOIN enrichment.zip_intel z ON z.zip5 = g.scope_key
            WHERE g.beds_bucket IS NOT NULL
            ON CONFLICT (scope_type, scope_key, property_type, beds_bucket) DO UPDATE SET
                active_count = EXCLUDED.active_count,
                leased_90d_count = EXCLUDED.leased_90d_count,
                median_rent = EXCLUDED.median_rent,
                p25_rent = EXCLUDED.p25_rent,
                p75_rent = EXCLUDED.p75_rent,
                median_rent_psf = EXCLUDED.median_rent_psf,
                median_dom = EXCLUDED.median_dom,
                price_cut_share_pct = EXCLUDED.price_cut_share_pct,
                zori_latest = EXCLUDED.zori_latest,
                zori_1y_pct = EXCLUDED.zori_1y_pct,
                hud_safmr_rent = EXCLUDED.hud_safmr_rent,
                updated_at = now()
            """
        )

        # 2. Tract-level rollups (all beds + per property type)
        conn.execute(
            """
            WITH base AS (
                SELECT
                    census_tract_geoid AS scope_key,
                    property_type,
                    rent_mid,
                    rent_psf_monthly,
                    days_on_market,
                    price_cut_count,
                    status
                FROM market.rental_listings
                WHERE state_fips = '37'
                  AND census_tract_geoid IS NOT NULL
                  AND rent_mid IS NOT NULL
                  AND (status = 'active' OR delisted_at >= now() - INTERVAL '90 days')
            )
            INSERT INTO enrichment.rental_market_stats (
                scope_type, scope_key, state_fips, property_type, beds_bucket,
                active_count, leased_90d_count, median_rent, p25_rent, p75_rent,
                median_rent_psf, median_dom, price_cut_share_pct, updated_at
            )
            SELECT
                'tract', scope_key, '37', COALESCE(property_type, 'all'), -1,
                COUNT(*) FILTER (WHERE status = 'active'),
                COUNT(*) FILTER (WHERE status = 'leased_or_delisted'),
                ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY rent_mid)::numeric, 2),
                ROUND(PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY rent_mid)::numeric, 2),
                ROUND(PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY rent_mid)::numeric, 2),
                ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY rent_psf_monthly)::numeric, 3),
                ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY days_on_market)::numeric, 1),
                ROUND((COUNT(*) FILTER (WHERE price_cut_count > 0)::numeric / GREATEST(COUNT(*), 1) * 100.0), 2),
                now()
            FROM base
            GROUP BY GROUPING SETS ((scope_key, property_type), (scope_key))
            ON CONFLICT (scope_type, scope_key, property_type, beds_bucket) DO NOTHING
            """
        )

        cnt = conn.execute(
            "SELECT COUNT(*) AS n FROM enrichment.rental_market_stats WHERE state_fips = '37'"
        ).fetchone()["n"]
        conn.commit()
    return {"benchmark_rows": cnt}


def _hud_for_beds(row: dict[str, Any], beds: float | None) -> float | None:
    b = int(round(beds)) if beds is not None else 2
    if b <= 0:
        v = row.get("hud_fmr_0br")
    elif b == 1:
        v = row.get("hud_fmr_1br")
    elif b == 2:
        v = row.get("hud_fmr_2br")
    elif b == 3:
        v = row.get("hud_fmr_3br")
    elif b == 4:
        v = row.get("hud_fmr_4br")
    else:
        v4 = row.get("hud_fmr_4br")
        v = float(v4) * 1.15 if v4 else None
    return float(v) if v else None


def run_rental_calibration_backtest(db: Database) -> dict[str, Any]:
    """Leave-one-out backtest on real NC single-unit rentals -> learns per-ZIP multipliers & logs MAPE."""
    with db.connection() as conn:
        counts = conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'active') AS active_n,
                COUNT(*) FILTER (WHERE status = 'leased_or_delisted') AS leased_n,
                (SELECT COUNT(*) FROM market.rental_listing_snapshots) AS snap_n
            FROM market.rental_listings
            WHERE state_fips = '37'
            """
        ).fetchone()

        # Pull single-unit listings (where rent_min ~= rent_max and beds_min == beds_max) for clean LOO validation
        rows = conn.execute(
            """
            SELECT
                r.rental_uid, r.zip5, r.property_type,
                r.latitude, r.longitude,
                r.rent_mid::float8 AS actual_rent,
                r.beds_min::float8 AS beds,
                r.sqft_min::float8 AS sqft,
                z.zori_latest::float8 AS zori,
                z.hud_fmr_0br, z.hud_fmr_1br, z.hud_fmr_2br, z.hud_fmr_3br, z.hud_fmr_4br
            FROM market.rental_listings r
            LEFT JOIN enrichment.zip_intel z ON z.zip5 = r.zip5
            WHERE r.state_fips = '37'
              AND r.rent_mid IS NOT NULL
              AND r.rent_max <= r.rent_min * 1.12
              AND r.beds_min IS NOT NULL
              AND (r.beds_max IS NULL OR r.beds_max = r.beds_min)
              AND r.is_income_restricted = FALSE
              AND r.is_student_housing = FALSE
              AND r.latitude IS NOT NULL
              AND r.longitude IS NOT NULL
              AND (r.status = 'active' OR r.delisted_at >= now() - INTERVAL '90 days')
            """
        ).fetchall()

        if len(rows) < 25:
            return {"sample_size": len(rows), "status": "insufficient_samples"}

        # Index listings by ZIP for fast leave-one-out local peer lookup
        by_zip_type: dict[tuple[str | None, str], list[dict[str, Any]]] = defaultdict(list)
        by_zip: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_zip_type[(r["zip5"], r["property_type"])].append(r)
            by_zip[r["zip5"]].append(r)

        bed_mult_from_2br = {0: 0.78, 1: 0.87, 2: 1.00, 3: 1.24, 4: 1.48, 5: 1.68}
        type_mult = {"sfr": 1.06, "townhouse": 1.00, "condo": 0.96, "duplex_mf": 0.94, "apartment": 0.92}

        raw_preds: list[tuple[dict[str, Any], float]] = []
        zip_ratios: dict[tuple[str, str], list[float]] = defaultdict(list)

        for r in rows:
            actual = r["actual_rent"]
            beds = int(round(r["beds"])) if r["beds"] is not None else 2
            beds_clamped = min(5, max(0, beds))
            sqft = r["sqft"]
            lat1, lon1 = r["latitude"], r["longitude"]

            # Out-of-sample peers in same ZIP (same type preferred, never itself)
            peers = [p for p in by_zip_type[(r["zip5"], r["property_type"])] if p["rental_uid"] != r["rental_uid"]]
            if len(peers) < 3:
                peers = [p for p in by_zip[r["zip5"]] if p["rental_uid"] != r["rental_uid"]]

            weighted_sum = 0.0
            weight_total = 0.0
            for p in peers:
                d_mi = math.hypot((p["latitude"] - lat1) * 69.0, (p["longitude"] - lon1) * 56.0)
                if d_mi > 3.5:
                    continue
                p_beds = int(round(p["beds"])) if p["beds"] is not None else 2
                bed_diff = abs(p_beds - beds)
                if bed_diff > 2:
                    continue
                # Adjust peer rent toward target beds/sqft
                adj_rent = p["actual_rent"]
                if sqft and p["sqft"] and 0.45 <= (sqft / p["sqft"]) <= 2.2:
                    adj_rent = adj_rent * (0.65 * (sqft / p["sqft"]) + 0.35)
                elif p_beds != beds:
                    m_t = bed_mult_from_2br.get(beds_clamped, 1.0)
                    m_p = bed_mult_from_2br.get(min(5, max(0, p_beds)), 1.0)
                    adj_rent = adj_rent * (m_t / m_p)
                w = math.exp(-d_mi / 0.85) * (1.0 if p["property_type"] == r["property_type"] else 0.5) * (1.0 / (1.0 + 0.8 * bed_diff))
                weighted_sum += adj_rent * w
                weight_total += w

            comp_est = (weighted_sum / weight_total) if weight_total > 0.15 else None
            zori_est = (
                r["zori"] * bed_mult_from_2br.get(beds_clamped, 1.0) * type_mult.get(r["property_type"], 1.0)
                if r["zori"]
                else None
            )
            hud_raw = _hud_for_beds(r, r["beds"])
            hud_est = hud_raw * 0.90 if hud_raw else None  # HUD SAFMR is 40th-pct incl. utilities -> slight trim for asking rent

            # Blend signals
            sig_vals: list[tuple[float, float]] = []
            if comp_est:
                sig_vals.append((comp_est, 0.65 if weight_total >= 1.5 else 0.45))
            if zori_est:
                sig_vals.append((zori_est, 0.25))
            if hud_est:
                sig_vals.append((hud_est, 0.15))
            if not sig_vals:
                continue
            w_s = sum(w for _, w in sig_vals)
            raw_pred = sum(v * w for v, w in sig_vals) / w_s
            raw_preds.append((r, raw_pred))
            if r["zip5"]:
                zip_ratios[(r["zip5"], r["property_type"])].append(actual / raw_pred)

        # Learn shrunk per-(ZIP, property_type) multipliers using leave-one-out shrinkage
        learned_mults: dict[tuple[str, str], float] = {}
        conn.execute("DELETE FROM enrichment.rental_zip_calibration")
        for (z5, ptype), ratios in zip_ratios.items():
            n = len(ratios)
            if n < 3:
                continue
            med_ratio = statistics.median(ratios)
            shrunk = ((n * med_ratio) + (8.0 * 1.0)) / (n + 8.0)
            shrunk = max(0.80, min(1.25, shrunk))
            learned_mults[(z5, ptype)] = round(shrunk, 4)

        raw_apes: list[float] = []
        cal_apes: list[float] = []
        sfr_apes: list[float] = []
        apt_apes: list[float] = []
        abs_errs: list[float] = []
        zip_err_raw: dict[tuple[str, str], list[float]] = defaultdict(list)
        zip_err_cal: dict[tuple[str, str], list[float]] = defaultdict(list)
        zip_abs_cal: dict[tuple[str, str], list[float]] = defaultdict(list)

        for r, raw_pred in raw_preds:
            actual = r["actual_rent"]
            raw_ape = abs(raw_pred - actual) / actual * 100.0
            key = (r["zip5"], r["property_type"])
            # True out-of-sample LOO multiplier (exclude current listing's ratio!)
            ratios = zip_ratios.get(key) or []
            if len(ratios) >= 4:
                other = [x for x in ratios if x != (actual / raw_pred)] or ratios
                loo_m = max(0.80, min(1.25, ((len(other) * statistics.median(other)) + 8.0) / (len(other) + 8.0)))
            else:
                loo_m = 1.0
            cal_pred = raw_pred * loo_m
            cal_ape = abs(cal_pred - actual) / actual * 100.0
            abs_err = abs(cal_pred - actual)

            raw_apes.append(raw_ape)
            cal_apes.append(cal_ape)
            abs_errs.append(abs_err)
            if r["property_type"] in ("sfr", "townhouse", "condo"):
                sfr_apes.append(cal_ape)
            else:
                apt_apes.append(cal_ape)
            if r["zip5"]:
                zip_err_raw[key].append(raw_ape)
                zip_err_cal[key].append(cal_ape)
                zip_abs_cal[key].append(abs_err)

        for (z5, ptype), mult in learned_mults.items():
            conn.execute(
                """
                INSERT INTO enrichment.rental_zip_calibration (
                    zip5, property_type, sample_size, learned_multiplier,
                    raw_mape_pct, calibrated_mape_pct, median_abs_error_usd, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (zip5, property_type) DO UPDATE SET
                    sample_size = EXCLUDED.sample_size,
                    learned_multiplier = EXCLUDED.learned_multiplier,
                    raw_mape_pct = EXCLUDED.raw_mape_pct,
                    calibrated_mape_pct = EXCLUDED.calibrated_mape_pct,
                    median_abs_error_usd = EXCLUDED.median_abs_error_usd,
                    updated_at = now()
                """,
                (
                    z5,
                    ptype,
                    len(zip_ratios[(z5, ptype)]),
                    mult,
                    round(statistics.mean(zip_err_raw[(z5, ptype)]), 2),
                    round(statistics.mean(zip_err_cal[(z5, ptype)]), 2),
                    round(statistics.median(zip_abs_cal[(z5, ptype)]), 2),
                ),
            )

        sample_n = len(cal_apes)
        raw_mape = round(statistics.mean(raw_apes), 2) if raw_apes else None
        cal_mape = round(statistics.mean(cal_apes), 2) if cal_apes else None
        sfr_mape = round(statistics.mean(sfr_apes), 2) if sfr_apes else None
        apt_mape = round(statistics.mean(apt_apes), 2) if apt_apes else None
        med_abs = round(statistics.median(abs_errs), 2) if abs_errs else None
        w10 = round(sum(1 for e in cal_apes if e <= 10.0) / max(sample_n, 1) * 100.0, 2)
        w15 = round(sum(1 for e in cal_apes if e <= 15.0) / max(sample_n, 1) * 100.0, 2)

        conn.execute(
            """
            INSERT INTO enrichment.rental_model_calibration (
                state_fips, run_at, active_listings_count, leased_history_count, snapshot_rows_count,
                sample_size, raw_mape_pct, calibrated_mape_pct, sfr_mape_pct, apt_mape_pct,
                median_abs_error_usd, within_10pct_rate, within_15pct_rate, weights_json, notes
            )
            VALUES (
                '37', now(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s
            )
            """,
            (
                counts["active_n"],
                counts["leased_n"],
                counts["snap_n"],
                sample_n,
                raw_mape,
                cal_mape,
                sfr_mape,
                apt_mape,
                med_abs,
                w10,
                w15,
                json.dumps({"comp_weight": 0.65, "zori_weight": 0.25, "hud_weight": 0.15, "calibrated_zips": len(learned_mults)}),
                f"LOO backtest across {sample_n} NC single-unit rentals; {len(learned_mults)} ZIP-type calibration multipliers fitted.",
            ),
        )
        conn.commit()

    return {
        "sample_size": sample_n,
        "active_listings": counts["active_n"],
        "leased_history": counts["leased_n"],
        "calibrated_zips": len(learned_mults),
        "raw_mape_pct": raw_mape,
        "calibrated_mape_pct": cal_mape,
        "sfr_mape_pct": sfr_mape,
        "apt_mape_pct": apt_mape,
        "median_abs_error_usd": med_abs,
        "within_10pct_rate": w10,
        "within_15pct_rate": w15,
    }
