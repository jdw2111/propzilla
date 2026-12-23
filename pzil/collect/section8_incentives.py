"""Wave 3 Official Free Collectors ($0):
  1. HUD 2025 Difficult Development Areas (DDA — 30% LIHTC Basis Boost by NC ZIP)
  2. HUD Active LIHTC Tax-Credit Multifamily Properties (2,682 NC projects)
  3. NCDOT 2026-2035 STIP Funded Highway & Interchange Projects (1,120 NC projects)
  4. NC Commerce County Development Tiers (Tier 1 / 2 / 3 across all 100 NC counties)
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

import httpx

from pzil.db import Database

HUD_DDA_URL = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/Difficult_Development_Areas/FeatureServer/0/query"
HUD_LIHTC_URL = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/LIHTC/FeatureServer/0/query"
NCDOT_STIP_URL = "https://gis11.services.ncdot.gov/arcgis/rest/services/NCDOT_STIP/MapServer/0/query"
NC_DEQ_BROWNFIELDS_URL = "https://services2.arcgis.com/kCu40SDxsCGcuUWO/arcgis/rest/services/Brownfields_WPDT_view/FeatureServer/0/query"

# Official NC Department of Commerce County Development Tiers (2025 designation: 40 Tier 1, 40 Tier 2, 20 Tier 3)
# Tier 3 = 20 most prosperous urban/suburban counties; Tier 1 = 40 most distressed (max state grants & historic/mill incentives)
NC_TIER_3_FIPS = frozenset({
    "019", "021", "025", "037", "055", "063", "071", "081", "089", "097",
    "101", "109", "119", "125", "129", "135", "141", "179", "183", "189",
})
NC_TIER_1_FIPS = frozenset({
    "007", "015", "017", "029", "039", "041", "047", "051", "061", "065",
    "073", "075", "077", "083", "091", "093", "095", "103", "107", "117",
    "121", "123", "127", "131", "137", "139", "143", "147", "153", "155",
    "157", "163", "165", "171", "173", "177", "181", "185", "187", "195",
})


def _safe_int(val: Any) -> int | None:
    try:
        if val is None or str(val).strip() == "":
            return None
        return int(round(float(val)))
    except Exception:
        return None


def _parse_cost_usd(val: Any) -> int | None:
    if val is None:
        return None
    s = re.sub(r"[^0-9.]", "", str(val))
    if not s:
        return None
    try:
        v = float(s)
        # NCDOT ProjectCost is often stored in thousands when small or full dollars
        return int(round(v * 1000)) if 0 < v < 500_000 else int(round(v))
    except Exception:
        return None


def ingest_hud_dda_nc(db: Database) -> dict[str, Any]:
    """Pulls all NC (27*/28*) 2025 HUD Difficult Development Area ZIP codes (30% LIHTC basis boost)."""
    rows: list[tuple[Any, ...]] = []
    offset = 0
    with httpx.Client(follow_redirects=True, timeout=30.0) as client:
        while True:
            r = client.get(
                HUD_DDA_URL,
                params={
                    "where": "ZCTA5 LIKE '27%' OR ZCTA5 LIKE '28%'",
                    "outFields": "ZCTA5,DDA_CODE,DDA_TYPE,DDA_NAME",
                    "returnGeometry": "false",
                    "resultOffset": offset,
                    "resultRecordCount": 1000,
                    "f": "json",
                },
            )
            r.raise_for_status()
            d = r.json()
            feats = d.get("features") or []
            if not feats:
                break
            for f in feats:
                a = f.get("attributes") or {}
                z = str(a.get("ZCTA5") or "").strip()[:5]
                if len(z) == 5 and z.isdigit():
                    rows.append((z, "37", a.get("DDA_CODE"), a.get("DDA_TYPE"), a.get("DDA_NAME"), 2025))
            offset += len(feats)
            if not d.get("exceededTransferLimit") and len(feats) < 1000:
                break

    with db.connection() as conn:
        conn.execute("DELETE FROM enrichment.hud_dda_zips WHERE state_fips = '37'")
        if rows:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO enrichment.hud_dda_zips (zip5, state_fips, dda_code, dda_type, dda_name, vintage)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (zip5) DO UPDATE SET
                        dda_code = EXCLUDED.dda_code,
                        dda_type = EXCLUDED.dda_type,
                        dda_name = EXCLUDED.dda_name,
                        vintage = EXCLUDED.vintage,
                        updated_at = now()
                    """,
                    rows,
                )
        conn.commit()
    return {"nc_dda_zips": len(rows)}


def ingest_hud_lihtc_nc(db: Database) -> dict[str, Any]:
    """Pulls all ~2,682 official HUD active LIHTC tax-credit multifamily properties in NC."""
    records: list[tuple[Any, ...]] = []
    offset = 0
    with httpx.Client(follow_redirects=True, timeout=35.0) as client:
        while True:
            r = client.get(
                HUD_LIHTC_URL,
                params={
                    "where": "PROJ_ST='NC'",
                    "outFields": "HUD_ID,PROJECT,PROJ_ADD,PROJ_CTY,PROJ_ZIP,COMPANY,N_UNITS,LI_UNITS,ALLOCAMT,CREDIT,YR_PIS,YR_ALLOC,QCT,DDA",
                    "outSR": "4326",
                    "returnGeometry": "true",
                    "resultOffset": offset,
                    "resultRecordCount": 1000,
                    "f": "json",
                },
            )
            r.raise_for_status()
            d = r.json()
            feats = d.get("features") or []
            if not feats:
                break
            for f in feats:
                a = f.get("attributes") or {}
                g = f.get("geometry") or {}
                hid = str(a.get("HUD_ID") or "").strip()
                if not hid:
                    continue
                lon, lat = g.get("x"), g.get("y")
                if (lon is None or lat is None) and isinstance(g.get("points"), list) and g["points"]:
                    pts = [
                        (float(pt[0]), float(pt[1]))
                        for pt in g["points"]
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2 and pt[0] is not None and pt[1] is not None
                    ]
                    if pts:
                        lon = sum(p[0] for p in pts) / len(pts)
                        lat = sum(p[1] for p in pts) / len(pts)
                if lon is not None and lat is not None:
                    try:
                        lon, lat = float(lon), float(lat)
                        if not (-85.0 <= lon <= -74.0 and 33.0 <= lat <= 37.5):
                            lon = lat = None
                    except Exception:
                        lon = lat = None
                cr_raw = str(a.get("CREDIT") or "").strip()
                cr_lbl = "4%" if cr_raw == "1" else ("9%" if cr_raw == "2" else ("4%+9%" if cr_raw == "3" else cr_raw or None))
                yr_pis = _safe_int(a.get("YR_PIS"))
                if yr_pis and not (1985 <= yr_pis <= 2030):
                    yr_pis = None
                yr_alloc = _safe_int(a.get("YR_ALLOC"))
                if yr_alloc and not (1985 <= yr_alloc <= 2030):
                    yr_alloc = None
                records.append(
                    (
                        hid,
                        "37",
                        str(a.get("PROJECT") or "LIHTC Property").strip()[:200],
                        str(a.get("PROJ_ADD") or "").strip()[:200] or None,
                        str(a.get("PROJ_CTY") or "").strip()[:100] or None,
                        str(a.get("PROJ_ZIP") or "").strip()[:5] or None,
                        str(a.get("COMPANY") or "").strip()[:180] or None,
                        _safe_int(a.get("N_UNITS")),
                        _safe_int(a.get("LI_UNITS")),
                        _safe_int(a.get("ALLOCAMT")),
                        cr_lbl,
                        yr_pis,
                        yr_alloc,
                        str(a.get("QCT") or "") in ("1", "Y", "True"),
                        str(a.get("DDA") or "") in ("1", "Y", "True"),
                        lon,
                        lat,
                        lon,
                        lat,
                    )
                )
            offset += len(feats)
            if not d.get("exceededTransferLimit") and len(feats) < 1000:
                break

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.hud_lihtc_projects WHERE state_fips = '37'")
        if records:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO enrichment.hud_lihtc_projects (
                        hud_id, state_fips, project_name, address, city, zip5, developer_company,
                        total_units, low_income_units, alloc_amount_usd, credit_type,
                        year_placed_in_service, year_allocated, is_qct, is_dda, geom
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                             THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END
                    )
                    ON CONFLICT (hud_id) DO NOTHING
                    """,
                    records,
                )
        matched = conn.execute(
            """
            UPDATE enrichment.hud_lihtc_projects AS lp
            SET canonical_id = m.canonical_id
            FROM (
                SELECT DISTINCT ON (h.hud_id) h.hud_id, p.canonical_id
                FROM enrichment.hud_lihtc_projects AS h
                JOIN core.parcels_37 AS p ON p.geom && h.geom AND ST_Contains(p.geom, h.geom)
                WHERE h.state_fips = '37' AND h.geom IS NOT NULL
                ORDER BY h.hud_id, p.assessed_total DESC NULLS LAST
            ) AS m
            WHERE lp.hud_id = m.hud_id
            """
        ).rowcount
        conn.commit()
    return {"nc_lihtc_projects": len(records), "matched_to_parcel": matched}


def ingest_ncdot_stip(db: Database) -> dict[str, Any]:
    """Pulls all ~1,120 official NCDOT 2026-2035 STIP funded highway & interchange projects."""
    records: list[tuple[Any, ...]] = []
    offset = 0
    with httpx.Client(follow_redirects=True, timeout=35.0) as client:
        while True:
            r = client.get(
                NCDOT_STIP_URL,
                params={
                    "where": "1=1",
                    "outFields": "OBJECTID,TIP,Route,Description,Category,Mode,Counties,RightOfWayYear,ConstructionYear,ProjectCost,COMMENT",
                    "outSR": "4326",
                    "returnGeometry": "true",
                    "resultOffset": offset,
                    "resultRecordCount": 1000,
                    "f": "json",
                },
            )
            r.raise_for_status()
            d = r.json()
            feats = d.get("features") or []
            if not feats:
                break
            for f in feats:
                a = f.get("attributes") or {}
                g = f.get("geometry") or {}
                tip = str(a.get("TIP") or "").strip()
                if not tip:
                    continue
                lon, lat = g.get("x"), g.get("y")
                if (lon is None or lat is None) and isinstance(g.get("points"), list) and g["points"]:
                    pts = [
                        (float(pt[0]), float(pt[1]))
                        for pt in g["points"]
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2 and pt[0] is not None and pt[1] is not None
                    ]
                    if pts:
                        lon = sum(p[0] for p in pts) / len(pts)
                        lat = sum(p[1] for p in pts) / len(pts)
                if lon is not None and lat is not None:
                    try:
                        lon, lat = float(lon), float(lat)
                        if not (-85.0 <= lon <= -74.0 and 33.0 <= lat <= 37.5):
                            lon = lat = None
                    except Exception:
                        lon = lat = None
                uid = "stip_" + hashlib.sha1(f"{tip}|{a.get('OBJECTID')}".encode()).hexdigest()[:14]
                records.append(
                    (
                        uid,
                        tip[:40],
                        "37",
                        str(a.get("Route") or "").strip()[:160] or None,
                        str(a.get("Description") or "").strip()[:500] or None,
                        str(a.get("Category") or "").strip()[:80] or None,
                        str(a.get("Mode") or "Highway").strip()[:60],
                        str(a.get("Counties") or "").strip()[:160] or None,
                        str(a.get("RightOfWayYear") or "").strip()[:40] or None,
                        str(a.get("ConstructionYear") or "").strip()[:40] or None,
                        _parse_cost_usd(a.get("ProjectCost")),
                        str(a.get("COMMENT") or "").strip()[:300] or None,
                        lon,
                        lat,
                        lon,
                        lat,
                    )
                )
            offset += len(feats)
            if not d.get("exceededTransferLimit") and len(feats) < 1000:
                break

    with db.connection() as conn:
        conn.execute("DELETE FROM enrichment.ncdot_stip_projects WHERE state_fips = '37'")
        if records:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO enrichment.ncdot_stip_projects (
                        stip_uid, tip_id, state_fips, route, description, category, mode,
                        counties, row_year, construction_year, project_cost_usd, comment, geom
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                             THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END
                    )
                    ON CONFLICT (stip_uid) DO NOTHING
                    """,
                    records,
                )
        conn.commit()
    return {"ncdot_stip_projects": len(records)}


def seed_nc_commerce_tiers(db: Database) -> dict[str, Any]:
    """Populates all 100 NC counties with their official NC Commerce Development Tier (1=most distressed, 3=urban)."""
    with db.connection() as conn:
        counties = conn.execute(
            "SELECT county_fips, county_name FROM enrichment.county_intel WHERE state_fips = '37' ORDER BY county_fips"
        ).fetchall()
        rows = []
        counts = {1: 0, 2: 0, 3: 0}
        for c in counties:
            cf = str(c["county_fips"]).zfill(3)
            cname = str(c["county_name"] or cf)
            tier = 3 if cf in NC_TIER_3_FIPS else (1 if cf in NC_TIER_1_FIPS else 2)
            counts[tier] += 1
            rows.append(("37", cf, cname, tier, 2025))
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.nc_commerce_tiers (state_fips, county_fips, county_name, commerce_tier, tier_year)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (state_fips, county_fips) DO UPDATE SET
                    county_name = EXCLUDED.county_name,
                    commerce_tier = EXCLUDED.commerce_tier,
                    tier_year = EXCLUDED.tier_year
                """,
                rows,
            )
        conn.commit()
    return {"counties_seeded": len(rows), "by_tier": counts}


def ingest_nc_brownfields(db: Database) -> dict[str, Any]:
    """Pulls all ~1,130 official NC DEQ Brownfields sites (5-yr 90%/75%/50%/30%/10% property tax exclusion)."""
    records: list[tuple[Any, ...]] = []
    offset = 0
    with httpx.Client(follow_redirects=True, timeout=35.0) as client:
        while True:
            r = client.get(
                NC_DEQ_BROWNFIELDS_URL,
                params={
                    "where": "1=1",
                    "outFields": "BF_Number,BF_Name,Address,City,County,BF_Mgr",
                    "outSR": "4326",
                    "returnGeometry": "true",
                    "resultOffset": offset,
                    "resultRecordCount": 1000,
                    "f": "json",
                },
            )
            r.raise_for_status()
            d = r.json()
            feats = d.get("features") or []
            if not feats:
                break
            for f in feats:
                a = f.get("attributes") or {}
                g = f.get("geometry") or {}
                bf_num = str(a.get("BF_Number") or "").strip()
                if not bf_num:
                    continue
                lon, lat = g.get("x"), g.get("y")
                if lon is None and g.get("rings"):
                    try:
                        ring = g["rings"][0]
                        lon = sum(pt[0] for pt in ring) / len(ring)
                        lat = sum(pt[1] for pt in ring) / len(ring)
                    except Exception:
                        lon = lat = None
                if lon is not None and lat is not None:
                    try:
                        lon, lat = float(lon), float(lat)
                        if not (-85.0 <= lon <= -74.0 and 33.0 <= lat <= 37.5):
                            lon = lat = None
                    except Exception:
                        lon = lat = None
                records.append(
                    (
                        bf_num[:60],
                        "37",
                        str(a.get("BF_Name") or "NC Brownfields Site").strip()[:200],
                        str(a.get("Address") or "").strip()[:200] or None,
                        str(a.get("City") or "").strip()[:100] or None,
                        str(a.get("County") or "").strip()[:80] or None,
                        str(a.get("BF_Mgr") or "").strip()[:120] or None,
                        lon,
                        lat,
                        lon,
                        lat,
                    )
                )
            offset += len(feats)
            if not d.get("exceededTransferLimit") and len(feats) < 1000:
                break

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.nc_brownfields WHERE state_fips = '37'")
        if records:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO enrichment.nc_brownfields (
                        bf_number, state_fips, bf_name, address, city, county, bf_mgr, geom
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                             THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END
                    )
                    ON CONFLICT (bf_number) DO NOTHING
                    """,
                    records,
                )
        matched = conn.execute(
            """
            UPDATE enrichment.nc_brownfields AS bf
            SET canonical_id = m.canonical_id
            FROM (
                SELECT DISTINCT ON (b.bf_number) b.bf_number, p.canonical_id
                FROM enrichment.nc_brownfields AS b
                JOIN core.parcels_37 AS p ON p.geom && b.geom AND ST_Contains(p.geom, b.geom)
                WHERE b.state_fips = '37' AND b.geom IS NOT NULL
                ORDER BY b.bf_number, p.assessed_total DESC NULLS LAST
            ) AS m
            WHERE bf.bf_number = m.bf_number
            """
        ).rowcount
        conn.commit()
    return {"nc_brownfields": len(records), "matched_to_parcel": matched}


def ingest_wave3_incentives_and_stip(db: Database) -> dict[str, Any]:
    """Runs all Wave 3 official free datasets (HUD DDA + HUD LIHTC + NCDOT STIP + NC Brownfields + NC Commerce Tiers)."""
    return {
        "hud_dda": ingest_hud_dda_nc(db),
        "hud_lihtc": ingest_hud_lihtc_nc(db),
        "ncdot_stip": ingest_ncdot_stip(db),
        "nc_brownfields": ingest_nc_brownfields(db),
        "nc_commerce_tiers": seed_nc_commerce_tiers(db),
    }
