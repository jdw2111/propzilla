"""NC-First Parcel Tenants (Overture Maps Places + OSM), Car Wash Lifecycle
(Active / Non-Operating / Future), Planned Projects & Resolved Current Use.

100% $0 free live primary sources:
  1. `overture_places`     — Overture Maps Places (public S3 Parquet via DuckDB httpfs)
  2. `osm_carwashes`       — OpenStreetMap Overpass (active + disused/abandoned car washes)
  3. `match_occupants`     — PostGIS polygon containment + 30m curb fallback onto `core.parcels`
  4. `planned_projects`    — Charlotte Commercial/Rezonings/Subdivisions + Durham Planning + NC Permits pipeline
  5. `carwash_lifecycle`   — Unified NC Car Wash Registry (`active`, `non_operating`, `future_planned`)
  6. `resolve_current_use` — Tiered Current Use resolver across 100% of NC parcels (`5.83M` rows)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import date, datetime, timezone
from typing import Any

import duckdb
import httpx

from pzil.collect.http import PoliteHttpClient
from pzil.collect.nc_enrichment_wave1 import (
    STATE_BBOX,
    STATE_FIPS_TO_ABBR,
    _clean_str,
    _extract_point_from_geojson_geom,
    _paginate_arcgis_geojson,
    _to_float,
    _to_int,
)
from pzil.db import Database

log = logging.getLogger(__name__)

OVERTURE_STAC_URL = "https://stac.overturemaps.org/catalog.json"
DEFAULT_OVERTURE_RELEASE = "2026-12-16.0"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"

CLT_COMM_PROJECTS_URL = "https://gis.charlottenc.gov/arcgis/rest/services/PLN/LandDevCommercialProjects/MapServer/0/query"
CLT_REZONINGS_URL = "https://gis.charlottenc.gov/arcgis/rest/services/PLN/Rezonings/MapServer/0/query"
CLT_SUBDIVISIONS_URL = "https://gis.charlottenc.gov/arcgis/rest/services/PLN/Subdivisions/MapServer/0/query"
DURHAM_PLANNING_URL = "https://webgis2.durhamnc.gov/server/rest/services/PublicServices/Planning/MapServer/17/query"

CARWASH_POSITIVE_RE = re.compile(
    r"\b(car\s*wash|carwash|auto\s*wash|autowash|express\s*wash|tunnel\s*wash|autobell|"
    r"sam'?s\s*xpress|zips\s*car|whistle\s*express|modwash|tommy'?s\s*express|tidal\s*wave|"
    r"mister\s*car\s*wash|take\s*5\s*car\s*wash|splash\s*car\s*wash|spiffy|wash\s*tub)\b",
    re.I,
)
CARWASH_FALSE_POSITIVE_RE = re.compile(
    r"(washed\s*out|carwash\s*rd|car\s*wash\s*rd|laundromat|pressure\s*wash|power\s*wash|dog\s*wash|pet\s*wash)",
    re.I,
)

QSR_RETAIL_RE = re.compile(
    r"\b(mcdonald|burger\s*king|chick-?fil-?a|starbucks|wendy'?s|taco\s*bell|bojangles|cook\s*out|"
    r"chipotle|wawa|sheetz|quiktrip|buc-?ee|dutch\s*bros|7\s*brew|raising\s*cane|popeyes|zaxby|"
    r"panera|dunkin|krispy\s*kreme|aldi|lidl|publix|harris\s*teeter|wegmans|costco|target|walmart|"
    r"dollar\s*general|family\s*dollar|autozone|o'?reilly|advance\s*auto|tractor\s*supply|cvs|walgreens|"
    r"fast\s*food|drive-?thru|restaurant|retail|shopping\s*center|convenience\s*store|gas\s*station)\b",
    re.I,
)


def normalize_business_name(name: str | None) -> str:
    if not name:
        return ""
    s = re.sub(r"[^A-Za-z0-9 ]+", " ", name.upper())
    return re.sub(r"\s+", " ", s).strip()


def classify_project_category(text: str | None, *, default: str = "commercial_mixed") -> str:
    s = (text or "").strip()
    if not s:
        return default
    if CARWASH_POSITIVE_RE.search(s) and not CARWASH_FALSE_POSITIVE_RE.search(s):
        return "car_wash"
    if QSR_RETAIL_RE.search(s):
        return "qsr_retail"
    sl = s.lower()
    if any(k in sl for k in ("apartment", "multifamily", "multi-family", "townhome", "townhouse", "condo", "senior living", "assisted living")):
        return "multifamily"
    if any(k in sl for k in ("subdivision", "single family", "residential lots", "cluster")):
        return "subdivision"
    if any(k in sl for k in ("warehouse", "industrial", "logistics", "distribution", "manufacturing", "data center", "self storage", "self-storage", "flex")):
        return "industrial_logistics"
    if any(k in sl for k in ("rezon", "conditional district", "udo")):
        return "rezoning"
    return default


def _epoch_ms_to_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        try:
            # Handle ms timestamps (13 digits) or sec timestamps
            sec = float(v) / 1000.0 if abs(float(v)) > 1e11 else float(v)
            dt = datetime.fromtimestamp(sec, tz=timezone.utc).date()
            if 1970 <= dt.year <= 2035:
                return dt
        except Exception:
            return None
    s = str(v).strip()[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _discover_latest_overture_release(user_agent: str) -> str:
    try:
        r = httpx.get(OVERTURE_STAC_URL, timeout=15.0, follow_redirects=True, headers={"User-Agent": user_agent})
        rels = []
        for lnk in r.json().get("links", []):
            m = re.search(r"(202\d-\d{2}-\d{2}\.\d+)", lnk.get("href", ""))
            if m:
                rels.append(m.group(1))
        if rels:
            return sorted(set(rels))[-1]
    except Exception as exc:
        log.warning("Could not fetch Overture STAC catalog, using default %s: %s", DEFAULT_OVERTURE_RELEASE, exc)
    return DEFAULT_OVERTURE_RELEASE


# ---------------------------------------------------------------------------
# Stage 1: Overture Maps Places (Free Public S3 Parquet -> parcel_occupants)
# ---------------------------------------------------------------------------
def stage_overture_places(
    db: Database,
    *,
    state_fips: str = "37",
    min_confidence: float = 0.45,
    user_agent: str = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)",
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    bbox = STATE_BBOX.get(st, (-84.33, 33.84, -75.45, 36.59))
    min_lon, min_lat, max_lon, max_lat = bbox

    release = _discover_latest_overture_release(user_agent)
    s3_path = f"s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"
    log.info("Pulling Overture Maps Places release=%s for state=%s (%s)", release, st, abbr)

    con = duckdb.connect()
    con.execute(
        "INSTALL httpfs; LOAD httpfs; "
        "SET s3_region='us-west-2'; SET s3_access_key_id=''; SET s3_secret_access_key='';"
    )
    query = f"""
        SELECT
            id,
            names.primary AS name,
            brand.names.primary AS brand_name,
            taxonomy.primary AS primary_category,
            basic_category,
            operating_status,
            confidence,
            addresses[1].freeform AS address,
            addresses[1].locality AS city,
            addresses[1].postcode AS postcode,
            phones[1] AS phone,
            websites[1] AS website,
            bbox.xmin AS lon,
            bbox.ymin AS lat
        FROM read_parquet('{s3_path}', filename=false, hive_partitioning=1)
        WHERE bbox.xmin BETWEEN {min_lon} AND {max_lon}
          AND bbox.ymin BETWEEN {min_lat} AND {max_lat}
          AND (addresses[1].region IN ('US-{abbr}', '{abbr}') OR addresses[1].region IS NULL)
          AND names.primary IS NOT NULL
          AND (
              confidence >= {min_confidence}
              OR taxonomy.primary = 'car_wash'
              OR operating_status IN ('permanently_closed', 'temporarily_closed')
          )
    """
    cur_duck = con.execute(query)

    create_stage_sql = """
        CREATE TEMP TABLE _ov_stage (
            occupant_uid TEXT,
            state_fips CHAR(2),
            name TEXT,
            name_norm TEXT,
            brand_name TEXT,
            brand_norm TEXT,
            primary_category TEXT,
            basic_category TEXT,
            operating_status TEXT,
            confidence NUMERIC(5,4),
            address TEXT,
            city TEXT,
            zip5 CHAR(5),
            phone TEXT,
            website TEXT,
            release_vintage TEXT,
            lon DOUBLE PRECISION,
            lat DOUBLE PRECISION
        ) ON COMMIT DROP
    """
    upsert_from_stage_sql = """
        INSERT INTO enrichment.parcel_occupants (
            occupant_uid, state_fips, name, name_norm, brand_name, brand_norm,
            primary_category, basic_category, operating_status, confidence,
            address, city, zip5, phone, website, source_id, release_vintage, retrieved_at, geom
        )
        SELECT DISTINCT ON (occupant_uid)
            occupant_uid, state_fips, name, name_norm, brand_name, brand_norm,
            primary_category, basic_category, operating_status, confidence,
            address, city, zip5, phone, website, 'overture_places', release_vintage, now(),
            ST_SetSRID(ST_MakePoint(lon, lat), 4326)
        FROM _ov_stage
        ORDER BY occupant_uid
        ON CONFLICT (occupant_uid) DO UPDATE SET
            name = EXCLUDED.name,
            name_norm = EXCLUDED.name_norm,
            brand_name = EXCLUDED.brand_name,
            brand_norm = EXCLUDED.brand_norm,
            primary_category = EXCLUDED.primary_category,
            basic_category = EXCLUDED.basic_category,
            operating_status = EXCLUDED.operating_status,
            confidence = EXCLUDED.confidence,
            address = EXCLUDED.address,
            city = EXCLUDED.city,
            zip5 = EXCLUDED.zip5,
            phone = EXCLUDED.phone,
            website = EXCLUDED.website,
            release_vintage = EXCLUDED.release_vintage,
            retrieved_at = now(),
            geom = EXCLUDED.geom
    """
    loaded = 0
    carwashes_seen = 0
    closed_seen = 0
    with db.connection() as conn:
        while True:
            chunk = cur_duck.fetchmany(25000)
            if not chunk:
                break
            batch: list[tuple[Any, ...]] = []
            for r in chunk:
                oid, name, brand, pcat, bcat, opstat, conf, addr, city, pcode, phone, web, lon, lat = r
                if lon is None or lat is None or not name:
                    continue
                n_clean = _clean_str(name, 200)
                if not n_clean:
                    continue
                n_norm = normalize_business_name(n_clean)
                b_clean = _clean_str(brand, 160)
                b_norm = normalize_business_name(b_clean) if b_clean else None
                z5 = re.sub(r"[^0-9]", "", str(pcode or ""))[:5]
                if len(z5) != 5:
                    z5 = None
                op_clean = _clean_str(opstat, 40) or "open"
                pcat_clean = _clean_str(pcat, 100)
                if pcat_clean == "car_wash":
                    carwashes_seen += 1
                if op_clean in ("permanently_closed", "temporarily_closed"):
                    closed_seen += 1
                batch.append(
                    (
                        f"ov:{oid}",
                        st,
                        n_clean,
                        n_norm,
                        b_clean,
                        b_norm,
                        pcat_clean,
                        _clean_str(bcat, 100),
                        op_clean,
                        round(float(conf), 4) if conf is not None else None,
                        _clean_str(addr, 240),
                        _clean_str(city, 100),
                        z5,
                        _clean_str(phone, 60),
                        _clean_str(web, 240),
                        release,
                        float(lon),
                        float(lat),
                    )
                )
            if not batch:
                continue
            conn.execute("SET LOCAL statement_timeout = 0")
            conn.execute(create_stage_sql)
            with conn.cursor() as cur:
                with cur.copy(
                    "COPY _ov_stage (occupant_uid, state_fips, name, name_norm, brand_name, brand_norm, "
                    "primary_category, basic_category, operating_status, confidence, address, city, zip5, "
                    "phone, website, release_vintage, lon, lat) FROM STDIN"
                ) as cp:
                    for row in batch:
                        cp.write_row(row)
                cur.execute(upsert_from_stage_sql)
            conn.commit()
            loaded += len(batch)
            print(f"  [overture_places] {st}: {loaded:,} places loaded (carwashes={carwashes_seen}, closed={closed_seen})", flush=True)
    con.close()
    return {
        "stage": "overture_places",
        "state_fips": st,
        "release": release,
        "places_loaded": loaded,
        "carwashes_seen": carwashes_seen,
        "closed_seen": closed_seen,
    }


# ---------------------------------------------------------------------------
# Stage 2: OpenStreetMap Overpass Car Washes (Active + Disused / Abandoned!)
# ---------------------------------------------------------------------------
def stage_osm_carwashes(db: Database, *, state_fips: str = "37", user_agent: str = "pzil/0.1") -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    overpass_ql = f"""
    [out:json][timeout:60];
    area["ISO3166-2"="US-{abbr}"]->.a;
    (
      nwr["amenity"="car_wash"](area.a);
      nwr["disused:amenity"="car_wash"](area.a);
      nwr["abandoned:amenity"="car_wash"](area.a);
      nwr["was:amenity"="car_wash"](area.a);
    );
    out center tags;
    """
    overpass_mirrors = [
        OVERPASS_URL,
        "https://overpass.kumi.systems/api/interpreter",
        "https://overpass.openstreetmap.ru/api/interpreter",
    ]
    elements: list[dict[str, Any]] = []
    last_exc: Exception | None = None
    for mirror in overpass_mirrors:
        for attempt in range(2):
            try:
                resp = httpx.post(
                    mirror,
                    data={"data": overpass_ql},
                    timeout=90.0,
                    headers={"User-Agent": user_agent},
                )
                resp.raise_for_status()
                elements = resp.json().get("elements") or []
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                log.warning("Overpass %s attempt %d failed: %s", mirror, attempt + 1, exc)
                time.sleep(2.0 * (attempt + 1))
        if last_exc is None:
            break
    if last_exc is not None:
        raise last_exc

    active_cnt = 0
    closed_cnt = 0
    rows: list[tuple[Any, ...]] = []
    for el in elements:
        tags = el.get("tags") or {}
        lat = el.get("lat") if el.get("lat") is not None else (el.get("center") or {}).get("lat")
        lon = el.get("lon") if el.get("lon") is not None else (el.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        is_closed = any(tags.get(k) == "car_wash" for k in ("disused:amenity", "abandoned:amenity", "was:amenity"))
        op_status = "permanently_closed" if is_closed else "open"
        if is_closed:
            closed_cnt += 1
        else:
            active_cnt += 1
        name = _clean_str(tags.get("name") or tags.get("brand") or tags.get("operator"), 200) or "Car Wash (OSM)"
        brand = _clean_str(tags.get("brand") or tags.get("operator"), 160)
        hnum = tags.get("addr:housenumber") or ""
        street = tags.get("addr:street") or ""
        addr = _clean_str(f"{hnum} {street}".strip(), 240)
        city = _clean_str(tags.get("addr:city"), 100)
        z5 = re.sub(r"[^0-9]", "", str(tags.get("addr:postcode") or ""))[:5] or None
        rows.append(
            (
                f"osm:{el.get('type','n')}:{el.get('id')}",
                st,
                name,
                normalize_business_name(name),
                brand,
                normalize_business_name(brand) if brand else None,
                "car_wash",
                "automotive_service",
                op_status,
                0.92,
                addr,
                city,
                z5,
                _clean_str(tags.get("phone"), 60),
                _clean_str(tags.get("website"), 240),
                "osm_overpass",
                date.today().isoformat(),
                float(lon),
                float(lat),
            )
        )

    sql = """
        INSERT INTO enrichment.parcel_occupants (
            occupant_uid, state_fips, name, name_norm, brand_name, brand_norm,
            primary_category, basic_category, operating_status, confidence,
            address, city, zip5, phone, website, source_id, release_vintage, retrieved_at, geom
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(),
            ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        )
        ON CONFLICT (occupant_uid) DO UPDATE SET
            name = EXCLUDED.name,
            brand_name = EXCLUDED.brand_name,
            operating_status = EXCLUDED.operating_status,
            retrieved_at = now(),
            geom = EXCLUDED.geom
    """
    with db.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(rows), 1000):
                cur.executemany(sql, rows[i : i + 1000])
        conn.commit()
    return {"stage": "osm_carwashes", "state_fips": st, "active": active_cnt, "closed_disused": closed_cnt, "loaded": len(rows)}


# ---------------------------------------------------------------------------
# Stage 3: Spatial Match Occupants onto Parcels + Rollup to parcel_intel
# ---------------------------------------------------------------------------
def stage_match_occupants(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    poly_matched = 0
    near_matched = 0

    # Chunk spatial matching by occupant_uid ranges so 600k+ POIs x 5.83M parcels
    # commits cleanly in small batches with live progress and zero lock contention.
    with db.connection() as conn:
        all_uids = [
            r["occupant_uid"]
            for r in conn.execute(
                """
                SELECT occupant_uid
                FROM enrichment.parcel_occupants
                WHERE state_fips = %s AND canonical_id IS NULL AND geom IS NOT NULL
                ORDER BY occupant_uid
                """,
                (st,),
            ).fetchall()
        ]

    chunk_size = 25000
    for i in range(0, len(all_uids), chunk_size):
        batch_uids = all_uids[i : i + chunk_size]
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            # Pass 1: Exact polygon containment (ST_Contains(p.geom, o.geom))
            c1 = conn.execute(
                """
                UPDATE enrichment.parcel_occupants AS o
                SET canonical_id = sub.canonical_id,
                    county_fips = sub.county_fips,
                    match_method = 'polygon_contains',
                    match_distance_m = 0
                FROM (
                    SELECT DISTINCT ON (o2.occupant_uid)
                        o2.occupant_uid, p.canonical_id, p.county_fips
                    FROM enrichment.parcel_occupants AS o2
                    JOIN core.parcels AS p
                      ON p.state_fips = %s
                     AND p.geom IS NOT NULL
                     AND p.geom && o2.geom
                     AND ST_Contains(p.geom, o2.geom)
                    WHERE o2.occupant_uid = ANY(%s)
                    ORDER BY o2.occupant_uid, p.assessed_total DESC NULLS LAST
                ) AS sub
                WHERE o.occupant_uid = sub.occupant_uid
                """,
                (st, batch_uids),
            )
            p1 = max(c1.rowcount, 0)
            poly_matched += p1
            conn.commit()

            # Pass 2: Nearest parcel within 30m for curb/driveway pins in same chunk
            conn.execute("SET LOCAL statement_timeout = 0")
            c2 = conn.execute(
                """
                UPDATE enrichment.parcel_occupants AS o
                SET canonical_id = sub.canonical_id,
                    county_fips = sub.county_fips,
                    match_method = 'nearest_30m',
                    match_distance_m = sub.dist_m
                FROM (
                    SELECT
                        o2.occupant_uid,
                        np.canonical_id,
                        np.county_fips,
                        ROUND(ST_Distance(o2.geom::geography, np.geom::geography)::numeric, 2) AS dist_m
                    FROM enrichment.parcel_occupants AS o2
                    CROSS JOIN LATERAL (
                        SELECT p.canonical_id, p.county_fips, p.geom
                        FROM core.parcels AS p
                        WHERE p.state_fips = %s
                          AND p.geom IS NOT NULL
                          AND ST_DWithin(p.geom, o2.geom, 0.00032)
                        ORDER BY p.geom <-> o2.geom
                        LIMIT 1
                    ) AS np
                    WHERE o2.occupant_uid = ANY(%s)
                      AND o2.canonical_id IS NULL
                ) AS sub
                WHERE o.occupant_uid = sub.occupant_uid
                """,
                (st, batch_uids),
            )
            p2 = max(c2.rowcount, 0)
            near_matched += p2
            conn.commit()
        done = min(i + chunk_size, len(all_uids))
        print(
            f"  [match_occupants] {st}: {done:,}/{len(all_uids):,} checked "
            f"(poly={poly_matched:,}, nearest_30m={near_matched:,})",
            flush=True,
        )

    # Pass 3: Roll up primary tenant + active/closed counts onto enrichment.parcel_intel
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        c3 = conn.execute(
            """
            WITH ranked AS (
                SELECT
                    canonical_id,
                    name,
                    brand_name,
                    primary_category,
                    operating_status,
                    ROW_NUMBER() OVER (
                        PARTITION BY canonical_id
                        ORDER BY
                            (operating_status = 'open') DESC,
                            (name <> 'Car Wash (OSM)') DESC,
                            (brand_name IS NOT NULL) DESC,
                            confidence DESC NULLS LAST,
                            (match_method = 'polygon_contains') DESC
                    ) AS rn,
                    (COUNT(*) FILTER (WHERE operating_status = 'open') OVER (PARTITION BY canonical_id))::int AS active_cnt,
                    (COUNT(*) FILTER (WHERE operating_status IN ('permanently_closed', 'temporarily_closed')) OVER (PARTITION BY canonical_id))::int AS closed_cnt
                FROM enrichment.parcel_occupants
                WHERE state_fips = %s AND canonical_id IS NOT NULL
            )
            UPDATE enrichment.parcel_intel AS pi
            SET primary_tenant_name = r.name,
                primary_tenant_brand = r.brand_name,
                primary_tenant_category = r.primary_category,
                active_tenant_count = r.active_cnt,
                closed_tenant_count = r.closed_cnt,
                updated_at = now()
            FROM ranked AS r
            WHERE pi.canonical_id = r.canonical_id
              AND r.rn = 1
            """,
            (st,),
        )
        parcels_rolled = max(c3.rowcount, 0)
        conn.commit()

    return {
        "stage": "match_occupants",
        "state_fips": st,
        "polygon_matched": poly_matched,
        "nearest_30m_matched": near_matched,
        "parcels_with_tenants": parcels_rolled,
    }


# ---------------------------------------------------------------------------
# Stage 4: Planned Projects (Charlotte, Durham, & Live NC Permit Pipeline)
# ---------------------------------------------------------------------------
def stage_planned_projects(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    counts = {"charlotte_commercial": 0, "charlotte_rezoning": 0, "charlotte_subdivision": 0, "durham_planning": 0, "nc_permit_pipeline": 0}

    insert_sql = """
        INSERT INTO enrichment.planned_projects (
            project_uid, state_fips, county_fips, project_source, project_number, project_name,
            project_category, project_status, submitted_date, status_date,
            applicant_or_developer, description, existing_zoning, proposed_zoning,
            valuation, units_or_lots, address, city, project_url, retrieved_at, geom
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(),
            CASE WHEN %s THEN ST_SetSRID(ST_MakePoint(%s, %s), 4326) ELSE NULL END
        )
        ON CONFLICT (project_uid) DO UPDATE SET
            project_status = EXCLUDED.project_status,
            status_date = EXCLUDED.status_date,
            project_category = EXCLUDED.project_category,
            retrieved_at = now()
    """

    def _geom_centroid(g: dict[str, Any] | None) -> tuple[float | None, float | None]:
        if not g:
            return None, None
        gt = g.get("type")
        if gt in ("Point", "LineString", "MultiLineString"):
            return _extract_point_from_geojson_geom(g)
        coords = g.get("coordinates")
        try:
            ring = coords[0] if gt == "Polygon" else (coords[0][0] if gt == "MultiPolygon" else None)
            if ring:
                xs = [pt[0] for pt in ring if len(pt) >= 2]
                ys = [pt[1] for pt in ring if len(pt) >= 2]
                if xs and ys:
                    return sum(xs) / len(xs), sum(ys) / len(ys)
        except Exception:
            pass
        return None, None

    if st == "37":
        # 1) Charlotte Commercial Development Projects (2022+)
        clt_comm = _paginate_arcgis_geojson(
            client, CLT_COMM_PROJECTS_URL, where="OpenDate >= timestamp '2022-01-01 00:00:00'",
            out_fields="UID,ProjectNumber,ProjectName,ProjectType,OpenDate,Status,StatusDate,ParcelNumber,Address,ProjectDetail",
            return_geometry=True, page_size=1000, max_pages=10,
        )
        batch = []
        for idx, f in enumerate(clt_comm):
            p = f.get("properties") or {}
            lon, lat = _geom_centroid(f.get("geometry"))
            pname = _clean_str(p.get("ProjectName"), 200)
            ptype = _clean_str(p.get("ProjectType"), 120)
            cat = classify_project_category(f"{pname or ''} {ptype or ''}", default="commercial_mixed")
            uid = f"clt_comm:{p.get('UID') or p.get('ProjectNumber') or idx}"
            batch.append((
                uid, "37", "119", "charlotte_commercial", _clean_str(p.get("ProjectNumber"), 60), pname,
                cat, _clean_str(p.get("Status"), 60), _epoch_ms_to_date(p.get("OpenDate")), _epoch_ms_to_date(p.get("StatusDate")),
                None, ptype, None, None, None, None, _clean_str(p.get("Address"), 200), "Charlotte",
                _clean_str(p.get("ProjectDetail"), 240), lon is not None and lat is not None, lon or 0.0, lat or 0.0,
            ))
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(insert_sql, batch)
            conn.commit()
        counts["charlotte_commercial"] = len(batch)

        # 2) Charlotte Active Rezonings
        clt_rez = _paginate_arcgis_geojson(
            client, CLT_REZONINGS_URL, where="1=1",
            out_fields="Petition,Petitioner,ExistZone,ReqZone,Type,Acres,Received,Approved,Status,Hyperlink",
            return_geometry=True, page_size=500, max_pages=5,
        )
        batch = []
        for idx, f in enumerate(clt_rez):
            p = f.get("properties") or {}
            lon, lat = _geom_centroid(f.get("geometry"))
            pet = _clean_str(p.get("Petition"), 60) or f"rez_{idx}"
            petitioner = _clean_str(p.get("Petitioner"), 180)
            ez, rz = _clean_str(p.get("ExistZone"), 40), _clean_str(p.get("ReqZone"), 40)
            desc = f"Rezoning {pet}: {ez or '?'} -> {rz or '?'} ({petitioner or 'applicant'})"
            batch.append((
                f"clt_rez:{pet}", "37", "119", "charlotte_rezoning", pet, f"Rezoning {pet} ({petitioner or rz or ''})".strip(),
                classify_project_category(f"{petitioner or ''} {desc}", default="rezoning"),
                _clean_str(p.get("Status"), 60), _epoch_ms_to_date(p.get("Received")), _epoch_ms_to_date(p.get("Approved")),
                petitioner, desc, ez, rz, None, None, None, "Charlotte",
                _clean_str(p.get("Hyperlink"), 240), lon is not None and lat is not None, lon or 0.0, lat or 0.0,
            ))
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(insert_sql, batch)
            conn.commit()
        counts["charlotte_rezoning"] = len(batch)

        # 3) Charlotte Subdivisions (2022+)
        clt_sub = _paginate_arcgis_geojson(
            client, CLT_SUBDIVISIONS_URL, where="SubmitDate >= timestamp '2022-01-01 00:00:00'",
            out_fields="AltID,SubmitDate,ProjName,Address,PlanType,Zoning,Developer,SFLots,MFUnits,AppStatus,StatusDate,Hyperlink",
            return_geometry=True, page_size=1000, max_pages=5,
        )
        batch = []
        for idx, f in enumerate(clt_sub):
            p = f.get("properties") or {}
            lon, lat = _geom_centroid(f.get("geometry"))
            alt = _clean_str(p.get("AltID"), 60) or f"sub_{idx}"
            lots = (_to_int(p.get("SFLots")) or 0) + (_to_int(p.get("MFUnits")) or 0)
            batch.append((
                f"clt_sub:{alt}", "37", "119", "charlotte_subdivision", alt, _clean_str(p.get("ProjName"), 200),
                "multifamily" if (_to_int(p.get("MFUnits")) or 0) > 0 else "subdivision",
                _clean_str(p.get("AppStatus"), 60), _epoch_ms_to_date(p.get("SubmitDate")), _epoch_ms_to_date(p.get("StatusDate")),
                _clean_str(p.get("Developer"), 180), _clean_str(p.get("PlanType"), 120), _clean_str(p.get("Zoning"), 40), None,
                None, lots if lots > 0 else None, _clean_str(p.get("Address"), 200), "Charlotte",
                _clean_str(p.get("Hyperlink"), 240), lon is not None and lat is not None, lon or 0.0, lat or 0.0,
            ))
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(insert_sql, batch)
            conn.commit()
        counts["charlotte_subdivision"] = len(batch)

        # 4) Durham Development Cases (2022+)
        dur_dev = _paginate_arcgis_geojson(
            client, DURHAM_PLANNING_URL, where="A_DATE >= timestamp '2022-01-01 00:00:00'",
            out_fields="A_NUMBER,A_DATE,A_STATUS_DATE,A_PROJECT_NAME,A_DESCRIPTION,AppStatus,AppType",
            return_geometry=True, page_size=1000, max_pages=10,
        )
        batch = []
        for idx, f in enumerate(dur_dev):
            p = f.get("properties") or {}
            lon, lat = _geom_centroid(f.get("geometry"))
            anum = _clean_str(p.get("A_NUMBER"), 60) or f"dur_{idx}"
            pname = _clean_str(p.get("A_PROJECT_NAME"), 200)
            pdesc = _clean_str(p.get("A_DESCRIPTION"), 300)
            atype = _clean_str(p.get("AppType"), 100)
            batch.append((
                f"dur_plan:{anum}", "37", "063", "durham_planning", anum, pname or atype,
                classify_project_category(f"{pname or ''} {pdesc or ''} {atype or ''}", default="commercial_mixed"),
                _clean_str(p.get("AppStatus"), 60), _epoch_ms_to_date(p.get("A_DATE")), _epoch_ms_to_date(p.get("A_STATUS_DATE")),
                None, pdesc or atype, None, None, None, None, None, "Durham",
                None, lon is not None and lat is not None, lon or 0.0, lat or 0.0,
            ))
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(insert_sql, batch)
            conn.commit()
        counts["durham_planning"] = len(batch)

    # 5) Live NC Building Permits Pipeline (all 2022+ car wash, QSR/retail, ground-up commercial, or >=$250k projects!)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        c_perm = conn.execute(
            """
            INSERT INTO enrichment.planned_projects (
                project_uid, state_fips, county_fips, canonical_id, project_source,
                project_number, project_name, project_category, project_status,
                submitted_date, status_date, applicant_or_developer, description,
                valuation, address, retrieved_at, geom
            )
            SELECT
                'permit:' || permit_uid,
                state_fips,
                county_fips,
                canonical_id,
                'nc_permit_pipeline',
                permit_number,
                LEFT(COALESCE(NULLIF(TRIM(description), ''), NULLIF(TRIM(work_class), ''), permit_type, 'Commercial Project'), 180),
                CASE
                    WHEN COALESCE(description, '') ~* '(car\\s*wash|carwash|express\\s*wash|autobell|zips\\s*car|whistle\\s*express|modwash|tommy.?s\\s*express)'
                         AND COALESCE(description, '') !~* '(dog\\s*wash|pet\\s*wash|pressure\\s*wash)'
                    THEN 'car_wash'
                    WHEN COALESCE(description, '') ~* '(mcdonald|burger\\s*king|chick-?fil-?a|starbucks|wendy|taco\\s*bell|bojangles|cook\\s*out|chipotle|wawa|sheetz|quiktrip|dutch\\s*bros|7\\s*brew|raising\\s*cane|aldi|publix|lidl|costco|target|walmart|drive-?thru|restaurant|retail)'
                    THEN 'qsr_retail'
                    WHEN COALESCE(description, '') ~* '(apartment|multifamily|multi-family|townhome|townhouse|condo)'
                    THEN 'multifamily'
                    WHEN COALESCE(description, '') ~* '(warehouse|industrial|logistics|distribution|data\\s*center|self.?storage)'
                    THEN 'industrial_logistics'
                    ELSE 'commercial_mixed'
                END,
                COALESCE(status, 'Issued'),
                COALESCE(applied_date, issued_date),
                issued_date,
                contractor_name,
                LEFT(description, 400),
                valuation,
                site_address,
                now(),
                CASE WHEN latitude IS NOT NULL AND longitude IS NOT NULL
                     THEN ST_SetSRID(ST_MakePoint(longitude, latitude), 4326) ELSE NULL END
            FROM core.permits
            WHERE state_fips = %s
              AND COALESCE(issued_date, applied_date) >= DATE '2022-01-01'
              AND (
                  COALESCE(description, '') ~* '(car\\s*wash|carwash|express\\s*wash|autobell|mcdonald|burger\\s*king|chick-?fil-?a|starbucks|wawa|sheetz|quiktrip|dutch\\s*bros|7\\s*brew|raising\\s*cane|publix|aldi|costco|data\\s*center|self.?storage)'
                  OR (valuation >= 250000 AND COALESCE(work_class, '') || ' ' || COALESCE(permit_type, '') ~* '(commercial|new|shell|multifamily|apartment|industrial)')
              )
            ON CONFLICT (project_uid) DO UPDATE SET
                project_status = EXCLUDED.project_status,
                canonical_id = COALESCE(enrichment.planned_projects.canonical_id, EXCLUDED.canonical_id),
                retrieved_at = now()
            """,
            (st,),
        )
        counts["nc_permit_pipeline"] = max(c_perm.rowcount, 0)

        # Spatially match unmatched municipal planning projects onto parcels
        conn.execute(
            """
            UPDATE enrichment.planned_projects AS pr
            SET canonical_id = sub.canonical_id,
                county_fips = COALESCE(pr.county_fips, sub.county_fips)
            FROM (
                SELECT DISTINCT ON (pr2.project_uid)
                    pr2.project_uid, p.canonical_id, p.county_fips
                FROM enrichment.planned_projects AS pr2
                JOIN core.parcels AS p
                  ON p.state_fips = %s
                 AND p.geom IS NOT NULL
                 AND p.geom && pr2.geom
                 AND ST_Contains(p.geom, pr2.geom)
                WHERE pr2.state_fips = %s
                  AND pr2.canonical_id IS NULL
                  AND pr2.geom IS NOT NULL
                ORDER BY pr2.project_uid, p.assessed_total DESC NULLS LAST
            ) AS sub
            WHERE pr.project_uid = sub.project_uid
            """,
            (st, st),
        )

        # Roll up planned projects onto enrichment.parcel_intel
        conn.execute(
            """
            WITH agg AS (
                SELECT
                    canonical_id,
                    COUNT(*)::int AS cnt,
                    (ARRAY_AGG(COALESCE(project_name, project_category) ORDER BY COALESCE(submitted_date, status_date) DESC NULLS LAST))[1] AS latest_name,
                    MAX(COALESCE(submitted_date, status_date)) AS latest_dt
                FROM enrichment.planned_projects
                WHERE state_fips = %s AND canonical_id IS NOT NULL
                GROUP BY canonical_id
            )
            UPDATE enrichment.parcel_intel AS pi
            SET planned_project_count = a.cnt,
                latest_planned_project = LEFT(a.latest_name, 160),
                latest_planned_project_date = a.latest_dt,
                updated_at = now()
            FROM agg AS a
            WHERE pi.canonical_id = a.canonical_id
            """,
            (st,),
        )
        conn.commit()
    return {"stage": "planned_projects", "state_fips": st, **counts}


# ---------------------------------------------------------------------------
# Stage 5: Unified Car Wash Lifecycle Registry (Active / Non-Operating / Future)
# ---------------------------------------------------------------------------
def stage_carwash_lifecycle(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.car_washes WHERE state_fips = %s", (st,))

        # 1) ACTIVE Car Washes (Overture open + OSM active car_wash, deduplicated by canonical_id or occupant_uid)
        c_act = conn.execute(
            """
            WITH cw_occ AS (
                SELECT
                    COALESCE('parcel:' || canonical_id::text, occupant_uid) AS cw_key,
                    canonical_id,
                    county_fips,
                    name,
                    brand_name,
                    address,
                    city,
                    zip5,
                    phone,
                    website,
                    source_id,
                    confidence,
                    geom
                FROM enrichment.parcel_occupants
                WHERE state_fips = %s
                  AND operating_status = 'open'
                  AND (
                      primary_category = 'car_wash'
                      OR (name ~* '(car\\s*wash|carwash|autobell|sam.?s\\s*xpress|zips\\s*car|whistle\\s*express|modwash|tommy.?s\\s*express|tidal\\s*wave|mister\\s*car\\s*wash)'
                          AND name !~* '(dog\\s*wash|pet\\s*wash|pressure\\s*wash|power\\s*wash|detailing\\s*supply)')
                  )
            ),
            grouped AS (
                SELECT
                    cw_key,
                    (ARRAY_AGG(canonical_id) FILTER (WHERE canonical_id IS NOT NULL))[1] AS canonical_id,
                    MAX(county_fips) AS county_fips,
                    (ARRAY_AGG(name ORDER BY (name <> 'Car Wash (OSM)') DESC, (source_id = 'overture_places') DESC, confidence DESC NULLS LAST))[1] AS name,
                    (ARRAY_AGG(brand_name) FILTER (WHERE brand_name IS NOT NULL))[1] AS brand_name,
                    (ARRAY_AGG(address) FILTER (WHERE address IS NOT NULL))[1] AS address,
                    (ARRAY_AGG(city) FILTER (WHERE city IS NOT NULL))[1] AS city,
                    (ARRAY_AGG(zip5) FILTER (WHERE zip5 IS NOT NULL))[1] AS zip5,
                    (ARRAY_AGG(phone) FILTER (WHERE phone IS NOT NULL))[1] AS phone,
                    (ARRAY_AGG(website) FILTER (WHERE website IS NOT NULL))[1] AS website,
                    COUNT(DISTINCT source_id)::smallint AS src_cnt,
                    ARRAY_AGG(DISTINCT source_id) AS srcs,
                    (ARRAY_AGG(geom))[1] AS geom
                FROM cw_occ
                GROUP BY cw_key
            )
            INSERT INTO enrichment.car_washes (
                carwash_uid, state_fips, county_fips, canonical_id,
                lifecycle_status, status_evidence, confidence_tier,
                name, brand_name, address, city, zip5, phone, website,
                source_count, sources, updated_at, geom
            )
            SELECT
                'cw_act:' || cw_key,
                %s,
                county_fips,
                canonical_id,
                'active',
                CASE WHEN src_cnt >= 2 THEN 'corroborated_overture_and_osm_open' ELSE 'poi_open:' || array_to_string(srcs, '+') END,
                CASE WHEN src_cnt >= 2 OR brand_name IS NOT NULL THEN 'high' ELSE 'medium' END,
                name, brand_name, address, city, zip5, phone, website,
                src_cnt, srcs, now(), geom
            FROM grouped
            """,
            (st, st),
        )
        active_n = max(c_act.rowcount, 0)

        # 2) FUTURE / PLANNED Car Washes (2023+ car wash permits & municipal projects where parcel has NO active car wash!)
        c_fut = conn.execute(
            """
            WITH active_cids AS (
                SELECT DISTINCT canonical_id FROM enrichment.car_washes WHERE state_fips = %s AND lifecycle_status = 'active' AND canonical_id IS NOT NULL
            )
            INSERT INTO enrichment.car_washes (
                carwash_uid, state_fips, county_fips, canonical_id,
                lifecycle_status, status_evidence, confidence_tier,
                name, address, city, permit_number, permit_date, permit_valuation, project_url,
                source_count, sources, updated_at, geom
            )
            SELECT DISTINCT ON (COALESCE(pr.canonical_id::text, pr.project_uid))
                'cw_fut:' || COALESCE(pr.canonical_id::text, pr.project_uid),
                %s,
                pr.county_fips,
                pr.canonical_id,
                'future_planned',
                'planned_or_permitted_no_active_poi:' || pr.project_source,
                CASE WHEN COALESCE(pr.submitted_date, pr.status_date) >= DATE '2024-01-01' THEN 'high' ELSE 'medium' END,
                COALESCE(pr.project_name, 'Planned Car Wash'),
                pr.address,
                pr.city,
                pr.project_number,
                COALESCE(pr.submitted_date, pr.status_date),
                pr.valuation,
                pr.project_url,
                1,
                ARRAY[pr.project_source],
                now(),
                pr.geom
            FROM enrichment.planned_projects AS pr
            WHERE pr.state_fips = %s
              AND pr.project_category = 'car_wash'
              AND COALESCE(pr.submitted_date, pr.status_date) >= DATE '2023-01-01'
              AND (pr.canonical_id IS NULL OR pr.canonical_id NOT IN (SELECT canonical_id FROM active_cids))
              AND NOT EXISTS (
                  SELECT 1 FROM enrichment.car_washes cw
                  WHERE cw.state_fips = %s AND cw.lifecycle_status = 'active'
                    AND cw.geom IS NOT NULL AND pr.geom IS NOT NULL
                    AND ST_DWithin(cw.geom, pr.geom, 0.0007)
              )
            ORDER BY COALESCE(pr.canonical_id::text, pr.project_uid), COALESCE(pr.submitted_date, pr.status_date) DESC NULLS LAST
            ON CONFLICT (carwash_uid) DO NOTHING
            """,
            (st, st, st, st),
        )
        future_n = max(c_fut.rowcount, 0)

        # 3) NON-OPERATING / CLOSED / DARK Car Washes
        #    3a) Overture permanently_closed/temporarily_closed OR OSM disused/abandoned car wash (with no active wash at same site)
        c_cl1 = conn.execute(
            """
            INSERT INTO enrichment.car_washes (
                carwash_uid, state_fips, county_fips, canonical_id,
                lifecycle_status, status_evidence, confidence_tier,
                name, brand_name, address, city, zip5,
                source_count, sources, updated_at, geom
            )
            SELECT DISTINCT ON (COALESCE(o.canonical_id::text, o.occupant_uid))
                'cw_closed_poi:' || COALESCE(o.canonical_id::text, o.occupant_uid),
                %s, o.county_fips, o.canonical_id,
                'non_operating',
                'poi_marked_' || o.operating_status || ':' || o.source_id,
                'high',
                o.name, o.brand_name, o.address, o.city, o.zip5,
                1, ARRAY[o.source_id], now(), o.geom
            FROM enrichment.parcel_occupants AS o
            WHERE o.state_fips = %s
              AND o.operating_status IN ('permanently_closed', 'temporarily_closed')
              AND (
                  o.primary_category = 'car_wash'
                  OR (o.name ~* '(car\\s*wash|carwash|autobell|sam.?s\\s*xpress|zips\\s*car|whistle\\s*express|modwash|tommy.?s\\s*express|tidal\\s*wave|mister\\s*car\\s*wash)'
                      AND o.name !~* '(dog\\s*wash|pet\\s*wash|pressure\\s*wash|power\\s*wash)')
              )
              AND NOT EXISTS (
                  SELECT 1 FROM enrichment.car_washes cw
                  WHERE cw.state_fips = %s AND cw.lifecycle_status = 'active'
                    AND (cw.canonical_id = o.canonical_id OR (cw.geom IS NOT NULL AND ST_DWithin(cw.geom, o.geom, 0.0007)))
              )
            ORDER BY COALESCE(o.canonical_id::text, o.occupant_uid), o.confidence DESC NULLS LAST
            ON CONFLICT (carwash_uid) DO NOTHING
            """,
            (st, st, st),
        )
        #    3b) Assessor parcel explicitly coded as CAR WASH (excluding WASHED OUT LOT / vacant land) with ZERO active/future car wash within 80m!
        c_cl2 = conn.execute(
            """
            INSERT INTO enrichment.car_washes (
                carwash_uid, state_fips, county_fips, canonical_id,
                lifecycle_status, status_evidence, confidence_tier,
                name, address, city, zip5,
                source_count, sources, updated_at, geom
            )
            SELECT
                'cw_dark_parcel:' || p.canonical_id::text,
                %s, p.county_fips, p.canonical_id,
                'non_operating',
                'assessor_carwash_structure_with_no_active_poi',
                'medium',
                COALESCE(NULLIF(TRIM(p.owner_name), ''), 'Former / Unlisted Car Wash'),
                p.situs_address, p.situs_city, p.situs_zip5,
                1, ARRAY['assessor_parcel'], now(), p.centroid
            FROM core.parcels AS p
            WHERE p.state_fips = %s
              AND (
                  (COALESCE(p.land_use_desc, '') ~* '(car\\s*wash|carwash|auto\\s*wash)' AND COALESCE(p.land_use_desc, '') !~* 'washed\\s*out')
                  OR (COALESCE(p.owner_name, '') ~* '(car\\s*wash|carwash|auto\\s*wash)' AND COALESCE(p.improvement_value, 0) >= 20000)
              )
              AND COALESCE(p.improvement_value, 0) >= 15000
              AND NOT EXISTS (
                  SELECT 1 FROM enrichment.car_washes cw
                  WHERE cw.state_fips = %s
                    AND (cw.canonical_id = p.canonical_id OR (cw.geom IS NOT NULL AND p.centroid IS NOT NULL AND ST_DWithin(cw.geom, p.centroid, 0.0008)))
              )
            ON CONFLICT (carwash_uid) DO NOTHING
            """,
            (st, st, st),
        )
        closed_n = max(c_cl1.rowcount, 0) + max(c_cl2.rowcount, 0)

        # Sync carwash_status onto enrichment.parcel_intel
        conn.execute(
            """
            UPDATE enrichment.parcel_intel AS pi
            SET carwash_status = sub.lifecycle_status,
                updated_at = now()
            FROM (
                SELECT DISTINCT ON (canonical_id) canonical_id, lifecycle_status
                FROM enrichment.car_washes
                WHERE state_fips = %s AND canonical_id IS NOT NULL
                ORDER BY canonical_id,
                    CASE lifecycle_status WHEN 'active' THEN 1 WHEN 'future_planned' THEN 2 ELSE 3 END
            ) AS sub
            WHERE pi.canonical_id = sub.canonical_id
            """,
            (st,),
        )
        conn.commit()
    return {
        "stage": "carwash_lifecycle",
        "state_fips": st,
        "active": active_n,
        "non_operating": closed_n,
        "future_planned": future_n,
    }


# ---------------------------------------------------------------------------
# Stage 6: Resolve Current Property Use Across 100% of NC Parcels
# ---------------------------------------------------------------------------
def stage_resolve_current_use(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        counties = [
            r["county_fips"]
            for r in conn.execute(
                "SELECT DISTINCT county_fips FROM enrichment.parcel_intel WHERE state_fips = %s ORDER BY county_fips",
                (st,),
            ).fetchall()
        ]
    total = 0
    for cf in counties:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            cur = conn.execute(
                """
                UPDATE enrichment.parcel_intel AS pi
                SET resolved_current_use = CASE
                        WHEN pi.carwash_status = 'active' THEN 'Active Car Wash — ' || COALESCE(pi.primary_tenant_brand, pi.primary_tenant_name, 'Car Wash')
                        WHEN pi.carwash_status = 'future_planned' THEN 'Future / Planned Car Wash'
                        WHEN pi.carwash_status = 'non_operating' THEN 'Non-Operating / Former Car Wash'
                        WHEN pi.active_tenant_count >= 3 THEN 'Multi-Tenant Commercial (' || pi.active_tenant_count || ' tenants; anchor: ' || COALESCE(pi.primary_tenant_brand, pi.primary_tenant_name) || ')'
                        WHEN pi.primary_tenant_name IS NOT NULL AND COALESCE(pi.active_tenant_count, 0) >= 1
                             THEN INITCAP(REPLACE(COALESCE(pi.primary_tenant_category, 'commercial'), '_', ' ')) || ' — ' || COALESCE(pi.primary_tenant_brand, pi.primary_tenant_name)
                        WHEN NULLIF(TRIM(p.land_use_desc), '') IS NOT NULL THEN TRIM(p.land_use_desc)
                        WHEN NULLIF(TRIM(p.property_class), '') IS NOT NULL THEN TRIM(p.property_class)
                        WHEN p.owner_type = 'gov' THEN 'Government / Public Land'
                        WHEN p.owner_type = 'hoa' THEN 'HOA / Common Area'
                        WHEN COALESCE(p.building_sqft, 0) = 0 AND COALESCE(p.improvement_value, 0) <= 5000 THEN 'Vacant Land'
                        WHEN p.bedrooms > 0 OR COALESCE(p.zoning_code, '') ~* '^(R|N1|RS|RR|SF|RE)' THEN 'Residential'
                        WHEN COALESCE(p.zoning_code, '') ~* '^(I|M-|ML|IND|HI|LI)' THEN 'Industrial'
                        WHEN COALESCE(p.zoning_code, '') ~* '^(C|B-|O-|MU|TOD|CG|CR|NC|CX|DX|NX|OX)' THEN 'Commercial'
                        ELSE 'Improved Property (Unspecified)'
                    END,
                    resolved_current_use_category = CASE
                        WHEN pi.carwash_status IS NOT NULL THEN 'car_wash'
                        WHEN pi.primary_tenant_category ~* '(fast_food|restaurant|coffee|cafe|bakery|bar|food)' AND COALESCE(pi.active_tenant_count, 0) >= 1 THEN 'qsr_restaurant'
                        WHEN pi.primary_tenant_category ~* '(church|school|university|college|hospital|government|library|police|fire_station|post_office|cemetery|museum)' AND COALESCE(pi.active_tenant_count, 0) >= 1 THEN 'institutional_gov'
                        WHEN pi.primary_tenant_category ~* '(retail|store|shop|supermarket|grocery|pharmacy|mall|auto|gas|fuel)' AND COALESCE(pi.active_tenant_count, 0) >= 1 THEN 'retail'
                        WHEN pi.primary_tenant_name IS NOT NULL AND COALESCE(pi.active_tenant_count, 0) >= 1 THEN 'commercial_occupied'
                        WHEN COALESCE(p.land_use_desc, p.property_class, '') ~* '(vacant|unimproved|undeveloped|lot only|residual)' THEN 'vacant_land'
                        WHEN COALESCE(p.land_use_desc, p.property_class, '') ~* '(agricult|farm|timber|forest|horticult|pasture|present use)' THEN 'agricultural'
                        WHEN COALESCE(p.land_use_desc, p.property_class, '') ~* '(industr|warehous|manufact|distrib|mining|quarry)' THEN 'industrial'
                        WHEN COALESCE(p.land_use_desc, p.property_class, '') ~* '(apart|multi.?fam|duplex|triplex|quad|condo|townho)' THEN 'multifamily'
                        WHEN COALESCE(p.land_use_desc, p.property_class, '') ~* '(commerc|retail|office|store|hotel|motel|bank|restaur|service|auto|shop)' THEN 'commercial'
                        WHEN COALESCE(p.land_use_desc, p.property_class, '') ~* '(exempt|church|school|gov|municip|county|state|public|cemetery|hospital)' OR p.owner_type = 'gov' THEN 'institutional_gov'
                        WHEN COALESCE(p.land_use_desc, p.property_class, '') ~* '(resid|single|home|dwell|sfr|mobile|manufac.*home)' THEN 'single_family'
                        WHEN COALESCE(p.building_sqft, 0) = 0 AND COALESCE(p.improvement_value, 0) <= 5000 THEN 'vacant_land'
                        ELSE 'other_improved'
                    END,
                    resolved_use_source = CASE
                        WHEN pi.carwash_status IS NOT NULL THEN 'carwash_lifecycle'
                        WHEN pi.primary_tenant_name IS NOT NULL AND COALESCE(pi.active_tenant_count, 0) >= 1 THEN 'active_tenant'
                        WHEN NULLIF(TRIM(p.land_use_desc), '') IS NOT NULL OR NULLIF(TRIM(p.property_class), '') IS NOT NULL THEN 'assessor_land_use'
                        ELSE 'zoning_or_structure_inferred'
                    END,
                    updated_at = now()
                FROM core.parcels AS p
                WHERE pi.canonical_id = p.canonical_id
                  AND pi.state_fips = %s
                  AND pi.county_fips = %s
                """,
                (st, cf),
            )
            total += max(cur.rowcount, 0)
            conn.commit()
    return {"stage": "resolve_current_use", "state_fips": st, "counties_processed": len(counties), "parcels_resolved": total}


def run_occupants_projects_pipeline(
    db: Database,
    *,
    state_fips: str = "37",
    stages: list[str] | None = None,
    user_agent: str = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)",
) -> dict[str, Any]:
    all_stages = [
        "overture_places",
        "osm_carwashes",
        "match_occupants",
        "planned_projects",
        "carwash_lifecycle",
        "resolve_current_use",
    ]
    selected = stages if stages else all_stages
    results: dict[str, Any] = {"state_fips": state_fips.zfill(2), "stages": {}}
    with PoliteHttpClient(user_agent=user_agent, timeout_sec=90.0, min_interval_sec=0.12) as client:
        for stg in selected:
            t0 = time.monotonic()
            if stg == "overture_places":
                res = stage_overture_places(db, state_fips=state_fips, user_agent=user_agent)
            elif stg == "osm_carwashes":
                res = stage_osm_carwashes(db, state_fips=state_fips, user_agent=user_agent)
            elif stg == "match_occupants":
                res = stage_match_occupants(db, state_fips=state_fips)
            elif stg == "planned_projects":
                res = stage_planned_projects(db, client, state_fips=state_fips)
            elif stg == "carwash_lifecycle":
                res = stage_carwash_lifecycle(db, state_fips=state_fips)
            elif stg == "resolve_current_use":
                res = stage_resolve_current_use(db, state_fips=state_fips)
            else:
                res = {"stage": stg, "error": f"Unknown stage: {stg}"}
            res["elapsed_s"] = round(time.monotonic() - t0, 2)
            results["stages"][stg] = res
            print(json.dumps({stg: res}, default=str), flush=True)
    return results
