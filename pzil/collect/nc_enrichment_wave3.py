"""NC-First Wave 3 Live Enrichment Engine (Health, NFIP Bulk, Amenities, Districts,
Contractors, Owner Portfolios, Composite AVM & Deal Score).

Completes Propzilla 583/620-field parity + §6.12 intelligence layers on NC ($0 public sources):
  1. `cdc_svi`              — CDC/ATSDR SVI 2022 Census Tracts -> `enrichment.tract_intel`
  2. `cdc_places`           — CDC PLACES 2024 Census Tracts (8 health metrics) -> `enrichment.tract_intel`
  3. `cms_healthcare`       — CMS Hospitals & Nursing Homes -> `enrichment.zip_intel`
  4. `nfip_bulk`            — OpenFEMA v3 NFIP Bulk Parquet (DuckDB aggregation) -> `enrichment.tract_intel`
  5. `nc_amenities`         — NC OneMap Schools, Colleges, Hospitals, EMS -> `enrichment.amenities`
  6. `tiger_districts`      — Census TIGERweb Congressional, State Senate/House, School Districts -> `enrichment.districts`
  7. `contractors`          — Derived Contractor Profiles from 1.25M live NC permits -> `enrichment.contractor_profiles`
  8. `owner_portfolios`     — Derived Owner Portfolios across 5.5M+ NC parcels -> `enrichment.owner_portfolios`
  9. `parcel_wave3_scoring` — County-by-county PostGIS Amenities/Districts + Portfolio + Composite AVM & Deal Score -> `enrichment.parcel_intel`
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
import time
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import httpx

from pzil.collect.http import PoliteHttpClient
from pzil.collect.nc_enrichment_wave1 import (
    STATE_FIPS_TO_ABBR,
    _clean_str,
    _paginate_arcgis_geojson,
    _to_float,
    _to_int,
)
from pzil.db import Database

log = logging.getLogger(__name__)

# Verified HTTP 200 $0 public URLs
CDC_SVI_2022_TRACTS_URL = "https://onemap.cdc.gov/OneMapServices/rest/services/SVI/CDC_ATSDR_Social_Vulnerability_Index_2022_USA/MapServer/2/query"
CDC_PLACES_2024_URL = "https://data.cdc.gov/resource/cwsq-ngmh.json"
CMS_HOSPITALS_URL = "https://data.cms.gov/provider-data/api/1/datastore/query/xubh-q36u/0"
CMS_NURSING_HOMES_URL = "https://data.cms.gov/provider-data/api/1/datastore/query/4pq5-n9py/0"
OPENFEMA_NFIP_PARQUET_URL = "https://www.fema.gov/about/reports-and-data/openfema/v3/NfipClaimsV3.parquet"

NCONEMAP_SCHOOLS_URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Education/MapServer/3/query"
NCONEMAP_COLLEGES_URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Education/MapServer/0/query"
NCONEMAP_HOSPITALS_URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Health/MapServer/0/query"
NCONEMAP_EMS_URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Emergency_Services/MapServer/0/query"

TIGERWEB_CONG_119_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Legislative/MapServer/8/query"
TIGERWEB_SENATE_2024_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Legislative/MapServer/9/query"
TIGERWEB_HOUSE_2024_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Legislative/MapServer/10/query"
TIGERWEB_SCHOOL_UNIFIED_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/School/MapServer/0/query"

PLACES_MEASURE_MAP: dict[str, str] = {
    "OBESITY": "places_obesity_pct",
    "DIABETES": "places_diabetes_pct",
    "CSMOKING": "places_smoking_pct",
    "DEPRESSION": "places_depression_pct",
    "ACCESS2": "places_uninsured_pct",
    "LPA": "places_inactivity_pct",
    "CASTHMA": "places_asthma_pct",
    "BPHIGH": "places_hypertension_pct",
}


def _clean_svi(v: Any) -> float | None:
    f = _to_float(v)
    if f is None or f < 0 or f > 1.0:
        return None
    return round(f, 4)


def classify_deal_tier(score: float | None) -> str | None:
    if score is None:
        return None
    if score >= 75.0:
        return "A"
    if score >= 60.0:
        return "B"
    if score >= 45.0:
        return "C"
    return "D"


def classify_portfolio_tier(parcel_count: int) -> tuple[str, bool]:
    if parcel_count >= 50:
        return "institutional", True
    if parcel_count >= 10:
        return "regional", True
    if parcel_count >= 2:
        return "multi_asset", False
    return "single", False


# ---------------------------------------------------------------------------
# Stage 1: CDC/ATSDR SVI 2022 Census Tracts
# ---------------------------------------------------------------------------
def stage_cdc_svi(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    feats = _paginate_arcgis_geojson(
        client,
        CDC_SVI_2022_TRACTS_URL,
        where=f"ST='{st}'",
        out_fields="FIPS,RPL_THEMES,RPL_THEME1,RPL_THEME2,RPL_THEME3,RPL_THEME4",
        return_geometry=False,
        page_size=1000,
        max_pages=20,
    )
    now = datetime.now(timezone.utc)
    prov = json.dumps({"cdc_svi": {"source": "cdc_svi_2022_tracts", "retrieved_at": now.isoformat()}})
    updated = 0
    with db.connection() as conn:
        for f in feats:
            a = f.get("attributes") or {}
            geoid = _clean_str(a.get("FIPS"), 11)
            if not geoid or len(geoid) != 11:
                continue
            cur = conn.execute(
                """
                UPDATE enrichment.tract_intel
                SET svi_overall = %s,
                    svi_socioeconomic = %s,
                    svi_household = %s,
                    svi_minority = %s,
                    svi_housing_transport = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE tract_geoid = %s
                """,
                (
                    _clean_svi(a.get("RPL_THEMES")),
                    _clean_svi(a.get("RPL_THEME1")),
                    _clean_svi(a.get("RPL_THEME2")),
                    _clean_svi(a.get("RPL_THEME3")),
                    _clean_svi(a.get("RPL_THEME4")),
                    prov,
                    geoid,
                ),
            )
            updated += max(cur.rowcount, 0)
        conn.commit()
    return {"stage": "cdc_svi", "state_fips": st, "tracts_fetched": len(feats), "tracts_updated": updated}


# ---------------------------------------------------------------------------
# Stage 2: CDC PLACES 2024 Census Tracts (8 Health Indicators)
# ---------------------------------------------------------------------------
def stage_cdc_places(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    measures_in = ",".join(f"'{m}'" for m in PLACES_MEASURE_MAP)
    by_tract: dict[str, dict[str, float]] = defaultdict(dict)
    offset = 0
    raw_rows = 0
    while offset < 100_000:
        resp = client.get(
            CDC_PLACES_2024_URL,
            params={
                "$select": "locationname,measureid,data_value",
                "$where": f"stateabbr='{abbr}' AND measureid in({measures_in})",
                "$limit": 50000,
                "$offset": offset,
            },
        )
        batch = resp.json()
        if not batch:
            break
        for r in batch:
            tr = _clean_str(r.get("locationname"), 11)
            mid = str(r.get("measureid") or "").upper()
            val = _to_float(r.get("data_value"))
            col = PLACES_MEASURE_MAP.get(mid)
            if tr and len(tr) == 11 and col and val is not None:
                by_tract[tr][col] = round(val, 1)
                raw_rows += 1
        if len(batch) < 50000:
            break
        offset += len(batch)

    now = datetime.now(timezone.utc)
    prov = json.dumps({"cdc_places": {"source": "cdc_places_2024", "retrieved_at": now.isoformat()}})
    updated = 0
    with db.connection() as conn:
        for tr, vals in by_tract.items():
            cur = conn.execute(
                """
                UPDATE enrichment.tract_intel
                SET places_obesity_pct = %s,
                    places_diabetes_pct = %s,
                    places_smoking_pct = %s,
                    places_depression_pct = %s,
                    places_uninsured_pct = %s,
                    places_inactivity_pct = %s,
                    places_asthma_pct = %s,
                    places_hypertension_pct = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE tract_geoid = %s
                """,
                (
                    vals.get("places_obesity_pct"),
                    vals.get("places_diabetes_pct"),
                    vals.get("places_smoking_pct"),
                    vals.get("places_depression_pct"),
                    vals.get("places_uninsured_pct"),
                    vals.get("places_inactivity_pct"),
                    vals.get("places_asthma_pct"),
                    vals.get("places_hypertension_pct"),
                    prov,
                    tr,
                ),
            )
            updated += max(cur.rowcount, 0)
        conn.commit()
    return {"stage": "cdc_places", "state_fips": st, "observations": raw_rows, "tracts_updated": updated}


# ---------------------------------------------------------------------------
# Stage 3: CMS Hospitals & Nursing Homes (ZIP5 Grain)
# ---------------------------------------------------------------------------
def _paginate_cms(client: PoliteHttpClient, url: str, state_abbr: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while offset < 10_000:
        r = client.get(
            url,
            params={
                "limit": 500,
                "offset": offset,
                "conditions[0][property]": "state",
                "conditions[0][value]": state_abbr,
            },
        ).json()
        batch = r.get("results") or []
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < 500:
            break
        offset += len(batch)
    return rows


def stage_cms_healthcare(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    hospitals = _paginate_cms(client, CMS_HOSPITALS_URL, abbr)
    nhs = _paginate_cms(client, CMS_NURSING_HOMES_URL, abbr)

    h_by_zip: dict[str, dict[str, Any]] = defaultdict(lambda: {"cnt": 0, "ratings": [], "emerg": 0})
    for h in hospitals:
        z = re.sub(r"[^0-9]", "", str(h.get("zip_code") or ""))[:5]
        if len(z) != 5:
            continue
        h_by_zip[z]["cnt"] += 1
        rt = _to_float(h.get("hospital_overall_rating"))
        if rt is not None and 1.0 <= rt <= 5.0:
            h_by_zip[z]["ratings"].append(rt)
        if str(h.get("emergency_services") or "").strip().lower() == "yes":
            h_by_zip[z]["emerg"] += 1

    nh_by_zip: dict[str, dict[str, Any]] = defaultdict(lambda: {"cnt": 0, "beds": 0, "res": []})
    for n in nhs:
        z = re.sub(r"[^0-9]", "", str(n.get("zip_code") or ""))[:5]
        if len(z) != 5:
            continue
        nh_by_zip[z]["cnt"] += 1
        nh_by_zip[z]["beds"] += _to_int(n.get("number_of_certified_beds")) or 0
        res = _to_float(n.get("average_number_of_residents_per_day"))
        if res is not None and res >= 0:
            nh_by_zip[z]["res"].append(res)

    all_zips = sorted(set(h_by_zip) | set(nh_by_zip))
    now = datetime.now(timezone.utc)
    prov = json.dumps({"cms_healthcare": {"source": "cms_hospitals_and_nursing_homes", "retrieved_at": now.isoformat()}})
    with db.connection() as conn:
        for z in all_zips:
            hd = h_by_zip.get(z)
            nd = nh_by_zip.get(z)
            avg_r = round(sum(hd["ratings"]) / len(hd["ratings"]), 2) if (hd and hd["ratings"]) else None
            avg_res = round(sum(nd["res"]) / len(nd["res"]), 1) if (nd and nd["res"]) else None
            conn.execute(
                """
                INSERT INTO enrichment.zip_intel (
                    zip5, cms_hospital_count, cms_hospital_avg_rating, cms_emergency_hospitals,
                    cms_nh_count, cms_nh_beds_total, cms_nh_avg_residents, provenance, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
                ON CONFLICT (zip5) DO UPDATE SET
                    cms_hospital_count = EXCLUDED.cms_hospital_count,
                    cms_hospital_avg_rating = EXCLUDED.cms_hospital_avg_rating,
                    cms_emergency_hospitals = EXCLUDED.cms_emergency_hospitals,
                    cms_nh_count = EXCLUDED.cms_nh_count,
                    cms_nh_beds_total = EXCLUDED.cms_nh_beds_total,
                    cms_nh_avg_residents = EXCLUDED.cms_nh_avg_residents,
                    provenance = enrichment.zip_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (
                    z,
                    hd["cnt"] if hd else None,
                    avg_r,
                    hd["emerg"] if hd else None,
                    nd["cnt"] if nd else None,
                    nd["beds"] if nd else None,
                    avg_res,
                    prov,
                ),
            )
        conn.commit()
    return {
        "stage": "cms_healthcare",
        "state_fips": st,
        "hospitals": len(hospitals),
        "nursing_homes": len(nhs),
        "zips_updated": len(all_zips),
    }


# ---------------------------------------------------------------------------
# Stage 4: OpenFEMA v3 NFIP Flood Claims Bulk Parquet (DuckDB Aggregation)
# ---------------------------------------------------------------------------
def stage_nfip_bulk(db: Database, *, state_fips: str = "37", user_agent: str = "pzil/0.1") -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    cutoff_5y = date.today().year - 5

    # Download OpenFEMA bulk Parquet cleanly to a temporary file, then aggregate with DuckDB
    with tempfile.NamedTemporaryFile(suffix=".parquet", delete=True) as tmp:
        with httpx.Client(timeout=180.0, follow_redirects=True, headers={"User-Agent": user_agent}) as c:
            with c.stream("GET", OPENFEMA_NFIP_PARQUET_URL) as r:
                r.raise_for_status()
                for chunk in r.iter_bytes(chunk_size=1024 * 1024):
                    tmp.write(chunk)
        tmp.flush()

        rows = duckdb.sql(
            f"""
            SELECT
                LPAD(REGEXP_REPLACE(CAST(censusTract AS VARCHAR), '\\.0$', ''), 11, '0') AS tract_geoid,
                COUNT(*)::INT AS claim_cnt,
                ROUND(SUM(
                    COALESCE(amountPaidOnBuildingClaim, 0)
                    + COALESCE(amountPaidOnContentsClaim, 0)
                    + COALESCE(amountPaidOnIncreasedCostOfComplianceClaim, 0)
                ), 2) AS total_paid,
                COUNT(*) FILTER (WHERE yearOfLoss >= {cutoff_5y})::INT AS claims_5y,
                MAX(yearOfLoss)::INT AS latest_yr
            FROM read_parquet('{tmp.name}')
            WHERE state = '{abbr}'
              AND censusTract IS NOT NULL
            GROUP BY 1
            HAVING LENGTH(LPAD(REGEXP_REPLACE(CAST(censusTract AS VARCHAR), '\\.0$', ''), 11, '0')) = 11
            """
        ).fetchall()

    now = datetime.now(timezone.utc)
    prov = json.dumps({"openfema_nfip_bulk": {"source": "openfema_v3_parquet", "retrieved_at": now.isoformat()}})
    updated = 0
    total_claims = 0
    with db.connection() as conn:
        for tr, cnt, paid, c5, max_yr in rows:
            if not str(tr).startswith(st):
                continue
            avg_p = round(float(paid) / cnt, 2) if (paid is not None and cnt > 0) else None
            cur = conn.execute(
                """
                UPDATE enrichment.tract_intel
                SET nfip_claim_count = %s,
                    nfip_total_paid_usd = %s,
                    nfip_avg_paid_usd = %s,
                    nfip_claims_last_5y = %s,
                    nfip_latest_claim_year = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE tract_geoid = %s
                """,
                (int(cnt), float(paid or 0), avg_p, int(c5 or 0), int(max_yr) if max_yr else None, prov, str(tr)),
            )
            updated += max(cur.rowcount, 0)
            total_claims += int(cnt)
        conn.commit()
    return {"stage": "nfip_bulk", "state_fips": st, "total_claims_aggregated": total_claims, "tracts_updated": updated}


# ---------------------------------------------------------------------------
# Stage 5: NC OneMap Authoritative Amenities (Schools, Colleges, Hospitals, EMS)
# ---------------------------------------------------------------------------
def stage_nc_amenities(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    if st != "37":
        return {"stage": "nc_amenities", "state_fips": st, "skipped": "NC OneMap is NC-specific"}

    sources = [
        ("school", NCONEMAP_SCHOOLS_URL, ("SCHOOL_NAM", "SCH_NAME", "NAME", "FACILITY", "INSTNM")),
        ("college", NCONEMAP_COLLEGES_URL, ("NAME", "INSTNM", "COLLEGE", "FACILITY")),
        ("hospital", NCONEMAP_HOSPITALS_URL, ("FACILITY", "NAME", "HOSP_NAME", "HLTH_NAME")),
        ("ems", NCONEMAP_EMS_URL, ("NAME", "FACILITY", "AGENCY", "STATION")),
    ]
    counts: dict[str, int] = {}
    with db.connection() as conn:
        for cat, url, name_keys in sources:
            feats = _paginate_arcgis_geojson(
                client, url, where="1=1", out_fields="*", return_geometry=True, page_size=1000, max_pages=15
            )
            loaded = 0
            for idx, f in enumerate(feats):
                p = f.get("properties") or {}
                g = f.get("geometry") or {}
                coords = g.get("coordinates")
                if not coords or len(coords) < 2:
                    continue
                lon, lat = _to_float(coords[0]), _to_float(coords[1])
                if lon is None or lat is None or not (-85.0 <= lon <= -75.0 and 33.5 <= lat <= 37.0):
                    continue
                # Find best name attribute dynamically
                name = None
                for k in name_keys:
                    for pk, pv in p.items():
                        if pk.upper() == k and _clean_str(pv):
                            name = _clean_str(pv, 200)
                            break
                    if name:
                        break
                if not name:
                    for pk, pv in p.items():
                        if "NAME" in pk.upper() and _clean_str(pv):
                            name = _clean_str(pv, 200)
                            break
                name = name or f"NC {cat.title()} #{idx}"
                city = _clean_str(p.get("CITY") or p.get("MCITY") or p.get("PHYS_CITY"), 100)
                county = _clean_str(p.get("COUNTY") or p.get("CNTYNAME") or p.get("CO_NAME"), 100)
                oid = p.get("OBJECTID") or p.get("FID") or idx
                uid = f"37:{cat}:{oid}"
                conn.execute(
                    """
                    INSERT INTO enrichment.amenities (
                        amenity_uid, state_fips, category, name, city, county_name, source_id, retrieved_at, geom
                    )
                    VALUES (%s, '37', %s, %s, %s, %s, %s, now(), ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                    ON CONFLICT (amenity_uid) DO UPDATE SET
                        name = EXCLUDED.name,
                        city = EXCLUDED.city,
                        county_name = EXCLUDED.county_name,
                        retrieved_at = now(),
                        geom = EXCLUDED.geom
                    """,
                    (uid, cat, name, city, county, f"nconemap_{cat}", lon, lat),
                )
                loaded += 1
            counts[cat] = loaded
        conn.commit()
    return {"stage": "nc_amenities", "state_fips": st, **counts}


# ---------------------------------------------------------------------------
# Stage 6: Census TIGERweb Political & School Districts
# ---------------------------------------------------------------------------
def stage_tiger_districts(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    layers = [
        ("congressional", TIGERWEB_CONG_119_URL, "GEOID,BASENAME,NAME"),
        ("state_senate", TIGERWEB_SENATE_2024_URL, "GEOID,BASENAME,NAME"),
        ("state_house", TIGERWEB_HOUSE_2024_URL, "GEOID,BASENAME,NAME"),
        ("school_unified", TIGERWEB_SCHOOL_UNIFIED_URL, "GEOID,BASENAME,NAME"),
    ]
    counts: dict[str, int] = {}
    with db.connection() as conn:
        for kind, url, fields in layers:
            feats = _paginate_arcgis_geojson(
                client, url, where=f"STATE='{st}'", out_fields=fields, return_geometry=True, page_size=100, max_pages=20
            )
            loaded = 0
            for idx, f in enumerate(feats):
                p = f.get("properties") or {}
                g = f.get("geometry")
                if not g:
                    continue
                geoid = _clean_str(p.get("GEOID"), 40) or f"{st}_{idx}"
                base = _clean_str(p.get("BASENAME"), 80) or geoid
                name = _clean_str(p.get("NAME"), 160) or base
                if kind == "congressional":
                    code = f"{abbr}-{base.zfill(2)}" if base.isdigit() else f"{abbr}-{base}"
                elif kind == "state_senate":
                    code = f"{abbr}-SD-{base}"
                elif kind == "state_house":
                    code = f"{abbr}-HD-{base}"
                else:
                    code = name
                uid = f"{st}:{kind}:{geoid}"
                conn.execute(
                    """
                    INSERT INTO enrichment.districts (
                        district_uid, state_fips, district_kind, code, name, source_id, retrieved_at, geom
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, 'census_tigerweb', now(),
                        ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)), 3))
                    )
                    ON CONFLICT (district_uid) DO UPDATE SET
                        code = EXCLUDED.code,
                        name = EXCLUDED.name,
                        retrieved_at = now(),
                        geom = EXCLUDED.geom
                    """,
                    (uid, st, kind, code, name, json.dumps(g)),
                )
                loaded += 1
            counts[kind] = loaded
        conn.commit()
    return {"stage": "tiger_districts", "state_fips": st, **counts}


# ---------------------------------------------------------------------------
# Stage 7: Propzilla §6.12 Contractor Profiles (Derived from 1.25M Live Permits)
# ---------------------------------------------------------------------------
def stage_contractor_profiles(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.contractor_profiles WHERE state_fips = %s", (st,))
        cur = conn.execute(
            """
            WITH norm AS (
                SELECT
                    state_fips,
                    county_fips,
                    TRIM(contractor_name) AS raw_name,
                    UPPER(REGEXP_REPLACE(TRIM(contractor_name), '[^A-Za-z0-9 ]+', '', 'g')) AS cname_norm,
                    valuation,
                    work_class,
                    permit_type,
                    description,
                    issued_date
                FROM core.permits
                WHERE state_fips = %s
                  AND contractor_name IS NOT NULL
                  AND LENGTH(TRIM(contractor_name)) >= 3
                  AND UPPER(TRIM(contractor_name)) NOT IN ('OWNER', 'HOMEOWNER', 'SELF', 'N/A', 'NA', 'NONE', 'UNKNOWN', 'TBD')
            ),
            county_rank AS (
                SELECT cname_norm, county_fips, COUNT(*) AS c_cnt,
                       ROW_NUMBER() OVER (PARTITION BY cname_norm ORDER BY COUNT(*) DESC) AS rn
                FROM norm
                WHERE LENGTH(cname_norm) >= 3 AND county_fips IS NOT NULL
                GROUP BY cname_norm, county_fips
            )
            INSERT INTO enrichment.contractor_profiles (
                state_fips, contractor_name_norm, display_name, permit_count,
                total_valuation, avg_valuation, counties_count,
                new_construction_count, renovation_count,
                first_permit_date, latest_permit_date, top_county_fips, updated_at
            )
            SELECT
                %s,
                n.cname_norm,
                MAX(n.raw_name) AS display_name,
                COUNT(*)::int AS permit_count,
                SUM(n.valuation) FILTER (WHERE n.valuation > 0 AND n.valuation < 5000000000) AS total_valuation,
                ROUND(AVG(n.valuation) FILTER (WHERE n.valuation > 0 AND n.valuation < 5000000000)::numeric, 2) AS avg_valuation,
                COUNT(DISTINCT n.county_fips)::smallint AS counties_count,
                COUNT(*) FILTER (WHERE COALESCE(n.work_class, '') ILIKE '%%new%%' OR COALESCE(n.permit_type, '') ILIKE '%%new%%')::int AS new_cnt,
                COUNT(*) FILTER (WHERE COALESCE(n.work_class, '') ILIKE '%%alt%%' OR COALESCE(n.work_class, '') ILIKE '%%renovat%%' OR COALESCE(n.work_class, '') ILIKE '%%addit%%')::int AS reno_cnt,
                MIN(n.issued_date) AS first_dt,
                MAX(n.issued_date) AS latest_dt,
                MAX(cr.county_fips) AS top_county_fips,
                now()
            FROM norm AS n
            LEFT JOIN county_rank AS cr ON cr.cname_norm = n.cname_norm AND cr.rn = 1
            WHERE LENGTH(n.cname_norm) >= 3
            GROUP BY n.cname_norm
            HAVING COUNT(*) >= 2
            """,
            (st, st),
        )
        cnt = max(cur.rowcount, 0)
        conn.commit()
    return {"stage": "contractors", "state_fips": st, "contractor_profiles_built": cnt}


# ---------------------------------------------------------------------------
# Stage 8: Propzilla §6.12 Owner Portfolios (Derived across all NC Parcels)
# ---------------------------------------------------------------------------
def stage_owner_portfolios(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.owner_portfolios WHERE state_fips = %s", (st,))
        cur = conn.execute(
            """
            WITH agg AS (
                SELECT
                    owner_name_norm,
                    MAX(owner_name) AS display_name,
                    MAX(owner_type) AS owner_type,
                    COUNT(*)::int AS parcel_count,
                    COUNT(DISTINCT county_fips)::smallint AS counties_count,
                    SUM(assessed_total) FILTER (WHERE assessed_total > 0 AND assessed_total < 50000000000) AS total_assessed,
                    ROUND(SUM(lot_acres) FILTER (WHERE lot_acres > 0 AND lot_acres < 1000000)::numeric, 2) AS total_acres,
                    COUNT(*) FILTER (WHERE is_absentee IS TRUE)::int AS absentee_count,
                    MODE() WITHIN GROUP (ORDER BY county_fips) AS top_county_fips
                FROM core.parcels
                WHERE state_fips = %s
                  AND owner_name_norm IS NOT NULL
                  AND LENGTH(owner_name_norm) >= 3
                GROUP BY owner_name_norm
                HAVING COUNT(*) >= 2
            )
            INSERT INTO enrichment.owner_portfolios (
                state_fips, owner_name_norm, display_name, owner_type,
                parcel_count, counties_count, total_assessed_value, total_acres,
                absentee_count, portfolio_tier, is_institutional, top_county_fips, updated_at
            )
            SELECT
                %s,
                owner_name_norm,
                display_name,
                owner_type,
                parcel_count,
                counties_count,
                total_assessed,
                total_acres,
                absentee_count,
                CASE
                    WHEN parcel_count >= 50 THEN 'institutional'
                    WHEN parcel_count >= 10 THEN 'regional'
                    ELSE 'multi_asset'
                END,
                (parcel_count >= 10),
                top_county_fips,
                now()
            FROM agg
            """,
            (st, st),
        )
        cnt = max(cur.rowcount, 0)
        conn.commit()
    return {"stage": "owner_portfolios", "state_fips": st, "multi_asset_owners_built": cnt}


# ---------------------------------------------------------------------------
# Stage 9: County-by-County Amenities + Districts + Portfolios + Composite AVM & Deal Score
# ---------------------------------------------------------------------------
def stage_parcel_wave3_scoring(
    db: Database,
    *,
    state_fips: str = "37",
    county_fips: str | None = None,
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        if county_fips:
            counties = [county_fips.zfill(3)]
        else:
            counties = [
                r["county_fips"]
                for r in conn.execute(
                    "SELECT DISTINCT county_fips FROM enrichment.parcel_intel WHERE state_fips = %s ORDER BY county_fips",
                    (st,),
                ).fetchall()
            ]
        # Precompute county median single-parcel sale-to-assessed ratio (2022+ arms-length sales) for grounded AVM!
        ratio_rows = conn.execute(
            """
            SELECT
                county_fips,
                PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY last_sale_price / assessed_total) AS med_ratio,
                COUNT(*) AS sample_n
            FROM core.parcels
            WHERE state_fips = %s
              AND last_sale_date >= CURRENT_DATE - INTERVAL '36 months'
              AND last_sale_price >= 25000
              AND assessed_total >= 25000
              AND COALESCE(last_transfer_parcel_count, 1) = 1
              AND (last_sale_price / assessed_total) BETWEEN 0.5 AND 3.0
            GROUP BY county_fips
            HAVING COUNT(*) >= 30
            """,
            (st,),
        ).fetchall()
        county_ratios = {r["county_fips"]: (round(float(r["med_ratio"]), 4), int(r["sample_n"])) for r in ratio_rows}

    total_updated = 0
    for cf in counties:
        med_ratio, sample_n = county_ratios.get(cf, (1.15, 0))
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            # 1) Spatial KNN to NC OneMap Amenities (school, hospital, ems, college)
            cur = conn.execute(
                """
                UPDATE enrichment.parcel_intel AS pi
                SET nearest_school_mi = sub.sch_mi,
                    nearest_school_name = sub.sch_name,
                    nearest_hospital_mi = sub.hosp_mi,
                    nearest_hospital_name = sub.hosp_name,
                    nearest_ems_mi = sub.ems_mi,
                    nearest_ems_name = sub.ems_name,
                    nearest_college_mi = sub.col_mi,
                    nearest_college_name = sub.col_name,
                    updated_at = now()
                FROM (
                    SELECT
                        p.canonical_id,
                        ROUND((ST_Distance(p.centroid::geography, sc.geom::geography) / 1609.344)::numeric, 2) AS sch_mi,
                        sc.name AS sch_name,
                        ROUND((ST_Distance(p.centroid::geography, ho.geom::geography) / 1609.344)::numeric, 2) AS hosp_mi,
                        ho.name AS hosp_name,
                        ROUND((ST_Distance(p.centroid::geography, em.geom::geography) / 1609.344)::numeric, 2) AS ems_mi,
                        em.name AS ems_name,
                        ROUND((ST_Distance(p.centroid::geography, co.geom::geography) / 1609.344)::numeric, 2) AS col_mi,
                        co.name AS col_name
                    FROM core.parcels AS p
                    LEFT JOIN LATERAL (
                        SELECT name, geom FROM enrichment.amenities WHERE state_fips = %s AND category = 'school' ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS sc ON p.centroid IS NOT NULL
                    LEFT JOIN LATERAL (
                        SELECT name, geom FROM enrichment.amenities WHERE state_fips = %s AND category = 'hospital' ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS ho ON p.centroid IS NOT NULL
                    LEFT JOIN LATERAL (
                        SELECT name, geom FROM enrichment.amenities WHERE state_fips = %s AND category = 'ems' ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS em ON p.centroid IS NOT NULL
                    LEFT JOIN LATERAL (
                        SELECT name, geom FROM enrichment.amenities WHERE state_fips = %s AND category = 'college' ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS co ON p.centroid IS NOT NULL
                    WHERE p.state_fips = %s AND p.county_fips = %s AND p.centroid IS NOT NULL
                ) AS sub
                WHERE pi.canonical_id = sub.canonical_id
                """,
                (st, st, st, st, st, cf),
            )
            total_updated += max(cur.rowcount, 0)

            # 2) Political & School Districts spatial join
            conn.execute(
                """
                UPDATE enrichment.parcel_intel AS pi
                SET congressional_district = sub.cd,
                    state_senate_district = sub.sd,
                    state_house_district = sub.hd,
                    school_district_name = sub.sch
                FROM (
                    SELECT
                        p.canonical_id,
                        (SELECT d.code FROM enrichment.districts d WHERE d.state_fips = %s AND d.district_kind = 'congressional' AND ST_Intersects(d.geom, p.centroid) LIMIT 1) AS cd,
                        (SELECT d.code FROM enrichment.districts d WHERE d.state_fips = %s AND d.district_kind = 'state_senate' AND ST_Intersects(d.geom, p.centroid) LIMIT 1) AS sd,
                        (SELECT d.code FROM enrichment.districts d WHERE d.state_fips = %s AND d.district_kind = 'state_house' AND ST_Intersects(d.geom, p.centroid) LIMIT 1) AS hd,
                        (SELECT d.name FROM enrichment.districts d WHERE d.state_fips = %s AND d.district_kind = 'school_unified' AND ST_Intersects(d.geom, p.centroid) LIMIT 1) AS sch
                    FROM core.parcels AS p
                    WHERE p.state_fips = %s AND p.county_fips = %s AND p.centroid IS NOT NULL
                ) AS sub
                WHERE pi.canonical_id = sub.canonical_id
                """,
                (st, st, st, st, st, cf),
            )

            # 3) Owner Portfolio + Grounded Composite AVM + Explainable Deal Score (0-100)
            conn.execute(
                """
                WITH calc AS (
                    SELECT
                        p.canonical_id,
                        COALESCE(op.parcel_count, 1) AS port_parcels,
                        COALESCE(op.total_assessed_value, p.assessed_total) AS port_assessed,
                        COALESCE(op.portfolio_tier, 'single') AS port_tier,
                        -- Grounded AVM: recent single-parcel sale indexed by ZHVI, else county sale/assessed ratio * assessed_total
                        CASE
                            WHEN p.last_sale_price >= 20000
                             AND COALESCE(p.last_transfer_parcel_count, 1) = 1
                             AND p.last_sale_date >= CURRENT_DATE - INTERVAL '36 months'
                            THEN LEAST(999999999999.0, ROUND((
                                p.last_sale_price * (1.0 + COALESCE(zi.zhvi_1y_pct, ci.fhfa_hpi_1y_pct, 3.0) / 100.0
                                * LEAST(3.0, GREATEST(0.0, (CURRENT_DATE - p.last_sale_date) / 365.25)))
                            )::numeric, 0))
                            WHEN p.assessed_total >= 5000
                            THEN LEAST(999999999999.0, ROUND((p.assessed_total * %s)::numeric, 0))
                            ELSE NULL
                        END AS avm_val,
                        CASE
                            WHEN p.last_sale_price >= 20000
                             AND COALESCE(p.last_transfer_parcel_count, 1) = 1
                             AND p.last_sale_date >= CURRENT_DATE - INTERVAL '36 months'
                            THEN 86.0
                            WHEN p.assessed_total >= 5000 AND %s >= 30 THEN 74.0
                            WHEN p.assessed_total >= 5000 THEN 62.0
                            ELSE NULL
                        END AS avm_conf,
                        CASE
                            WHEN p.last_sale_price >= 20000
                             AND COALESCE(p.last_transfer_parcel_count, 1) = 1
                             AND p.last_sale_date >= CURRENT_DATE - INTERVAL '36 months'
                            THEN 'recent_sale_indexed_zhvi'
                            WHEN p.assessed_total >= 5000 AND %s >= 30 THEN 'county_sales_ratio_x_assessed'
                            WHEN p.assessed_total >= 5000 THEN 'state_ratio_x_assessed'
                            ELSE NULL
                        END AS avm_meth,
                        p.assessed_total,
                        -- Explainable 0-100 Deal Score combining yield, market growth, safety, climate, incentives & motivation
                        LEAST(100.0, GREATEST(0.0, ROUND((
                            50.0
                            -- Rent yield & pricing momentum (+/-15)
                            + COALESCE(LEAST(10.0, GREATEST(-5.0, (pi.rent_yield_pct - 5.0) * 2.0)), 0.0)
                            + COALESCE(LEAST(6.0, GREATEST(-4.0, COALESCE(zi.zhvi_5y_pct, ci.fhfa_hpi_5y_pct, 25.0) / 12.0)), 0.0)
                            -- County growth & jobs (+6/-4)
                            + COALESCE(LEAST(6.0, GREATEST(-4.0, ci.pep_pop_growth_4y_pct * 0.8)), 0.0)
                            -- Traffic visibility bonus (+5)
                            + COALESCE(LEAST(5.0, (pi.vpd_visibility_score - 50.0) / 10.0), 0.0)
                            -- Safety & climate resilience (+/-10)
                            + COALESCE((ci.crime_score - 50.0) / 10.0, 0.0)
                            - COALESCE(GREATEST(0.0, (pi.climate_composite_score - 55.0) / 6.0), 0.0)
                            - (CASE WHEN p.is_sfha IS TRUE THEN 6.0 ELSE 0.0 END)
                            - (CASE WHEN pi.has_superfund_nearby IS TRUE THEN 5.0 ELSE 0.0 END)
                            -- Tax incentives & owner motivation signals (+14 max)
                            + (CASE WHEN ti.is_opportunity_zone IS TRUE THEN 5.0 ELSE 0.0 END)
                            + (CASE WHEN ti.is_lihtc_qct IS TRUE THEN 3.0 ELSE 0.0 END)
                            + (CASE WHEN pi.is_redevelopment_candidate IS TRUE THEN 4.0 ELSE 0.0 END)
                            + (CASE WHEN pi.is_long_hold IS TRUE AND p.is_absentee IS TRUE THEN 4.0
                                    WHEN p.is_absentee IS TRUE OR pi.is_long_hold IS TRUE THEN 2.0 ELSE 0.0 END)
                        )::numeric, 1))) AS d_score
                    FROM core.parcels AS p
                    JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = p.canonical_id
                    LEFT JOIN enrichment.owner_portfolios AS op
                      ON op.state_fips = p.state_fips AND op.owner_name_norm = p.owner_name_norm
                    LEFT JOIN enrichment.tract_intel AS ti ON ti.tract_geoid = p.census_tract_geoid
                    LEFT JOIN enrichment.zip_intel AS zi ON zi.zip5 = p.situs_zip5
                    LEFT JOIN enrichment.county_intel AS ci ON ci.county_geoid = (p.state_fips || p.county_fips)
                    WHERE p.state_fips = %s AND p.county_fips = %s
                )
                UPDATE enrichment.parcel_intel AS pi
                SET owner_portfolio_parcels = c.port_parcels,
                    owner_portfolio_assessed_total = c.port_assessed,
                    owner_portfolio_tier = c.port_tier,
                    avm_value = c.avm_val,
                    avm_confidence = c.avm_conf,
                    avm_method = c.avm_meth,
                    avm_vs_assessed_pct = CASE
                        WHEN c.avm_val IS NOT NULL AND c.assessed_total > 0
                        THEN LEAST(999.99, GREATEST(-999.99, ROUND(((c.avm_val - c.assessed_total) / c.assessed_total * 100.0)::numeric, 2)))
                        ELSE NULL
                    END,
                    deal_score = c.d_score,
                    deal_tier = CASE
                        WHEN c.d_score >= 75.0 THEN 'A'
                        WHEN c.d_score >= 60.0 THEN 'B'
                        WHEN c.d_score >= 45.0 THEN 'C'
                        ELSE 'D'
                    END,
                    updated_at = now()
                FROM calc AS c
                WHERE pi.canonical_id = c.canonical_id
                """,
                (med_ratio, sample_n, sample_n, st, cf),
            )
            conn.commit()
            print(f"  [wave3_scoring] {st}-{cf}: {max(cur.rowcount, 0)} parcels scored (AVM ratio={med_ratio}, n={sample_n})", flush=True)

    return {
        "stage": "parcel_wave3_scoring",
        "state_fips": st,
        "counties_processed": len(counties),
        "parcels_scored": total_updated,
    }


def run_wave3_pipeline(
    db: Database,
    *,
    state_fips: str = "37",
    stages: list[str] | None = None,
    county_fips: str | None = None,
    user_agent: str = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)",
) -> dict[str, Any]:
    all_stages = [
        "cdc_svi",
        "cdc_places",
        "cms_healthcare",
        "nfip_bulk",
        "nc_amenities",
        "tiger_districts",
        "contractors",
        "owner_portfolios",
        "parcel_wave3_scoring",
    ]
    selected = stages if stages else all_stages
    results: dict[str, Any] = {"state_fips": state_fips.zfill(2), "stages": {}}

    with PoliteHttpClient(user_agent=user_agent, timeout_sec=90.0, min_interval_sec=0.12) as client:
        for stg in selected:
            t0 = time.monotonic()
            if stg == "cdc_svi":
                res = stage_cdc_svi(db, client, state_fips=state_fips)
            elif stg == "cdc_places":
                res = stage_cdc_places(db, client, state_fips=state_fips)
            elif stg == "cms_healthcare":
                res = stage_cms_healthcare(db, client, state_fips=state_fips)
            elif stg == "nfip_bulk":
                res = stage_nfip_bulk(db, state_fips=state_fips, user_agent=user_agent)
            elif stg == "nc_amenities":
                res = stage_nc_amenities(db, client, state_fips=state_fips)
            elif stg == "tiger_districts":
                res = stage_tiger_districts(db, client, state_fips=state_fips)
            elif stg == "contractors":
                res = stage_contractor_profiles(db, state_fips=state_fips)
            elif stg == "owner_portfolios":
                res = stage_owner_portfolios(db, state_fips=state_fips)
            elif stg == "parcel_wave3_scoring":
                res = stage_parcel_wave3_scoring(db, state_fips=state_fips, county_fips=county_fips)
            else:
                res = {"stage": stg, "error": f"Unknown stage: {stg}"}
            res["elapsed_s"] = round(time.monotonic() - t0, 2)
            results["stages"][stg] = res
            print(json.dumps({stg: res}, default=str), flush=True)
    return results
