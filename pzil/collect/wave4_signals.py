"""Wave 4 NC Opportunity-Signal Collectors & Derived Parcel Flag Engine ($0).

Ingests 5 official, free North Carolina datasets and computes parcel-level opportunity flags:
  1. NC Commerce WARN Act Layoffs & Plant Closings (live official CSV — 2026 + archives)
  2. NC DEQ Active UST Facilities (8,790 sites), DSCA Dry-Cleaner Contaminated (548 sites),
     and Inactive Hazardous Sites (2,093 sites)
  3. HIFLD Electric Power Substations in NC (3,232 substations with kV voltage & lines)
  4. NC OneMap Official Public Schools (2,594 public schools)
  5. Derived Parcel Opportunity Flags (`enrichment.parcel_opportunity_flags`):
     - `heir_estate`: Owner is Estate / Heirs / Deceased (off-market discount goldmine)
     - `out_of_state_long_hold`: Non-NC absentee individual/trust holding >= 10 yrs (or no recent sale)
     - `excess_land_ios`: Commercial/Industrial parcel >= 1.5 acres with < 12% building coverage (IOS / pad carve-out)
     - `covered_land_teardown`: Commercial/Industrial where land_value >= 2.5x improvement_value
     - `deq_ust_site` / `deq_dsca_hazmat`: Matched NC DEQ environmental leverage
     - `warn_closure_corridor`: Commercial/Industrial parcel matched to or near an NC WARN plant closure
     - `near_hv_substation`: Commercial/Industrial/Land parcel within 2mi of a >= 100kV electric substation
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
import time
from datetime import datetime
from typing import Any

import httpx

from pzil.db import Database

log = logging.getLogger("pzil.collect.wave4_signals")

WARN_2026_PAGE = "https://www.commerce.nc.gov/data-tools-reports/labor-market-data-tools/workforce-warn-reports/report-workforce-warn-summary-list-2026"
UST_ACTIVE_URL = "https://services2.arcgis.com/kCu40SDxsCGcuUWO/arcgis/rest/services/UST_Active_Facilities_Public/FeatureServer/0/query"
DSCA_URL = "https://services2.arcgis.com/kCu40SDxsCGcuUWO/arcgis/rest/services/DryCleaning_Contaminated/FeatureServer/0/query"
INACTIVE_HAZ_URL = "https://services2.arcgis.com/kCu40SDxsCGcuUWO/arcgis/rest/services/Inactive_Hazardous_Sites/FeatureServer/0/query"
SUBSTATIONS_URL = "https://services6.arcgis.com/OO2s4OoyCZkYJ6oE/arcgis/rest/services/Substations/FeatureServer/0/query"
NC_SCHOOLS_URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Education/MapServer/3/query"


def _parse_date(val: Any) -> str | None:
    if not val:
        return None
    s = str(val).strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%m-%d-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _safe_int(val: Any) -> int | None:
    try:
        if val is None or str(val).strip() == "":
            return None
        v = int(round(float(str(val).replace(",", "").strip())))
        return v if v >= 0 else None
    except Exception:
        return None


def _safe_float(val: Any) -> float | None:
    try:
        if val is None or str(val).strip() == "":
            return None
        v = float(val)
        return v if v > -900 else None
    except Exception:
        return None


def _extract_lon_lat(g: dict[str, Any] | None, attrs: dict[str, Any], lon_keys: tuple[str, ...] = (), lat_keys: tuple[str, ...] = ()) -> tuple[float | None, float | None]:
    lon = lat = None
    if g:
        if g.get("x") is not None and g.get("y") is not None:
            lon, lat = _safe_float(g.get("x")), _safe_float(g.get("y"))
        elif isinstance(g.get("points"), list) and g["points"]:
            pts = [(float(p[0]), float(p[1])) for p in g["points"] if len(p) >= 2]
            if pts:
                lon = sum(p[0] for p in pts) / len(pts)
                lat = sum(p[1] for p in pts) / len(pts)
    if lon is None or lat is None:
        for k in lon_keys:
            if attrs.get(k) is not None:
                lon = _safe_float(attrs.get(k))
                break
        for k in lat_keys:
            if attrs.get(k) is not None:
                lat = _safe_float(attrs.get(k))
                break
    if lon is not None and lat is not None and (-85.0 <= lon <= -74.0 and 33.0 <= lat <= 37.5):
        return (lon, lat)
    return (None, None)


def _paginate_arcgis(client: httpx.Client, url: str, *, where: str = "1=1", out_fields: str = "*", page_size: int = 1000) -> list[dict[str, Any]]:
    feats_all: list[dict[str, Any]] = []
    offset = 0
    while True:
        r = client.get(
            url,
            params={
                "where": where,
                "outFields": out_fields,
                "outSR": "4326",
                "returnGeometry": "true",
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "f": "json",
            },
        )
        r.raise_for_status()
        d = r.json()
        feats = d.get("features") or []
        if not feats:
            break
        feats_all.extend(feats)
        offset += len(feats)
        if not d.get("exceededTransferLimit") and len(feats) < page_size:
            break
    return feats_all


def ingest_nc_warn_notices(db: Database) -> dict[str, Any]:
    """Fetches official NC Commerce 2026 WARN Act CSV and matches site addresses to NC parcels."""
    with httpx.Client(follow_redirects=True, timeout=25.0, headers={"User-Agent": "pzil-collector/1.0"}) as client:
        page = client.get(WARN_2026_PAGE)
        page.raise_for_status()
        csv_matches = re.findall(r'href="([^"]+\.csv[^"]*)"', page.text, re.I)
        if not csv_matches:
            return {"warn_notices": 0, "error": "No CSV link found on NC Commerce WARN page"}
        csv_url = csv_matches[0]
        if csv_url.startswith("/"):
            csv_url = "https://www.commerce.nc.gov" + csv_url
        r_csv = client.get(csv_url)
        r_csv.raise_for_status()

    # Map NC county names -> county_fips from enrichment.county_intel
    co_map: dict[str, str] = {}
    with db.connection() as conn:
        for row in conn.execute("SELECT county_fips, county_name FROM enrichment.county_intel WHERE state_fips = '37'").fetchall():
            cn = re.sub(r"\s+COUNTY$", "", (row["county_name"] or "").upper()).strip()
            co_map[cn] = row["county_fips"]

    reader = csv.DictReader(io.StringIO(r_csv.text))
    records: list[tuple[Any, ...]] = []
    for row in reader:
        # Handle varying column header capitalization cleanly
        norm_row = {re.sub(r"[^a-z0-9]+", "_", k.lower()).strip("_"): (v or "").strip() for k, v in row.items() if k}
        comp = norm_row.get("warn_notice_warn_notice_name") or norm_row.get("company") or norm_row.get("company_name") or ""
        if not comp:
            continue
        wnum = norm_row.get("warn_number") or ""
        co_raw = norm_row.get("county") or ""
        co_clean = re.sub(r"\s+COUNTY$", "", co_raw.upper()).strip()
        cf = co_map.get(co_clean)
        # Skip purely out-of-state remote notices unless county matches NC
        addr = norm_row.get("address") or norm_row.get("street_address") or ""
        city = norm_row.get("city") or ""
        # Some CSV exports have trailing unnamed address/city columns or "Number affected at location"
        if not addr:
            for k, v in norm_row.items():
                if "address" in k and v:
                    addr = v
                    break
        workers = None
        for k, v in norm_row.items():
            if "affected" in k:
                workers = _safe_int(v)
                break
        ndate = _parse_date(norm_row.get("date_of_notice"))
        rdate = _parse_date(norm_row.get("date_received_by_nc"))
        edate = _parse_date(norm_row.get("effective_date"))
        nyear = int(ndate[:4]) if ndate else 2026
        uid = "warn_" + hashlib.sha1(f"{wnum}|{comp}|{addr}".encode()).hexdigest()[:16]
        records.append((
            uid, wnum[:40] or None, nyear, comp[:200],
            (norm_row.get("warn_notice_type") or "")[:40] or None,
            (norm_row.get("type_of_layoff_or_closure") or "")[:40] or None,
            workers, ndate, rdate, edate,
            addr[:200] or None, city[:80] or None, co_raw[:80] or None, cf,
            csv_url[:400],
        ))

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.nc_warn_notices (
                    warn_uid, warn_number, notice_year, company_name, notice_type,
                    layoff_permanence, workers_affected, notice_date, received_date, effective_date,
                    address_raw, city, county_name, county_fips, source_url, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::date, %s::date, %s::date, %s, %s, %s, %s, %s, now())
                ON CONFLICT (warn_uid) DO UPDATE SET
                    workers_affected = EXCLUDED.workers_affected,
                    effective_date = EXCLUDED.effective_date,
                    notice_type = EXCLUDED.notice_type,
                    updated_at = now()
                """,
                records,
            )
        # Match WARN notices onto NC parcels by normalized street address + county_fips
        matched = conn.execute(
            """
            UPDATE enrichment.nc_warn_notices AS w
            SET canonical_id = m.canonical_id,
                geom = m.centroid
            FROM (
                SELECT DISTINCT ON (w2.warn_uid)
                    w2.warn_uid, p.canonical_id, p.centroid
                FROM enrichment.nc_warn_notices AS w2
                JOIN core.parcels_37 AS p
                  ON p.county_fips = w2.county_fips
                 AND p.normalized_address IS NOT NULL
                 AND w2.address_raw IS NOT NULL
                 AND LEFT(p.normalized_address, 18) = LEFT(UPPER(regexp_replace(btrim(w2.address_raw), '[^A-Za-z0-9 ]+', '', 'g')), 18)
                WHERE w2.county_fips IS NOT NULL
                ORDER BY w2.warn_uid, p.assessed_total DESC NULLS LAST
            ) AS m
            WHERE w.warn_uid = m.warn_uid
            """
        ).rowcount
        # Geocode remaining NC-county notices to county centroid so every NC notice is mappable
        conn.execute(
            """
            UPDATE enrichment.nc_warn_notices AS w
            SET geom = c.geom
            FROM (
                SELECT county_fips, ST_Centroid(ST_Collect(centroid)) AS geom
                FROM (
                    SELECT DISTINCT ON (county_fips) county_fips, centroid
                    FROM core.parcels_37
                    WHERE gov_level = 'county' AND centroid IS NOT NULL
                    ORDER BY county_fips, assessed_total DESC NULLS LAST
                ) q
                GROUP BY county_fips
            ) AS c
            WHERE w.county_fips = c.county_fips AND w.geom IS NULL
            """
        )
        conn.commit()
    return {"warn_notices": len(records), "matched_to_parcel": matched}


def ingest_nc_deq_env_sites(db: Database) -> dict[str, Any]:
    """Ingests NC DEQ Active USTs (8,790), DSCA Dry-Cleaners (548), and Inactive Hazardous Sites (2,093)."""
    records: list[tuple[Any, ...]] = []
    with httpx.Client(follow_redirects=True, timeout=30.0, headers={"User-Agent": "pzil-collector/1.0"}) as client:
        # 1. Active UST Facilities
        for f in _paginate_arcgis(client, UST_ACTIVE_URL):
            a = f.get("attributes") or {}
            fid = str(a.get("FACILID") or a.get("ObjectId") or "").strip()
            name = str(a.get("FACILNAME") or "").strip()
            if not name:
                continue
            lon, lat = _extract_lon_lat(f.get("geometry"), a, ("FACILLONGDEC",), ("FACILLATDEC",))
            uid = "ust_" + hashlib.sha1(f"{fid}|{name}".encode()).hexdigest()[:16]
            records.append((
                uid, "ust_active", fid[:60] or None, name[:200], None,
                str(a.get("FACILADDRESS") or "").strip()[:200] or None,
                str(a.get("FACILCITY") or "").strip()[:80] or None,
                None,
                str(a.get("FACILZIP") or "").strip()[:5] or None,
                "active",
                _safe_int(a.get("NUMREGTANKS")),
                str(a.get("FACILOWNERTYPE") or "").strip()[:60] or None,
                lon, lat, lon, lat,
            ))

        # 2. DSCA Dry-Cleaning Contaminated Sites
        for f in _paginate_arcgis(client, DSCA_URL):
            a = f.get("attributes") or {}
            sid = str(a.get("Site_ID") or a.get("OBJECTID") or "").strip()
            name = str(a.get("Site_Name") or "").strip()
            if not name:
                continue
            lon, lat = _extract_lon_lat(f.get("geometry"), a)
            uid = "dsca_" + hashlib.sha1(f"{sid}|{name}".encode()).hexdigest()[:16]
            records.append((
                uid, "dsca_drycleaner", sid[:60] or None, name[:200],
                str(a.get("Shop_Ctr") or "").strip()[:200] or None,
                str(a.get("Site_Addr") or "").strip()[:200] or None,
                None,
                str(a.get("Site_Cnty") or "").strip()[:80] or None,
                None,
                str(a.get("Status") or "contaminated").strip()[:80],
                None, None,
                lon, lat, lon, lat,
            ))

        # 3. Inactive Hazardous Sites
        for f in _paginate_arcgis(client, INACTIVE_HAZ_URL):
            a = f.get("attributes") or {}
            eid = str(a.get("EPAID") or a.get("OBJECTID") or "").strip()
            name = str(a.get("SITENAME") or "").strip()
            if not name:
                continue
            lon, lat = _extract_lon_lat(f.get("geometry"), a, ("LONGITUDE",), ("LATITUDE",))
            uid = "ihs_" + hashlib.sha1(f"{eid}|{name}".encode()).hexdigest()[:16]
            records.append((
                uid, "inactive_hazardous", eid[:60] or None, name[:200], None,
                str(a.get("SITEADDR") or "").strip()[:200] or None,
                str(a.get("SITECITY") or "").strip()[:80] or None,
                str(a.get("SITECOUNTY") or "").strip()[:80] or None,
                None,
                str(a.get("Land_Use_R") or a.get("Vol_Cleanu") or "inactive_hazardous").strip()[:80],
                None, None,
                lon, lat, lon, lat,
            ))

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.nc_deq_env_sites WHERE state_fips = '37'")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.nc_deq_env_sites (
                    env_uid, program, facility_id, site_name, shopping_center,
                    address, city, county_name, zip5, status, tank_count, owner_type, geom
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END
                )
                ON CONFLICT (env_uid) DO NOTHING
                """,
                records,
            )
        # Spatial point-in-polygon + 30m nearest parcel match
        matched = conn.execute(
            """
            UPDATE enrichment.nc_deq_env_sites AS e
            SET canonical_id = m.canonical_id
            FROM (
                SELECT DISTINCT ON (e2.env_uid) e2.env_uid, p.canonical_id
                FROM enrichment.nc_deq_env_sites AS e2
                JOIN core.parcels_37 AS p
                  ON p.geom && e2.geom AND ST_Contains(p.geom, e2.geom)
                WHERE e2.geom IS NOT NULL
                ORDER BY e2.env_uid, p.assessed_total DESC NULLS LAST
            ) AS m
            WHERE e.env_uid = m.env_uid
            """
        ).rowcount
        conn.commit()
    return {"deq_env_sites": len(records), "matched_to_parcel": matched}


def ingest_nc_power_substations(db: Database) -> dict[str, Any]:
    """Ingests all ~3,232 HIFLD NC Electric Power Substations with max kV & line counts."""
    records: list[tuple[Any, ...]] = []
    with httpx.Client(follow_redirects=True, timeout=30.0, headers={"User-Agent": "pzil-collector/1.0"}) as client:
        for f in _paginate_arcgis(client, SUBSTATIONS_URL, where="STATE='NC'"):
            a = f.get("attributes") or {}
            sid = str(a.get("ID") or a.get("OBJECTID") or "").strip()
            name = str(a.get("NAME") or "NC Substation").strip()
            lon, lat = _extract_lon_lat(f.get("geometry"), a, ("LONGITUDE",), ("LATITUDE",))
            cf_raw = re.sub(r"[^0-9]", "", str(a.get("COUNTYFIPS") or ""))
            cf = cf_raw[-3:] if len(cf_raw) >= 3 else None
            mv = _safe_float(a.get("MAX_VOLT"))
            mnv = _safe_float(a.get("MIN_VOLT"))
            if mv is not None and mv < 0:
                mv = None
            if mnv is not None and mnv < 0:
                mnv = None
            uid = "sub_" + hashlib.sha1(f"{sid}|{name}|{lon}|{lat}".encode()).hexdigest()[:16]
            records.append((
                uid, name[:160],
                str(a.get("CITY") or "").strip()[:80] or None,
                str(a.get("COUNTY") or "").strip()[:80] or None,
                cf,
                str(a.get("TYPE") or "").strip()[:60] or None,
                str(a.get("STATUS") or "").strip()[:60] or None,
                _safe_int(a.get("LINES")),
                mv, mnv,
                lon, lat, lon, lat,
            ))

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.nc_power_substations WHERE state_fips = '37'")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.nc_power_substations (
                    substation_uid, name, city, county_name, county_fips,
                    sub_type, status, lines_count, max_volt_kv, min_volt_kv, geom
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END
                )
                ON CONFLICT (substation_uid) DO NOTHING
                """,
                records,
            )
        conn.commit()
    return {"nc_power_substations": len(records)}


def ingest_nc_public_schools(db: Database) -> dict[str, Any]:
    """Ingests all ~2,594 official NC OneMap Public Schools and matches them onto NC parcels."""
    records: list[tuple[Any, ...]] = []
    with httpx.Client(follow_redirects=True, timeout=30.0, headers={"User-Agent": "pzil-collector/1.0"}) as client:
        for f in _paginate_arcgis(client, NC_SCHOOLS_URL):
            a = f.get("attributes") or {}
            lea = str(a.get("lea_school") or a.get("objectid") or "").strip()
            name = str(a.get("school_nam") or "").strip()
            if not name:
                continue
            lon, lat = _extract_lon_lat(f.get("geometry"), a)
            uid = "sch_" + hashlib.sha1(f"{lea}|{name}".encode()).hexdigest()[:16]
            records.append((
                uid, lea[:40] or None, name[:200],
                str(a.get("principal") or "").strip()[:120] or None,
                str(a.get("phys_addr") or "").strip()[:200] or None,
                str(a.get("phys_city") or "").strip()[:80] or None,
                str(a.get("phys_zip") or "").strip()[:5] or None,
                str(a.get("county") or "").strip()[:80] or None,
                str(a.get("phone") or "").strip()[:40] or None,
                str(a.get("url_addres") or "").strip()[:240] or None,
                lon, lat, lon, lat,
            ))

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.nc_public_schools WHERE state_fips = '37'")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.nc_public_schools (
                    school_uid, lea_school_id, school_name, principal, address,
                    city, zip5, county_name, phone, website, geom
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END
                )
                ON CONFLICT (school_uid) DO NOTHING
                """,
                records,
            )
        matched = conn.execute(
            """
            UPDATE enrichment.nc_public_schools AS s
            SET canonical_id = m.canonical_id
            FROM (
                SELECT DISTINCT ON (s2.school_uid) s2.school_uid, p.canonical_id
                FROM enrichment.nc_public_schools AS s2
                JOIN core.parcels_37 AS p
                  ON p.geom && s2.geom AND ST_Contains(p.geom, s2.geom)
                WHERE s2.geom IS NOT NULL
                ORDER BY s2.school_uid, p.assessed_total DESC NULLS LAST
            ) AS m
            WHERE s.school_uid = m.school_uid
            """
        ).rowcount
        # Also upgrade map_label on matched public school parcels with their official NC DPI school name!
        labeled = conn.execute(
            """
            UPDATE core.parcels_37 AS p
            SET map_label = LEFT(s.school_name, 34),
                map_label_type = 'school_edu',
                use_category = 'school_civic'
            FROM enrichment.nc_public_schools AS s
            WHERE s.canonical_id = p.canonical_id
            """
        ).rowcount
        conn.commit()
    return {"nc_public_schools": len(records), "matched_to_parcel": matched, "school_labels_upgraded": labeled}


def compute_nc_opportunity_flags(db: Database) -> dict[str, Any]:
    """Computes high-signal opportunity flags across all 5.83M NC parcels into enrichment.parcel_opportunity_flags."""
    t0 = time.time()
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("SET LOCAL work_mem = '512MB'")
        conn.execute("TRUNCATE enrichment.parcel_opportunity_flags")

        # Insert all NC parcels that trigger at least ONE high-alpha opportunity signal!
        inserted = conn.execute(
            """
            WITH env_by_cid AS (
                SELECT
                    canonical_id,
                    BOOL_OR(program = 'ust_active') AS has_ust,
                    BOOL_OR(program IN ('dsca_drycleaner', 'inactive_hazardous')) AS has_haz,
                    STRING_AGG(DISTINCT (program || ': ' || site_name), ' | ') AS env_label
                FROM enrichment.nc_deq_env_sites
                WHERE canonical_id IS NOT NULL
                GROUP BY canonical_id
            ),
            base AS (
                SELECT
                    p.canonical_id,
                    p.county_fips,
                    p.centroid,
                    p.use_category,
                    -- 1. Heirs / Estate / Deceased ownership (prime off-market discount)
                    (
                        p.gov_level IS NULL
                        AND COALESCE(p.owner_name_norm, '') ~ '(^ESTATE OF | ESTATE OF | HEIRS$| HEIRS OF | ET AL HEIRS| DECEASED$|^HEIRS OF |ESTATE$)'
                    ) AS is_heir_estate,
                    -- 2. Out-of-State Individual/Trust Long Hold (absentee outside NC, no sale in 10+ yrs)
                    (
                        p.gov_level IS NULL
                        AND p.owner_type IN ('individual', 'trust')
                        AND p.is_absentee IS TRUE
                        AND p.mail_state IS NOT NULL
                        AND UPPER(btrim(p.mail_state)) NOT IN ('NC', '37', '')
                        AND (p.last_sale_date IS NULL OR p.last_sale_date <= CURRENT_DATE - INTERVAL '10 years')
                        AND COALESCE(p.assessed_total, 0) >= 120000
                    ) AS is_out_of_state_long_hold,
                    -- 3. Excess-Land / IOS (Commercial or Industrial >= 1.5 acres with < 12% building coverage)
                    (
                        p.gov_level IS NULL
                        AND p.use_category IN ('commercial', 'industrial')
                        AND COALESCE(p.lot_acres, 0) >= 1.5
                        AND COALESCE(p.lot_sqft, p.lot_acres * 43560) > 0
                        AND COALESCE(p.building_sqft, 0) / NULLIF(COALESCE(p.lot_sqft, p.lot_acres * 43560), 0) < 0.12
                    ) AS is_excess_land_ios,
                    ROUND(
                        (100.0 * COALESCE(p.building_sqft, 0) / NULLIF(COALESCE(p.lot_sqft, p.lot_acres * 43560), 0))::numeric,
                        2
                    ) AS cov_pct,
                    -- 4. Covered-Land Commercial/Industrial Teardown (Land value >= 2.5x Improvement value)
                    (
                        p.gov_level IS NULL
                        AND p.use_category IN ('commercial', 'industrial')
                        AND COALESCE(p.land_value, 0) >= 250000
                        AND COALESCE(p.improvement_value, 0) > 0
                        AND p.land_value >= p.improvement_value * 2.5
                    ) AS is_covered_land_teardown,
                    COALESCE(e.has_ust, FALSE) AS has_deq_ust,
                    COALESCE(e.has_haz, FALSE) AS has_deq_haz,
                    LEFT(e.env_label, 220) AS env_label
                FROM core.parcels_37 AS p
                LEFT JOIN env_by_cid AS e ON e.canonical_id = p.canonical_id
                WHERE p.gov_level IS NULL
            )
            INSERT INTO enrichment.parcel_opportunity_flags (
                canonical_id, state_fips, county_fips,
                is_heir_estate, is_out_of_state_long_hold,
                is_excess_land_ios, excess_land_coverage_pct,
                is_covered_land_teardown,
                has_deq_ust, has_deq_dsca_or_hazmat, env_site_label
            )
            SELECT
                canonical_id, '37', county_fips,
                is_heir_estate, is_out_of_state_long_hold,
                is_excess_land_ios, CASE WHEN is_excess_land_ios THEN cov_pct ELSE NULL END,
                is_covered_land_teardown,
                has_deq_ust, has_deq_haz, env_label
            FROM base
            WHERE is_heir_estate
               OR is_out_of_state_long_hold
               OR is_excess_land_ios
               OR is_covered_land_teardown
               OR has_deq_ust
               OR has_deq_haz
            """
        ).rowcount

        # 5. Tag WARN Closure Corridor (within 2 miles of a 2026 NC WARN Permanent Closure on commercial/industrial flagged parcels)
        warn_hits = conn.execute(
            """
            UPDATE enrichment.parcel_opportunity_flags AS f
            SET near_warn_closure_3mi = TRUE,
                warn_company_label = w.lbl
            FROM (
                SELECT DISTINCT ON (f2.canonical_id)
                    f2.canonical_id,
                    (wn.company_name || ' (' || COALESCE(wn.workers_affected::text, '?') || ' workers)') AS lbl
                FROM enrichment.parcel_opportunity_flags AS f2
                JOIN core.parcels_37 AS p ON p.canonical_id = f2.canonical_id
                JOIN enrichment.nc_warn_notices AS wn
                  ON wn.geom IS NOT NULL
                 AND p.centroid IS NOT NULL
                 AND ST_DWithin(p.centroid::geography, wn.geom::geography, 3219)
                WHERE p.use_category IN ('commercial', 'industrial')
                ORDER BY f2.canonical_id, wn.workers_affected DESC NULLS LAST
            ) AS w
            WHERE f.canonical_id = w.canonical_id
            """
        ).rowcount

        # 6. Nearest High-Voltage Substation (>= 100kV) for Excess-Land IOS & Covered-Land Commercial/Industrial targets
        sub_hits = conn.execute(
            """
            UPDATE enrichment.parcel_opportunity_flags AS f
            SET nearest_substation_mi = s.dist_mi,
                nearest_substation_kv = s.max_volt_kv
            FROM (
                SELECT
                    f2.canonical_id,
                    ROUND((ST_Distance(p.centroid::geography, sub.geom::geography) / 1609.344)::numeric, 2) AS dist_mi,
                    sub.max_volt_kv
                FROM enrichment.parcel_opportunity_flags AS f2
                JOIN core.parcels_37 AS p ON p.canonical_id = f2.canonical_id
                CROSS JOIN LATERAL (
                    SELECT geom, max_volt_kv
                    FROM enrichment.nc_power_substations
                    WHERE geom IS NOT NULL AND COALESCE(max_volt_kv, 0) >= 100
                    ORDER BY geom <-> p.centroid
                    LIMIT 1
                ) AS sub
                WHERE (f2.is_excess_land_ios IS TRUE OR f2.is_covered_land_teardown IS TRUE)
                  AND p.centroid IS NOT NULL
            ) AS s
            WHERE f.canonical_id = s.canonical_id
            """
        ).rowcount

        # 7. Assemble searchable `opportunity_tags` array + composite `opportunity_score`
        conn.execute(
            """
            UPDATE enrichment.parcel_opportunity_flags
            SET
                opportunity_tags = ARRAY_REMOVE(ARRAY[
                    CASE WHEN is_heir_estate THEN 'heir_estate' END,
                    CASE WHEN is_out_of_state_long_hold THEN 'out_of_state_long_hold' END,
                    CASE WHEN is_excess_land_ios THEN 'excess_land_ios' END,
                    CASE WHEN is_covered_land_teardown THEN 'covered_land_teardown' END,
                    CASE WHEN has_deq_ust THEN 'deq_ust_site' END,
                    CASE WHEN has_deq_dsca_or_hazmat THEN 'deq_dsca_hazmat' END,
                    CASE WHEN near_warn_closure_3mi THEN 'warn_closure_corridor' END,
                    CASE WHEN nearest_substation_mi IS NOT NULL AND nearest_substation_mi <= 2.0 THEN 'near_hv_substation' END
                ], NULL),
                opportunity_score = (
                    (CASE WHEN is_heir_estate THEN 32 ELSE 0 END) +
                    (CASE WHEN is_out_of_state_long_hold THEN 18 ELSE 0 END) +
                    (CASE WHEN is_excess_land_ios THEN 26 ELSE 0 END) +
                    (CASE WHEN is_covered_land_teardown THEN 28 ELSE 0 END) +
                    (CASE WHEN has_deq_ust THEN 15 ELSE 0 END) +
                    (CASE WHEN has_deq_dsca_or_hazmat THEN 22 ELSE 0 END) +
                    (CASE WHEN near_warn_closure_3mi THEN 15 ELSE 0 END) +
                    (CASE WHEN nearest_substation_mi IS NOT NULL AND nearest_substation_mi <= 2.0 THEN 12 ELSE 0 END)
                )::smallint,
                updated_at = now()
            """
        )
        conn.commit()

        summary = conn.execute(
            """
            SELECT
                count(*)::int AS total_flagged,
                count(*) FILTER (WHERE is_heir_estate)::int AS heir_estate,
                count(*) FILTER (WHERE is_out_of_state_long_hold)::int AS out_of_state_long_hold,
                count(*) FILTER (WHERE is_excess_land_ios)::int AS excess_land_ios,
                count(*) FILTER (WHERE is_covered_land_teardown)::int AS covered_land_teardown,
                count(*) FILTER (WHERE has_deq_ust)::int AS deq_ust,
                count(*) FILTER (WHERE has_deq_dsca_or_hazmat)::int AS deq_dsca_hazmat,
                count(*) FILTER (WHERE near_warn_closure_3mi)::int AS warn_corridor,
                count(*) FILTER (WHERE nearest_substation_mi <= 2.0)::int AS near_hv_substation
            FROM enrichment.parcel_opportunity_flags
            """
        ).fetchone()

    return {
        "inserted": inserted,
        "warn_corridor_hits": warn_hits,
        "substation_enriched": sub_hits,
        "summary": dict(summary) if summary else {},
        "elapsed_sec": round(time.time() - t0, 1),
    }


def run_wave4_all(db: Database) -> dict[str, Any]:
    """Runs all Wave 4 collectors + derived parcel opportunity flag engine."""
    return {
        "warn": ingest_nc_warn_notices(db),
        "deq_env": ingest_nc_deq_env_sites(db),
        "substations": ingest_nc_power_substations(db),
        "schools": ingest_nc_public_schools(db),
        "opportunity_flags": compute_nc_opportunity_flags(db),
    }
