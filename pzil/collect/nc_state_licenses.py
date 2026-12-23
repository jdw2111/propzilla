"""Free NC State Commercial Permit & Facility Collector ($0 Official NC DEQ ArcGIS REST).

Ingests 3 open, official North Carolina DEQ commercial facility/permit registries
into `identity.nc_licenses` and links them to `identity.entities`, `core.parcels_37`,
and `identity.persons`:
  1. NC DEQ State Stormwater Permits (`18,080` commercial/development sites):
     `OWNER_NAME`, `OWNER_AFFIL` (parent company/affiliate!), `FACILITY`, `FACIL_ADDR`, lat/lon.
  2. NC DEQ Active UST Facilities (`8,790` gas stations, c-stores, car wash/fuel combos):
     `FACILNAME`, `FACILADDRESS`, `FACILPHONE`, `NUMREGTANKS`, lat/lon.
  3. NC DEQ Air Quality Permitted Facilities (`2,501` commercial/industrial sites):
     `AFFILIATE_`, `CONTACT_FI`/`CONTACT_LA` (real contact person!), `CONTACT_JO`, `CONTACT_PH`, `CONTACT_EM`.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import httpx

from pzil.db import Database
from pzil.identity import normalize_owner_name
from pzil.identity_graph.owner_graph import (
    canonical_owner_key,
    canonical_person_key,
    normalize_street_key,
)

USER_AGENT = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)"
BASE_DEQ = "https://services2.arcgis.com/kCu40SDxsCGcuUWO/arcgis/rest/services"

STORMWATER_URL = f"{BASE_DEQ}/STATE_Stormwater_Permits/FeatureServer/0/query"
UST_ACTIVE_URL = f"{BASE_DEQ}/UST_Active_Facilities_Public/FeatureServer/0/query"
AQ_FACILITIES_URL = f"{BASE_DEQ}/AQ_Permited_Facilities/FeatureServer/0/query"


def _paginate_arcgis(
    client: httpx.Client,
    url: str,
    *,
    out_fields: str = "*",
    page_size: int = 1000,
    max_records: int = 30000,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while offset < max_records:
        resp = client.get(
            url,
            params={
                "where": "1=1",
                "outFields": out_fields,
                "returnGeometry": "false",
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "f": "json",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        feats = data.get("features") or []
        if not feats:
            break
        for f in feats:
            rows.append(f.get("attributes") or {})
        if len(feats) < page_size and not data.get("exceededTransferLimit"):
            break
        offset += len(feats)
    return rows


def _upsert_licenses(conn: Any, batch: list[tuple[Any, ...]]) -> None:
    if not batch:
        return
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO identity.nc_licenses (
                license_uid, source_id, state_fips, license_number,
                business_name, business_name_norm, canonical_key, dba_name,
                license_type, status, street_address, street_addr_norm,
                city, county_name, zip5, raw_attributes, retrieved_at
            )
            VALUES (%s, %s, '37', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
            ON CONFLICT (license_uid) DO UPDATE SET
                status = EXCLUDED.status,
                dba_name = COALESCE(EXCLUDED.dba_name, identity.nc_licenses.dba_name),
                raw_attributes = EXCLUDED.raw_attributes,
                retrieved_at = now()
            """,
            batch,
        )
    conn.commit()
    batch.clear()


def _safe_float(v: Any) -> float | None:
    try:
        f = float(v)
        return f if f != 0.0 else None
    except (TypeError, ValueError):
        return None


def ingest_nc_state_licenses(db: Database) -> dict[str, Any]:
    """Ingests NC DEQ Stormwater, Active UST, and Air Quality facility registries and matches them."""
    stats: dict[str, Any] = {
        "stormwater_ingested": 0,
        "ust_active_ingested": 0,
        "aq_facilities_ingested": 0,
        "matched_by_name": 0,
        "matched_by_spatial": 0,
        "matched_by_addr": 0,
        "aq_contacts_linked": 0,
    }

    batch: list[tuple[Any, ...]] = []
    # Keep point coordinates for fast PostGIS spatial matching to parcels
    point_coords: list[tuple[str, float, float]] = []

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            # 1. NC DEQ State Stormwater Permits (18,080 commercial/development sites)
            sw_rows = _paginate_arcgis(
                client,
                STORMWATER_URL,
                out_fields="PERMIT_NO,OWNER_TYPE,OWNER_NAME,OWNER_AFFIL,FACILITY,FACIL_ADDR,CITY,ZIP,COUNTY,PERMIT_TYP,STATUS,FAC_LATITU,FAC_LONGIT",
            )
            for a in sw_rows:
                bname = (a.get("OWNER_NAME") or a.get("FACILITY") or "").strip()
                if not bname:
                    continue
                pno = (a.get("PERMIT_NO") or "").strip()
                uid = "ncdeq_sw:" + hashlib.sha256(f"{pno}|{bname}|{a.get('FACILITY','')}".encode()).hexdigest()[:20]
                street = (a.get("FACIL_ADDR") or "").strip()
                zip5 = re.sub(r"[^0-9]", "", str(a.get("ZIP") or ""))[:5] or None
                lat = _safe_float(a.get("FAC_LATITU"))
                lon = _safe_float(a.get("FAC_LONGIT"))
                if lat and lon and 33.5 <= lat <= 36.8 and -84.5 <= lon <= -75.0:
                    point_coords.append((uid, lon, lat))
                batch.append(
                    (
                        uid, "ncdeq_stormwater", pno or None,
                        bname[:180], normalize_owner_name(bname) or bname.upper(), canonical_owner_key(bname),
                        (a.get("FACILITY") or "").strip()[:180] or None,
                        (a.get("PERMIT_TYP") or "stormwater").strip()[:80],
                        (a.get("STATUS") or "").strip()[:40] or None,
                        street[:180] or None, normalize_street_key(street),
                        (a.get("CITY") or "").strip().upper()[:60] or None,
                        (a.get("COUNTY") or "").strip().upper()[:60] or None,
                        zip5,
                        json.dumps({"owner_affil": a.get("OWNER_AFFIL"), "owner_type": a.get("OWNER_TYPE"), "lat": lat, "lon": lon}),
                    )
                )
                stats["stormwater_ingested"] += 1
                if len(batch) >= 2000:
                    _upsert_licenses(conn, batch)
            _upsert_licenses(conn, batch)

            # 2. NC DEQ Active UST Facilities (8,790 gas stations, c-stores, car wash/fuel sites)
            ust_rows = _paginate_arcgis(
                client,
                UST_ACTIVE_URL,
                out_fields="FACILID,FACILNAME,FACILADDRESS,FACILCITY,FACILZIP,FACILPHONE,FACILLATDEC,FACILLONGDEC,FACILOWNERTYPE,NUMREGTANKS",
            )
            for a in ust_rows:
                fname = (a.get("FACILNAME") or "").strip()
                fid = str(a.get("FACILID") or "").strip()
                if not fname:
                    continue
                uid = "ncdeq_ust:" + (fid or hashlib.sha256(f"{fname}|{a.get('FACILADDRESS','')}".encode()).hexdigest()[:18])
                street = (a.get("FACILADDRESS") or "").strip()
                zip5 = re.sub(r"[^0-9]", "", str(a.get("FACILZIP") or ""))[:5] or None
                lat = _safe_float(a.get("FACILLATDEC"))
                lon = _safe_float(a.get("FACILLONGDEC"))
                if lat and lon and 33.5 <= lat <= 36.8 and -84.5 <= lon <= -75.0:
                    point_coords.append((uid, lon, lat))
                batch.append(
                    (
                        uid, "ncdeq_ust_active", fid or None,
                        fname[:180], normalize_owner_name(fname) or fname.upper(), canonical_owner_key(fname),
                        fname[:180],
                        f"UST ({a.get('NUMREGTANKS') or 0} tanks)",
                        "active",
                        street[:180] or None, normalize_street_key(street),
                        (a.get("FACILCITY") or "").strip().upper()[:60] or None,
                        None,
                        zip5,
                        json.dumps({"phone": a.get("FACILPHONE"), "owner_type": a.get("FACILOWNERTYPE"), "num_reg_tanks": a.get("NUMREGTANKS"), "lat": lat, "lon": lon}),
                    )
                )
                stats["ust_active_ingested"] += 1
                if len(batch) >= 2000:
                    _upsert_licenses(conn, batch)
            _upsert_licenses(conn, batch)

            # 3. NC DEQ Air Quality Permitted Facilities (2,501 facilities with real contacts!)
            aq_rows = _paginate_arcgis(
                client,
                AQ_FACILITIES_URL,
                out_fields="EPA_FACILI,LOCATION_N,LOC_COUNTY,LOC_ADDR_L,LOC_CITY_N,LOC_ZIP,NAICS_CODE,AFFILIATE_,CONTACT_FI,CONTACT_LA,CONTACT_JO,CONTACT_PH,CONTACT_EM,LATITUDE,LONGITUDE,Facility_S",
            )
            for a in aq_rows:
                bname = str(a.get("LOCATION_N") or a.get("AFFILIATE_") or "").strip()
                if not bname or bname.isdigit():
                    continue
                fid = str(a.get("EPA_FACILI") or "").strip()
                uid = "ncdeq_aq:" + hashlib.sha256(f"{fid}|{bname}|{a.get('LOC_ADDR_L','')}".encode()).hexdigest()[:20]
                street = str(a.get("LOC_ADDR_L") or "").strip()
                zip5 = re.sub(r"[^0-9]", "", str(a.get("LOC_ZIP") or ""))[:5] or None
                lat = _safe_float(a.get("LATITUDE"))
                lon = _safe_float(a.get("LONGITUDE"))
                if lat and lon and 33.5 <= lat <= 36.8 and -84.5 <= lon <= -75.0:
                    point_coords.append((uid, lon, lat))
                contact_name = " ".join(str(x).strip() for x in (a.get("CONTACT_FI") or "", a.get("CONTACT_LA") or "") if x and str(x).strip())
                batch.append(
                    (
                        uid, "ncdeq_air_quality", fid or None,
                        bname[:180], normalize_owner_name(bname) or bname.upper(), canonical_owner_key(bname),
                        str(a.get("LOCATION_N") or "").strip()[:180] or None,
                        f"AirQuality NAICS {a.get('NAICS_CODE') or ''}".strip(),
                        str(a.get("Facility_S") or "active").strip()[:40],
                        street[:180] or None, normalize_street_key(street),
                        str(a.get("LOC_CITY_N") or "").strip().upper()[:60] or None,
                        str(a.get("LOC_COUNTY") or "").strip().upper()[:60] or None,
                        zip5,
                        json.dumps({
                            "contact_name": contact_name or None,
                            "contact_title": a.get("CONTACT_JO"),
                            "contact_phone": a.get("CONTACT_PH"),
                            "contact_email": a.get("CONTACT_EM"),
                            "naics": a.get("NAICS_CODE"),
                            "lat": lat, "lon": lon,
                        }),
                    )
                )
                stats["aq_facilities_ingested"] += 1
                if len(batch) >= 2000:
                    _upsert_licenses(conn, batch)
            _upsert_licenses(conn, batch)

        conn.execute("ANALYZE identity.nc_licenses")

        # Match Pass 1: Canonical entity name match (0.91 confidence)
        r_name = conn.execute(
            """
            WITH unique_ents AS (
                SELECT canonical_key, MIN(entity_id::text)::uuid AS entity_id
                FROM identity.entities
                WHERE state_fips = '37' AND canonical_key IS NOT NULL AND length(canonical_key) >= 6
                  AND entity_kind IN ('llc', 'corp', 'trust')
                GROUP BY canonical_key
                HAVING COUNT(*) <= 3
            )
            UPDATE identity.nc_licenses AS l
            SET matched_entity_id = u.entity_id, match_method = 'canonical_name_key', match_confidence = 0.910
            FROM unique_ents AS u
            WHERE l.state_fips = '37' AND l.canonical_key = u.canonical_key AND l.matched_entity_id IS NULL
            """
        )
        stats["matched_by_name"] = r_name.rowcount or 0

        # Match Pass 2: Fast PostGIS spatial containment for geocoded NC DEQ facilities -> parcel -> entity!
        if point_coords:
            conn.execute("CREATE TEMP TABLE tmp_lic_pts (license_uid TEXT PRIMARY KEY, lon DOUBLE PRECISION, lat DOUBLE PRECISION) ON COMMIT DROP")
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO tmp_lic_pts VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", point_coords)
            r_sp = conn.execute(
                """
                WITH hits AS (
                    SELECT DISTINCT ON (t.license_uid)
                        t.license_uid,
                        p.canonical_id,
                        e.entity_id
                    FROM tmp_lic_pts AS t
                    JOIN core.parcels_37 AS p
                      ON p.geom IS NOT NULL
                     AND ST_Contains(p.geom, ST_SetSRID(ST_MakePoint(t.lon, t.lat), 4326))
                    LEFT JOIN identity.entities AS e
                      ON e.state_fips = '37' AND e.entity_name_norm = p.owner_name_norm
                    ORDER BY t.license_uid, p.assessed_total DESC NULLS LAST
                )
                UPDATE identity.nc_licenses AS l
                SET
                    matched_canonical_id = COALESCE(l.matched_canonical_id, h.canonical_id),
                    matched_entity_id = COALESCE(l.matched_entity_id, h.entity_id),
                    match_method = COALESCE(l.match_method, 'spatial_parcel_contains'),
                    match_confidence = COALESCE(l.match_confidence, 0.870)
                FROM hits AS h
                WHERE l.license_uid = h.license_uid
                  AND (l.matched_canonical_id IS NULL OR l.matched_entity_id IS NULL)
                """
            )
            stats["matched_by_spatial"] = r_sp.rowcount or 0

        # Match Pass 3: Street address + ZIP5 fallback
        r_addr = conn.execute(
            """
            WITH p_addr AS (
                SELECT DISTINCT ON (upper(regexp_replace(trim(p.situs_address), '[^A-Za-z0-9 ]', ' ', 'g')), p.situs_zip5)
                    upper(regexp_replace(trim(p.situs_address), '[^A-Za-z0-9 ]', ' ', 'g')) AS saddr,
                    p.situs_zip5 AS zip5,
                    p.canonical_id,
                    e.entity_id
                FROM core.parcels_37 AS p
                LEFT JOIN identity.entities AS e
                  ON e.state_fips = '37' AND e.entity_name_norm = p.owner_name_norm
                WHERE p.situs_address IS NOT NULL AND length(trim(p.situs_address)) >= 8 AND p.situs_zip5 IS NOT NULL
                ORDER BY upper(regexp_replace(trim(p.situs_address), '[^A-Za-z0-9 ]', ' ', 'g')), p.situs_zip5, p.assessed_total DESC NULLS LAST
            )
            UPDATE identity.nc_licenses AS l
            SET
                matched_canonical_id = COALESCE(l.matched_canonical_id, pa.canonical_id),
                matched_entity_id = COALESCE(l.matched_entity_id, pa.entity_id),
                match_method = COALESCE(l.match_method, 'situs_street_zip5'),
                match_confidence = COALESCE(l.match_confidence, 0.840)
            FROM p_addr AS pa
            WHERE l.state_fips = '37'
              AND l.street_addr_norm = pa.saddr
              AND l.zip5 = pa.zip5
              AND (l.matched_canonical_id IS NULL OR l.matched_entity_id IS NULL)
            """
        )
        stats["matched_by_addr"] = r_addr.rowcount or 0

        # Extract real Air Quality contact persons onto matched entities!
        aq_contacts = conn.execute(
            """
            SELECT matched_entity_id::text AS eid, license_uid, city, zip5, raw_attributes
            FROM identity.nc_licenses
            WHERE source_id = 'ncdeq_air_quality' AND matched_entity_id IS NOT NULL
              AND COALESCE(raw_attributes->>'contact_name', '') <> ''
            """
        ).fetchall()
        for cr in aq_contacts:
            ra = cr["raw_attributes"] or {}
            cname = (ra.get("contact_name") or "").strip()
            pkey = canonical_person_key(cname)
            if not pkey:
                continue
            pnorm = re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", cname.upper())).strip()
            pid = conn.execute(
                """
                INSERT INTO identity.persons (
                    state_fips, full_name, full_name_norm, canonical_name_key,
                    primary_city, primary_state, primary_zip5, occupation,
                    confidence, source_id, redistribution_policy, updated_at
                )
                VALUES ('37', %s, %s, %s, %s, 'NC', %s, %s, 0.860, 'ncdeq_air_quality', 'public_unrestricted', now())
                ON CONFLICT (state_fips, canonical_name_key, COALESCE(primary_zip5, ''))
                DO UPDATE SET occupation = COALESCE(identity.persons.occupation, EXCLUDED.occupation), updated_at = now()
                RETURNING person_id::text AS pid
                """,
                (cname, pnorm, pkey, cr["city"], cr["zip5"], (ra.get("contact_title") or "")[:100] or None),
            ).fetchone()["pid"]
            conn.execute(
                """
                INSERT INTO identity.edges (
                    state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                    evidence_tier, confidence, source_id, redistribution_policy, evidence_json
                )
                VALUES ('37', 'person', %s, 'entity', %s, 'NC_LICENSE_LINK',
                        'strong_corroboration', 0.860, 'ncdeq_air_quality', 'public_unrestricted', %s::jsonb)
                ON CONFLICT DO NOTHING
                """,
                (pid, cr["eid"], json.dumps({"title": ra.get("contact_title"), "phone": ra.get("contact_phone"), "email": ra.get("contact_email")})),
            )
            stats["aq_contacts_linked"] += 1

        conn.commit()

    return stats
