"""Statewide NC Power, Grid & Electrification Intelligence Pipeline (Schema 36, $0 Public Data).

Ingests 5 authoritative federal/state public infrastructure & energy feeds for North Carolina:
  1. Electric Retail Service Territories + EIA Form 861 (2025 Residential/Commercial/Industrial ¢/kWh
     rates, customer counts, MWh sales, IEEE SAIDI/SAIFI outage reliability & highest dist voltage).
  2. HIFLD High-Voltage Electric Transmission Lines (69kV-500kV corridors + parcel HV easement check).
  3. EIA Form 860M Monthly Electric Generator Inventory (Operating, Planned & Retired NC power plants,
     utility-scale solar farms, and Battery Energy Storage Systems / BESS with MW & MWh).
  4. USDOT BTS / NREL AFDC Public EV Charging Stations (DC Fast Chargers, Level 2, NEVI corridors &
     curb-level 480V 3-phase power proof).
  5. HIFLD Natural Gas Interstate & Intrastate Pipelines (industrial gas access & ROW proximity flag).

Also exposes `lookup_parcel_power_grid()` for instant (<15ms) PostGIS parcel-level underwriting on
100% of North Carolina's 5.7M parcels.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import io
import json
import logging
import re
import time
from typing import Any, Iterator
import xml.etree.ElementTree as ET
import zipfile

import httpx

from pzil.db import Database

log = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; propzilla/0.1; +https://github.com/jdw2111/propzilla)"
NC_ENV = "-84.35,33.80,-75.40,36.60"

UTILITIES_LAYER_URL = (
    "https://services8.arcgis.com/peDZJliSvYims39Q/arcgis/rest/services/"
    "Electricity_Rates_H3_Res5/FeatureServer/7/query"
)
TX_LINES_URL = (
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/"
    "US_Electric_Power_Transmission_Lines/FeatureServer/0/query"
)
EV_STATIONS_URL = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/arcgis/rest/services/"
    "Alternative_Fueling_Stations/FeatureServer/0/query"
)
NATGAS_PIPELINES_URL = (
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/"
    "Natural_Gas_Interstate_and_Intrastate_Pipelines_1/FeatureServer/0/query"
)
EIA_861_INDEX_URL = "https://www.eia.gov/electricity/data/eia861/"
EIA_860M_INDEX_URL = "https://www.eia.gov/electricity/data/eia860m/"


# ---------------------------------------------------------------------------
# Helpers: Sparse-safe stdlib XLSX parser + ArcGIS GeoJSON paginator
# ---------------------------------------------------------------------------

def _col_letters_to_idx(ref: str) -> int:
    """Convert Excel cell ref like 'AJ14' -> 0-based column index 35."""
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def iter_xlsx_rows(xlsx_bytes: bytes, *, sheet_name: str | None = None, sheet_index: int = 0) -> Iterator[list[str | None]]:
    """Stream rows from an XLSX sheet using pure stdlib (zipfile + ElementTree), preserving sparse columns."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot:
                shared_strings.append(
                    "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t")
                )

        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_map = {el.attrib["Id"]: el.attrib["Target"] for el in rels}
        sheet_els = [el for el in wb.iter() if el.tag.endswith("sheet")]
        if not sheet_els:
            return

        chosen = None
        if sheet_name:
            for el in sheet_els:
                if (el.attrib.get("name") or "").strip().lower() == sheet_name.strip().lower():
                    chosen = el
                    break
        if chosen is None:
            chosen = sheet_els[min(sheet_index, len(sheet_els) - 1)]

        rid = next(v for k, v in chosen.attrib.items() if k.endswith("id"))
        target = rel_map[rid].lstrip("/")
        if not target.startswith("xl/"):
            target = "xl/" + target

        with zf.open(target) as sf:
            for _ev, elem in ET.iterparse(sf, events=("end",)):
                if not elem.tag.endswith("}row"):
                    continue
                row_map: dict[int, str | None] = {}
                max_col = -1
                seq_col = 0
                for c in elem:
                    if not c.tag.endswith("}c"):
                        continue
                    ref = c.attrib.get("r")
                    col_idx = _col_letters_to_idx(ref) if ref else seq_col
                    seq_col = col_idx + 1
                    if col_idx > max_col:
                        max_col = col_idx
                    ctype = c.attrib.get("t")
                    val: str | None = None
                    for ch in c:
                        if ch.tag.endswith("}v"):
                            val = ch.text
                        elif ch.tag.endswith("}is"):
                            val = "".join(x.text or "" for x in ch.iter() if x.tag.endswith("}t"))
                    if ctype == "s" and val is not None:
                        try:
                            val = shared_strings[int(val)]
                        except (ValueError, IndexError):
                            pass
                    row_map[col_idx] = val
                elem.clear()
                if max_col >= 0:
                    yield [row_map.get(i) for i in range(max_col + 1)]


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s in (".", "-", "N/A", "NA", "NONE", "NOT AVAILABLE"):
        return None
    try:
        v = float(s)
        if v <= -999000:
            return None
        return v
    except ValueError:
        return None


def _to_int(val: Any) -> int | None:
    f = _to_float(val)
    return int(round(f)) if f is not None else None


def _clean_str(val: Any) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.upper() in ("NOT AVAILABLE", "UNKNOWN", "NONE", "NULL", "N/A", "."):
        return None
    return s


def _paginate_arcgis_geojson(
    client: httpx.Client,
    url: str,
    *,
    where: str = "1=1",
    envelope: str | None = None,
    out_fields: str = "*",
    page_size: int = 1000,
    max_pages: int = 40,
) -> list[dict[str, Any]]:
    """Paginate an ArcGIS FeatureServer returning GeoJSON features with offset pagination."""
    feats: list[dict[str, Any]] = []
    offset = 0
    for _ in range(max_pages):
        params: dict[str, Any] = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "true",
            "outSR": "4326",
            "resultOffset": offset,
            "resultRecordCount": page_size,
            "f": "geojson",
        }
        if envelope:
            params.update(
                {
                    "geometry": envelope,
                    "geometryType": "esriGeometryEnvelope",
                    "inSR": "4326",
                    "spatialRel": "esriSpatialRelIntersects",
                }
            )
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
        time.sleep(0.15)
    return feats


# ---------------------------------------------------------------------------
# 1. Electric Retail Service Territories + EIA Form 861 (Rates & Reliability)
# ---------------------------------------------------------------------------

def _fetch_eia861_nc_metrics(client: httpx.Client) -> tuple[int | None, dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    """Download latest EIA-861 annual ZIP and parse NC 2025/2024 Sales rates & IEEE Reliability (SAIDI/SAIFI)."""
    sales_by_uid: dict[int, dict[str, Any]] = {}
    rel_by_uid: dict[int, dict[str, Any]] = {}
    data_year: int | None = None

    # Resolve latest annual f861YYYY.zip from EIA index page
    candidates = [
        "https://www.eia.gov/electricity/data/eia861/zip/f8612025.zip",
        "https://www.eia.gov/electricity/data/eia861/archive/zip/f8612024.zip",
    ]
    try:
        idx = client.get(EIA_861_INDEX_URL, timeout=20.0)
        if idx.status_code == 200:
            found = re.findall(r'href=["\']([^"\']*f861\d{4}\.zip)["\']', idx.text, re.I)
            for lk in found[:4]:
                u = lk if lk.startswith("http") else f"https://www.eia.gov/electricity/data/eia861/{lk.lstrip('/')}"
                if u not in candidates:
                    candidates.append(u)
    except Exception:
        pass
    # Always prefer the newest EIA-861 year first (e.g. 2025 -> 2024 -> 2023)
    candidates.sort(key=lambda u: int(m.group(1)) if (m := re.search(r"f861(\d{4})", u)) else 0, reverse=True)

    zip_bytes: bytes | None = None
    for u in candidates:
        try:
            r = client.get(u, timeout=45.0)
            if r.status_code == 200 and len(r.content) > 500_000 and r.content[:2] == b"PK":
                zip_bytes = r.content
                m_yr = re.search(r"f861(\d{4})", u)
                data_year = int(m_yr.group(1)) if m_yr else None
                break
        except Exception:
            continue

    if not zip_bytes:
        return None, sales_by_uid, rel_by_uid

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = zf.namelist()
        sales_file = next((n for n in names if re.match(r"Sales_Ult_Cust_\d{4}\.xlsx$", n.split("/")[-1], re.I)), None)
        rel_file = next((n for n in names if re.match(r"Reliability_\d{4}\.xlsx$", n.split("/")[-1], re.I)), None)

        if sales_file:
            header_seen = False
            for row in iter_xlsx_rows(zf.read(sales_file), sheet_index=0):
                if not header_seen:
                    if any(str(x or "").strip() == "Utility Number" for x in row):
                        header_seen = True
                    continue
                if len(row) < 18:
                    continue
                st = str(row[6] or "").strip().upper()
                if st != "NC":
                    continue
                uid = _to_int(row[1])
                if not uid:
                    continue
                yr = _to_int(row[0]) or data_year
                res_rev, res_mwh, res_cust = _to_float(row[9]), _to_float(row[10]), _to_int(row[11])
                com_rev, com_mwh, com_cust = _to_float(row[12]), _to_float(row[13]), _to_int(row[14])
                ind_rev, ind_mwh, ind_cust = _to_float(row[15]), _to_float(row[16]), _to_int(row[17])
                rec = sales_by_uid.setdefault(
                    uid,
                    {
                        "year": yr,
                        "ownership": _clean_str(row[7]),
                        "res_rev": 0.0,
                        "res_mwh": 0.0,
                        "res_cust": 0,
                        "com_rev": 0.0,
                        "com_mwh": 0.0,
                        "com_cust": 0,
                        "ind_rev": 0.0,
                        "ind_mwh": 0.0,
                        "ind_cust": 0,
                    },
                )
                rec["res_rev"] += res_rev or 0.0
                rec["res_mwh"] += res_mwh or 0.0
                rec["res_cust"] += res_cust or 0
                rec["com_rev"] += com_rev or 0.0
                rec["com_mwh"] += com_mwh or 0.0
                rec["com_cust"] += com_cust or 0
                rec["ind_rev"] += ind_rev or 0.0
                rec["ind_mwh"] += ind_mwh or 0.0
                rec["ind_cust"] += ind_cust or 0

        if rel_file:
            header_seen = False
            for row in iter_xlsx_rows(zf.read(rel_file), sheet_index=0):
                if not header_seen:
                    if any(str(x or "").strip() == "Utility Number" for x in row):
                        header_seen = True
                    continue
                if len(row) < 16:
                    continue
                st = str(row[3] or "").strip().upper()
                if st != "NC":
                    continue
                uid = _to_int(row[1])
                if not uid:
                    continue
                # IEEE columns: [5]=SAIDI all, [6]=SAIFI all, [8]=SAIDI no-MED, [9]=SAIFI no-MED, [10]=CAIDI no-MED, [15]=Highest Dist Voltage
                saidi_all = _to_float(row[5])
                saifi_all = _to_float(row[6])
                saidi_nomed = _to_float(row[8])
                saifi_nomed = _to_float(row[9])
                caidi_nomed = _to_float(row[10])
                # Fallback to "Other Standard" cols [17]=SAIDI all, [18]=SAIFI all, [20]=SAIDI no-MED, [21]=SAIFI no-MED
                if saidi_all is None and len(row) > 17:
                    saidi_all = _to_float(row[17])
                if saifi_all is None and len(row) > 18:
                    saifi_all = _to_float(row[18])
                if saidi_nomed is None and len(row) > 20:
                    saidi_nomed = _to_float(row[20])
                if saifi_nomed is None and len(row) > 21:
                    saifi_nomed = _to_float(row[21])
                dist_kv = _to_float(row[15])
                rel_by_uid[uid] = {
                    "year": _to_int(row[0]) or data_year,
                    "saidi_all": saidi_all,
                    "saifi_all": saifi_all,
                    "saidi_nomed": saidi_nomed,
                    "saifi_nomed": saifi_nomed,
                    "caidi_nomed": caidi_nomed,
                    "highest_dist_kv": dist_kv,
                }

    return data_year, sales_by_uid, rel_by_uid


def ingest_nc_electric_utilities(db: Database) -> dict[str, Any]:
    """Ingest all ~101 NC Electric Retail Service Territory polygons joined with EIA-861 rates & reliability."""
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        feats = _paginate_arcgis_geojson(client, UTILITIES_LAYER_URL, where="STATE='NC'", page_size=200)
        eia_yr, sales_map, rel_map = _fetch_eia861_nc_metrics(client)

    rows: list[dict[str, Any]] = []
    for f in feats:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        eia_uid = _to_int(p.get("Utility_ID"))
        oid = p.get("OBJECTID")
        uid_key = f"nc_util_{eia_uid or oid}_{oid}"
        uname = _clean_str(p.get("NAME")) or f"NC Electric Utility {eia_uid or oid}"

        # Prefer EIA-861 2025 rates; fallback to Living Atlas 2024 rates embedded in the service
        s = sales_map.get(eia_uid) if eia_uid else None
        if s and (s["res_mwh"] > 0 or s["com_mwh"] > 0 or s["ind_mwh"] > 0):
            rate_year = s["year"] or eia_yr
            res_rate = round((s["res_rev"] / s["res_mwh"]) * 100.0, 3) if s["res_mwh"] > 0 else None
            com_rate = round((s["com_rev"] / s["com_mwh"]) * 100.0, 3) if s["com_mwh"] > 0 else None
            ind_rate = round((s["ind_rev"] / s["ind_mwh"]) * 100.0, 3) if s["ind_mwh"] > 0 else None
            res_cust, com_cust, ind_cust = s["res_cust"] or None, s["com_cust"] or None, s["ind_cust"] or None
            res_mwh, com_mwh, ind_mwh = round(s["res_mwh"], 2) or None, round(s["com_mwh"], 2) or None, round(s["ind_mwh"], 2) or None
            ownership = s.get("ownership") or _clean_str(p.get("TYPE"))
        else:
            rate_year = 2024
            r_rev, r_mwh = _to_float(p.get("Res_Rev_Thousand_USD_2024")), _to_float(p.get("Res_Sales_Mwh_2024"))
            c_rev, c_mwh = _to_float(p.get("Cmrcl_Rev_Thousand_USD_2024")), _to_float(p.get("Cmrcl_Sales_Mwh_2024"))
            i_rev, i_mwh = _to_float(p.get("Indust_Rev_Thousand_USD_2024")), _to_float(p.get("Indust_Sales_Mwh_2024"))
            res_rate = round((r_rev / r_mwh) * 100.0, 3) if r_rev and r_mwh and r_mwh > 0 else None
            com_rate = round((c_rev / c_mwh) * 100.0, 3) if c_rev and c_mwh and c_mwh > 0 else None
            ind_rate = round((i_rev / i_mwh) * 100.0, 3) if i_rev and i_mwh and i_mwh > 0 else None
            res_cust = _to_int(p.get("Res_Customer_Count_2024"))
            com_cust = _to_int(p.get("Cmrcl_Customer_Count_2024"))
            ind_cust = _to_int(p.get("Indust_Customer_Count_2024"))
            res_mwh, com_mwh, ind_mwh = r_mwh, c_mwh, i_mwh
            ownership = _clean_str(p.get("TYPE"))

        rel = rel_map.get(eia_uid) if eia_uid else None
        rows.append(
            {
                "utility_uid": uid_key,
                "eia_utility_id": eia_uid,
                "utility_name": uname,
                "ownership_type": ownership,
                "holding_co": _clean_str(p.get("HOLDING_CO")),
                "control_area": _clean_str(p.get("CNTRL_AREA")),
                "regulated": _clean_str(p.get("REGULATED")),
                "website": _clean_str(p.get("WEBSITE")),
                "rate_year": rate_year,
                "res_rate_cents_kwh": res_rate,
                "com_rate_cents_kwh": com_rate,
                "ind_rate_cents_kwh": ind_rate,
                "res_customers": res_cust,
                "com_customers": com_cust,
                "ind_customers": ind_cust,
                "res_sales_mwh": res_mwh,
                "com_sales_mwh": com_mwh,
                "ind_sales_mwh": ind_mwh,
                "reliability_year": rel["year"] if rel else None,
                "saidi_all_min": rel["saidi_all"] if rel else None,
                "saifi_all_cnt": rel["saifi_all"] if rel else None,
                "saidi_no_med_min": rel["saidi_nomed"] if rel else None,
                "saifi_no_med_cnt": rel["saifi_nomed"] if rel else None,
                "caidi_no_med_min": rel["caidi_nomed"] if rel else None,
                "highest_dist_kv": rel["highest_dist_kv"] if rel else None,
                "geom_json": json.dumps(g),
            }
        )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_electric_utilities WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_electric_utilities (
                    utility_uid, eia_utility_id, state_fips, utility_name, ownership_type,
                    holding_co, control_area, regulated, website,
                    rate_year, res_rate_cents_kwh, com_rate_cents_kwh, ind_rate_cents_kwh,
                    res_customers, com_customers, ind_customers,
                    res_sales_mwh, com_sales_mwh, ind_sales_mwh,
                    reliability_year, saidi_all_min, saifi_all_cnt,
                    saidi_no_med_min, saifi_no_med_cnt, caidi_no_med_min, highest_dist_kv,
                    geom, updated_at
                )
                VALUES (
                    %(utility_uid)s, %(eia_utility_id)s, '37', %(utility_name)s, %(ownership_type)s,
                    %(holding_co)s, %(control_area)s, %(regulated)s, %(website)s,
                    %(rate_year)s, %(res_rate_cents_kwh)s, %(com_rate_cents_kwh)s, %(ind_rate_cents_kwh)s,
                    %(res_customers)s, %(com_customers)s, %(ind_customers)s,
                    %(res_sales_mwh)s, %(com_sales_mwh)s, %(ind_sales_mwh)s,
                    %(reliability_year)s, %(saidi_all_min)s, %(saifi_all_cnt)s,
                    %(saidi_no_med_min)s, %(saifi_no_med_cnt)s, %(caidi_no_med_min)s, %(highest_dist_kv)s,
                    ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%(geom_json)s), 4326))), now()
                )
                ON CONFLICT (utility_uid) DO NOTHING
                """,
                rec,
            )
    return {
        "nc_electric_utilities": len(rows),
        "eia861_year": eia_yr,
        "eia861_nc_sales_matched": sum(1 for r in rows if r["eia_utility_id"] in sales_map),
        "eia861_nc_reliability_matched": sum(1 for r in rows if r["eia_utility_id"] in rel_map),
    }


# ---------------------------------------------------------------------------
# 2. HIFLD High-Voltage Electric Transmission Lines (NC)
# ---------------------------------------------------------------------------

def ingest_nc_transmission_lines(db: Database) -> dict[str, Any]:
    """Ingest all ~8,300 HIFLD NC High-Voltage Electric Transmission Line segments."""
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        feats = _paginate_arcgis_geojson(
            client,
            TX_LINES_URL,
            where="1=1",
            envelope=NC_ENV,
            out_fields="OBJECTID_1,OBJECTID,ID,TYPE,STATUS,OWNER,VOLTAGE,VOLT_CLASS,SUB_1,SUB_2",
            page_size=1500,
            max_pages=20,
        )

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for f in feats:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        lid = str(p.get("ID") or p.get("OBJECTID_1") or p.get("OBJECTID") or "").strip()
        if not lid:
            continue
        uid = f"hifld_tx_{lid}_{p.get('OBJECTID_1') or p.get('OBJECTID') or ''}".rstrip("_")
        if uid in seen:
            continue
        seen.add(uid)
        kv = _to_float(p.get("VOLTAGE"))
        if kv is not None and (kv <= 0 or kv > 1200):
            kv = None
        rows.append(
            {
                "line_uid": uid,
                "owner": _clean_str(p.get("OWNER")),
                "line_type": _clean_str(p.get("TYPE")),
                "status": _clean_str(p.get("STATUS")),
                "voltage_kv": kv,
                "volt_class": _clean_str(p.get("VOLT_CLASS")),
                "sub_1": _clean_str(p.get("SUB_1")),
                "sub_2": _clean_str(p.get("SUB_2")),
                "geom_json": json.dumps(g),
            }
        )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_transmission_lines WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_transmission_lines (
                    line_uid, state_fips, owner, line_type, status,
                    voltage_kv, volt_class, sub_1, sub_2, geom, updated_at
                )
                VALUES (
                    %(line_uid)s, '37', %(owner)s, %(line_type)s, %(status)s,
                    %(voltage_kv)s, %(volt_class)s, %(sub_1)s, %(sub_2)s,
                    ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%(geom_json)s), 4326)), now()
                )
                ON CONFLICT (line_uid) DO NOTHING
                """,
                rec,
            )
    return {
        "nc_transmission_lines": len(rows),
        "hv_100kv_plus": sum(1 for r in rows if (r["voltage_kv"] or 0) >= 100),
    }


# ---------------------------------------------------------------------------
# 3. EIA Form 860M Operating, Planned & Retired NC Generators (Solar / BESS / Gas)
# ---------------------------------------------------------------------------

def ingest_nc_power_generators(db: Database) -> dict[str, Any]:
    """Download latest working EIA-860M workbook and ingest NC Operating, Planned & Retired generators."""
    xlsx_bytes: bytes | None = None
    chosen_url: str | None = None
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        candidates: list[str] = []
        try:
            pg = client.get(EIA_860M_INDEX_URL, timeout=20.0)
            if pg.status_code == 200:
                for lk in re.findall(r'href=["\']([^"\']+generator\d{4}\.xlsx)["\']', pg.text, re.I):
                    u = lk if lk.startswith("http") else f"https://www.eia.gov{lk}"
                    if u not in candidates:
                        candidates.append(u)
        except Exception:
            pass
        for u in candidates[:8]:
            try:
                hr = client.head(u, timeout=15.0)
                if hr.status_code == 200 and int(hr.headers.get("content-length") or 0) > 1_000_000:
                    rr = client.get(u, timeout=60.0)
                    if rr.status_code == 200 and rr.content[:2] == b"PK":
                        xlsx_bytes = rr.content
                        chosen_url = u
                        break
            except Exception:
                continue

    if not xlsx_bytes:
        return {"nc_power_generators": 0, "error": "No valid EIA-860M workbook available"}

    records: list[dict[str, Any]] = []
    stage_counts = {"operating": 0, "planned": 0, "retired": 0}

    for sheet_name, stage in (("Operating", "operating"), ("Planned", "planned"), ("Retired", "retired")):
        col_idx: dict[str, int] | None = None
        for row in iter_xlsx_rows(xlsx_bytes, sheet_name=sheet_name):
            if col_idx is None:
                if any(str(x or "").strip() == "Plant State" for x in row):
                    col_idx = {str(x or "").strip().lower(): i for i, x in enumerate(row) if x}
                continue

            def _get(key: str) -> Any:
                i = col_idx.get(key)  # type: ignore[union-attr]
                return row[i] if i is not None and i < len(row) else None

            st = str(_get("plant state") or "").strip().upper()
            if st != "NC":
                continue
            plant_id = _to_int(_get("plant id"))
            gen_id = _clean_str(_get("generator id")) or "1"
            plant_name = _clean_str(_get("plant name"))
            if not plant_id or not plant_name:
                continue

            lat = _to_float(_get("latitude"))
            lon = _to_float(_get("longitude"))
            if lat is not None and not (33.5 <= lat <= 37.0):
                lat, lon = None, None
            if lon is not None and not (-84.6 <= lon <= -75.2):
                lat, lon = None, None

            uid = f"eia860m_{stage}_{plant_id}_{gen_id}"
            records.append(
                {
                    "gen_uid": uid,
                    "plant_id": plant_id,
                    "generator_id": gen_id,
                    "plant_name": plant_name,
                    "entity_name": _clean_str(_get("entity name")),
                    "county_name": _clean_str(_get("county")),
                    "balancing_authority": _clean_str(_get("balancing authority code")),
                    "sector": _clean_str(_get("sector")),
                    "lifecycle_stage": stage,
                    "status_code": _clean_str(_get("status")),
                    "technology": _clean_str(_get("technology")),
                    "energy_source": _clean_str(_get("energy source code")),
                    "prime_mover": _clean_str(_get("prime mover code")),
                    "nameplate_mw": _to_float(_get("nameplate capacity (mw)")),
                    "summer_mw": _to_float(_get("net summer capacity (mw)")),
                    "energy_capacity_mwh": _to_float(_get("nameplate energy capacity (mwh)")),
                    "operating_year": _to_int(_get("operating year")),
                    "planned_op_year": _to_int(_get("planned operation year")),
                    "planned_retire_year": _to_int(_get("planned retirement year")),
                    "retired_year": _to_int(_get("retirement year")),
                    "latitude": lat,
                    "longitude": lon,
                }
            )
            stage_counts[stage] += 1

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_power_generators WHERE state_fips = '37'")
        for rec in records:
            conn.execute(
                """
                INSERT INTO enrichment.nc_power_generators (
                    gen_uid, state_fips, plant_id, generator_id, plant_name, entity_name,
                    county_name, balancing_authority, sector, lifecycle_stage, status_code,
                    technology, energy_source, prime_mover, nameplate_mw, summer_mw,
                    energy_capacity_mwh, operating_year, planned_op_year,
                    planned_retire_year, retired_year, latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(gen_uid)s, '37', %(plant_id)s, %(generator_id)s, %(plant_name)s, %(entity_name)s,
                    %(county_name)s, %(balancing_authority)s, %(sector)s, %(lifecycle_stage)s, %(status_code)s,
                    %(technology)s, %(energy_source)s, %(prime_mover)s, %(nameplate_mw)s, %(summer_mw)s,
                    %(energy_capacity_mwh)s, %(operating_year)s, %(planned_op_year)s,
                    %(planned_retire_year)s, %(retired_year)s, %(latitude)s, %(longitude)s,
                    CASE WHEN %(longitude)s IS NOT NULL AND %(latitude)s IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326)
                         ELSE NULL END,
                    now()
                )
                ON CONFLICT (gen_uid) DO NOTHING
                """,
                rec,
            )

    planned_mw = round(sum(r["nameplate_mw"] or 0.0 for r in records if r["lifecycle_stage"] == "planned"), 1)
    bess_mw = round(
        sum(r["nameplate_mw"] or 0.0 for r in records if "battery" in (r["technology"] or "").lower()),
        1,
    )
    return {
        "nc_power_generators": len(records),
        "source_url": chosen_url,
        "by_stage": stage_counts,
        "planned_mw": planned_mw,
        "battery_storage_mw": bess_mw,
    }


# ---------------------------------------------------------------------------
# 4. USDOT BTS / NREL AFDC Public EV Charging Stations (NC)
# ---------------------------------------------------------------------------

def ingest_nc_ev_charging_stations(db: Database) -> dict[str, Any]:
    """Ingest all ~2,090 NC public EV charging stations (DC Fast + Level 2 + NEVI)."""
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        feats = _paginate_arcgis_geojson(
            client,
            EV_STATIONS_URL,
            where="state='NC' AND fuel_type_code='ELEC'",
            out_fields=(
                "OBJECTID,id,station_name,street_address,city,zip,access_code,status_code,"
                "ev_network,ev_dc_fast_num,ev_level2_evse_num,ev_level1_evse_num,"
                "ev_connector_types,funding_sources,open_date,latitude,longitude"
            ),
            page_size=1500,
            max_pages=10,
        )

    rows: list[dict[str, Any]] = []
    for f in feats:
        p = f.get("properties") or {}
        g = f.get("geometry") or {}
        coords = g.get("coordinates") if g.get("type") == "Point" else None
        lat = _to_float(p.get("latitude")) or (float(coords[1]) if coords and len(coords) >= 2 else None)
        lon = _to_float(p.get("longitude")) or (float(coords[0]) if coords and len(coords) >= 2 else None)
        if lat is None or lon is None or not (33.5 <= lat <= 37.0 and -84.6 <= lon <= -75.2):
            continue
        afdc_id = _to_int(p.get("id"))
        uid = f"afdc_{afdc_id or p.get('OBJECTID')}"
        sname = _clean_str(p.get("station_name")) or "NC EV Charging Station"
        open_dt: date | None = None
        od_raw = p.get("open_date")
        if isinstance(od_raw, (int, float)) and od_raw > 0:
            try:
                open_dt = datetime.fromtimestamp(od_raw / 1000.0, tz=timezone.utc).date()
            except Exception:
                open_dt = None
        elif isinstance(od_raw, str) and len(od_raw) >= 10:
            try:
                open_dt = date.fromisoformat(od_raw[:10])
            except ValueError:
                open_dt = None

        z_raw = _clean_str(p.get("zip"))
        zip5 = z_raw[:5] if z_raw and len(z_raw) >= 5 else None

        rows.append(
            {
                "station_uid": uid,
                "afdc_id": afdc_id,
                "station_name": sname,
                "street_address": _clean_str(p.get("street_address")),
                "city": _clean_str(p.get("city")),
                "zip5": zip5,
                "access_code": _clean_str(p.get("access_code")),
                "status_code": _clean_str(p.get("status_code")),
                "ev_network": _clean_str(p.get("ev_network")),
                "dc_fast_count": _to_int(p.get("ev_dc_fast_num")) or 0,
                "level2_count": _to_int(p.get("ev_level2_evse_num")) or 0,
                "level1_count": _to_int(p.get("ev_level1_evse_num")) or 0,
                "connector_types": _clean_str(p.get("ev_connector_types")),
                "funding_sources": _clean_str(p.get("funding_sources")),
                "open_date": open_dt,
                "latitude": lat,
                "longitude": lon,
            }
        )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_ev_charging_stations WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_ev_charging_stations (
                    station_uid, afdc_id, state_fips, station_name, street_address, city, zip5,
                    access_code, status_code, ev_network, dc_fast_count, level2_count, level1_count,
                    connector_types, funding_sources, open_date, latitude, longitude, geom, updated_at
                )
                VALUES (
                    %(station_uid)s, %(afdc_id)s, '37', %(station_name)s, %(street_address)s, %(city)s, %(zip5)s,
                    %(access_code)s, %(status_code)s, %(ev_network)s, %(dc_fast_count)s, %(level2_count)s, %(level1_count)s,
                    %(connector_types)s, %(funding_sources)s, %(open_date)s, %(latitude)s, %(longitude)s,
                    ST_SetSRID(ST_MakePoint(%(longitude)s, %(latitude)s), 4326), now()
                )
                ON CONFLICT (station_uid) DO NOTHING
                """,
                rec,
            )

    return {
        "nc_ev_charging_stations": len(rows),
        "dcfc_stations": sum(1 for r in rows if r["dc_fast_count"] > 0),
        "total_dcfc_stalls": sum(r["dc_fast_count"] for r in rows),
        "total_l2_stalls": sum(r["level2_count"] for r in rows),
    }


# ---------------------------------------------------------------------------
# 5. HIFLD Natural Gas Interstate & Intrastate Pipelines (NC)
# ---------------------------------------------------------------------------

def ingest_nc_natgas_pipelines(db: Database) -> dict[str, Any]:
    """Ingest all ~305 HIFLD NC Natural Gas Interstate & Intrastate pipeline segments."""
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        feats = _paginate_arcgis_geojson(
            client,
            NATGAS_PIPELINES_URL,
            where="1=1",
            envelope=NC_ENV,
            out_fields="FID,TYPEPIPE,Operator,Status",
            page_size=1000,
            max_pages=5,
        )

    rows: list[dict[str, Any]] = []
    for i, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        fid = p.get("FID") if p.get("FID") is not None else i
        rows.append(
            {
                "pipeline_uid": f"hifld_ng_{fid}",
                "operator": _clean_str(p.get("Operator")),
                "pipe_type": _clean_str(p.get("TYPEPIPE")),
                "status": _clean_str(p.get("Status")),
                "geom_json": json.dumps(g),
            }
        )

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '180s'")
        conn.execute("DELETE FROM enrichment.nc_natgas_pipelines WHERE state_fips = '37'")
        for rec in rows:
            conn.execute(
                """
                INSERT INTO enrichment.nc_natgas_pipelines (
                    pipeline_uid, state_fips, operator, pipe_type, status, geom, updated_at
                )
                VALUES (
                    %(pipeline_uid)s, '37', %(operator)s, %(pipe_type)s, %(status)s,
                    ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%(geom_json)s), 4326)), now()
                )
                ON CONFLICT (pipeline_uid) DO NOTHING
                """,
                rec,
            )
    return {"nc_natgas_pipelines": len(rows)}


def run_nc_power_grid_pipeline(db: Database) -> dict[str, Any]:
    """Run all 5 Schema 36 NC Power, Grid & Electrification collectors."""
    t0 = time.time()
    out: dict[str, Any] = {}
    out["electric_utilities"] = ingest_nc_electric_utilities(db)
    out["transmission_lines"] = ingest_nc_transmission_lines(db)
    out["power_generators"] = ingest_nc_power_generators(db)
    out["ev_charging_stations"] = ingest_nc_ev_charging_stations(db)
    out["natgas_pipelines"] = ingest_nc_natgas_pipelines(db)
    out["elapsed_sec"] = round(time.time() - t0, 1)
    return out


# ---------------------------------------------------------------------------
# Instant (<15ms) Parcel-Level Power & Electrification Lookup (100% of NC)
# ---------------------------------------------------------------------------

def lookup_parcel_power_grid(
    conn: Any,
    lat: float,
    lon: float,
    *,
    canonical_id: str | None = None,
) -> dict[str, Any] | None:
    """Return full electric utility, rates, reliability, HV transmission, planned generation, EV & gas profile."""
    # 1. Electric retail utility territory + 2025 EIA-861 rates & reliability
    util = conn.execute(
        """
        SELECT utility_name, ownership_type, holding_co, control_area, regulated, website,
               rate_year, res_rate_cents_kwh::float8 AS res_rate_cents_kwh,
               com_rate_cents_kwh::float8 AS com_rate_cents_kwh,
               ind_rate_cents_kwh::float8 AS ind_rate_cents_kwh,
               reliability_year, saidi_all_min::float8 AS saidi_all_min,
               saifi_all_cnt::float8 AS saifi_all_cnt,
               saidi_no_med_min::float8 AS saidi_no_med_min,
               saifi_no_med_cnt::float8 AS saifi_no_med_cnt,
               highest_dist_kv::float8 AS highest_dist_kv
        FROM enrichment.nc_electric_utilities
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_Intersects(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326))
        ORDER BY
            CASE WHEN ownership_type ILIKE '%%Municipal%%' THEN 0
                 WHEN ownership_type ILIKE '%%Coop%%' THEN 1
                 ELSE 2 END,
            ST_Area(geom) ASC
        LIMIT 1
        """,
        (lon, lat),
    ).fetchone()

    # 2. Nearest HV transmission line + parcel easement/ROW crossing flag
    tx = conn.execute(
        """
        SELECT owner, line_type, status, voltage_kv::float8 AS voltage_kv, volt_class, sub_1, sub_2,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) * 3.28084)::numeric, 0)::int AS dist_ft
        FROM enrichment.nc_transmission_lines
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.15)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat, lon, lat),
    ).fetchone()

    # Check direct polygon intersection if canonical_id provided and tx line is close (< 500 ft)
    tx_intersects_parcel = False
    if canonical_id and tx and (tx.get("dist_ft") or 9999) <= 500:
        hit = conn.execute(
            """
            SELECT 1
            FROM core.parcels p
            JOIN enrichment.nc_transmission_lines t
              ON t.state_fips = '37' AND t.geom IS NOT NULL AND p.geom && t.geom AND ST_Intersects(p.geom, t.geom)
            WHERE p.canonical_id = %s
            LIMIT 1
            """,
            (canonical_id,),
        ).fetchone()
        tx_intersects_parcel = bool(hit)

    hv_easement_risk = tx_intersects_parcel or (tx is not None and (tx.get("dist_ft") or 9999) <= 150)

    # 3. Nearest electric substation (reuses existing enrichment.nc_power_substations)
    sub = conn.execute(
        """
        SELECT name, max_volt_kv::float8 AS max_volt_kv, lines_count, status,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_power_substations
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.25)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat),
    ).fetchone()

    # 4. Planned & Operating generation / Solar / BESS within 10 miles (0.16 deg)
    planned_summary = conn.execute(
        """
        SELECT COUNT(DISTINCT plant_id)::int AS planned_projects,
               ROUND(COALESCE(SUM(nameplate_mw), 0)::numeric, 1)::float8 AS planned_mw,
               ROUND(COALESCE(SUM(nameplate_mw) FILTER (WHERE technology ILIKE '%%battery%%'), 0)::numeric, 1)::float8 AS planned_bess_mw,
               ROUND(COALESCE(SUM(nameplate_mw) FILTER (WHERE technology ILIKE '%%solar%%'), 0)::numeric, 1)::float8 AS planned_solar_mw
        FROM enrichment.nc_power_generators
        WHERE state_fips = '37'
          AND lifecycle_stage = 'planned'
          AND geom IS NOT NULL
          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 16093.44)
        """,
        (lon, lat),
    ).fetchone()

    nearest_planned = conn.execute(
        """
        SELECT plant_name, entity_name, technology, status_code, planned_op_year,
               ROUND(SUM(nameplate_mw)::numeric, 1)::float8 AS total_mw,
               ROUND((ST_Distance(ST_Centroid(ST_Collect(geom))::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_power_generators
        WHERE state_fips = '37'
          AND lifecycle_stage = 'planned'
          AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.30)
        GROUP BY plant_id, plant_name, entity_name, technology, status_code, planned_op_year
        ORDER BY dist_mi ASC
        LIMIT 3
        """,
        (lon, lat, lon, lat),
    ).fetchall()

    # 5. Nearest EV DC Fast Charger + DCFC stalls within 3 miles (curb 3-phase proof & dwell synergy)
    nearest_dcfc = conn.execute(
        """
        SELECT station_name, ev_network, dc_fast_count, level2_count, street_address, city,
               funding_sources, open_date::text AS open_date,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi
        FROM enrichment.nc_ev_charging_stations
        WHERE state_fips = '37'
          AND dc_fast_count > 0
          AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.35)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat),
    ).fetchone()

    ev_3mi = conn.execute(
        """
        SELECT COUNT(*)::int AS stations_3mi,
               COALESCE(SUM(dc_fast_count), 0)::int AS dcfc_stalls_3mi,
               COALESCE(SUM(level2_count), 0)::int AS l2_stalls_3mi
        FROM enrichment.nc_ev_charging_stations
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 4828.0)
        """,
        (lon, lat),
    ).fetchone()

    # 6. Nearest Natural Gas Transmission Pipeline
    ng = conn.execute(
        """
        SELECT operator, pipe_type, status,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2)::float8 AS dist_mi,
               ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) * 3.28084)::numeric, 0)::int AS dist_ft
        FROM enrichment.nc_natgas_pipelines
        WHERE state_fips = '37'
          AND geom IS NOT NULL
          AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(%s, %s), 4326), 0.25)
        ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        LIMIT 1
        """,
        (lon, lat, lon, lat, lon, lat, lon, lat),
    ).fetchone()

    if not any([util, tx, sub, nearest_dcfc, ng]):
        return None

    three_phase_curb_proof = bool(nearest_dcfc and (nearest_dcfc.get("dist_mi") or 99) <= 0.75)
    gas_row_risk = bool(ng and (ng.get("dist_ft") or 9999) <= 200)

    return {
        "utility": dict(util) if util else None,
        "nearest_transmission": (
            {**dict(tx), "intersects_parcel": tx_intersects_parcel, "hv_easement_risk": hv_easement_risk}
            if tx
            else None
        ),
        "hv_easement_risk": hv_easement_risk,
        "nearest_substation": dict(sub) if sub else None,
        "planned_generation_10mi": dict(planned_summary) if planned_summary else None,
        "nearest_planned_projects": [dict(r) for r in nearest_planned],
        "nearest_dcfc": dict(nearest_dcfc) if nearest_dcfc else None,
        "ev_within_3mi": dict(ev_3mi) if ev_3mi else None,
        "three_phase_curb_proof": three_phase_curb_proof,
        "nearest_natgas_pipeline": ({**dict(ng), "gas_row_risk": gas_row_risk} if ng else None),
    }
