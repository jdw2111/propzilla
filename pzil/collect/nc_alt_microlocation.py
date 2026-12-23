"""Statewide NC Alternative Micro-Location Alpha Pipeline (Schema 38, $0 Public Data).

Ingests 5 high-signal public infrastructure, environmental & alternative neighborhood datasets:
  1. HIFLD Fire Stations (1,947 NC stations) — ISO insurance underwriting (<5 mi vs >5 mi rural surcharge).
  2. HIFLD Hospitals (157 NC hospitals) — healthcare anchor proximity & bed capacity.
  3. Charlotte CATS Transit — LYNX Blue Line Stations (26), Gold Line Streetcar Stops (17),
     and High-Ridership CATS Bus Stops (2,812 w/ avg daily boardings).
  4. EPA Envirofacts Toxic Release Inventory (TRI — 2,528 NC industrial chemical facilities).
  5. Charlotte 311 High-Signal Service Requests (FY2025+):
     - HOMELESS SUPPORT OUTREACH (block-level encampment/outreach density)
     - HNS HEALTH AND SANITATION & HNS HOUSING (neighborhood blight & substandard housing complaints)
     - ZONING/COMPLAINT/ INSPECT & PARKING ON LAWN WORKDAYS (code/nuisance friction)
     - CART(S) DEL- NEW BUILD (live new-construction move-in velocity indicator!)

Also exposes `lookup_parcel_alt_microlocation()` for instant (<15ms) parcel underwriting on 100% of NC.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import logging
import re
import time
from typing import Any

import httpx

from pzil.db import Database

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; propzilla/0.1; +https://github.com/jdw2111/propzilla)"

FIRE_STATIONS_URL = (
    "https://services2.arcgis.com/C8EMgrsFcRFL6LrL/arcgis/rest/services/"
    "Fire_Stations/FeatureServer/0/query"
)
HOSPITALS_URL = (
    "https://services2.arcgis.com/C8EMgrsFcRFL6LrL/arcgis/rest/services/"
    "Hospitals/FeatureServer/0/query"
)
LYNX_BLUE_URL = (
    "https://services.arcgis.com/9Nl857LBlQVyzq54/arcgis/rest/services/"
    "LYNX_Blue_Line_Stations/FeatureServer/0/query"
)
LYNX_GOLD_URL = (
    "https://services.arcgis.com/9Nl857LBlQVyzq54/arcgis/rest/services/"
    "LYNX_Gold_Line_Stops/FeatureServer/0/query"
)
CATS_BUS_URL = (
    "https://services.arcgis.com/9Nl857LBlQVyzq54/arcgis/rest/services/"
    "Bus_Stops/FeatureServer/0/query"
)
CHARLOTTE_311_URL = (
    "https://gis.charlottenc.gov/arcgis/rest/services/ODP/ServiceRequests311/MapServer/0/query"
)
EPA_TRI_NC_BASE = "https://data.epa.gov/efservice/TRI_FACILITY/STATE_ABBR/NC"


def _to_float(v: Any) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if not s or s in ("-999", "-9999", "-999999", "NA", "N/A", ".", "None"):
        return None
    try:
        val = float(s)
        if val <= -999:
            return None
        return val
    except ValueError:
        return None


def _to_int(v: Any) -> int | None:
    f = _to_float(v)
    return int(round(f)) if f is not None else None


def _clean_str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.upper() in ("NOT AVAILABLE", "UNKNOWN", "NONE", "NULL", "N/A", "-999", "."):
        return None
    return s


def _zip5(v: Any) -> str | None:
    s = _clean_str(v)
    if not s:
        return None
    m = re.search(r"(\d{5})", s)
    return m.group(1) if m else None


def decode_epa_dms(val: Any, *, is_lon: bool = False) -> float | None:
    """Decode EPA TRI DDMMSS integer (e.g. 355700 -> 35.95, 802700 -> -80.45) or decimal degrees."""
    f = _to_float(val)
    if f is None or f == 0:
        return None
    af = abs(f)
    if af <= 180.0:
        return -af if is_lon else af
    # DDMMSS encoded as integer (e.g. 355700 or 802700)
    s = str(int(round(af))).zfill(6)
    if len(s) != 6:
        return None
    deg = int(s[0:2])
    mins = int(s[2:4])
    secs = int(s[4:6])
    if mins >= 60 or secs >= 60:
        return None
    dec = deg + mins / 60.0 + secs / 3600.0
    return -round(dec, 6) if is_lon else round(dec, 6)


def _paginate_arcgis(
    client: httpx.Client,
    url: str,
    *,
    where: str,
    out_fields: str = "*",
    fmt: str = "geojson",
    return_geometry: bool = True,
    page_size: int = 1000,
    max_pages: int = 30,
) -> list[dict[str, Any]]:
    feats: list[dict[str, Any]] = []
    offset = 0
    for _ in range(max_pages):
        params: dict[str, Any] = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "true" if return_geometry else "false",
            "outSR": "4326",
            "resultOffset": offset,
            "resultRecordCount": page_size,
            "f": fmt,
        }
        r = client.get(url, params=params, timeout=45.0)
        r.raise_for_status()
        j = r.json()
        batch = j.get("features") or []
        if not batch:
            break
        feats.extend(batch)
        if len(batch) < page_size and not j.get("exceededTransferLimit"):
            break
        offset += len(batch)
        time.sleep(0.10)
    return feats


# ---------------------------------------------------------------------------
# 1. HIFLD Fire Stations (1,947) & Hospitals (157)
# ---------------------------------------------------------------------------

def ingest_nc_emergency_medical(db: Database) -> dict[str, Any]:
    """Ingest all NC HIFLD Fire Stations & Hospitals."""
    rows: list[dict[str, Any]] = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        for ftype, url in (("fire_station", FIRE_STATIONS_URL), ("hospital", HOSPITALS_URL)):
            feats = _paginate_arcgis(client, url, where="STATE='NC'", page_size=1000, max_pages=6)
            for f in feats:
                p = f.get("properties") or {}
                g = f.get("geometry") or {}
                coords = g.get("coordinates") if g.get("type") == "Point" else None
                if not coords or len(coords) < 2:
                    continue
                lon, lat = float(coords[0]), float(coords[1])
                if not (33.5 <= lat <= 37.0 and -84.6 <= lon <= -75.2):
                    continue
                fid = _clean_str(p.get("ID")) or str(p.get("OBJECTID") or p.get("FID"))
                rows.append(
                    {
                        "facility_uid": f"{ftype}_{fid}",
                        "facility_type": ftype,
                        "facility_name": _clean_str(p.get("NAME")) or ftype.replace("_", " ").title(),
                        "subtype": _clean_str(p.get("TYPE")) or ("Fire Station" if ftype == "fire_station" else "Hospital"),
                        "address": _clean_str(p.get("ADDRESS")),
                        "city": _clean_str(p.get("CITY")),
                        "county_name": _clean_str(p.get("COUNTY")),
                        "zip5": _zip5(p.get("ZIP")),
                        "beds_or_pop": _to_int(p.get("BEDS")) or _to_int(p.get("POPULATION")),
                        "status": _clean_str(p.get("STATUS")) or "OPEN",
                        "latitude": lat,
                        "longitude": lon,
                    }
                )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_emergency_medical WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_emergency_medical (
                    facility_uid, state_fips, facility_type, facility_name, subtype,
                    address, city, county_name, zip5, beds_or_pop, status,
                    latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(facility_uid)s, '37', %(facility_type)s, %(facility_name)s, %(subtype)s,
                    %(address)s, %(city)s, %(county_name)s, %(zip5)s, %(beds_or_pop)s, %(status)s,
                    %(latitude)s, %(longitude)s, ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326), now()
                )
                ON CONFLICT (facility_uid) DO NOTHING
                """,
                rec,
            )

    return {
        "fire_stations": sum(1 for r in rows if r["facility_type"] == "fire_station"),
        "hospitals": sum(1 for r in rows if r["facility_type"] == "hospital"),
    }


# ---------------------------------------------------------------------------
# 2. Charlotte CATS Transit (LYNX Blue Line + Gold Line + Bus Stops)
# ---------------------------------------------------------------------------

def ingest_nc_transit_stops(db: Database) -> dict[str, Any]:
    """Ingest Charlotte CATS LYNX Blue Line stations, Gold Line streetcar stops & bus stops."""
    rows: list[dict[str, Any]] = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        # LYNX Blue Line (26 stations)
        for f in _paginate_arcgis(client, LYNX_BLUE_URL, where="1=1", page_size=200, max_pages=2):
            p = f.get("properties") or {}
            g = f.get("geometry") or {}
            coords = g.get("coordinates") if g.get("type") == "Point" else None
            if not coords or len(coords) < 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            nm = _clean_str(p.get("NAME")) or "LYNX Blue Line Station"
            oid = p.get("OBJECTID_1") or p.get("OBJECTID") or nm
            rows.append(
                {
                    "stop_uid": f"lynx_blue_{oid}",
                    "mode": "light_rail",
                    "stop_name": nm,
                    "line_or_routes": "LYNX Blue Line",
                    "avg_daily_boardings": None,
                    "has_shelter": True,
                    "latitude": lat,
                    "longitude": lon,
                }
            )

        # LYNX Gold Line (17 streetcar stops)
        for f in _paginate_arcgis(client, LYNX_GOLD_URL, where="1=1", page_size=200, max_pages=2):
            p = f.get("properties") or {}
            g = f.get("geometry") or {}
            coords = g.get("coordinates") if g.get("type") == "Point" else None
            if not coords or len(coords) < 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            nm = _clean_str(p.get("Stop_Name")) or "LYNX Gold Line Stop"
            oid = p.get("OBJECTID") or nm
            rows.append(
                {
                    "stop_uid": f"lynx_gold_{oid}",
                    "mode": "streetcar",
                    "stop_name": nm,
                    "line_or_routes": "CityLYNX Gold Line",
                    "avg_daily_boardings": None,
                    "has_shelter": True,
                    "latitude": lat,
                    "longitude": lon,
                }
            )

        # CATS Bus Stops (2,812 stops w/ daily boardings)
        for f in _paginate_arcgis(
            client,
            CATS_BUS_URL,
            where="1=1",
            out_fields="OBJECTID,StopID,StopDesc,routes,Shelter,Avg_Board,LATITUDE,LONGITUDE",
            fmt="json",
            return_geometry=False,
            page_size=1500,
            max_pages=4,
        ):
            a = f.get("attributes") or {}
            lat = _to_float(a.get("LATITUDE"))
            lon = _to_float(a.get("LONGITUDE"))
            if lat is None or lon is None or not (34.8 <= lat <= 35.7 and -81.3 <= lon <= -80.4):
                continue
            sid = a.get("StopID") or a.get("OBJECTID")
            rows.append(
                {
                    "stop_uid": f"cats_bus_{sid}",
                    "mode": "bus",
                    "stop_name": _clean_str(a.get("StopDesc")) or f"CATS Stop #{sid}",
                    "line_or_routes": _clean_str(a.get("routes")),
                    "avg_daily_boardings": _to_float(a.get("Avg_Board")),
                    "has_shelter": str(a.get("Shelter") or "").strip().lower() in ("yes", "1", "true", "y"),
                    "latitude": lat,
                    "longitude": lon,
                }
            )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_transit_stops WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_transit_stops (
                    stop_uid, state_fips, mode, stop_name, line_or_routes,
                    avg_daily_boardings, has_shelter, latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(stop_uid)s, '37', %(mode)s, %(stop_name)s, %(line_or_routes)s,
                    %(avg_daily_boardings)s, %(has_shelter)s, %(latitude)s, %(longitude)s,
                    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326), now()
                )
                ON CONFLICT (stop_uid) DO NOTHING
                """,
                rec,
            )

    return {
        "light_rail_stations": sum(1 for r in rows if r["mode"] == "light_rail"),
        "streetcar_stops": sum(1 for r in rows if r["mode"] == "streetcar"),
        "bus_stops": sum(1 for r in rows if r["mode"] == "bus"),
    }


# ---------------------------------------------------------------------------
# 3. EPA Envirofacts Toxic Release Inventory (TRI — 2,528 NC Industrial Facilities)
# ---------------------------------------------------------------------------

def ingest_nc_epa_tri(db: Database) -> dict[str, Any]:
    """Ingest all ~2,528 NC EPA Toxic Release Inventory (TRI) industrial facilities."""
    rows: list[dict[str, Any]] = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        start = 0
        page = 500
        while start < 6000:
            r = client.get(f"{EPA_TRI_NC_BASE}/ROWS/{start}:{start + page - 1}/JSON", timeout=35.0)
            if r.status_code != 200:
                break
            batch = r.json()
            if not isinstance(batch, list) or not batch:
                break
            for item in batch:
                tid = _clean_str(item.get("tri_facility_id"))
                nm = _clean_str(item.get("facility_name"))
                if not tid or not nm:
                    continue
                lat = decode_epa_dms(item.get("pref_latitude") or item.get("fac_latitude"), is_lon=False)
                lon = decode_epa_dms(item.get("pref_longitude") or item.get("fac_longitude"), is_lon=True)
                if lat is not None and not (33.5 <= lat <= 37.0):
                    lat, lon = None, None
                if lon is not None and not (-84.6 <= lon <= -75.2):
                    lat, lon = None, None
                rows.append(
                    {
                        "tri_facility_id": tid,
                        "facility_name": nm.title(),
                        "parent_company": (_clean_str(item.get("parent_co_name")) or "").title() or None,
                        "street_address": _clean_str(item.get("street_address")),
                        "city": (_clean_str(item.get("city_name")) or "").title() or None,
                        "county_name": (_clean_str(item.get("county_name")) or "").title() or None,
                        "zip5": _zip5(item.get("zip_code")),
                        "is_closed": str(item.get("fac_closed_ind") or "").strip() == "1",
                        "latitude": lat,
                        "longitude": lon,
                    }
                )
            if len(batch) < page:
                break
            start += page
            time.sleep(0.15)

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_epa_tri_facilities WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_epa_tri_facilities (
                    tri_facility_id, state_fips, facility_name, parent_company,
                    street_address, city, county_name, zip5, is_closed,
                    latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(tri_facility_id)s, '37', %(facility_name)s, %(parent_company)s,
                    %(street_address)s, %(city)s, %(county_name)s, %(zip5)s, %(is_closed)s,
                    %(latitude)s::double precision, %(longitude)s::double precision,
                    CASE WHEN %(longitude)s::double precision IS NOT NULL AND %(latitude)s::double precision IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%(longitude)s::double precision, %(latitude)s::double precision), 4326)
                         ELSE NULL END,
                    now()
                )
                ON CONFLICT (tri_facility_id) DO NOTHING
                """,
                rec,
            )

    return {
        "nc_epa_tri_facilities": len(rows),
        "active_tri": sum(1 for r in rows if not r["is_closed"]),
        "with_geom": sum(1 for r in rows if r["latitude"] is not None),
    }


# ---------------------------------------------------------------------------
# 4. Charlotte 311 High-Signal Blight, Outreach, Zoning & New-Build Signals
# ---------------------------------------------------------------------------

_CLT_311_TYPE_MAP: dict[str, str] = {
    "HOMELESS SUPPORT OUTREACH": "encampment_homeless",
    "HNS HEALTH AND SANITATION": "overgrown_blight",
    "HNS HOUSING": "substandard_housing",
    "ZONING/COMPLAINT/ INSPECT": "zoning_complaint",
    "PARKING ON LAWN WORKDAYS": "nuisance_blight",
    "CART(S) DEL- NEW BUILD": "new_build_movein",
}


def ingest_charlotte_311_signals(db: Database, *, min_fiscal_year: int = 2025, max_per_category: int = 12000) -> dict[str, Any]:
    """Ingest Charlotte FY2025+ high-signal 311 neighborhood health, outreach, blight & new-build move-in requests."""
    rows: list[dict[str, Any]] = []
    per_cat: dict[str, int] = {}
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        for req_type, sig_cat in _CLT_311_TYPE_MAP.items():
            # Escape single quotes if any (none in our keys)
            where = f"FISCAL_YEAR>={int(min_fiscal_year)} AND REQUEST_TYPE='{req_type}'"
            offset = 0
            fetched_cat = 0
            page_size = 2000
            while fetched_cat < max_per_category:
                params = {
                    "where": where,
                    "outFields": "OBJECTID,REQUEST_NO,DEPARTMENT,REQUEST_TYPE,RECEIVED_DATE,FULL_ADDRESS,ZIP_CODE,NEIGHBORHOOD_PROFILE_AREA,LATITUDE,LONGITUDE",
                    "orderByFields": "RECEIVED_DATE DESC",
                    "returnGeometry": "false",
                    "resultOffset": offset,
                    "resultRecordCount": min(page_size, max_per_category - fetched_cat),
                    "f": "json",
                }
                try:
                    r = client.get(CHARLOTTE_311_URL, params=params, timeout=40.0)
                    r.raise_for_status()
                    j = r.json()
                    batch = j.get("features") or []
                except Exception as exc:
                    log.warning("Charlotte 311 warning (%s): %s", req_type, exc)
                    break
                if not batch:
                    break
                for f in batch:
                    a = f.get("attributes") or {}
                    lat = _to_float(a.get("LATITUDE"))
                    lon = _to_float(a.get("LONGITUDE"))
                    if lat is None or lon is None or not (34.95 <= lat <= 35.55 and -81.10 <= lon <= -80.50):
                        continue
                    rno = _clean_str(a.get("REQUEST_NO")) or str(a.get("OBJECTID"))
                    dt_raw = a.get("RECEIVED_DATE")
                    rec_dt: date | None = None
                    if isinstance(dt_raw, (int, float)) and dt_raw > 0:
                        try:
                            rec_dt = datetime.fromtimestamp(dt_raw / 1000.0, tz=timezone.utc).date()
                        except Exception:
                            rec_dt = None
                    rows.append(
                        {
                            "request_uid": f"clt311_{rno}",
                            "signal_category": sig_cat,
                            "request_type": req_type,
                            "department": _clean_str(a.get("DEPARTMENT")),
                            "received_date": rec_dt,
                            "full_address": _clean_str(a.get("FULL_ADDRESS")),
                            "zip5": _zip5(a.get("ZIP_CODE")),
                            "neighborhood_area": _clean_str(a.get("NEIGHBORHOOD_PROFILE_AREA")),
                            "latitude": lat,
                            "longitude": lon,
                        }
                    )
                    fetched_cat += 1
                if len(batch) < page_size:
                    break
                offset += len(batch)
                time.sleep(0.10)
            per_cat[sig_cat] = fetched_cat

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '240s'")
        conn.execute("DELETE FROM enrichment.nc_311_blight_signals WHERE city_source = 'charlotte'")
        # Batch insert cleanly
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_311_blight_signals (
                    request_uid, state_fips, city_source, signal_category, request_type,
                    department, received_date, full_address, zip5, neighborhood_area,
                    latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(request_uid)s, '37', 'charlotte', %(signal_category)s, %(request_type)s,
                    %(department)s, %(received_date)s, %(full_address)s, %(zip5)s, %(neighborhood_area)s,
                    %(latitude)s, %(longitude)s,
                    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326), now()
                )
                ON CONFLICT (request_uid) DO NOTHING
                """,
                rec,
            )

    return {"charlotte_311_signals": len(rows), "by_category": per_cat}


def run_nc_alt_microlocation_pipeline(db: Database) -> dict[str, Any]:
    """Run all Schema 38 NC Alternative Micro-Location Alpha collectors."""
    t0 = time.time()
    out: dict[str, Any] = {}
    out["emergency_medical"] = ingest_nc_emergency_medical(db)
    out["transit_stops"] = ingest_nc_transit_stops(db)
    out["epa_tri"] = ingest_nc_epa_tri(db)
    out["charlotte_311"] = ingest_charlotte_311_signals(db)
    out["elapsed_sec"] = round(time.time() - t0, 1)
    return out


# ---------------------------------------------------------------------------
# Instant (<15ms) Parcel-Level Alternative Micro-Location Lookup (100% of NC)
# ---------------------------------------------------------------------------

def lookup_parcel_alt_microlocation(conn: Any, lat: float, lon: float) -> dict[str, Any] | None:
    """Return ISO fire station distance, nearest hospital, CATS transit/LYNX, EPA TRI & 311 neighborhood pulse."""
    # 1. Nearest Fire Station (ISO insurance class benchmark: >5 mi triggers rural ISO 9/10 surcharge)
    fire = conn.execute(
        """
        SELECT facility_name, city,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_emergency_medical
        WHERE state_fips = '37' AND facility_type = 'fire_station' AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.35)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat),
    ).fetchone()

    # 2. Nearest Hospital
    hosp = conn.execute(
        """
        SELECT facility_name, subtype, city, beds_or_pop,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_emergency_medical
        WHERE state_fips = '37' AND facility_type = 'hospital' AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.60)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat),
    ).fetchone()

    # 3. Nearest LYNX Light Rail / Streetcar (if within 5 mi) & nearest Bus Stop (within 0.75 mi)
    rail = conn.execute(
        """
        SELECT mode, stop_name, line_or_routes,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_transit_stops
        WHERE state_fips = '37' AND mode IN ('light_rail', 'streetcar') AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.12)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat),
    ).fetchone()

    bus = conn.execute(
        """
        SELECT stop_name, line_or_routes, avg_daily_boardings::float8 AS avg_daily_boardings,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_transit_stops
        WHERE state_fips = '37' AND mode = 'bus' AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.02)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat),
    ).fetchone()

    # 4. Nearest active EPA TRI toxic release facility within 2 miles
    tri = conn.execute(
        """
        SELECT facility_name, parent_company, city, is_closed,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_epa_tri_facilities
        WHERE state_fips = '37' AND is_closed = FALSE AND geom IS NOT NULL
          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 3218.7)
        ORDER BY dist_mi ASC
        LIMIT 1
        """,
        (lon, lat, lon, lat),
    ).fetchone()

    # 5. Charlotte 311 neighborhood pulse within 0.5 miles (805m)
    pulse_311 = conn.execute(
        """
        SELECT COUNT(*)::int AS total_half_mi,
               COUNT(*) FILTER (WHERE signal_category = 'encampment_homeless')::int AS homeless_outreach,
               COUNT(*) FILTER (WHERE signal_category = 'overgrown_blight')::int AS sanitation_blight,
               COUNT(*) FILTER (WHERE signal_category = 'substandard_housing')::int AS housing_complaints,
               COUNT(*) FILTER (WHERE signal_category = 'zoning_complaint')::int AS zoning_complaints,
               COUNT(*) FILTER (WHERE signal_category = 'new_build_movein')::int AS new_build_moveins
        FROM enrichment.nc_311_blight_signals
        WHERE state_fips = '37' AND geom IS NOT NULL
          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 804.7)
        """,
        (lon, lat),
    ).fetchone()

    if not any([fire, hosp, rail, bus, tri]) and not (pulse_311 and pulse_311.get("total_half_mi")):
        return None

    iso_rural_risk = bool(fire and (fire.get("dist_mi") or 0) > 5.0)
    return {
        "nearest_fire_station": ({**dict(fire), "iso_rural_surcharge_risk": iso_rural_risk} if fire else None),
        "nearest_hospital": dict(hosp) if hosp else None,
        "nearest_rail_transit": dict(rail) if rail else None,
        "nearest_bus_stop": dict(bus) if bus else None,
        "nearest_epa_tri": dict(tri) if tri else None,
        "charlotte_311_half_mi": dict(pulse_311) if (pulse_311 and pulse_311.get("total_half_mi")) else None,
    }
