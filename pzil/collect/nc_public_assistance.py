"""Statewide NC Public Assistance, Subsidized Housing & Social Infrastructure Pipeline (Schema 37, $0 Public Data).

Ingests 7 authoritative public datasets for North Carolina:
  1. HUD Public Housing Developments (203) & Project-Based Section 8 / HUD Multifamily Assisted (913)
     with total/assisted units, occupancy %, REAC inspection scores, risk categories & client groups.
  2. HUD Housing Choice Vouchers (Section 8 HCV) by Tract (2,668 NC tracts) + Census ACS5 2023
     SNAP/Food Stamps (B22003), Cash Public Assistance/TANF (B19057), SSI (B19056), Medicaid (C27007),
     and Severe Rent Burden >=50% (B25070).
  3. USDA FNS SNAP / EBT Retailers (8,772 NC stores) bucketed into Supermarket vs. Convenience/Dollar
     to measure retail/cash-economy corridor composition.
  4. SAMHSA Behavioral Health, Substance & Opioid Treatment / Rescue Mission Locator (full NC).
  5. FEMA / HIFLD Correctional Facilities, Prisons & Jails (223 NC facilities).
  6. IRS Exempt Organizations BMF (eo_nc.csv — 60,020 NC non-profits):
     - Homeless shelters (NTEE L41), food banks/soup kitchens (K31/K30), & emergency social hubs
     - Land-Rich / Revenue-Light Churches & Non-Profits matched to core.parcels (off-market infill radar!)

Also exposes `lookup_parcel_public_assistance()` for instant (<15ms) parcel underwriting on 100% of NC.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import time
from typing import Any

import httpx

from pzil.db import Database

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; propzilla/0.1; +https://github.com/jdw2111/propzilla)"

HUD_PH_DEV_URL = (
    "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/"
    "Public_Housing_Developments/FeatureServer/0/query"
)
HUD_MF_ASSIST_URL = (
    "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/"
    "Multifamily_Properties_Assisted/FeatureServer/0/query"
)
HUD_HCV_TRACT_URL = (
    "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/"
    "Housing_Choice_Vouchers_by_Tract/FeatureServer/0/query"
)
USDA_SNAP_URL = (
    "https://services1.arcgis.com/RLQu0rK7h4kbsBq5/arcgis/rest/services/"
    "snap_retailer_location_data/FeatureServer/0/query"
)
FEMA_PRISONS_URL = (
    "https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/"
    "Prison_Points/FeatureServer/0/query"
)
SAMHSA_URL = "https://findtreatment.gov/locator/exportsAsJson/v2"
IRS_EO_NC_URL = "https://www.irs.gov/pub/irs-soi/eo_nc.csv"


def _to_float(v: Any) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if not s or s in ("-999", "-9999", "-999999", "-666666666", "NA", "N/A", ".", "None"):
        return None
    try:
        val = float(s)
        if val <= -999 or val == -666666666:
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


def _norm_addr_key(addr: str | None) -> str | None:
    if not addr:
        return None
    s = re.sub(r"[^A-Za-z0-9 ]", " ", addr.upper())
    s = re.sub(r"\s+", " ", s).strip()
    return s[:22] if len(s) >= 5 else None


def _paginate_arcgis(
    client: httpx.Client,
    url: str,
    *,
    where: str,
    out_fields: str = "*",
    fmt: str = "geojson",
    return_geometry: bool = True,
    page_size: int = 1000,
    max_pages: int = 25,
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
        time.sleep(0.12)
    return feats


# ---------------------------------------------------------------------------
# 1. HUD Public Housing Developments + HUD Multifamily Assisted (Section 8)
# ---------------------------------------------------------------------------

def ingest_nc_hud_assisted_housing(db: Database) -> dict[str, Any]:
    """Ingest NC HUD Public Housing Developments (203) & Project-Based Section 8 / MF Assisted (913)."""
    rows: list[dict[str, Any]] = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        # 1a. Public Housing Developments
        ph_feats = _paginate_arcgis(client, HUD_PH_DEV_URL, where="STD_ST='NC'", page_size=500, max_pages=5)
        for f in ph_feats:
            p = f.get("properties") or {}
            g = f.get("geometry") or {}
            coords = g.get("coordinates") if g.get("type") == "Point" else None
            lon = float(coords[0]) if coords and len(coords) >= 2 else _to_float(p.get("LON"))
            lat = float(coords[1]) if coords and len(coords) >= 2 else _to_float(p.get("LAT"))
            if lat is None or lon is None or not (33.5 <= lat <= 37.0 and -84.6 <= lon <= -75.2):
                continue
            dev_code = _clean_str(p.get("DEVELOPMENT_CODE")) or str(p.get("OBJECTID"))
            rows.append(
                {
                    "housing_uid": f"hud_ph_{dev_code}",
                    "program_type": "public_housing_dev",
                    "property_name": _clean_str(p.get("PROJECT_NAME")) or f"PHA Development {dev_code}",
                    "pha_or_owner_name": _clean_str(p.get("FORMAL_PARTICIPANT_NAME")),
                    "address": _clean_str(p.get("STD_ADDR")),
                    "city": _clean_str(p.get("STD_CITY")),
                    "zip5": _zip5(p.get("STD_ZIP5")),
                    "county_name": _clean_str(p.get("CNTY_NM2KX")),
                    "total_units": _to_int(p.get("TOTAL_DWELLING_UNITS")) or _to_int(p.get("TOTAL_UNITS")),
                    "assisted_units": _to_int(p.get("ACC_UNITS")) or _to_int(p.get("TOTAL_DWELLING_UNITS")),
                    "pct_occupied": _to_float(p.get("PCT_OCCUPIED")),
                    "reac_score": None,
                    "risk_category": _clean_str(p.get("PD_STATUS_TYPE_CODE")),
                    "client_group": "Public Housing",
                    "is_sec8": False,
                    "has_use_restriction": True,
                    "financing_type": "PHA Public Housing",
                    "critical_date_desc": None,
                    "latitude": lat,
                    "longitude": lon,
                }
            )

        # 1b. HUD Multifamily Assisted / Project-Based Section 8
        mf_feats = _paginate_arcgis(client, HUD_MF_ASSIST_URL, where="STD_ST='NC'", page_size=500, max_pages=5)
        for f in mf_feats:
            p = f.get("properties") or {}
            g = f.get("geometry") or {}
            coords = g.get("coordinates") if g.get("type") == "Point" else None
            lon = float(coords[0]) if coords and len(coords) >= 2 else _to_float(p.get("LON"))
            lat = float(coords[1]) if coords and len(coords) >= 2 else _to_float(p.get("LAT"))
            if lat is None or lon is None or not (33.5 <= lat <= 37.0 and -84.6 <= lon <= -75.2):
                continue
            pid = _clean_str(p.get("PROPERTY_ID")) or str(p.get("OBJECTID"))
            is_s8 = str(p.get("IS_SEC8_IND") or "").strip().upper() in ("Y", "1", "TRUE")
            has_ur = str(p.get("HAS_USE_RESTRICTION_IND") or "").strip().upper() in ("Y", "1", "TRUE")
            rows.append(
                {
                    "housing_uid": f"hud_mf_{pid}",
                    "program_type": "project_based_sec8" if is_s8 else "hud_mf_assisted",
                    "property_name": _clean_str(p.get("PROPERTY_NAME_TEXT")) or f"HUD Assisted {pid}",
                    "pha_or_owner_name": _clean_str(p.get("PROPERTY_CATEGORY_NAME")),
                    "address": _clean_str(p.get("ADDRESS_LINE1_TEXT")) or _clean_str(p.get("STD_ADDR")),
                    "city": _clean_str(p.get("PLACED_BASE_CITY_NAME_TEXT")) or _clean_str(p.get("STD_CITY")),
                    "zip5": _zip5(p.get("STD_ZIP5")),
                    "county_name": _clean_str(p.get("CNTY_NM2KX")),
                    "total_units": _to_int(p.get("TOTAL_UNIT_COUNT")),
                    "assisted_units": _to_int(p.get("TOTAL_ASSISTED_UNIT_COUNT")),
                    "pct_occupied": None,
                    "reac_score": _to_float(p.get("REAC_LAST_INSPECTION_SCORE")),
                    "risk_category": _clean_str(p.get("OPIIS_RISK_CATEGORY")),
                    "client_group": _clean_str(p.get("CLIENT_GROUP_NAME")) or _clean_str(p.get("CLIENT_GROUP_TYPE")),
                    "is_sec8": is_s8,
                    "has_use_restriction": has_ur,
                    "financing_type": _clean_str(p.get("PRIMARY_FINANCING_TYPE")),
                    "critical_date_desc": _clean_str(p.get("LAST_CRITICAL_DATE_DESC")),
                    "latitude": lat,
                    "longitude": lon,
                }
            )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_hud_assisted_housing WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_hud_assisted_housing (
                    housing_uid, state_fips, program_type, property_name, pha_or_owner_name,
                    address, city, zip5, county_name, total_units, assisted_units,
                    pct_occupied, reac_score, risk_category, client_group,
                    is_sec8, has_use_restriction, financing_type, critical_date_desc,
                    latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(housing_uid)s, '37', %(program_type)s, %(property_name)s, %(pha_or_owner_name)s,
                    %(address)s, %(city)s, %(zip5)s, %(county_name)s, %(total_units)s, %(assisted_units)s,
                    %(pct_occupied)s, %(reac_score)s, %(risk_category)s, %(client_group)s,
                    %(is_sec8)s, %(has_use_restriction)s, %(financing_type)s, %(critical_date_desc)s,
                    %(latitude)s, %(longitude)s, ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326), now()
                )
                ON CONFLICT (housing_uid) DO NOTHING
                """,
                rec,
            )

    return {
        "nc_hud_assisted_housing": len(rows),
        "public_housing_devs": sum(1 for r in rows if r["program_type"] == "public_housing_dev"),
        "project_based_sec8": sum(1 for r in rows if r["program_type"] == "project_based_sec8"),
        "other_hud_mf": sum(1 for r in rows if r["program_type"] == "hud_mf_assisted"),
        "total_assisted_units": sum(r["assisted_units"] or 0 for r in rows),
    }


# ---------------------------------------------------------------------------
# 2. HUD Housing Choice Vouchers (Section 8 HCV) + Census ACS5 Public Assistance
# ---------------------------------------------------------------------------

def ingest_nc_tract_public_assistance(db: Database, *, census_api_key: str = "") -> dict[str, Any]:
    """Ingest HUD Section 8 HCV voucher counts + Census ACS5 SNAP/TANF/SSI/Medicaid/Severe Rent Burden by tract."""
    hcv_by_geoid: dict[str, dict[str, Any]] = {}
    acs_by_geoid: dict[str, dict[str, Any]] = {}

    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        # 2a. HUD Housing Choice Vouchers by Tract (attributes only — we reuse tract_intel geometries!)
        hcv_feats = _paginate_arcgis(
            client,
            HUD_HCV_TRACT_URL,
            where="STATE='37'",
            out_fields="GEOID,COUNTY,HCV_PUBLIC,HCV_PUBLIC_PCT",
            fmt="json",
            return_geometry=False,
            page_size=1500,
            max_pages=5,
        )
        for f in hcv_feats:
            a = f.get("attributes") or {}
            gid = str(a.get("GEOID") or "").strip().zfill(11)
            if len(gid) == 11 and gid.startswith("37"):
                hcv_by_geoid[gid] = {
                    "county_fips": gid[2:5],
                    "hcv_voucher_count": _to_int(a.get("HCV_PUBLIC")),
                    "hcv_voucher_pct": _to_float(a.get("HCV_PUBLIC_PCT")),
                }

        # 2b. Census ACS5 2023 Public Assistance (SNAP, Cash TANF, SSI, Medicaid, Severe Rent Burden >=50%)
        if census_api_key:
            vars_list = [
                "NAME",
                "B22003_001E", "B22003_002E",  # SNAP / Food Stamps
                "B19057_001E", "B19057_002E",  # Cash Public Assistance (TANF)
                "B19056_001E", "B19056_002E",  # SSI
                "B25070_001E", "B25070_010E",  # Renter Severe Cost Burden >=50%
                "C27007_001E", "C27007_004E", "C27007_007E", "C27007_010E", "C27007_014E", "C27007_017E", "C27007_020E",  # Medicaid
            ]
            r = client.get(
                "https://api.census.gov/data/2023/acs/acs5",
                params={
                    "get": ",".join(vars_list),
                    "for": "tract:*",
                    "in": "state:37 county:*",
                    "key": census_api_key,
                },
                timeout=35.0,
            )
            if r.status_code == 200:
                data = r.json()
                hdr = data[0]
                idx = {k: i for i, k in enumerate(hdr)}
                for row in data[1:]:
                    gid = f"{row[idx['state']]}{row[idx['county']]}{row[idx['tract']]}"
                    hh = _to_int(row[idx["B22003_001E"]]) or 0
                    snap = _to_int(row[idx["B22003_002E"]]) or 0
                    c_tot = _to_int(row[idx["B19057_001E"]]) or 0
                    c_yes = _to_int(row[idx["B19057_002E"]]) or 0
                    s_tot = _to_int(row[idx["B19056_001E"]]) or 0
                    s_yes = _to_int(row[idx["B19056_002E"]]) or 0
                    r_tot = _to_int(row[idx["B25070_001E"]]) or 0
                    r_50 = _to_int(row[idx["B25070_010E"]]) or 0
                    m_tot = _to_int(row[idx["C27007_001E"]]) or 0
                    m_yes = sum(
                        _to_int(row[idx[k]]) or 0
                        for k in ("C27007_004E", "C27007_007E", "C27007_010E", "C27007_014E", "C27007_017E", "C27007_020E")
                    )
                    acs_by_geoid[gid] = {
                        "tract_name": row[idx["NAME"]],
                        "county_fips": row[idx["county"]],
                        "total_households": hh or None,
                        "snap_households": snap if hh > 0 else None,
                        "snap_pct": round(snap / hh * 100.0, 2) if hh > 0 else None,
                        "cash_assist_pct": round(c_yes / c_tot * 100.0, 2) if c_tot > 0 else None,
                        "ssi_pct": round(s_yes / s_tot * 100.0, 2) if s_tot > 0 else None,
                        "medicaid_pct": round(m_yes / m_tot * 100.0, 2) if m_tot > 0 else None,
                        "severe_rent_burden_pct": round(r_50 / r_tot * 100.0, 2) if r_tot > 0 else None,
                    }

    all_geoids = sorted(set(hcv_by_geoid.keys()) | set(acs_by_geoid.keys()))
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_tract_public_assistance WHERE state_fips = '37'")
        for gid in all_geoids:
            h = hcv_by_geoid.get(gid) or {}
            a = acs_by_geoid.get(gid) or {}
            snap_p = a.get("snap_pct") or 0.0
            med_p = a.get("medicaid_pct") or 0.0
            hcv_p = h.get("hcv_voucher_pct") or 0.0
            srb_p = a.get("severe_rent_burden_pct") or 0.0
            # Composite 0..100 public assistance intensity index
            assist_idx = round(min(100.0, snap_p * 1.6 + med_p * 0.7 + hcv_p * 2.5 + srb_p * 0.5), 1)
            conn.execute(
                """
                INSERT INTO enrichment.nc_tract_public_assistance (
                    tract_geoid, state_fips, county_fips, tract_name,
                    hcv_voucher_count, hcv_voucher_pct,
                    total_households, snap_households, snap_pct,
                    cash_assist_pct, ssi_pct, medicaid_pct, severe_rent_burden_pct,
                    assistance_index, updated_at
                )
                VALUES (
                    %s, '37', %s, %s,
                    %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, now()
                )
                ON CONFLICT (tract_geoid) DO NOTHING
                """,
                (
                    gid,
                    a.get("county_fips") or h.get("county_fips") or gid[2:5],
                    a.get("tract_name"),
                    h.get("hcv_voucher_count"),
                    h.get("hcv_voucher_pct"),
                    a.get("total_households"),
                    a.get("snap_households"),
                    a.get("snap_pct"),
                    a.get("cash_assist_pct"),
                    a.get("ssi_pct"),
                    a.get("medicaid_pct"),
                    a.get("severe_rent_burden_pct"),
                    assist_idx,
                ),
            )
        # Copy authoritative tract polygons from enrichment.tract_intel in 1 SQL pass
        geom_linked = conn.execute(
            """
            UPDATE enrichment.nc_tract_public_assistance pa
            SET geom = ST_Multi(t.geom),
                tract_name = COALESCE(pa.tract_name, t.tract_name)
            FROM enrichment.tract_intel t
            WHERE t.tract_geoid = pa.tract_geoid
              AND t.geom IS NOT NULL
            """
        ).rowcount

    return {
        "nc_tract_public_assistance": len(all_geoids),
        "hud_hcv_tracts": len(hcv_by_geoid),
        "acs5_public_assist_tracts": len(acs_by_geoid),
        "tracts_with_geom": geom_linked,
    }


# ---------------------------------------------------------------------------
# 3. USDA FNS SNAP / EBT Retailers (8,772 NC Stores)
# ---------------------------------------------------------------------------

def classify_snap_store_bucket(store_type: str | None) -> str:
    st = (store_type or "").lower()
    if "supermarket" in st or "super store" in st or "large grocery" in st:
        return "supermarket"
    if "convenience" in st or "combination" in st:
        return "convenience_dollar"
    if "small grocery" in st or "medium grocery" in st or "specialty" in st or "meat" in st or "bakery" in st:
        return "small_grocery"
    return "farmers_other"


def ingest_nc_snap_retailers(db: Database) -> dict[str, Any]:
    """Ingest all ~8,772 USDA FNS SNAP/EBT retail locations across NC."""
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        feats = _paginate_arcgis(
            client,
            USDA_SNAP_URL,
            where="State='NC'",
            out_fields="Record_ID,Store_Name,Store_Street_Address,City,County,Zip_Code,Store_Type,Latitude,Longitude,ObjectId",
            fmt="json",
            return_geometry=False,
            page_size=2000,
            max_pages=10,
        )

    rows: list[dict[str, Any]] = []
    for f in feats:
        a = f.get("attributes") or {}
        lat = _to_float(a.get("Latitude"))
        lon = _to_float(a.get("Longitude"))
        if lat is None or lon is None or not (33.5 <= lat <= 37.0 and -84.6 <= lon <= -75.2):
            continue
        rid = _clean_str(a.get("Record_ID")) or str(a.get("ObjectId"))
        sname = _clean_str(a.get("Store_Name")) or "SNAP Retailer"
        stype = _clean_str(a.get("Store_Type"))
        rows.append(
            {
                "retailer_uid": f"snap_{rid}",
                "store_name": sname,
                "store_type": stype,
                "retailer_bucket": classify_snap_store_bucket(stype),
                "street_address": _clean_str(a.get("Store_Street_Address")),
                "city": _clean_str(a.get("City")),
                "county_name": _clean_str(a.get("County")),
                "zip5": _zip5(a.get("Zip_Code")),
                "latitude": lat,
                "longitude": lon,
            }
        )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_snap_retailers WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_snap_retailers (
                    retailer_uid, state_fips, store_name, store_type, retailer_bucket,
                    street_address, city, county_name, zip5, latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(retailer_uid)s, '37', %(store_name)s, %(store_type)s, %(retailer_bucket)s,
                    %(street_address)s, %(city)s, %(county_name)s, %(zip5)s, %(latitude)s, %(longitude)s,
                    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326), now()
                )
                ON CONFLICT (retailer_uid) DO NOTHING
                """,
                rec,
            )

    return {
        "nc_snap_retailers": len(rows),
        "supermarkets": sum(1 for r in rows if r["retailer_bucket"] == "supermarket"),
        "convenience_dollar": sum(1 for r in rows if r["retailer_bucket"] == "convenience_dollar"),
    }


# ---------------------------------------------------------------------------
# 4. Social Facilities (SAMHSA Clinics/Rescue Missions + FEMA Prisons + IRS Shelters/Food Banks)
#    & IRS Land-Rich / Revenue-Light Non-Profit & Church Infill Parcels
# ---------------------------------------------------------------------------

def classify_samhsa_facility(name: str, services: list[dict[str, Any]] | None) -> tuple[str, str]:
    """Accurately distinguish rescue missions, federally-certified Methadone/OTP clinics, MAT medical clinics, and private outpatient IOP/counseling."""
    if re.search(r"rescue\s*mission|homeless|shelter|salvation\s*army", name, re.I):
        return ("homeless_shelter", "Rescue Mission / Shelter")
    svc_by_code: dict[str, str] = {}
    for s in services or []:
        if isinstance(s, dict) and s.get("f2"):
            svc_by_code[str(s["f2"]).upper()] = str(s.get("f3") or "")
    ot = svc_by_code.get("OT", "")
    pay = svc_by_code.get("PAY", "")
    is_private_only = bool(re.search(r"private\s+health\s+insurance|cash\s+or\s+self", pay, re.I)) and not bool(
        re.search(r"medicaid|state-financed|free|no\s+payment|sliding\s+fee", pay, re.I)
    )
    if re.search(r"federally-certified\s+opioid\s+treatment\s+program|methadone", ot, re.I):
        return ("opioid_otp_clinic", "Federally-Certified Methadone / OTP Clinic")
    if re.search(r"prescribes\s+buprenorphine|buprenorphine\s+maintenance|buprenorphine\s+detox", ot, re.I):
        pay_tag = "Private/Medical" if is_private_only else "Outpatient MAT"
        return ("behavioral_mat_clinic", f"Medical / Outpatient MAT ({pay_tag})")
    pay_tag = "Private Insurance / IOP" if is_private_only else "Outpatient Behavioral / Counseling"
    return ("outpatient_counseling", pay_tag)


def ingest_nc_social_facilities_and_nonprofits(db: Database) -> dict[str, Any]:
    """Ingest SAMHSA clinics/rescue missions, FEMA/HIFLD prisons & jails, and IRS EO BMF NC shelters + church infill targets."""
    fac_rows: dict[str, dict[str, Any]] = {}
    irs_shelters: list[dict[str, Any]] = []
    np_targets: list[dict[str, Any]] = []

    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        # 4a. FEMA / HIFLD Prisons, Jails & Detention Facilities (223 NC)
        p_feats = _paginate_arcgis(client, FEMA_PRISONS_URL, where="STATE='NC'", page_size=500, max_pages=3)
        for f in p_feats:
            p = f.get("properties") or {}
            g = f.get("geometry") or {}
            coords = g.get("coordinates") if g.get("type") == "Point" else None
            if not coords or len(coords) < 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            if not (33.5 <= lat <= 37.0 and -84.6 <= lon <= -75.2):
                continue
            fid = _clean_str(p.get("FACILITYID")) or str(p.get("OBJECTID"))
            uid = f"fema_prison_{fid}"
            fac_rows[uid] = {
                "facility_uid": uid,
                "facility_category": "correctional_facility",
                "facility_name": _clean_str(p.get("NAME")) or f"Correctional Facility {fid}",
                "subtype": _clean_str(p.get("TYPE")),
                "street_address": _clean_str(p.get("ADDRESS")),
                "city": _clean_str(p.get("CITY")),
                "county_name": _clean_str(p.get("COUNTY")),
                "zip5": _zip5(p.get("ZIP")),
                "phone": _clean_str(p.get("TELEPHONE")),
                "capacity_or_pop": _to_int(p.get("POPULATION")),
                "status": _clean_str(p.get("STATUS")),
                "source_name": "fema_hifld_prisons",
                "canonical_id": None,
                "latitude": lat,
                "longitude": lon,
            }

        # 4b. SAMHSA Behavioral Health, Substance/Opioid Treatment & Rescue Missions (4 regional NC centers)
        samhsa_centers = [
            ("35.2271,-80.8431", 160934),  # Charlotte / Piedmont / Montgomery (100mi)
            ("35.7796,-78.6382", 160934),  # Raleigh / Triad / Sandhills (100mi)
            ("35.5951,-82.5515", 145000),  # Asheville / Western NC (90mi)
            ("34.8000,-77.5000", 160934),  # Coastal / Wilmington / Greenville (100mi)
        ]
        for center, rad_m in samhsa_centers:
            for page in range(1, 15):
                try:
                    r = client.get(
                        SAMHSA_URL,
                        params={"sAddr": center, "limitType": 2, "limitValue": rad_m, "pageSize": 100, "page": page},
                        timeout=25.0,
                    )
                    if r.status_code != 200:
                        break
                    j = r.json()
                    batch = j.get("rows") or []
                    if not batch:
                        break
                    for item in batch:
                        if str(item.get("state") or "").strip().upper() != "NC":
                            continue
                        lat = _to_float(item.get("latitude"))
                        lon = _to_float(item.get("longitude"))
                        if lat is None or lon is None:
                            continue
                        nm1 = _clean_str(item.get("name1")) or ""
                        nm2 = _clean_str(item.get("name2")) or ""
                        full_nm = f"{nm1} — {nm2}".strip(" —") if nm2 and nm2.lower() not in nm1.lower() else (nm1 or "Treatment Facility")
                        cat, sub = classify_samhsa_facility(full_nm, item.get("services"))
                        key_base = re.sub(r"[^a-z0-9]", "", f"{full_nm}{item.get('street1') or ''}".lower())[:40]
                        uid = f"samhsa_{key_base}"
                        fac_rows[uid] = {
                            "facility_uid": uid,
                            "facility_category": cat,
                            "facility_name": full_nm,
                            "subtype": sub,
                            "street_address": _clean_str(item.get("street1")),
                            "city": _clean_str(item.get("city")),
                            "county_name": _clean_str(item.get("county")),
                            "zip5": _zip5(item.get("zip")),
                            "phone": _clean_str(item.get("phone")),
                            "capacity_or_pop": None,
                            "status": "OPEN",
                            "source_name": "samhsa_locator",
                            "canonical_id": None,
                            "latitude": lat,
                            "longitude": lon,
                        }
                    if page >= int(j.get("totalPages") or 1):
                        break
                    time.sleep(0.08)
                except Exception:
                    break

        # 4c. IRS Exempt Organizations BMF NC CSV (60,020 NC non-profits -> Homeless Shelters, Food Banks & Church/Non-Profit Land Targets)
        try:
            ri = client.get(IRS_EO_NC_URL, timeout=45.0)
            if ri.status_code == 200 and len(ri.text) > 100_000:
                reader = csv.DictReader(io.StringIO(ri.text))
                for r in reader:
                    ein = _clean_str(r.get("EIN"))
                    nm = _clean_str(r.get("NAME"))
                    street = _clean_str(r.get("STREET"))
                    z5 = _zip5(r.get("ZIP"))
                    if not ein or not nm or not street or not z5:
                        continue
                    # Ignore P.O. Boxes for parcel matching
                    if re.match(r"^(?:P\.?\s*O\.?\s*BOX|PO\s*BOX|POST\s+OFFICE)", street, re.I):
                        continue
                    ntee = (_clean_str(r.get("NTEE_CD")) or "").upper()
                    city = _clean_str(r.get("CITY"))
                    asset_amt = _to_int(r.get("ASSET_AMT"))
                    income_amt = _to_int(r.get("INCOME_AMT"))
                    rev_amt = _to_int(r.get("REVENUE_AMT"))

                    # Classify Homeless Shelters (L41), Food Banks/Soup Kitchens (K30/K31), Emergency Hubs (L40/P60)
                    is_shelter = ntee.startswith(("L41", "L40")) or bool(
                        re.search(r"\b(HOMELESS|RESCUE MISSION|SHELTER|TRANSITIONAL HOUSING|URBAN MINISTRY)\b", nm, re.I)
                    )
                    is_food = ntee.startswith(("K31", "K30", "K34", "K35")) or bool(
                        re.search(r"\b(FOOD BANK|FOOD PANTRY|SOUP KITCHEN|LOAVES AND FISHES|FEEDING)\b", nm, re.I)
                    )
                    if is_shelter or is_food:
                        irs_shelters.append(
                            {
                                "facility_uid": f"irs_eo_{ein}",
                                "facility_category": "homeless_shelter" if is_shelter else "food_bank_kitchen",
                                "facility_name": nm.title(),
                                "subtype": f"IRS NTEE {ntee}" if ntee else ("Shelter / Ministry" if is_shelter else "Food Bank / Pantry"),
                                "street_address": street,
                                "addr_key": _norm_addr_key(street),
                                "city": city.title() if city else None,
                                "zip5": z5,
                            }
                        )

                    # Track Churches (X20/X21/SUBSECTION=03 + church keywords) & Civic/Fraternal/Housing Non-Profits for Land-Rich Infill Radar
                    is_church = ntee.startswith("X") or bool(re.search(r"\b(CHURCH|BAPTIST|METHODIST|PRESBYTERIAN|LUTHERAN|MINISTRIES|TEMPLE|CHAPEL|CONGREGATION|PARISH)\b", nm, re.I))
                    is_civic = ntee.startswith(("S", "P", "L", "N")) or bool(re.search(r"\b(LODGE|VFW|AMERICAN LEGION|ELKS|MOOSE|CIVIC|COMMUNITY CENTER)\b", nm, re.I))
                    if is_church or is_civic:
                        cat = "church_religious" if is_church else ("housing_charity" if ntee.startswith("L") else "civic_fraternal")
                        np_targets.append(
                            {
                                "ein": ein,
                                "org_name": nm.title(),
                                "ntee_cd": ntee or None,
                                "org_category": cat,
                                "street_address": street,
                                "addr_key": _norm_addr_key(street),
                                "city": city.title() if city else None,
                                "zip5": z5,
                                "asset_amt": asset_amt,
                                "income_amt": income_amt,
                                "revenue_amt": rev_amt,
                            }
                        )
        except Exception as exc:
            log.warning("IRS EO BMF NC fetch warning: %s", exc)

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '300s'")
        conn.execute("DELETE FROM enrichment.nc_social_facilities WHERE state_fips = '37'")
        for rec in fac_rows.values():
            conn.execute(
                """
                INSERT INTO enrichment.nc_social_facilities (
                    facility_uid, state_fips, facility_category, facility_name, subtype,
                    street_address, city, county_name, zip5, phone, capacity_or_pop, status,
                    source_name, canonical_id, latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(facility_uid)s, '37', %(facility_category)s, %(facility_name)s, %(subtype)s,
                    %(street_address)s, %(city)s, %(county_name)s, %(zip5)s, %(phone)s, %(capacity_or_pop)s, %(status)s,
                    %(source_name)s, %(canonical_id)s, %(latitude)s, %(longitude)s,
                    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326), now()
                )
                ON CONFLICT (facility_uid) DO NOTHING
                """,
                rec,
            )

        # Insert IRS shelters/food banks & batch-geocode them against core.parcels by zip5 + normalized address
        for rec in irs_shelters:
            conn.execute(
                """
                INSERT INTO enrichment.nc_social_facilities (
                    facility_uid, state_fips, facility_category, facility_name, subtype,
                    street_address, city, zip5, status, source_name, updated_at
                )
                VALUES (
                    %(facility_uid)s, '37', %(facility_category)s, %(facility_name)s, %(subtype)s,
                    %(street_address)s, %(city)s, %(zip5)s, 'ACTIVE', 'irs_eo_bmf', now()
                )
                ON CONFLICT (facility_uid) DO NOTHING
                """,
                rec,
            )

        irs_fac_matched = conn.execute(
            """
            WITH p_keys AS (
                SELECT canonical_id, situs_zip5, latitude, longitude, assessed_total,
                       left(regexp_replace(upper(coalesce(situs_address, '')), '[^A-Z0-9 ]', ' ', 'g'), 16) AS akey
                FROM core.parcels_37
                WHERE situs_zip5 IS NOT NULL AND situs_address IS NOT NULL AND latitude IS NOT NULL
            )
            UPDATE enrichment.nc_social_facilities f
            SET canonical_id = m.canonical_id,
                latitude = m.latitude,
                longitude = m.longitude,
                geom = ST_SetSRID(ST_MakePoint(m.longitude, m.latitude), 4326)
            FROM (
                SELECT DISTINCT ON (f2.facility_uid)
                    f2.facility_uid, p.canonical_id, p.latitude, p.longitude
                FROM enrichment.nc_social_facilities f2
                JOIN p_keys p
                  ON p.situs_zip5 = f2.zip5
                 AND p.akey = left(regexp_replace(upper(coalesce(f2.street_address, '')), '[^A-Z0-9 ]', ' ', 'g'), 16)
                WHERE f2.source_name = 'irs_eo_bmf'
                  AND f2.geom IS NULL
                  AND f2.zip5 IS NOT NULL
                  AND length(coalesce(f2.street_address, '')) >= 6
                ORDER BY f2.facility_uid, p.assessed_total DESC NULLS LAST
            ) m
            WHERE f.facility_uid = m.facility_uid
            """
        ).rowcount

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '300s'")
        # Upsert IRS Non-Profit / Church Land Targets & batch-match to core.parcels_37 via fast Hash Join
        conn.execute("DELETE FROM enrichment.nc_nonprofit_land_targets WHERE state_fips = '37'")
        for rec in np_targets:
            conn.execute(
                """
                INSERT INTO enrichment.nc_nonprofit_land_targets (
                    ein, state_fips, org_name, ntee_cd, org_category,
                    street_address, city, zip5, asset_amt, income_amt, revenue_amt, updated_at
                )
                VALUES (
                    %(ein)s, '37', %(org_name)s, %(ntee_cd)s, %(org_category)s,
                    %(street_address)s, %(city)s, %(zip5)s, %(asset_amt)s, %(income_amt)s, %(revenue_amt)s, now()
                )
                ON CONFLICT (ein) DO NOTHING
                """,
                rec,
            )

        np_matched = conn.execute(
            """
            WITH p_keys AS (
                SELECT canonical_id, county_fips, situs_zip5, assessed_total, lot_sqft, latitude, longitude,
                       left(regexp_replace(upper(coalesce(situs_address, '')), '[^A-Z0-9 ]', ' ', 'g'), 16) AS akey
                FROM core.parcels_37
                WHERE situs_zip5 IS NOT NULL AND situs_address IS NOT NULL AND latitude IS NOT NULL
            )
            UPDATE enrichment.nc_nonprofit_land_targets t
            SET canonical_id = m.canonical_id,
                county_fips = m.county_fips,
                assessed_total = m.assessed_total,
                lot_sqft = m.lot_sqft,
                latitude = m.latitude,
                longitude = m.longitude,
                geom = ST_SetSRID(ST_MakePoint(m.longitude, m.latitude), 4326),
                land_to_revenue_ratio = CASE
                    WHEN COALESCE(t.revenue_amt, 0) > 0 AND m.assessed_total IS NOT NULL
                    THEN ROUND((m.assessed_total / GREATEST(t.revenue_amt, 1))::numeric, 2)
                    WHEN m.assessed_total >= 500000 AND COALESCE(t.revenue_amt, 0) = 0
                    THEN 99.0
                    ELSE NULL END,
                is_land_rich_rev_light = (
                    COALESCE(m.assessed_total, 0) >= 500000
                    AND COALESCE(m.lot_sqft, 0) >= 21780
                    AND (COALESCE(t.revenue_amt, 0) = 0 OR m.assessed_total > COALESCE(t.revenue_amt, 0) * 4)
                )
            FROM (
                SELECT DISTINCT ON (t2.ein)
                    t2.ein, p.canonical_id, p.county_fips, p.assessed_total, p.lot_sqft, p.latitude, p.longitude
                FROM enrichment.nc_nonprofit_land_targets t2
                JOIN p_keys p
                  ON p.situs_zip5 = t2.zip5
                 AND p.akey = left(regexp_replace(upper(coalesce(t2.street_address, '')), '[^A-Z0-9 ]', ' ', 'g'), 16)
                WHERE t2.zip5 IS NOT NULL
                  AND length(coalesce(t2.street_address, '')) >= 6
                ORDER BY t2.ein, p.assessed_total DESC NULLS LAST
            ) m
            WHERE t.ein = m.ein
            """
        ).rowcount

        land_rich_cnt = conn.execute(
            "SELECT COUNT(*)::int AS n FROM enrichment.nc_nonprofit_land_targets WHERE is_land_rich_rev_light = TRUE"
        ).fetchone()["n"]

    return {
        "social_facilities_geo": len(fac_rows) + irs_fac_matched,
        "correctional_facilities": sum(1 for r in fac_rows.values() if r["facility_category"] == "correctional_facility"),
        "samhsa_facilities": sum(1 for r in fac_rows.values() if r["source_name"] == "samhsa_locator"),
        "irs_shelters_food_parsed": len(irs_shelters),
        "irs_shelters_food_matched": irs_fac_matched,
        "irs_nonprofit_targets_parsed": len(np_targets),
        "irs_nonprofit_parcel_matched": np_matched,
        "land_rich_rev_light_infill_targets": land_rich_cnt,
    }


def run_nc_public_assistance_pipeline(db: Database, *, census_api_key: str = "") -> dict[str, Any]:
    """Run all Schema 37 NC Public Assistance, Subsidized Housing & Social Infrastructure collectors."""
    t0 = time.time()
    out: dict[str, Any] = {}
    out["hud_assisted_housing"] = ingest_nc_hud_assisted_housing(db)
    out["tract_public_assistance"] = ingest_nc_tract_public_assistance(db, census_api_key=census_api_key)
    out["snap_retailers"] = ingest_nc_snap_retailers(db)
    out["social_and_nonprofits"] = ingest_nc_social_facilities_and_nonprofits(db)
    out["elapsed_sec"] = round(time.time() - t0, 1)
    return out


# ---------------------------------------------------------------------------
# Instant (<15ms) Parcel-Level Public Assistance & Social Profile (100% of NC)
# ---------------------------------------------------------------------------

def lookup_parcel_public_assistance(
    conn: Any,
    lat: float,
    lon: float,
    *,
    canonical_id: str | None = None,
    tract_geoid: str | None = None,
) -> dict[str, Any] | None:
    """Return tract public-assistance profile, nearby HUD housing, SNAP ratio, shelters/clinics/jails & non-profit land flag."""
    # 1. Tract-level HUD Section 8 HCV + Census ACS5 SNAP / Cash TANF / SSI / Medicaid / Severe Rent Burden
    tract_pa = None
    if tract_geoid:
        tract_pa = conn.execute(
            """
            SELECT tract_geoid, hcv_voucher_count, hcv_voucher_pct::float8 AS hcv_voucher_pct,
                   snap_pct::float8 AS snap_pct, cash_assist_pct::float8 AS cash_assist_pct,
                   ssi_pct::float8 AS ssi_pct, medicaid_pct::float8 AS medicaid_pct,
                   severe_rent_burden_pct::float8 AS severe_rent_burden_pct,
                   assistance_index::float8 AS assistance_index
            FROM enrichment.nc_tract_public_assistance
            WHERE tract_geoid = %s
            """,
            (tract_geoid,),
        ).fetchone()
    if not tract_pa:
        tract_pa = conn.execute(
            """
            SELECT tract_geoid, hcv_voucher_count, hcv_voucher_pct::float8 AS hcv_voucher_pct,
                   snap_pct::float8 AS snap_pct, cash_assist_pct::float8 AS cash_assist_pct,
                   ssi_pct::float8 AS ssi_pct, medicaid_pct::float8 AS medicaid_pct,
                   severe_rent_burden_pct::float8 AS severe_rent_burden_pct,
                   assistance_index::float8 AS assistance_index
            FROM enrichment.nc_tract_public_assistance
            WHERE geom IS NOT NULL
              AND ST_Intersects(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
            LIMIT 1
            """,
            (lon, lat),
        ).fetchone()

    # 2. Nearby HUD Public Housing & Project-Based Section 8 within 1.5 miles
    hud_near = conn.execute(
        """
        SELECT program_type, property_name, pha_or_owner_name, assisted_units, total_units,
               reac_score::float8 AS reac_score, is_sec8, client_group,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_hud_assisted_housing
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 2414.0)
        ORDER BY dist_mi ASC
        LIMIT 5
        """,
        (lon, lat, lon, lat),
    ).fetchall()

    # 3. 1-mile USDA SNAP Retailer Composition (Supermarkets vs. Convenience/Dollar Stores)
    snap_1mi = conn.execute(
        """
        SELECT COUNT(*)::int AS total_1mi,
               COUNT(*) FILTER (WHERE retailer_bucket = 'supermarket')::int AS supermarkets_1mi,
               COUNT(*) FILTER (WHERE retailer_bucket = 'convenience_dollar')::int AS conv_dollar_1mi,
               COUNT(*) FILTER (WHERE retailer_bucket = 'small_grocery')::int AS small_grocery_1mi
        FROM enrichment.nc_snap_retailers
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 1609.344)
        """,
        (lon, lat),
    ).fetchone()

    # 4. Nearest Social Facilities within 2 miles (Shelters, Food Banks, Behavioral/Opioid Clinics, Jails/Prisons)
    soc_near = conn.execute(
        """
        SELECT facility_category, facility_name, subtype, city, capacity_or_pop,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_social_facilities
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 3218.7)
        ORDER BY dist_mi ASC
        LIMIT 6
        """,
        (lon, lat, lon, lat),
    ).fetchall()

    # 5. Check if THIS parcel is an IRS Land-Rich / Revenue-Light Non-Profit or Church
    np_self = None
    if canonical_id:
        np_self = conn.execute(
            """
            SELECT ein, org_name, org_category, ntee_cd, asset_amt, income_amt, revenue_amt,
                   land_to_revenue_ratio::float8 AS land_to_revenue_ratio, is_land_rich_rev_light
            FROM enrichment.nc_nonprofit_land_targets
            WHERE canonical_id = %s
            LIMIT 1
            """,
            (canonical_id,),
        ).fetchone()

    if not any([tract_pa, hud_near, soc_near, np_self]) and not (snap_1mi and snap_1mi.get("total_1mi")):
        return None

    return {
        "tract": dict(tract_pa) if tract_pa else None,
        "nearby_hud_housing": [dict(r) for r in hud_near],
        "snap_retailers_1mi": dict(snap_1mi) if snap_1mi else None,
        "nearby_social_facilities": [dict(r) for r in soc_near],
        "nonprofit_land_owner": dict(np_self) if np_self else None,
    }
