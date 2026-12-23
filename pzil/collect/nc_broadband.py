"""Statewide NC Broadband & Internet Access Collector + O(1) H3 Parcel Lookup.

Ingests official NC DIT / FCC Broadband Data Collection (BDC) public layers covering
100% of North Carolina's 100 counties:
1. FCC_BDC_Hexbins_v8 (Level 8 — 222,892 neighborhood hexes: Fiber/Cable/DSL/5G/Unserved %)
2. fcc_bdc_provider_hexbins_v6 (583,664 ISP x H3-hex rows: exact carrier & technology per hex)
3. FCC_BDC_Hexbins_v8 (Level 6 — 6,092 hex polygons for the statewide Fiber/Broadband map lens)
4. NC_Broadband_Project_Summary_area (NC DIT GREAT / CAB / BEAD funded fiber grant buildouts)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from typing import Any

import h3
import httpx

from pzil.db import Database

NCDIT_AGOL = "https://services5.arcgis.com/mSDBiLWaIfH92NqI/arcgis/rest/services"
NCONEMAP_BB = "https://services.nconemap.gov/secure/rest/services/Broadband"

HEX8_URL = f"{NCDIT_AGOL}/FCC_BDC_Hexbins_v8/FeatureServer/2/query"
HEX6_URL = f"{NCDIT_AGOL}/FCC_BDC_Hexbins_v8/FeatureServer/0/query"
PROV_URL = f"{NCDIT_AGOL}/fcc_bdc_provider_hexbins_v6/FeatureServer/0/query"
GRANTS_URL = f"{NCONEMAP_BB}/NC_Broadband_Project_Summary_area/MapServer/1/query"


def estimate_provider_speeds(provider: str, tech_family: str, tech_code: int | None = None) -> tuple[int, int]:
    """Return realistic NC carrier-tier advertised max (download_mbps, upload_mbps) by provider & technology."""
    p = (provider or "").upper()
    tf = (tech_family or "").upper()

    if "FIBER" in tf or tech_code == 50:
        if "GOOGLE" in p:
            return (8000, 8000)
        if "AT&T" in p or "ATT" in p:
            return (5000, 5000)
        if any(k in p for k in ("LUMOS", "RIPPLE", "TING", "METRONET", "FRONTIER", "BRIGHTSPEED", "WINDSTREAM", "KINETIC", "FOCUS", "ZIPLY")):
            return (2000, 2000)
        if "SPECTRUM" in p or "CHARTER" in p:
            return (1000, 1000)
        return (1000, 1000)

    if "CABLE" in tf or tech_code == 40:
        if any(k in p for k in ("SPECTRUM", "CHARTER", "COMCAST", "XFINITY", "COX")):
            return (1000, 35)
        if any(k in p for k in ("OPTIMUM", "ALTICE", "MEDIACOM", "BREEZELINE", "SPARKLIGHT", "VYVE", "ASTOUND")):
            return (1000, 50)
        return (1000, 35)

    if "LICENSED FIXED WIRELESS" in tf or tech_code == 71:
        if "VERIZON" in p:
            return (300, 20)
        if "T-MOBILE" in p or "T MOBILE" in p:
            return (245, 35)
        if "AT&T" in p or "ATT" in p:
            return (140, 25)
        return (100, 20)

    if "FIXED WIRELESS" in tf or tech_code in (70, 72):
        return (100, 20)

    if "COPPER" in tf or "DSL" in tf or tech_code == 10:
        if any(k in p for k in ("AT&T", "BRIGHTSPEED", "CENTURYLINK", "WINDSTREAM", "FRONTIER")):
            return (50, 10)
        return (25, 5)

    return (100, 20)


def _fetch_oid_chunks(
    url: str,
    out_fields: str,
    *,
    return_geometry: bool = False,
    chunk_size: int = 2000,
    workers: int = 6,
) -> list[dict[str, Any]]:
    """Fast parallel ArcGIS pagination using OBJECTID ranges (min/max statistics)."""
    with httpx.Client(timeout=30.0) as client:
        st = client.get(
            url,
            params={
                "where": "1=1",
                "outStatistics": json.dumps([
                    {"statisticType": "min", "onStatisticField": "OBJECTID", "outStatisticFieldName": "min_oid"},
                    {"statisticType": "max", "onStatisticField": "OBJECTID", "outStatisticFieldName": "max_oid"},
                ]),
                "f": "json",
            },
        )
        st.raise_for_status()
        s_attrs = (st.json().get("features") or [{}])[0].get("attributes") or {}
        min_oid = int(s_attrs.get("min_oid") or 1)
        max_oid = int(s_attrs.get("max_oid") or 0)

    if max_oid <= 0:
        return []

    ranges: list[tuple[int, int]] = []
    cur = min_oid
    while cur <= max_oid:
        ranges.append((cur, min(max_oid, cur + chunk_size - 1)))
        cur += chunk_size

    def _get_range(lo: int, hi: int) -> list[dict[str, Any]]:
        params: dict[str, str] = {
            "where": f"OBJECTID >= {lo} AND OBJECTID <= {hi}",
            "outFields": out_fields,
            "returnGeometry": "true" if return_geometry else "false",
            "f": "geojson" if return_geometry else "json",
        }
        if return_geometry:
            params["outSR"] = "4326"
            params["maxAllowableOffset"] = "0.001"
        for attempt in range(3):
            try:
                with httpx.Client(timeout=35.0) as c:
                    r = c.get(url, params=params)
                    if r.status_code == 200:
                        return r.json().get("features") or []
            except Exception:
                if attempt == 2:
                    return []
        return []

    all_feats: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_get_range, lo, hi) for lo, hi in ranges]
        for fut in as_completed(futs):
            all_feats.extend(fut.result())
    return all_feats


def _num(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except Exception:
        return default


def _int(val: Any, default: int = 0) -> int:
    try:
        return int(round(float(val))) if val is not None else default
    except Exception:
        return default


def ingest_nc_broadband(db: Database) -> dict[str, Any]:
    """Ingest all 4 official NC DIT / FCC BDC broadband datasets into Schema 35."""
    # 1. Level-8 H3 Hex Coverage (222,892 rows — attributes only!)
    hex8_feats = _fetch_oid_chunks(
        HEX8_URL,
        "hex_id,county,total_bsl,served_bsl,pct_served,unserved_bsl,pct_unserved,underserved_bsl,pct_underserved,fiber_bsl,pct_fiber,cable_bsl,pct_cable,dslbsl,pct_dsl,lfwbsl,pct_lfw,lbrfwbsl,pct_lbrfw",
        return_geometry=False,
        chunk_size=2000,
        workers=8,
    )
    hex8_dedup: dict[str, tuple[Any, ...]] = {}
    for f in hex8_feats:
        a = f.get("attributes") or {}
        hid = str(a.get("hex_id") or "").strip().lower()
        if not hid:
            continue
        tbsl = _int(a.get("total_bsl"))
        prev = hex8_dedup.get(hid)
        if prev is not None and prev[2] >= tbsl:
            continue
        hex8_dedup[hid] = (
            hid,
            str(a.get("county") or "")[:80] or None,
            tbsl,
            _int(a.get("served_bsl")),
            round(_num(a.get("pct_served")), 2),
            _int(a.get("unserved_bsl")),
            round(_num(a.get("pct_unserved")), 2),
            _int(a.get("underserved_bsl")),
            round(_num(a.get("pct_underserved")), 2),
            _int(a.get("fiber_bsl")),
            round(_num(a.get("pct_fiber")), 2),
            _int(a.get("cable_bsl")),
            round(_num(a.get("pct_cable")), 2),
            _int(a.get("dslbsl")),
            round(_num(a.get("pct_dsl")), 2),
            _int(a.get("lfwbsl")),
            round(_num(a.get("pct_lfw")), 2),
            _int(a.get("lbrfwbsl")),
            round(_num(a.get("pct_lbrfw")), 2),
        )

    # 2. Provider-by-Provider H3 Level-8 Hexbins (583,664 rows — attributes only!)
    prov_feats = _fetch_oid_chunks(
        PROV_URL,
        "hex_id,county,total_bsl,served_loc,provider,provider_id,tech_code,tech_family,pct_served",
        return_geometry=False,
        chunk_size=2000,
        workers=8,
    )
    prov_dedup: dict[tuple[str, str, str], tuple[Any, ...]] = {}
    for f in prov_feats:
        a = f.get("attributes") or {}
        hid = str(a.get("hex_id") or "").strip().lower()
        pname = str(a.get("provider") or "").strip()
        tf = str(a.get("tech_family") or "").strip()
        if not hid or not pname or not tf:
            continue
        tc = _int(a.get("tech_code"), 0) or None
        down_m, up_m = estimate_provider_speeds(pname, tf, tc)
        sloc = _int(a.get("served_loc"))
        key = (hid, pname, tf)
        prev = prov_dedup.get(key)
        if prev is not None and prev[6] >= sloc:
            continue
        prov_dedup[key] = (
            hid,
            pname[:140],
            tf[:64],
            _int(a.get("provider_id"), 0) or None,
            tc,
            str(a.get("county") or "")[:80] or None,
            _int(a.get("total_bsl")),
            sloc,
            round(min(100.0, _num(a.get("pct_served"))), 2),
            down_m,
            up_m,
        )

    # 3. Level-6 Hex Polygons (6,092 rows for fast statewide Fiber/Broadband choropleth lens!)
    hex6_feats = _fetch_oid_chunks(
        HEX6_URL,
        "hex_id,county,total_bsl,pct_served,pct_unserved,pct_fiber,pct_cable,pct_lfw",
        return_geometry=True,
        chunk_size=1000,
        workers=6,
    )
    hex6_dedup: dict[str, tuple[Any, ...]] = {}
    for f in hex6_feats:
        p = f.get("properties") or {}
        g = f.get("geometry")
        hid = str(p.get("hex_id") or "").strip().lower()
        if not hid or not g:
            continue
        tbsl = _int(p.get("total_bsl"))
        prev = hex6_dedup.get(hid)
        if prev is not None and prev[2] >= tbsl:
            continue
        hex6_dedup[hid] = (
            hid,
            str(p.get("county") or "")[:80] or None,
            tbsl,
            round(_num(p.get("pct_served")), 2),
            round(_num(p.get("pct_unserved")), 2),
            round(_num(p.get("pct_fiber")), 2),
            round(_num(p.get("pct_cable")), 2),
            round(_num(p.get("pct_lfw")), 2),
            json.dumps(g),
        )

    # 4. NC DIT Funded Fiber Grant Buildout Areas (GREAT / CAB / BEAD)
    grant_feats: list[dict[str, Any]] = []
    with httpx.Client(timeout=45.0) as client:
        offset = 0
        while True:
            r = client.get(
                GRANTS_URL,
                params={
                    "where": "1=1",
                    "outFields": "project_id,county,provider_name,business_marketing_name,program,grant_status,project_status,required_construction_completion,technology,avg_download,avg_upload,proposed_households_served,proposed_businesses_served,ncdit_grant_amount",
                    "outSR": "4326",
                    "maxAllowableOffset": "0.0008",
                    "resultOffset": str(offset),
                    "resultRecordCount": "250",
                    "f": "geojson",
                },
            )
            if r.status_code != 200:
                break
            fs = r.json().get("features") or []
            grant_feats.extend(fs)
            if len(fs) < 250:
                break
            offset += len(fs)

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '300s'")

        # Bulk-load hex8 via COPY
        conn.execute("TRUNCATE TABLE enrichment.nc_broadband_hex8")
        with conn.cursor() as cur:
            with cur.copy(
                """
                COPY enrichment.nc_broadband_hex8 (
                    hex_id, county, total_bsl, served_bsl, pct_served,
                    unserved_bsl, pct_unserved, underserved_bsl, pct_underserved,
                    fiber_bsl, pct_fiber, cable_bsl, pct_cable,
                    dsl_bsl, pct_dsl, lfw_bsl, pct_lfw, lbrfw_bsl, pct_lbrfw
                ) FROM STDIN
                """
            ) as copy:
                for row in hex8_dedup.values():
                    copy.write_row(row)

        # Bulk-load hex providers via COPY
        conn.execute("TRUNCATE TABLE enrichment.nc_broadband_hex_providers")
        with conn.cursor() as cur:
            with cur.copy(
                """
                COPY enrichment.nc_broadband_hex_providers (
                    hex_id, provider, tech_family, provider_id, tech_code, county,
                    total_bsl, served_loc, pct_served, est_max_down_mbps, est_max_up_mbps
                ) FROM STDIN
                """
            ) as copy:
                for row in prov_dedup.values():
                    copy.write_row(row)

        # Load hex6 map polygons
        conn.execute("TRUNCATE TABLE enrichment.nc_broadband_hex6_map")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.nc_broadband_hex6_map (
                    hex_id, county, total_bsl, pct_served, pct_unserved,
                    pct_fiber, pct_cable, pct_lfw, geom
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s,
                    ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)))
                )
                ON CONFLICT (hex_id) DO NOTHING
                """,
                list(hex6_dedup.values()),
            )

        # Load funded grant project areas
        conn.execute("TRUNCATE TABLE enrichment.nc_broadband_grant_projects")
        for idx, gf in enumerate(grant_feats):
            p = gf.get("properties") or {}
            g = gf.get("geometry")
            if not g:
                continue
            puid = f"ncdit_grant:{p.get('project_id') or idx}"
            conn.execute(
                """
                INSERT INTO enrichment.nc_broadband_grant_projects (
                    project_uid, county, provider_name, marketing_name, program,
                    grant_status, project_status, completion_date_text, technology,
                    avg_download_mbps, avg_upload_mbps, proposed_households,
                    proposed_businesses, ncdit_grant_amount, geom
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)))
                )
                ON CONFLICT (project_uid) DO NOTHING
                """,
                (
                    puid,
                    str(p.get("county") or "")[:80] or None,
                    str(p.get("provider_name") or "")[:160] or None,
                    str(p.get("business_marketing_name") or "")[:160] or None,
                    str(p.get("program") or "")[:160] or None,
                    str(p.get("grant_status") or "")[:64] or None,
                    str(p.get("project_status") or "")[:80] or None,
                    str(p.get("required_construction_completion") or "")[:40] or None,
                    str(p.get("technology") or "")[:64] or None,
                    _int(p.get("avg_download"), 0) or None,
                    _int(p.get("avg_upload"), 0) or None,
                    _int(p.get("proposed_households_served"), 0) or None,
                    _int(p.get("proposed_businesses_served"), 0) or None,
                    _num(p.get("ncdit_grant_amount"), 0.0) or None,
                    json.dumps(g),
                ),
            )
        conn.commit()

    return {
        "hex8_rows": len(hex8_dedup),
        "provider_hex_rows": len(prov_dedup),
        "hex6_map_rows": len(hex6_dedup),
        "grant_project_areas": len(grant_feats),
    }


def lookup_parcel_broadband(conn: Any, lat: float, lon: float) -> dict[str, Any] | None:
    """Instant O(1) H3 Level-8 internet provider & speed lookup for ANY North Carolina coordinate."""
    hex_id = h3.latlng_to_cell(float(lat), float(lon), 8).lower()

    hex_row = conn.execute(
        """
        SELECT hex_id, county, total_bsl, served_bsl,
               pct_served::float8 AS pct_served,
               unserved_bsl, pct_unserved::float8 AS pct_unserved,
               underserved_bsl, pct_underserved::float8 AS pct_underserved,
               fiber_bsl, pct_fiber::float8 AS pct_fiber,
               cable_bsl, pct_cable::float8 AS pct_cable,
               dsl_bsl, pct_dsl::float8 AS pct_dsl,
               lfw_bsl, pct_lfw::float8 AS pct_lfw,
               fcc_version
        FROM enrichment.nc_broadband_hex8
        WHERE hex_id = %s
        """,
        (hex_id,),
    ).fetchone()

    prov_rows = conn.execute(
        """
        SELECT provider, tech_family, tech_code,
               served_loc, total_bsl,
               pct_served::float8 AS pct_served,
               est_max_down_mbps, est_max_up_mbps
        FROM enrichment.nc_broadband_hex_providers
        WHERE hex_id = %s
          AND pct_served >= 1.0
        ORDER BY est_max_down_mbps DESC, pct_served DESC
        """,
        (hex_id,),
    ).fetchall()

    # Check if parcel falls inside an upcoming NC DIT GREAT / CAB / BEAD funded fiber grant buildout
    grants = conn.execute(
        """
        SELECT marketing_name, provider_name, program, project_status,
               completion_date_text, technology, avg_download_mbps, avg_upload_mbps,
               ncdit_grant_amount::float8 AS ncdit_grant_amount
        FROM enrichment.nc_broadband_grant_projects
        WHERE geom IS NOT NULL
          AND geom && ST_SetSRID(ST_MakePoint(%s, %s), 4326)
          AND ST_Intersects(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
        ORDER BY avg_download_mbps DESC NULLS LAST
        LIMIT 3
        """,
        (lon, lat, lon, lat),
    ).fetchall()

    if not hex_row and not prov_rows and not grants:
        return None

    providers = [dict(r) for r in prov_rows]
    # Add Starlink LEO satellite baseline (available statewide across NC)
    providers.append({
        "provider": "Starlink (SpaceX)",
        "tech_family": "LEO Satellite",
        "tech_code": 61,
        "served_loc": hex_row["total_bsl"] if hex_row else 1,
        "total_bsl": hex_row["total_bsl"] if hex_row else 1,
        "pct_served": 100.0,
        "est_max_down_mbps": 220,
        "est_max_up_mbps": 25,
    })

    # Compute max terrestrial download/upload speeds & overall tier
    terrestrial = [p for p in providers if p["tech_family"] != "LEO Satellite"]
    max_down = max((p["est_max_down_mbps"] for p in terrestrial), default=220)
    max_up = max((p["est_max_up_mbps"] for p in terrestrial), default=25)

    pct_fiber = float(hex_row["pct_fiber"]) if hex_row else 0.0
    pct_cable = float(hex_row["pct_cable"]) if hex_row else 0.0
    pct_lfw = float(hex_row["pct_lfw"]) if hex_row else 0.0
    pct_served = float(hex_row["pct_served"]) if hex_row else 0.0

    has_fiber = pct_fiber >= 10.0 or any("fiber" in p["tech_family"].lower() and p["pct_served"] >= 10.0 for p in terrestrial)
    has_cable = pct_cable >= 10.0 or any("cable" in p["tech_family"].lower() and p["pct_served"] >= 10.0 for p in terrestrial)
    has_5g = pct_lfw >= 10.0 or any("wireless" in p["tech_family"].lower() and p["pct_served"] >= 10.0 for p in terrestrial)

    if has_fiber:
        tier = "FIBER_GIGABIT"
        if max_down < 1000:
            max_down, max_up = 1000, 1000
    elif has_cable:
        tier = "CABLE_GIGABIT"
        if max_down < 1000:
            max_down, max_up = 1000, 35
    elif has_5g:
        tier = "FIXED_WIRELESS_5G"
    elif pct_served >= 50.0:
        tier = "DSL_STANDARD"
    else:
        tier = "UNSERVED_SATELLITE"

    return {
        "hex_id": hex_id,
        "tier": tier,
        "max_down_mbps": max_down,
        "max_up_mbps": max_up,
        "fiber_available": has_fiber,
        "cable_available": has_cable,
        "fixed_wireless_available": has_5g,
        "pct_served": pct_served,
        "pct_fiber": pct_fiber,
        "pct_cable": pct_cable,
        "pct_fixed_wireless": pct_lfw,
        "pct_unserved": float(hex_row["pct_unserved"]) if hex_row else 0.0,
        "total_bsl_in_hex": int(hex_row["total_bsl"]) if hex_row else 0,
        "fcc_version": hex_row["fcc_version"] if hex_row else "v8",
        "providers": providers,
        "funded_buildouts": [dict(g) for g in grants],
    }
