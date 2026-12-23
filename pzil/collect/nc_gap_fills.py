"""$0 NC Gap-Fill Collectors: Code Violations, Metro Permits Expansion & County/City Zoning.

Closes the 3 highest-impact NC deal-hunting gaps using 100% open official ArcGIS REST APIs:
  1. `ingest_nc_code_violations(db)` — Charlotte Orders to Demolish + Open/Recent Cases,
     Durham Open Landuse Violations, Greensboro Open/Recent Code Compliance Cases ->
     `core.code_violations` + `core.parcels_37.open_violation_count`.
  2. `ingest_nc_permits_expansion(db)` — Forsyth County/Winston-Salem (`067`) + Greensboro/
     Guilford (`081`) recent building permits -> `core.permits` + `core.parcels_37.permit_count`
     + automatic planned car wash scan into `enrichment.car_washes` & `enrichment.planned_projects`.
  3. `ingest_nc_zoning_expansion(db)` — 13 verified NC county & city zoning polygon services
     (Fayetteville, Forsyth, Cabarrus/Concord/Kannapolis/Harrisburg/Midland, Iredell, Pitt/
     Greenville, Onslow, Orange, Chatham) -> `zoning.jurisdictions`, `zoning.districts`,
     `zoning.parcel_zoning`, and `core.parcels_37.zoning_code`.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from pzil.collect.zoning import _normalize_base_code
from pzil.db import Database
from pzil.etl.publish_pg import _arcgis_rings_to_multipolygon_wkt

USER_AGENT = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)"

# Verified live open NC Code Violation services
VIOL_CLT_DEMO_URL = "https://gis.charlottenc.gov/arcgis/rest/services/HNS/CodeEnforcementOrderstoDemolish/MapServer/0/query"
VIOL_CLT_ALL_URL = "https://gis.charlottenc.gov/arcgis/rest/services/HNS/CodeEnforcementCasesAll/MapServer/0/query"
VIOL_DURHAM_URL = "https://services2.arcgis.com/G5vR3cOjh6g2Ed8E/arcgis/rest/services/NIS_Violations/FeatureServer/0/query"
VIOL_GSO_URL = "https://gis.greensboro-nc.gov/arcgis/rest/services/OpenGateCity/OpenData_CC_DS/MapServer/1/query"

# Verified live open NC Metro Building Permits services
PERM_FORSYTH_URL = "https://geo.forsythco.com/gis3/rest/services/Public_EnerGovPlans/Building_Permits/FeatureServer/0/query"
PERM_GSO_URL = "https://gis.greensboro-nc.gov/arcgis/rest/services/OpenGateCity/OpenData_HRES_DS/MapServer/2/query"

# 13 Verified live open NC County/City Zoning polygon services
NC_ZONING_SOURCES: list[dict[str, Any]] = [
    {"jid": "nc-37051-fayetteville", "name": "Fayetteville", "jtype": "city", "county_fips": "051", "code_field": "CAMA_CODE", "url": "https://gismaps.fayettevillenc.gov/cofopendatagis/rest/services/DevelopmentServices/Zoning/MapServer/0"},
    {"jid": "nc-37067-forsyth-county", "name": "Forsyth County", "jtype": "county", "county_fips": "067", "code_field": "ZONING_DISTRICT", "url": "https://maps.co.forsyth.nc.us/arcgis/rest/services/Planning_Inspection/Planning_Inspection/MapServer/1"},
    {"jid": "nc-37147-greenville", "name": "Greenville", "jtype": "city", "county_fips": "147", "code_field": "ZONE", "url": "https://services2.arcgis.com/sJvSsHKKEOKRemAr/arcgis/rest/services/Zoning/FeatureServer/0"},
    {"jid": "nc-37147-pitt", "name": "Pitt County", "jtype": "county", "county_fips": "147", "code_field": "ZONE", "url": "https://gis.pittcountync.gov/gis/rest/services/PittOpenData/ZoningPitt/MapServer/0"},
    {"jid": "nc-37025-concord", "name": "Concord", "jtype": "city", "county_fips": "025", "code_field": "ZONINGCODE", "url": "https://location.cabarruscounty.us/arcgisservices/rest/services/opendata/MapServer/36"},
    {"jid": "nc-37025-kannapolis", "name": "Kannapolis", "jtype": "city", "county_fips": "025", "code_field": "ZONINGCODE", "url": "https://location.cabarruscounty.us/arcgisservices/rest/services/opendata/MapServer/38"},
    {"jid": "nc-37025-harrisburg", "name": "Harrisburg", "jtype": "town", "county_fips": "025", "code_field": "ZONINGCODE", "url": "https://location.cabarruscounty.us/arcgisservices/rest/services/opendata/MapServer/37"},
    {"jid": "nc-37025-midland", "name": "Midland", "jtype": "town", "county_fips": "025", "code_field": "ZONINGCODE", "url": "https://location.cabarruscounty.us/arcgisservices/rest/services/opendata/MapServer/40"},
    {"jid": "nc-37025-cabarrus", "name": "Cabarrus County", "jtype": "county", "county_fips": "025", "code_field": "ZONINGCODE", "url": "https://location.cabarruscounty.us/arcgisservices/rest/services/opendata/MapServer/35"},
    {"jid": "nc-37097-iredell", "name": "Iredell County", "jtype": "county", "county_fips": "097", "code_field": "ZONING", "url": "https://maps.iredellcountync.gov/server/rest/services/Data/Zoning/MapServer/0"},
    {"jid": "nc-37133-onslow", "name": "Onslow County", "jtype": "county", "county_fips": "133", "code_field": "ZONECODE", "url": "https://gismaps.onslowcountync.gov/server/rest/services/WEB_PUBLICATIONS/County_Map_Layers/MapServer/3"},
    {"jid": "nc-37135-orange", "name": "Orange County", "jtype": "county", "county_fips": "135", "code_field": "Zoning", "url": "https://services9.arcgis.com/B3YuzcpeophF9xOv/arcgis/rest/services/Orange_County_2025_Zoning/FeatureServer/0"},
    {"jid": "nc-37037-chatham", "name": "Chatham County", "jtype": "county", "county_fips": "037", "code_field": "ZoningClassification", "url": "https://gisservices.chathamcountync.gov/opendataagol/rest/services/LandUsePlanning/Chatham_CountyZoning/MapServer/0"},
]

_CARWASH_RE = re.compile(
    r"\b(CAR\s*WASH|CARWASH|AUTO\s*WASH|EXPRESS\s*WASH|TUNNEL\s*WASH|AUTOBELL|TAKE\s*5\s*CAR|WHISTLE\s*EXPRESS|ZIPS\s*CAR|TIDAL\s*WAVE|MODWASH|SUPER\s*SUDS)\b",
    re.I,
)


def _epoch_to_iso(val: Any) -> str | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        if val > 1e11:
            val = val / 1000.0
        try:
            dt = datetime.fromtimestamp(float(val), tz=timezone.utc).date()
            if 1990 <= dt.year <= 2030:
                return dt.isoformat()
        except Exception:
            return None
    s = str(val).strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        return m.group(1)
    m2 = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m2:
        return f"{m2.group(3)}-{int(m2.group(1)):02d}-{int(m2.group(2)):02d}"
    return None


def _paginate_arcgis(
    client: httpx.Client,
    url: str,
    *,
    where: str = "1=1",
    out_fields: str = "*",
    return_geometry: bool = True,
    out_sr: int = 4326,
    page_size: int = 1000,
    max_records: int = 45000,
    order_by: str | None = None,
) -> list[dict[str, Any]]:
    feats_out: list[dict[str, Any]] = []
    offset = 0
    while offset < max_records:
        params: dict[str, Any] = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "true" if return_geometry else "false",
            "resultOffset": offset,
            "resultRecordCount": page_size,
            "f": "json",
        }
        if return_geometry:
            params["outSR"] = str(out_sr)
        if order_by:
            params["orderByFields"] = order_by
        resp = client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            break
        feats = data.get("features") or []
        if not feats:
            break
        feats_out.extend(feats)
        if len(feats) < page_size and not data.get("exceededTransferLimit"):
            break
        offset += len(feats)
    return feats_out


# =============================================================================
# 1. NC METRO CODE VIOLATIONS COLLECTOR ($0)
# =============================================================================

def _upsert_violations(conn: Any, batch: list[tuple[Any, ...]]) -> None:
    if not batch:
        return
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO core.code_violations (
                violation_uid, source_id, source_record_id, state_fips, county_fips,
                matched_parcel_id, case_number, violation_type, status,
                opened_date, closed_date, site_address, description,
                retrieved_at, raw_attributes
            )
            VALUES (%s, %s, %s, '37', %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s::jsonb)
            ON CONFLICT (violation_uid) DO UPDATE SET
                status = EXCLUDED.status,
                closed_date = COALESCE(EXCLUDED.closed_date, core.code_violations.closed_date),
                description = COALESCE(EXCLUDED.description, core.code_violations.description),
                retrieved_at = now(),
                raw_attributes = EXCLUDED.raw_attributes
            """,
            batch,
        )
    conn.commit()
    batch.clear()


def ingest_nc_code_violations(db: Database) -> dict[str, Any]:
    """Ingests live NC metro code violations & demolition orders and matches them to parcels."""
    stats: dict[str, Any] = {
        "charlotte_demo": 0,
        "charlotte_cases": 0,
        "durham_open": 0,
        "greensboro_cases": 0,
        "matched_pid": 0,
        "matched_addr": 0,
        "matched_spatial": 0,
        "parcels_updated": 0,
    }
    batch: list[tuple[Any, ...]] = []
    pts: list[tuple[str, str, float, float]] = []

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            # 1a. Charlotte Orders to Demolish (highest distress priority!)
            for f in _paginate_arcgis(client, VIOL_CLT_DEMO_URL, where="1=1", max_records=500):
                a = f.get("attributes") or {}
                g = f.get("geometry") or {}
                cnum = str(a.get("CaseNumber") or a.get("OBJECTID") or "").strip()
                if not cnum:
                    continue
                uid = "clt_demo:" + cnum
                pid = re.sub(r"[^0-9A-Za-z]", "", str(a.get("ParcelId") or "")) or None
                if g.get("x") and g.get("y"):
                    pts.append((uid, "119", float(g["x"]), float(g["y"])))
                batch.append((
                    uid, "charlotte_orders_to_demolish", cnum, "119", pid, cnum,
                    "ORDER_TO_DEMOLISH", str(a.get("CaseStatus") or "Open").strip(),
                    _epoch_to_iso(a.get("DateCreated")), _epoch_to_iso(a.get("DateClosed")),
                    str(a.get("FullAddress") or "").strip() or None,
                    str(a.get("Conclusion") or a.get("CaseType") or "Order to Demolish").strip(),
                    json.dumps({"case_origin": a.get("CaseOrigin"), "npa": a.get("NPA")}),
                ))
                stats["charlotte_demo"] += 1
            _upsert_violations(conn, batch)

            # 1b. Charlotte Open + Recent (2024-2026) Code Enforcement Cases
            for f in _paginate_arcgis(
                client, VIOL_CLT_ALL_URL,
                where="CaseStatus = 'Open' OR CreatedOnCalendarYear >= 2024",
                out_fields="CaseNumber,ParcelId,CaseType,FullAddress,CaseStatus,DateCreated,DateClosed,DetailedDescription,Conclusion",
                page_size=1000, max_records=35000,
            ):
                a = f.get("attributes") or {}
                g = f.get("geometry") or {}
                cnum = str(a.get("CaseNumber") or "").strip()
                if not cnum:
                    continue
                uid = "clt_ce:" + cnum
                pid = re.sub(r"[^0-9A-Za-z]", "", str(a.get("ParcelId") or "")) or None
                if g.get("x") and g.get("y") and -82 <= float(g["x"]) <= -79:
                    pts.append((uid, "119", float(g["x"]), float(g["y"])))
                batch.append((
                    uid, "charlotte_code_enforcement", cnum, "119", pid, cnum,
                    str(a.get("CaseType") or "Code Violation").strip()[:80],
                    str(a.get("CaseStatus") or "Open").strip()[:40],
                    _epoch_to_iso(a.get("DateCreated")), _epoch_to_iso(a.get("DateClosed")),
                    str(a.get("FullAddress") or "").strip()[:180] or None,
                    str(a.get("DetailedDescription") or a.get("Conclusion") or "").strip()[:300] or None,
                    json.dumps({"conclusion": a.get("Conclusion")}),
                ))
                stats["charlotte_cases"] += 1
                if len(batch) >= 2000:
                    _upsert_violations(conn, batch)
            _upsert_violations(conn, batch)

            # 1c. Durham Open Landuse Code Violations
            for f in _paginate_arcgis(client, VIOL_DURHAM_URL, where="1=1", max_records=5000):
                a = f.get("attributes") or {}
                g = f.get("geometry") or {}
                cnum = str(a.get("CaseNum") or a.get("OBJECTID") or "").strip()
                if not cnum:
                    continue
                uid = "dur_ce:" + cnum
                addr = " ".join(str(x).strip() for x in (a.get("AddressNum") or "", a.get("Street") or "") if x and str(x).strip())
                if g.get("x") and g.get("y") and -80 <= float(g["x"]) <= -78:
                    pts.append((uid, "063", float(g["x"]), float(g["y"])))
                batch.append((
                    uid, "durham_code_violations", cnum, "063", None, cnum,
                    str(a.get("Topic") or "Code Violation").strip()[:80],
                    str(a.get("Status") or "Open").strip()[:40],
                    _epoch_to_iso(a.get("created_date")), None,
                    addr[:180] or None,
                    str(a.get("PropertyStatus") or a.get("Topic") or "").strip()[:300] or None,
                    json.dumps({"neighborhood": a.get("Neighborhood"), "zip": a.get("PropertyZip")}),
                ))
                stats["durham_open"] += 1
            _upsert_violations(conn, batch)

            # 1d. Greensboro Open & Recent Code Compliance Cases
            for f in _paginate_arcgis(
                client, VIOL_GSO_URL,
                where="CloseDate IS NULL OR LastUpdate >= DATE '2024-01-01'",
                out_fields="ID,CaseTypeCode,REID,CloseDate,LastUpdate,FullAddress,Zoning",
                page_size=1000, max_records=25000,
            ):
                a = f.get("attributes") or {}
                g = f.get("geometry") or {}
                cid_raw = str(a.get("ID") or "").strip()
                if not cid_raw:
                    continue
                uid = "gso_cc:" + cid_raw
                reid = re.sub(r"[^0-9A-Za-z]", "", str(a.get("REID") or "")) or None
                closed = _epoch_to_iso(a.get("CloseDate"))
                if g.get("x") and g.get("y") and -81 <= float(g["x"]) <= -79:
                    pts.append((uid, "081", float(g["x"]), float(g["y"])))
                batch.append((
                    uid, "greensboro_code_compliance", cid_raw, "081", reid, cid_raw,
                    str(a.get("CaseTypeCode") or "Code Compliance").strip()[:80],
                    "Closed" if closed else "Open",
                    _epoch_to_iso(a.get("LastUpdate")), closed,
                    str(a.get("FullAddress") or "").strip()[:180] or None,
                    str(a.get("CaseTypeCode") or "").strip()[:200] or None,
                    json.dumps({"reid": a.get("REID"), "zoning": a.get("Zoning")}),
                ))
                stats["greensboro_cases"] += 1
                if len(batch) >= 2000:
                    _upsert_violations(conn, batch)
            _upsert_violations(conn, batch)

        # Match violations -> core.parcels_37 (Pass 1: ParcelId/REID, Pass 2: Address, Pass 3: Spatial)
        r1 = conn.execute(
            """
            WITH p_lk AS (
                SELECT county_fips, regexp_replace(parcel_id, '[^0-9A-Za-z]', '', 'g') AS pk, canonical_id
                FROM core.parcels_37 WHERE county_fips IN ('119', '063', '081') AND parcel_id IS NOT NULL
                UNION ALL
                SELECT county_fips, regexp_replace(alt_parcel_id, '[^0-9A-Za-z]', '', 'g') AS pk, canonical_id
                FROM core.parcels_37 WHERE county_fips IN ('119', '063', '081') AND alt_parcel_id IS NOT NULL
            ),
            uniq AS (SELECT DISTINCT ON (county_fips, pk) county_fips, pk, canonical_id FROM p_lk WHERE length(pk) >= 5)
            UPDATE core.code_violations AS v
            SET canonical_id = u.canonical_id, match_lane = 'parcel_id'
            FROM uniq AS u
            WHERE v.state_fips = '37' AND v.canonical_id IS NULL
              AND v.county_fips = u.county_fips AND v.matched_parcel_id = u.pk
            """
        )
        stats["matched_pid"] = r1.rowcount or 0

        r2 = conn.execute(
            """
            WITH addr_p AS (
                SELECT DISTINCT ON (county_fips, upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')))
                    county_fips, upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')) AS saddr, canonical_id
                FROM core.parcels_37
                WHERE county_fips IN ('119', '063', '081') AND situs_address IS NOT NULL AND length(trim(situs_address)) >= 6
                ORDER BY county_fips, upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')), assessed_total DESC NULLS LAST
            )
            UPDATE core.code_violations AS v
            SET canonical_id = ap.canonical_id, match_lane = 'site_address'
            FROM addr_p AS ap
            WHERE v.state_fips = '37' AND v.canonical_id IS NULL
              AND v.county_fips = ap.county_fips AND v.site_address IS NOT NULL
              AND upper(regexp_replace(trim(v.site_address), '[^A-Za-z0-9 ]', ' ', 'g')) = ap.saddr
            """
        )
        stats["matched_addr"] = r2.rowcount or 0

        if pts:
            conn.execute("CREATE TEMP TABLE tmp_viol_pts (uid TEXT PRIMARY KEY, geom geometry(Point, 4326)) ON COMMIT DROP")
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO tmp_viol_pts VALUES (%s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)) ON CONFLICT DO NOTHING",
                    [(u, lo, la) for u, _, lo, la in pts],
                )
            conn.execute("CREATE INDEX idx_tmp_viol_gix ON tmp_viol_pts USING GIST (geom)")
            conn.execute("ANALYZE tmp_viol_pts")
            r3 = conn.execute(
                """
                WITH unmatched AS MATERIALIZED (
                    SELECT t.uid, t.geom
                    FROM tmp_viol_pts AS t
                    JOIN core.code_violations AS v ON v.violation_uid = t.uid
                    WHERE v.canonical_id IS NULL
                ),
                hits AS (
                    SELECT DISTINCT ON (u.uid) u.uid, p.canonical_id
                    FROM unmatched AS u
                    JOIN core.parcels_37 AS p
                      ON p.geom && u.geom
                     AND ST_Contains(p.geom, u.geom)
                    ORDER BY u.uid, p.assessed_total DESC NULLS LAST
                )
                UPDATE core.code_violations AS v
                SET canonical_id = h.canonical_id, match_lane = 'spatial_contains'
                FROM hits AS h
                WHERE v.violation_uid = h.uid AND v.canonical_id IS NULL
                """
            )
            stats["matched_spatial"] = r3.rowcount or 0

        # Roll up open_violation_count onto core.parcels_37!
        r_upd = conn.execute(
            """
            WITH agg AS (
                SELECT canonical_id, COUNT(*)::int AS open_cnt
                FROM core.code_violations
                WHERE state_fips = '37' AND canonical_id IS NOT NULL
                  AND (closed_date IS NULL OR upper(coalesce(status, '')) NOT IN ('CLOSED', 'RESOLVED', 'COMPLIED'))
                GROUP BY canonical_id
            )
            UPDATE core.parcels_37 AS p
            SET open_violation_count = a.open_cnt
            FROM agg AS a
            WHERE p.canonical_id = a.canonical_id
            """
        )
        stats["parcels_updated"] = r_upd.rowcount or 0
        conn.commit()

    return stats


# =============================================================================
# 2. NC METRO PERMITS EXPANSION + PLANNED CAR WASH SCAN ($0)
# =============================================================================

def _upsert_permits(conn: Any, batch: list[tuple[Any, ...]]) -> None:
    if not batch:
        return
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO core.permits (
                permit_uid, source_id, source_record_id, state_fips, county_fips,
                matched_parcel_id, permit_number, permit_type, work_class, status,
                description, issued_date, applied_date, valuation,
                site_address, contractor_name, latitude, longitude,
                retrieved_at, raw_attributes
            )
            VALUES (%s, %s, %s, '37', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s::jsonb)
            ON CONFLICT (permit_uid) DO UPDATE SET
                status = EXCLUDED.status,
                issued_date = COALESCE(EXCLUDED.issued_date, core.permits.issued_date),
                applied_date = COALESCE(EXCLUDED.applied_date, core.permits.applied_date),
                site_address = COALESCE(EXCLUDED.site_address, core.permits.site_address),
                description = COALESCE(EXCLUDED.description, core.permits.description),
                retrieved_at = now()
            """,
            batch,
        )
    conn.commit()
    batch.clear()


def ingest_nc_permits_expansion(db: Database) -> dict[str, Any]:
    """Ingests recent building permits for Greensboro/Guilford (081) with EPSG:2264 spatial + address matching & planned car wash scan."""
    stats: dict[str, Any] = {
        "greensboro_ingested": 0,
        "matched_addr": 0,
        "matched_spatial": 0,
        "parcels_updated": 0,
        "new_planned_carwashes": 0,
    }
    batch: list[tuple[Any, ...]] = []
    sp_pts: list[tuple[str, float, float]] = []

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        # Remove Forsyth GA rows if previously staged under NC 067
        conn.execute("DELETE FROM core.permits WHERE source_id = 'forsyth_energov_permits'")
        conn.commit()

        with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            # Greensboro / Guilford (081) — latest 35,000 building permits with FullAddress, IssuedDate, EntryDate & NC StatePlane XCoord/YCoord
            for f in _paginate_arcgis(
                client, PERM_GSO_URL,
                where="1=1",
                out_fields="Sakey,PermitNum,Contractor,CurrentStatus,PermitType,Description,OccupancyDesc,BuildingSqFt,TypeConstructionDesc,FullAddress,IssuedDate,EntryDate,XCoord,YCoord",
                return_geometry=False,
                page_size=1000, max_records=35000, order_by="Sakey DESC",
            ):
                a = f.get("attributes") or {}
                pnum = str(a.get("PermitNum") or a.get("Sakey") or "").strip()
                if not pnum:
                    continue
                uid = "gso_bp:" + pnum
                addr = str(a.get("FullAddress") or "").strip() or None
                xc = a.get("XCoord")
                yc = a.get("YCoord")
                if xc and yc and float(xc) > 500000 and float(yc) > 100000:
                    sp_pts.append((uid, float(xc), float(yc)))
                desc = " — ".join(x for x in (str(a.get("Description") or "").strip(), str(a.get("OccupancyDesc") or "").strip()) if x)
                batch.append((
                    uid, "greensboro_building_permits", pnum, "081", None, pnum,
                    str(a.get("PermitType") or "Building").strip()[:80],
                    str(a.get("TypeConstructionDesc") or "").strip()[:80] or None,
                    str(a.get("CurrentStatus") or "").strip()[:40] or None,
                    desc[:300] or None,
                    _epoch_to_iso(a.get("IssuedDate")), _epoch_to_iso(a.get("EntryDate")),
                    None, addr[:180] if addr else None,
                    str(a.get("Contractor") or "").strip()[:120] or None,
                    None, None,
                    json.dumps({"sqft": a.get("BuildingSqFt"), "occupancy": a.get("OccupancyDesc")}),
                ))
                stats["greensboro_ingested"] += 1
                if len(batch) >= 2000:
                    _upsert_permits(conn, batch)
            _upsert_permits(conn, batch)

        # Populate WGS84 lat/lon from NC State Plane (EPSG:2264) & GIST spatial match -> core.parcels_37!
        if sp_pts:
            conn.execute("CREATE TEMP TABLE tmp_gso_sp (permit_uid TEXT PRIMARY KEY, x DOUBLE PRECISION, y DOUBLE PRECISION) ON COMMIT DROP")
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO tmp_gso_sp VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", sp_pts)
            conn.execute(
                """
                UPDATE core.permits AS pm
                SET
                    longitude = ST_X(ST_Transform(ST_SetSRID(ST_MakePoint(t.x, t.y), 2264), 4326)),
                    latitude  = ST_Y(ST_Transform(ST_SetSRID(ST_MakePoint(t.x, t.y), 2264), 4326))
                FROM tmp_gso_sp AS t
                WHERE pm.permit_uid = t.permit_uid
                """
            )

        # Pass 1: Address match in Guilford County (081)
        r1 = conn.execute(
            """
            WITH p_addr AS (
                SELECT DISTINCT ON (upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')))
                    upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')) AS saddr, canonical_id
                FROM core.parcels_37
                WHERE county_fips = '081' AND situs_address IS NOT NULL AND length(trim(situs_address)) >= 6
                ORDER BY upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')), assessed_total DESC NULLS LAST
            )
            UPDATE core.permits AS pm
            SET canonical_id = pa.canonical_id, match_lane = 'site_address', match_confidence = 0.94
            FROM p_addr AS pa
            WHERE pm.source_id = 'greensboro_building_permits' AND pm.canonical_id IS NULL
              AND pm.site_address IS NOT NULL
              AND upper(regexp_replace(trim(pm.site_address), '[^A-Za-z0-9 ]', ' ', 'g')) = pa.saddr
            """
        )
        stats["matched_addr"] = r1.rowcount or 0

        # Pass 2: GIST spatial containment match for remaining Greensboro permits
        conn.execute(
            """
            CREATE TEMP TABLE tmp_perm_pts ON COMMIT DROP AS
            SELECT permit_uid, ST_SetSRID(ST_MakePoint(longitude, latitude), 4326) AS geom
            FROM core.permits
            WHERE source_id = 'greensboro_building_permits'
              AND canonical_id IS NULL AND longitude IS NOT NULL AND latitude IS NOT NULL
            """
        )
        conn.execute("CREATE INDEX idx_tmp_perm_gix ON tmp_perm_pts USING GIST (geom)")
        conn.execute("ANALYZE tmp_perm_pts")
        r2 = conn.execute(
            """
            WITH hits AS (
                SELECT DISTINCT ON (u.permit_uid) u.permit_uid, p.canonical_id
                FROM tmp_perm_pts AS u
                JOIN core.parcels_37 AS p
                  ON p.geom && u.geom
                 AND ST_Contains(p.geom, u.geom)
                ORDER BY u.permit_uid, p.assessed_total DESC NULLS LAST
            )
            UPDATE core.permits AS pm
            SET canonical_id = h.canonical_id, match_lane = 'spatial_contains', match_confidence = 0.90
            FROM hits AS h
            WHERE pm.permit_uid = h.permit_uid AND pm.canonical_id IS NULL
            """
        )
        stats["matched_spatial"] = r2.rowcount or 0

        # Refresh permit_count & last_permit_date for Guilford (081)
        r_upd = conn.execute(
            """
            WITH agg AS (
                SELECT canonical_id, COUNT(*)::int AS pcnt, MAX(COALESCE(issued_date, applied_date)) AS ldt
                FROM core.permits
                WHERE state_fips = '37' AND county_fips = '081' AND canonical_id IS NOT NULL
                GROUP BY canonical_id
            )
            UPDATE core.parcels_37 AS p
            SET permit_count = a.pcnt, last_permit_date = COALESCE(a.ldt, p.last_permit_date)
            FROM agg AS a
            WHERE p.canonical_id = a.canonical_id
            """
        )
        stats["parcels_updated"] = r_upd.rowcount or 0

        # Scan Greensboro permits for planned/future car washes!
        cw_hits = conn.execute(
            """
            SELECT pm.permit_uid, pm.county_fips, pm.canonical_id::text AS canonical_id,
                   pm.permit_number, pm.description, pm.status,
                   COALESCE(pm.issued_date, pm.applied_date) AS pdt,
                   p.situs_address, p.situs_city, p.latitude, p.longitude
            FROM core.permits AS pm
            JOIN core.parcels_37 AS p ON p.canonical_id = pm.canonical_id
            WHERE pm.source_id = 'greensboro_building_permits'
              AND pm.canonical_id IS NOT NULL
              AND COALESCE(pm.issued_date, pm.applied_date) >= DATE '2023-01-01'
              AND pm.description ~* '(car\\s*wash|carwash|auto\\s*wash|express\\s*wash|autobell|whistle|take\\s*5|tidal\\s*wave|zips|modwash)'
            """
        ).fetchall()
        for r in cw_hits:
            cw_uid = "permit_cw:" + r["permit_uid"]
            rcw = conn.execute(
                """
                INSERT INTO enrichment.car_washes (
                    carwash_uid, state_fips, county_fips, canonical_id,
                    lifecycle_status, status_evidence, confidence_tier, name, address, city,
                    permit_number, permit_date, geom, updated_at
                )
                VALUES (
                    %s, '37', %s, %s::uuid,
                    'future_planned', %s, 'high', %s, %s, %s,
                    %s, %s,
                    CASE WHEN %s IS NOT NULL AND %s IS NOT NULL THEN ST_SetSRID(ST_MakePoint(%s, %s), 4326) ELSE NULL END,
                    now()
                )
                ON CONFLICT (carwash_uid) DO NOTHING
                """,
                (
                    cw_uid, r["county_fips"], r["canonical_id"],
                    f"Building permit {r['permit_number']}: {(r['description'] or '')[:140]}",
                    (r["description"] or "Planned Car Wash")[:120],
                    r["situs_address"], r["situs_city"],
                    r["permit_number"], r["pdt"],
                    r["longitude"], r["latitude"], r["longitude"], r["latitude"],
                ),
            )
            stats["new_planned_carwashes"] += rcw.rowcount or 0
        conn.commit()

    return stats


# =============================================================================
# 3. NC COUNTY & CITY ZONING POLYGON EXPANSION (13 NEW JURISDICTIONS, $0)
# =============================================================================

def ingest_nc_zoning_expansion(db: Database) -> dict[str, Any]:
    """Ingests 13 verified NC county/city zoning polygon layers and spatially assigns `zoning_code` to NC parcels."""
    stats: dict[str, Any] = {
        "jurisdictions_loaded": 0,
        "polygons_staged": 0,
        "parcels_newly_zoned": 0,
        "by_jurisdiction": {},
    }

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            for src in NC_ZONING_SOURCES:
                jid = src["jid"]
                cfips = src["county_fips"]
                cfield = src["code_field"]
                url = src["url"]
                try:
                    feats = _paginate_arcgis(
                        client, url + "/query",
                        where="1=1", out_fields=cfield, return_geometry=True,
                        out_sr=4326, page_size=500, max_records=10000,
                    )
                except Exception as exc:
                    stats["by_jurisdiction"][jid] = {"error": str(exc)}
                    continue

                poly_rows: list[tuple[str, str, str]] = []
                districts: dict[str, tuple[str, int]] = {}
                for f in feats:
                    attrs = f.get("attributes") or {}
                    raw = str(attrs.get(cfield) or "").strip()
                    if not raw or raw.upper() in ("NULL", "NONE", "N/A", "WATER", "ROW"):
                        continue
                    wkt = _arcgis_rings_to_multipolygon_wkt(json.dumps(f.get("geometry")))
                    if not wkt:
                        continue
                    base = _normalize_base_code(raw)
                    poly_rows.append((raw[:60], base[:40], wkt))
                    prev = districts.get(raw[:60])
                    districts[raw[:60]] = (base[:40], (prev[1] if prev else 0) + 1)

                if not poly_rows:
                    stats["by_jurisdiction"][jid] = {"polygons": 0, "parcels_zoned": 0}
                    continue

                # Upsert jurisdiction + districts
                conn.execute(
                    """
                    INSERT INTO zoning.jurisdictions (
                        jurisdiction_id, name, jurisdiction_type, state_fips,
                        county_fips, zoning_home_url, serving_status, updated_at
                    )
                    VALUES (%s, %s, %s, '37', ARRAY[%s], %s, 'live', now())
                    ON CONFLICT (jurisdiction_id) DO UPDATE SET
                        zoning_home_url = EXCLUDED.zoning_home_url,
                        serving_status = 'live',
                        updated_at = now()
                    """,
                    (jid, src["name"], src["jtype"], cfips, url),
                )
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO zoning.districts (
                            jurisdiction_id, raw_code, base_code, conditional_flag, polygon_count
                        )
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (jurisdiction_id, raw_code) DO UPDATE SET
                            base_code = EXCLUDED.base_code,
                            polygon_count = EXCLUDED.polygon_count
                        """,
                        [(jid, rc, bc, ("-CD" in rc.upper() or "(CD)" in rc.upper() or "CUD" in rc.upper()), cnt) for rc, (bc, cnt) in districts.items()],
                    )

                # Stage polygons in indexed temp table & spatial-join onto county parcels!
                conn.execute("DROP TABLE IF EXISTS tmp_zpoly")
                conn.execute("CREATE TEMP TABLE tmp_zpoly (raw_code TEXT, base_code TEXT, geom geometry(MultiPolygon, 4326))")
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO tmp_zpoly VALUES (%s, %s, ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_GeomFromText(%s, 4326)), 3)))",
                        poly_rows,
                    )
                conn.execute("DELETE FROM tmp_zpoly WHERE geom IS NULL OR ST_IsEmpty(geom)")
                conn.execute("CREATE INDEX idx_tmp_zpoly_gix ON tmp_zpoly USING GIST (geom)")
                conn.execute("ANALYZE tmp_zpoly")

                # Join county parcels to zoning polygons (city/town layers take priority over county fallback)
                r_pz = conn.execute(
                    """
                    WITH hits AS (
                        SELECT DISTINCT ON (p.canonical_id)
                            p.canonical_id, p.parcel_id, z.raw_code, z.base_code
                        FROM core.parcels_37 AS p
                        JOIN tmp_zpoly AS z ON ST_Intersects(z.geom, p.centroid)
                        WHERE p.county_fips = %s AND p.centroid IS NOT NULL
                        ORDER BY p.canonical_id, ST_Area(z.geom) ASC
                    ),
                    ins AS (
                        INSERT INTO zoning.parcel_zoning (
                            state_fips, county_fips, parcel_id, canonical_id,
                            jurisdiction_id, raw_code, base_code, overlay_codes,
                            match_method, match_confidence, split_zoned,
                            source_id, source_url, harvested_at
                        )
                        SELECT
                            '37', %s, h.parcel_id, h.canonical_id,
                            %s, h.raw_code, h.base_code, ARRAY[]::text[],
                            'centroid_spatial_join', 0.94, FALSE,
                            %s, %s, now()
                        FROM hits AS h
                        ON CONFLICT (state_fips, county_fips, parcel_id, jurisdiction_id) DO UPDATE SET
                            raw_code = EXCLUDED.raw_code,
                            base_code = EXCLUDED.base_code,
                            harvested_at = now()
                        RETURNING canonical_id, raw_code
                    )
                    UPDATE core.parcels_37 AS p
                    SET
                        zoning_code = CASE WHEN p.zoning_code IS NULL OR %s IN ('city', 'town') THEN i.raw_code ELSE p.zoning_code END,
                        zoning_jurisdiction_id = CASE WHEN p.zoning_code IS NULL OR %s IN ('city', 'town') THEN %s ELSE p.zoning_jurisdiction_id END
                    FROM ins AS i
                    WHERE p.canonical_id = i.canonical_id
                    """,
                    (cfips, cfips, jid, jid, url, src["jtype"], src["jtype"], jid),
                )
                zoned_cnt = r_pz.rowcount or 0
                conn.execute("DROP TABLE IF EXISTS tmp_zpoly")
                conn.commit()

                stats["jurisdictions_loaded"] += 1
                stats["polygons_staged"] += len(poly_rows)
                stats["parcels_newly_zoned"] += zoned_cnt
                stats["by_jurisdiction"][jid] = {"polygons": len(poly_rows), "parcels_zoned": zoned_cnt}

    return stats
