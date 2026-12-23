"""Collectors for Local Historic Districts (HDO), Mecklenburg CAMA Building Conditions,
Community Floodplain, and Accela New-Build / Demolition Permit Blueprints.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from typing import Any

import httpx

from pzil.db import Database

MECKGIS_BASE = "https://meckgis.mecklenburgcountync.gov/server/rest/services"
CLT_GIS_BASE = "https://gis.charlottenc.gov/arcgis/rest/services"

CLT_HDC_STANDARDS_URL = "https://www.charlottenc.gov/files/assets/document-resources/planning/historic-districts/historic-district-design-standards.pdf"
CLT_HDC_AGENDAS_URL = "https://www.charlottenc.gov/Planning-Design-and-Development/Historic-Districts/HDC-Agendas"
MECK_ACCELA_URL = "https://webpermit.mecklenburgcountync.gov/"


def _clean_str(val: Any, max_len: int = 200) -> str | None:
    if val is None:
        return None
    s = " ".join(str(val).strip().split())
    if not s or s.upper() in ("NONE", "NULL", "N/A", "NA"):
        return None
    return s[:max_len]


def _to_int(val: Any) -> int | None:
    if val is None or val == "":
        return None
    try:
        v = int(round(float(str(val).replace(",", "").strip())))
        return v
    except Exception:
        return None


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except Exception:
        return None


def _epoch_ms_to_date(val: Any) -> str | None:
    if val is None or val == "":
        return None
    try:
        ms = float(val)
        if ms <= 0:
            return None
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).date().isoformat()
    except Exception:
        return None


def ingest_local_historic_districts(db: Database) -> dict[str, Any]:
    """Ingest Charlotte/Mecklenburg official HDO polygons, surveyed contributing parcels,
    local landmarks, and sync ALL NC Local Historic District zoning overlays into enrichment.local_historic_parcels.
    """
    stats = {"districts": 0, "surveyed_parcels": 0, "local_landmarks": 0, "hdo_parcels_total": 0}

    with httpx.Client(timeout=30.0) as client:
        # 1. Official 8 Charlotte Local Historic District polygons
        r_hd = client.get(
            f"{MECKGIS_BASE}/HistoricDistricts/MapServer/0/query",
            params={"where": "1=1", "outFields": "*", "outSR": "4326", "f": "geojson"},
        )
        r_hd.raise_for_status()
        hd_feats = r_hd.json().get("features") or []

        # 2. Charlotte 3,215 surveyed contributing historic parcels
        survey_rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            r_sp = client.get(
                f"{CLT_GIS_BASE}/PLN/HistoricDistrictParcels/MapServer/0/query",
                params={
                    "where": "1=1",
                    "outFields": "Parcel,Historic_District_Name,Survey_Code_1,SurveyHeight",
                    "returnGeometry": "false",
                    "resultOffset": str(offset),
                    "resultRecordCount": "2000",
                    "f": "json",
                },
            )
            r_sp.raise_for_status()
            d_sp = r_sp.json()
            feats = d_sp.get("features") or []
            for f in feats:
                a = f.get("attributes") or {}
                pid = _clean_str(a.get("Parcel"), 40)
                if pid:
                    survey_rows.append(
                        {
                            "parcel_id": pid,
                            "district_name": _clean_str(a.get("Historic_District_Name"), 120) or "Charlotte HDO",
                            "survey_code": _clean_str(a.get("Survey_Code_1"), 40),
                            "survey_height": _to_float(a.get("SurveyHeight")),
                        }
                    )
            if not d_sp.get("exceededTransferLimit") or len(feats) < 2000:
                break
            offset += len(feats)

        # 3. Mecklenburg Local Historic Landmarks
        r_lm = client.get(
            f"{MECKGIS_BASE}/LocalHistoricProperty/MapServer/0/query",
            params={"where": "1=1", "outFields": "*", "outSR": "4326", "f": "geojson"},
        )
        lm_feats = r_lm.json().get("features") or [] if r_lm.status_code == 200 else []

    with db.connection() as conn:
        for feat in hd_feats:
            props = feat.get("properties") or {}
            geom = feat.get("geometry")
            dname = _clean_str(props.get("districtname") or props.get("DISTRICTNAME") or props.get("NAME"), 120)
            if not dname or not geom:
                continue
            uid = f"clt_hdo:{dname.lower().replace(' ', '_')}"
            conn.execute(
                """
                INSERT INTO enrichment.local_historic_districts (
                    district_uid, state_fips, county_fips, municipality, district_name,
                    overlay_code, demo_delay_days, coa_required,
                    design_standards_url, agendas_url, source_id, geom, updated_at
                )
                VALUES (
                    %s, '37', '119', 'Charlotte', %s, 'HDO', 365, TRUE,
                    %s, %s, 'meckgis_historic_districts',
                    ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))), now()
                )
                ON CONFLICT (district_uid) DO UPDATE SET
                    district_name = EXCLUDED.district_name,
                    geom = EXCLUDED.geom,
                    updated_at = now()
                """,
                (uid, dname, CLT_HDC_STANDARDS_URL, CLT_HDC_AGENDAS_URL, json.dumps(geom)),
            )
            stats["districts"] += 1

        # Stage surveyed contributing parcels
        conn.execute("CREATE TEMP TABLE tmp_hdo_survey (parcel_id TEXT, district_name TEXT, survey_code TEXT, survey_height NUMERIC) ON COMMIT DROP")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO tmp_hdo_survey (parcel_id, district_name, survey_code, survey_height) VALUES (%s, %s, %s, %s)",
                [(r["parcel_id"], r["district_name"], r["survey_code"], r["survey_height"]) for r in survey_rows],
            )
        conn.execute("CREATE INDEX ON tmp_hdo_survey (parcel_id)")

        # Stage local historic landmark polygons/points
        conn.execute("CREATE TEMP TABLE tmp_hdo_landmarks (name TEXT, geom GEOMETRY(Geometry, 4326)) ON COMMIT DROP")
        for feat in lm_feats:
            geom = feat.get("geometry")
            props = feat.get("properties") or {}
            lname = _clean_str(props.get("NAME") or props.get("name") or props.get("PROPNAME") or "Local Historic Landmark", 160)
            if geom:
                conn.execute(
                    "INSERT INTO tmp_hdo_landmarks (name, geom) VALUES (%s, ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)))",
                    (lname, json.dumps(geom)),
                )
                stats["local_landmarks"] += 1
        conn.execute("CREATE INDEX ON tmp_hdo_landmarks USING GIST (geom)")

        # Step A: Fast index-driven candidate CTE (3 small index scans instead of full 5.7M parcel scan!)
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.local_historic_parcels WHERE state_fips = '37'")

        conn.execute(
            """
            WITH cand_ids AS (
                SELECT p.canonical_id
                FROM enrichment.local_historic_districts lhd
                JOIN core.parcels_37 p
                  ON p.county_fips = '119' AND p.centroid IS NOT NULL
                 AND lhd.geom && p.centroid AND ST_Intersects(lhd.geom, p.centroid)
                WHERE lhd.state_fips = '37' AND lhd.geom IS NOT NULL
                UNION
                SELECT p.canonical_id
                FROM tmp_hdo_survey s
                JOIN core.parcels_37 p
                  ON p.state_fips = '37' AND p.county_fips = '119' AND p.parcel_id = s.parcel_id
                UNION
                SELECT pz.canonical_id
                FROM zoning.parcel_zoning pz
                WHERE pz.state_fips = '37'
                  AND pz.overlay_codes IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM unnest(pz.overlay_codes) ov
                      WHERE ov ILIKE '%%HDO%%' OR ov ILIKE '%%HISTORIC%%' OR ov ILIKE 'HOD%%'
                  )
            )
            INSERT INTO enrichment.local_historic_parcels (
                canonical_id, state_fips, county_fips, municipality, district_name,
                overlay_code, zoning_raw_code, is_surveyed_contributing, is_local_landmark,
                survey_code, survey_height_ft, demo_stay_risk, demo_delay_days,
                design_standards_url, agendas_url, guidance_summary, source_id, updated_at
            )
            SELECT DISTINCT ON (p.canonical_id)
                p.canonical_id,
                '37',
                p.county_fips,
                COALESCE(lhd.municipality, INITCAP(COALESCE(p.situs_city, 'NC Municipality'))),
                COALESCE(s.district_name, lhd.district_name, 'Local Historic District'),
                CASE
                    WHEN 'HDO' = ANY(pz.overlay_codes) THEN 'HDO'
                    WHEN 'HDO-S' = ANY(pz.overlay_codes) THEN 'HDO-S'
                    ELSE COALESCE(pz.overlay_codes[1], 'HDO')
                END AS overlay_code,
                pz.raw_code,
                (s.parcel_id IS NOT NULL) AS is_surveyed_contributing,
                FALSE AS is_local_landmark,
                s.survey_code,
                s.survey_height,
                CASE
                    WHEN s.parcel_id IS NOT NULL THEN '365d_contributing_stay'
                    ELSE 'hdo_design_review'
                END AS demo_stay_risk,
                365,
                CASE WHEN p.county_fips = '119' THEN %s ELSE NULL END,
                CASE WHEN p.county_fips = '119' THEN %s ELSE NULL END,
                CASE
                    WHEN s.parcel_id IS NOT NULL THEN
                        'Surveyed contributing parcel (' || COALESCE(s.survey_code, 'HDO') || ') inside ' ||
                        COALESCE(s.district_name, lhd.district_name, 'Local Historic District') ||
                        ' (' || COALESCE(pz.raw_code, 'HDO') || '). Requires HDC Certificate of Appropriateness (COA); demolition subject to up to 365-day HDC stay.'
                    ELSE
                        'Inside ' || COALESCE(lhd.district_name, 'Local Historic District') ||
                        ' zoning overlay (' || COALESCE(pz.raw_code, 'HDO') ||
                        '). New builds & exterior changes require HDC COA design review; parcel not on contributing survey list (verify non-contributing status with HDC to avoid 365-day demo stay).'
                END,
                'clt_zoning_hdo_plus_survey',
                now()
            FROM cand_ids c
            JOIN core.parcels_37 p ON p.canonical_id = c.canonical_id
            LEFT JOIN zoning.parcel_zoning pz ON pz.canonical_id = p.canonical_id
            LEFT JOIN enrichment.local_historic_districts lhd
              ON lhd.state_fips = '37' AND lhd.geom IS NOT NULL AND p.centroid IS NOT NULL
             AND lhd.geom && p.centroid AND ST_Intersects(lhd.geom, p.centroid)
            LEFT JOIN tmp_hdo_survey s
              ON p.county_fips = '119' AND s.parcel_id = p.parcel_id
            ORDER BY p.canonical_id, (s.parcel_id IS NOT NULL) DESC, (lhd.district_uid IS NOT NULL) DESC
            ON CONFLICT (canonical_id) DO UPDATE SET
                district_name = EXCLUDED.district_name,
                zoning_raw_code = COALESCE(EXCLUDED.zoning_raw_code, enrichment.local_historic_parcels.zoning_raw_code),
                is_surveyed_contributing = EXCLUDED.is_surveyed_contributing,
                survey_code = COALESCE(EXCLUDED.survey_code, enrichment.local_historic_parcels.survey_code),
                survey_height_ft = COALESCE(EXCLUDED.survey_height_ft, enrichment.local_historic_parcels.survey_height_ft),
                demo_stay_risk = EXCLUDED.demo_stay_risk,
                guidance_summary = EXCLUDED.guidance_summary,
                updated_at = now()
            """,
            (CLT_HDC_STANDARDS_URL, CLT_HDC_AGENDAS_URL),
        )

        # Step B: Flag Mecklenburg Local Historic Landmarks
        conn.execute(
            """
            INSERT INTO enrichment.local_historic_parcels (
                canonical_id, state_fips, county_fips, municipality, district_name,
                overlay_code, is_surveyed_contributing, is_local_landmark,
                demo_stay_risk, demo_delay_days, design_standards_url, agendas_url,
                guidance_summary, source_id, updated_at
            )
            SELECT DISTINCT ON (p.canonical_id)
                p.canonical_id, '37', '119', 'Charlotte/Mecklenburg', lm.name,
                'LANDMARK', TRUE, TRUE, 'local_landmark', 365, %s, %s,
                'Designated Mecklenburg Local Historic Landmark (' || lm.name || '). Strict HLC Certificate of Appropriateness & 365-day demolition stay apply.',
                'meckgis_local_historic_landmark', now()
            FROM tmp_hdo_landmarks lm
            JOIN core.parcels_37 p
              ON p.county_fips = '119' AND p.geom IS NOT NULL
             AND p.geom && lm.geom AND ST_Intersects(p.geom, lm.geom)
            ORDER BY p.canonical_id
            ON CONFLICT (canonical_id) DO UPDATE SET
                is_local_landmark = TRUE,
                demo_stay_risk = 'local_landmark',
                guidance_summary = EXCLUDED.guidance_summary,
                updated_at = now()
            """,
            (CLT_HDC_STANDARDS_URL, CLT_HDC_AGENDAS_URL),
        )

        # Also sync enrichment.parcel_intel.is_historic_district for all local HDO parcels so legacy checks see them!
        conn.execute(
            """
            UPDATE enrichment.parcel_intel pi
            SET is_historic_district = TRUE,
                historic_site_name = COALESCE(pi.historic_site_name, lhp.district_name || ' (' || lhp.overlay_code || ')'),
                is_historic_landmark = (pi.is_historic_landmark OR lhp.is_local_landmark)
            FROM enrichment.local_historic_parcels lhp
            WHERE pi.canonical_id = lhp.canonical_id
            """
        )

        stats["surveyed_parcels"] = len(survey_rows)
        stats["hdo_parcels_total"] = conn.execute(
            "SELECT COUNT(*) AS n FROM enrichment.local_historic_parcels WHERE state_fips = '37'"
        ).fetchone()["n"]
        conn.commit()

    return stats


def ingest_mecklenburg_accela_blueprints(db: Database) -> dict[str, Any]:
    """Ingest Mecklenburg Accela New Construction, Demolition, and Addition permits with exact sqft & build costs."""
    fields = (
        "objectid,permit_number,parent_record_number,project_number,project_name,"
        "permit_type,type_of_work,permit_status,issue_date,completion_date,"
        "heated_square_feet,unheated_square_feet,total_square_feet,"
        "building_construction_cost_customer,building_construction_cost_system,"
        "number_of_units,zoning_code,construction_type,description_of_work,"
        "owner_name,cama_parcel_number,project_address,zip_code,latitude,longitude"
    )
    where = "type_of_work IN ('New', 'Demolition', 'Addition') OR permit_number LIKE 'RES-NEW-%' OR permit_number LIKE 'RES-DEM-%' OR permit_number LIKE 'COM-NEW-%'"

    rows: list[dict[str, Any]] = []
    last_oid = 0
    with httpx.Client(timeout=30.0) as client:
        while True:
            r = client.get(
                f"{MECKGIS_BASE}/AccelaAllPermits/MapServer/0/query",
                params={
                    "where": f"({where}) AND objectid > {last_oid}",
                    "outFields": fields,
                    "orderByFields": "objectid ASC",
                    "returnGeometry": "false",
                    "resultRecordCount": "2000",
                    "f": "json",
                },
            )
            r.raise_for_status()
            feats = r.json().get("features") or []
            if not feats:
                break
            for f in feats:
                a = f.get("attributes") or {}
                oid = int(a.get("objectid") or 0)
                if oid > last_oid:
                    last_oid = oid
                pnum = _clean_str(a.get("permit_number"), 64)
                if not pnum:
                    continue
                tow = (_clean_str(a.get("type_of_work"), 60) or "").lower()
                if "demo" in tow or "-dem-" in pnum.lower():
                    wcat = "demolition"
                elif "new" in tow or "-new-" in pnum.lower():
                    wcat = "new_build"
                elif "add" in tow:
                    wcat = "addition"
                else:
                    wcat = "major_alteration"

                h_sf = _to_int(a.get("heated_square_feet"))
                u_sf = _to_int(a.get("unheated_square_feet"))
                t_sf = _to_int(a.get("total_square_feet"))
                cost = _to_float(a.get("building_construction_cost_customer")) or _to_float(a.get("building_construction_cost_system"))
                if cost is not None and (cost <= 0 or cost > 2_000_000_000):
                    cost = None
                cpsf = round(cost / h_sf, 2) if (cost and h_sf and h_sf >= 250) else None
                lat = _to_float(a.get("latitude"))
                lon = _to_float(a.get("longitude"))
                if lat and lon and not (34.8 <= lat <= 35.7 and -81.3 <= lon <= -80.4):
                    lat, lon = None, None
                zip5 = _clean_str(a.get("zip_code"), 10)
                zip5 = zip5[:5] if zip5 and len(zip5) >= 5 and zip5[:5].isdigit() else None

                rows.append(
                    {
                        "permit_uid": f"meck_accela:{pnum}",
                        "parcel_id": _clean_str(a.get("cama_parcel_number"), 40),
                        "address": _clean_str(a.get("project_address"), 220),
                        "zip5": zip5,
                        "permit_number": pnum,
                        "parent_record_number": _clean_str(a.get("parent_record_number"), 64),
                        "project_number": _clean_str(a.get("project_number"), 64),
                        "project_name": _clean_str(a.get("project_name"), 180),
                        "work_category": wcat,
                        "permit_type": _clean_str(a.get("permit_type"), 80),
                        "type_of_work": _clean_str(a.get("type_of_work"), 80),
                        "permit_status": _clean_str(a.get("permit_status"), 80),
                        "issue_date": _epoch_ms_to_date(a.get("issue_date")),
                        "completion_date": _epoch_ms_to_date(a.get("completion_date")),
                        "heated_sqft": h_sf if (h_sf and h_sf > 0) else None,
                        "unheated_sqft": u_sf if (u_sf and u_sf > 0) else None,
                        "total_sqft": t_sf if (t_sf and t_sf > 0) else None,
                        "declared_cost_usd": round(cost, 2) if cost else None,
                        "cost_per_sqft": cpsf,
                        "units": _to_int(a.get("number_of_units")),
                        "zoning_code": _clean_str(a.get("zoning_code"), 40),
                        "construction_type": _clean_str(a.get("construction_type"), 80),
                        "description_of_work": _clean_str(a.get("description_of_work"), 600),
                        "owner_name": _clean_str(a.get("owner_name"), 160),
                        "accela_lookup_url": MECK_ACCELA_URL,
                        "latitude": lat,
                        "longitude": lon,
                    }
                )
            if len(feats) < 2000:
                break

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '300s'")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.new_build_blueprints (
                    permit_uid, state_fips, county_fips, parcel_id, address, zip5,
                    permit_number, parent_record_number, project_number, project_name,
                    work_category, permit_type, type_of_work, permit_status,
                    issue_date, completion_date, heated_sqft, unheated_sqft, total_sqft,
                    declared_cost_usd, cost_per_sqft, units, zoning_code, construction_type,
                    description_of_work, owner_name, accela_lookup_url,
                    latitude, longitude, geom, source_id, updated_at
                )
                VALUES (
                    %(permit_uid)s, '37', '119', %(parcel_id)s, %(address)s, %(zip5)s,
                    %(permit_number)s, %(parent_record_number)s, %(project_number)s, %(project_name)s,
                    %(work_category)s, %(permit_type)s, %(type_of_work)s, %(permit_status)s,
                    %(issue_date)s, %(completion_date)s, %(heated_sqft)s, %(unheated_sqft)s, %(total_sqft)s,
                    %(declared_cost_usd)s, %(cost_per_sqft)s, %(units)s, %(zoning_code)s, %(construction_type)s,
                    %(description_of_work)s, %(owner_name)s, %(accela_lookup_url)s,
                    %(latitude)s, %(longitude)s,
                    CASE WHEN %(longitude)s::float8 IS NOT NULL AND %(latitude)s::float8 IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%(longitude)s::float8, %(latitude)s::float8), 4326)
                         ELSE NULL END,
                    'meckgis_accela_permits', now()
                )
                ON CONFLICT (permit_uid) DO UPDATE SET
                    permit_status = EXCLUDED.permit_status,
                    issue_date = COALESCE(EXCLUDED.issue_date, enrichment.new_build_blueprints.issue_date),
                    completion_date = COALESCE(EXCLUDED.completion_date, enrichment.new_build_blueprints.completion_date),
                    heated_sqft = COALESCE(EXCLUDED.heated_sqft, enrichment.new_build_blueprints.heated_sqft),
                    declared_cost_usd = COALESCE(EXCLUDED.declared_cost_usd, enrichment.new_build_blueprints.declared_cost_usd),
                    cost_per_sqft = COALESCE(EXCLUDED.cost_per_sqft, enrichment.new_build_blueprints.cost_per_sqft),
                    description_of_work = COALESCE(EXCLUDED.description_of_work, enrichment.new_build_blueprints.description_of_work),
                    updated_at = now()
                """,
                rows,
            )

        # Match to core.parcels_37 by parcel_id first, then spatial point-in-polygon
        conn.execute(
            """
            UPDATE enrichment.new_build_blueprints nb
            SET canonical_id = p.canonical_id,
                geom = COALESCE(nb.geom, p.centroid),
                latitude = COALESCE(nb.latitude, p.latitude),
                longitude = COALESCE(nb.longitude, p.longitude)
            FROM core.parcels_37 p
            WHERE nb.county_fips = '119'
              AND nb.canonical_id IS NULL
              AND nb.parcel_id IS NOT NULL
              AND p.state_fips = '37'
              AND p.county_fips = '119'
              AND p.parcel_id = nb.parcel_id
            """
        )
        conn.execute(
            """
            UPDATE enrichment.new_build_blueprints nb
            SET canonical_id = p.canonical_id,
                parcel_id = COALESCE(nb.parcel_id, p.parcel_id)
            FROM core.parcels_37 p
            WHERE nb.county_fips = '119'
              AND nb.canonical_id IS NULL
              AND nb.geom IS NOT NULL
              AND p.state_fips = '37'
              AND p.county_fips = '119'
              AND p.geom IS NOT NULL
              AND p.geom && nb.geom
              AND ST_Covers(p.geom, nb.geom)
            """
        )
        matched = conn.execute(
            "SELECT COUNT(*) AS n FROM enrichment.new_build_blueprints WHERE canonical_id IS NOT NULL"
        ).fetchone()["n"]
        conn.commit()

    return {"fetched": len(rows), "matched_parcels": matched}


def ingest_mecklenburg_community_floodplain(db: Database) -> dict[str, Any]:
    """Flag Mecklenburg parcels intersecting stricter local Community Floodplain / Floodway."""
    with httpx.Client(timeout=45.0) as client:
        fp_geoms: list[tuple[str, str]] = []
        for svc, label in (("CommunityFloodplain", "community_floodplain"), ("CommunityFloodway", "community_floodway")):
            offset = 0
            while True:
                r = client.get(
                    f"{MECKGIS_BASE}/{svc}/MapServer/0/query",
                    params={
                        "where": "1=1",
                        "outFields": "OBJECTID",
                        "outSR": "4326",
                        "resultOffset": str(offset),
                        "resultRecordCount": "500",
                        "f": "geojson",
                    },
                )
                if r.status_code != 200:
                    break
                feats = r.json().get("features") or []
                for f in feats:
                    g = f.get("geometry")
                    if g:
                        fp_geoms.append((label, json.dumps(g)))
                if len(feats) < 500:
                    break
                offset += len(feats)

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("CREATE TEMP TABLE tmp_comm_fp (kind TEXT, geom GEOMETRY(Geometry, 4326)) ON COMMIT DROP")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO tmp_comm_fp (kind, geom) VALUES (%s, ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)))",
                fp_geoms,
            )
        conn.execute("CREATE INDEX ON tmp_comm_fp USING GIST (geom)")
        conn.execute("DELETE FROM enrichment.community_floodplain_flags WHERE county_fips = '119'")
        conn.execute(
            """
            INSERT INTO enrichment.community_floodplain_flags (
                canonical_id, state_fips, county_fips, in_community_floodplain, in_community_floodway, zone_label, updated_at
            )
            SELECT
                p.canonical_id, '37', '119',
                BOOL_OR(fp.kind = 'community_floodplain'),
                BOOL_OR(fp.kind = 'community_floodway'),
                CASE
                    WHEN BOOL_OR(fp.kind = 'community_floodway') THEN 'Community Floodway'
                    ELSE 'Community Floodplain'
                END,
                now()
            FROM tmp_comm_fp fp
            JOIN core.parcels_37 p
              ON p.county_fips = '119' AND p.geom IS NOT NULL
             AND p.geom && fp.geom AND ST_Intersects(p.geom, fp.geom)
            GROUP BY p.canonical_id
            """
        )
        n_flagged = conn.execute(
            "SELECT COUNT(*) AS n FROM enrichment.community_floodplain_flags WHERE county_fips = '119'"
        ).fetchone()["n"]
        conn.commit()
    return {"polygons": len(fp_geoms), "parcels_flagged": n_flagged}


def ingest_mecklenburg_cama_buildings(db: Database, *, max_rows: int | None = None) -> dict[str, Any]:
    """Ingest all Mecklenburg County CAMA physical building condition records (~443k rows) and backfill building_sqft."""
    fields = (
        "objectid,parcelid,buildingsequence,extwall,storyheight,buildingtype,"
        "buildingcategorydescription,foundation,internalwall,roofcover,heat,heatfuel,"
        "heat2description,frame,yearbuilt,effectiveyearbuilt,fullbath,halfbath,"
        "fireplaces,commercialunits,residentialunits,finishedarea,totalarea,bedrooms,"
        "grade,base_area,total_garage_area,total_carport_area"
    )

    by_parcel: dict[str, dict[str, Any]] = {}
    last_oid = 0
    fetched = 0

    with httpx.Client(timeout=30.0) as client:
        while True:
            r = client.get(
                f"{MECKGIS_BASE}/CamaDataTables/MapServer/1/query",
                params={
                    "where": f"objectid > {last_oid}",
                    "outFields": fields,
                    "orderByFields": "objectid ASC",
                    "returnGeometry": "false",
                    "resultRecordCount": "2000",
                    "f": "json",
                },
            )
            r.raise_for_status()
            feats = r.json().get("features") or []
            if not feats:
                break
            for f in feats:
                a = f.get("attributes") or {}
                oid = int(a.get("objectid") or 0)
                if oid > last_oid:
                    last_oid = oid
                fetched += 1
                pid = _clean_str(a.get("parcelid"), 40)
                if not pid:
                    continue

                fin = _to_int(a.get("finishedarea")) or 0
                tot = _to_int(a.get("totalarea")) or 0
                base_a = _to_int(a.get("base_area")) or 0
                gar = _to_int(a.get("total_garage_area")) or 0
                car = _to_int(a.get("total_carport_area")) or 0
                beds = _to_int(a.get("bedrooms")) or 0
                fb = _to_int(a.get("fullbath")) or 0
                hb = _to_int(a.get("halfbath")) or 0
                fp = _to_int(a.get("fireplaces")) or 0
                ru = _to_int(a.get("residentialunits")) or 0
                cu = _to_int(a.get("commercialunits")) or 0
                yb = _to_int(a.get("yearbuilt"))
                eyb = _to_int(a.get("effectiveyearbuilt"))
                if yb and not (1750 <= yb <= 2030):
                    yb = None
                if eyb and not (1750 <= eyb <= 2030):
                    eyb = None

                cur = by_parcel.get(pid)
                if cur is None:
                    by_parcel[pid] = {
                        "parcel_id": pid,
                        "building_count": 1,
                        "finished_sqft": fin,
                        "total_sqft": tot,
                        "base_area_sqft": base_a,
                        "garage_sqft": gar,
                        "carport_sqft": car,
                        "bedrooms": beds,
                        "full_baths": fb,
                        "half_baths": hb,
                        "story_height": _clean_str(a.get("storyheight"), 60),
                        "building_type": _clean_str(a.get("buildingtype"), 100),
                        "building_category": _clean_str(a.get("buildingcategorydescription"), 80),
                        "exterior_wall": _clean_str(a.get("extwall"), 100),
                        "interior_wall": _clean_str(a.get("internalwall"), 100),
                        "roof_cover": _clean_str(a.get("roofcover"), 100),
                        "foundation_type": _clean_str(a.get("foundation"), 80),
                        "frame_type": _clean_str(a.get("frame"), 80),
                        "heat_type": _clean_str(a.get("heat"), 80),
                        "heat_fuel": _clean_str(a.get("heatfuel"), 40),
                        "ac_type": _clean_str(a.get("heat2description"), 60),
                        "grade": _clean_str(a.get("grade"), 40),
                        "year_built": yb,
                        "effective_year_built": eyb,
                        "fireplaces": fp,
                        "residential_units": ru,
                        "commercial_units": cu,
                        "_primary_fin": fin,
                    }
                else:
                    cur["building_count"] += 1
                    cur["finished_sqft"] += fin
                    cur["total_sqft"] += tot
                    cur["base_area_sqft"] += base_a
                    cur["garage_sqft"] += gar
                    cur["carport_sqft"] += car
                    cur["bedrooms"] += beds
                    cur["full_baths"] += fb
                    cur["half_baths"] += hb
                    cur["fireplaces"] += fp
                    cur["residential_units"] += ru
                    cur["commercial_units"] += cu
                    if fin > cur["_primary_fin"]:
                        cur["_primary_fin"] = fin
                        for k, src_k in (
                            ("story_height", "storyheight"),
                            ("building_type", "buildingtype"),
                            ("building_category", "buildingcategorydescription"),
                            ("exterior_wall", "extwall"),
                            ("interior_wall", "internalwall"),
                            ("roof_cover", "roofcover"),
                            ("foundation_type", "foundation"),
                            ("frame_type", "frame"),
                            ("heat_type", "heat"),
                            ("heat_fuel", "heatfuel"),
                            ("ac_type", "heat2description"),
                            ("grade", "grade"),
                        ):
                            v = _clean_str(a.get(src_k), 100)
                            if v:
                                cur[k] = v
                        if yb:
                            cur["year_built"] = yb
                        if eyb:
                            cur["effective_year_built"] = eyb
            if len(feats) < 2000 or (max_rows and fetched >= max_rows):
                break

    # Compute deterministic condition & hazard flags and bulk-load via temp table -> join core.parcels_37
    staged: list[tuple[Any, ...]] = []
    for rec in by_parcel.values():
        yb = rec["year_built"]
        roof_u = (rec["roof_cover"] or "").upper()
        ext_u = (rec["exterior_wall"] or "").upper()
        fnd_u = (rec["foundation_type"] or "").upper()

        lead_flag = bool(yb and yb <= 1978)
        crawl_flag = "CRAWL" in fnd_u
        if "ASBESTOS" in roof_u or "ASBESTOS" in ext_u:
            asb_risk = "high"
        elif yb and yb <= 1978 and ("VINYL" in ext_u or "ALUMINUM" in ext_u or "WOOD" in ext_u):
            asb_risk = "high"
        elif yb and yb <= 1980:
            asb_risk = "moderate"
        else:
            asb_risk = "low"

        summary_parts = [
            f"{rec['finished_sqft']:,} sf" if rec["finished_sqft"] else None,
            f"{rec['bedrooms']}bd/{rec['full_baths']}ba" if (rec["bedrooms"] or rec["full_baths"]) else None,
            rec["story_height"],
            rec["grade"],
            f"Roof: {rec['roof_cover']}" if rec["roof_cover"] else None,
            f"Ext: {rec['exterior_wall']}" if rec["exterior_wall"] else None,
            f"Fnd: {rec['foundation_type']}" if rec["foundation_type"] else None,
        ]
        summary = " · ".join(x for x in summary_parts if x)[:320]

        staged.append(
            (
                rec["parcel_id"],
                min(32000, rec["building_count"]),
                rec["finished_sqft"] or None,
                rec["total_sqft"] or None,
                rec["base_area_sqft"] or None,
                rec["garage_sqft"] or None,
                rec["carport_sqft"] or None,
                min(32000, rec["bedrooms"]) if rec["bedrooms"] else None,
                min(32000, rec["full_baths"]) if rec["full_baths"] else None,
                min(32000, rec["half_baths"]) if rec["half_baths"] else None,
                rec["story_height"],
                rec["building_type"],
                rec["building_category"],
                rec["exterior_wall"],
                rec["interior_wall"],
                rec["roof_cover"],
                rec["foundation_type"],
                rec["frame_type"],
                rec["heat_type"],
                rec["heat_fuel"],
                rec["ac_type"],
                rec["grade"],
                yb,
                rec["effective_year_built"],
                min(32000, rec["fireplaces"]) if rec["fireplaces"] else None,
                min(32000, rec["residential_units"]) if rec["residential_units"] else None,
                min(32000, rec["commercial_units"]) if rec["commercial_units"] else None,
                asb_risk,
                lead_flag,
                crawl_flag,
                summary,
            )
        )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '300s'")
        conn.execute(
            """
            CREATE TEMP TABLE tmp_cama_bldg (
                parcel_id TEXT, building_count SMALLINT, finished_sqft INT, total_sqft INT,
                base_area_sqft INT, garage_sqft INT, carport_sqft INT, bedrooms SMALLINT,
                full_baths SMALLINT, half_baths SMALLINT, story_height TEXT, building_type TEXT,
                building_category TEXT, exterior_wall TEXT, interior_wall TEXT, roof_cover TEXT,
                foundation_type TEXT, frame_type TEXT, heat_type TEXT, heat_fuel TEXT, ac_type TEXT,
                grade TEXT, year_built SMALLINT, effective_year_built SMALLINT, fireplaces SMALLINT,
                residential_units SMALLINT, commercial_units SMALLINT, asbestos_era_risk TEXT,
                lead_paint_era_flag BOOLEAN, crawlspace_flag BOOLEAN, condition_summary TEXT
            ) ON COMMIT DROP
            """
        )
        with conn.cursor() as cur:
            with cur.copy(
                """
                COPY tmp_cama_bldg FROM STDIN
                """
            ) as copy:
                for row in staged:
                    copy.write_row(row)

        conn.execute("CREATE INDEX ON tmp_cama_bldg (parcel_id)")

        conn.execute(
            """
            INSERT INTO enrichment.parcel_building_conditions (
                canonical_id, state_fips, county_fips, parcel_id, building_count,
                finished_sqft, total_sqft, base_area_sqft, garage_sqft, carport_sqft,
                bedrooms, full_baths, half_baths, story_height, building_type, building_category,
                exterior_wall, interior_wall, roof_cover, foundation_type, frame_type,
                heat_type, heat_fuel, ac_type, grade, year_built, effective_year_built,
                fireplaces, residential_units, commercial_units,
                asbestos_era_risk, lead_paint_era_flag, crawlspace_flag, condition_summary,
                source_id, updated_at
            )
            SELECT
                p.canonical_id, '37', '119', t.parcel_id, t.building_count,
                t.finished_sqft, t.total_sqft, t.base_area_sqft, t.garage_sqft, t.carport_sqft,
                t.bedrooms, t.full_baths, t.half_baths, t.story_height, t.building_type, t.building_category,
                t.exterior_wall, t.interior_wall, t.roof_cover, t.foundation_type, t.frame_type,
                t.heat_type, t.heat_fuel, t.ac_type, t.grade, t.year_built, t.effective_year_built,
                t.fireplaces, t.residential_units, t.commercial_units,
                t.asbestos_era_risk, t.lead_paint_era_flag, t.crawlspace_flag, t.condition_summary,
                'meckgis_cama_buildings', now()
            FROM tmp_cama_bldg t
            JOIN core.parcels_37 p
              ON p.county_fips = '119' AND p.parcel_id = t.parcel_id
            ON CONFLICT (canonical_id) DO UPDATE SET
                building_count = EXCLUDED.building_count,
                finished_sqft = EXCLUDED.finished_sqft,
                total_sqft = EXCLUDED.total_sqft,
                base_area_sqft = EXCLUDED.base_area_sqft,
                garage_sqft = EXCLUDED.garage_sqft,
                carport_sqft = EXCLUDED.carport_sqft,
                bedrooms = EXCLUDED.bedrooms,
                full_baths = EXCLUDED.full_baths,
                half_baths = EXCLUDED.half_baths,
                story_height = EXCLUDED.story_height,
                building_type = EXCLUDED.building_type,
                building_category = EXCLUDED.building_category,
                exterior_wall = EXCLUDED.exterior_wall,
                interior_wall = EXCLUDED.interior_wall,
                roof_cover = EXCLUDED.roof_cover,
                foundation_type = EXCLUDED.foundation_type,
                frame_type = EXCLUDED.frame_type,
                heat_type = EXCLUDED.heat_type,
                heat_fuel = EXCLUDED.heat_fuel,
                ac_type = EXCLUDED.ac_type,
                grade = EXCLUDED.grade,
                year_built = EXCLUDED.year_built,
                effective_year_built = EXCLUDED.effective_year_built,
                fireplaces = EXCLUDED.fireplaces,
                residential_units = EXCLUDED.residential_units,
                commercial_units = EXCLUDED.commercial_units,
                asbestos_era_risk = EXCLUDED.asbestos_era_risk,
                lead_paint_era_flag = EXCLUDED.lead_paint_era_flag,
                crawlspace_flag = EXCLUDED.crawlspace_flag,
                condition_summary = EXCLUDED.condition_summary,
                updated_at = now()
            """
        )

        # Backfill core.parcels_37.building_sqft where null (unlocks better Comps, Rent AVM & Flip MAO!)
        res_bf = conn.execute(
            """
            UPDATE core.parcels_37 p
            SET building_sqft = c.finished_sqft,
                year_built = COALESCE(p.year_built, c.year_built)
            FROM enrichment.parcel_building_conditions c
            WHERE p.canonical_id = c.canonical_id
              AND p.county_fips = '119'
              AND c.finished_sqft IS NOT NULL
              AND c.finished_sqft > 0
              AND (p.building_sqft IS NULL OR p.building_sqft <= 0)
            """
        )
        matched = conn.execute(
            "SELECT COUNT(*) AS n FROM enrichment.parcel_building_conditions WHERE county_fips = '119'"
        ).fetchone()["n"]
        conn.commit()

    return {
        "rows_fetched": fetched,
        "unique_parcels_in_cama": len(by_parcel),
        "matched_parcels": matched,
        "building_sqft_backfilled": res_bf.rowcount or 0,
    }
