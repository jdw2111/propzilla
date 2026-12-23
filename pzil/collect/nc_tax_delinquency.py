"""Free NC County Tax Delinquency & Tax Foreclosure Collector ($0 Official Public Feeds).

Populates `core.tax_delinquency` and flags `core.parcels_37.tax_delinquent_flag` from
live, official NC county public portals:
  1. Wake County (FIPS 183): Daily-refreshed `REAL_ESTATE_delq*.xlsx` from
     `https://services.wake.gov/collection_extracts/`
  2. Mecklenburg County (FIPS 119): Live official Tax Foreclosures ArcGIS MapServer
     `https://meckags.mecklenburgcountync.gov/server/rest/services/TaxForeclosures/MapServer/0`
  3. Chatham County (FIPS 037): Live official Tax Foreclosures ArcGIS FeatureServer
     `Chatham_TaxForeclosuresActiveSold/FeatureServer/0`
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

import httpx

from pzil.db import Database
from pzil.identity_graph.owner_graph import normalize_street_key

USER_AGENT = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)"
WAKE_INDEX_URL = "https://services.wake.gov/collection_extracts/"
MECK_FORECLOSURE_URL = "https://meckags.mecklenburgcountync.gov/server/rest/services/TaxForeclosures/MapServer/0/query"
CHATHAM_FORECLOSURE_URL = (
    "https://services3.arcgis.com/YgrExeJfxG5F4At7/arcgis/rest/services/"
    "Chatham_TaxForeclosuresActiveSold/FeatureServer/0/query"
)


def _col_ref_to_idx(ref: str) -> int:
    letters = re.match(r"([A-Z]+)", ref.upper())
    if not letters:
        return 0
    idx = 0
    for ch in letters.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def iter_xlsx_dicts(raw_bytes: bytes) -> list[dict[str, str]]:
    """Zero-dependency stdlib XLSX reader returning list of header-keyed row dicts."""
    zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    ns_uri = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns = {"s": ns_uri}
    shared: list[str] = []
    if "xl/sharedStrings.xml" in zf.namelist():
        root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
        for si in root.findall("s:si", ns):
            shared.append("".join(t.text or "" for t in si.findall(".//s:t", ns)))

    sheets = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
    if not sheets:
        return []

    headers: list[str] = []
    out: list[dict[str, str]] = []
    v_tag = f"{{{ns_uri}}}v"
    is_tag = f"{{{ns_uri}}}is"
    for _, elem in ET.iterparse(io.BytesIO(zf.read(sheets[0])), events=("end",)):
        if elem.tag.endswith("}row"):
            row_map: dict[int, str] = {}
            max_idx = -1
            for c in elem:
                r_attr = c.attrib.get("r", "")
                idx = _col_ref_to_idx(r_attr) if r_attr else (max_idx + 1)
                max_idx = max(max_idx, idx)
                t = c.attrib.get("t")
                v_el = c.find(v_tag)
                is_el = c.find(is_tag)
                if t == "s" and v_el is not None and v_el.text:
                    row_map[idx] = shared[int(v_el.text)]
                elif t == "inlineStr" and is_el is not None:
                    row_map[idx] = "".join(x.text or "" for x in is_el.iter() if x.tag.endswith("}t"))
                elif v_el is not None and v_el.text is not None:
                    row_map[idx] = v_el.text
                else:
                    row_map[idx] = ""
            vals = [row_map.get(i, "").strip() for i in range(max_idx + 1)]
            if not headers:
                headers = vals
            elif any(vals):
                out.append({headers[i]: vals[i] for i in range(min(len(headers), len(vals))) if headers[i]})
            elem.clear()
    return out


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "").replace("$", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _to_int(val: Any) -> int | None:
    f = _to_float(val)
    return int(round(f)) if f is not None else None


def _upsert_batch(conn: Any, batch: list[tuple[Any, ...]]) -> None:
    if not batch:
        return
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO core.tax_delinquency (
                record_uid, source_id, state_fips, county_fips, parcel_id,
                tax_year, amount_due, status, owner_name, site_address,
                retrieved_at, raw_attributes
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s::jsonb)
            ON CONFLICT (record_uid) DO UPDATE SET
                amount_due = EXCLUDED.amount_due,
                status = EXCLUDED.status,
                owner_name = COALESCE(EXCLUDED.owner_name, core.tax_delinquency.owner_name),
                site_address = COALESCE(EXCLUDED.site_address, core.tax_delinquency.site_address),
                retrieved_at = now(),
                raw_attributes = EXCLUDED.raw_attributes
            """,
            batch,
        )
    conn.commit()
    batch.clear()


def _ingest_wake_delinquent(client: httpx.Client, conn: Any) -> int:
    resp = client.get(WAKE_INDEX_URL)
    resp.raise_for_status()
    m = re.search(r'href="(/collection_extracts/REAL_ESTATE_delq[^"]+\.xlsx)"', resp.text, re.I)
    if not m:
        return 0
    url = "https://services.wake.gov" + m.group(1)
    xlsx_resp = client.get(url)
    xlsx_resp.raise_for_status()
    rows = iter_xlsx_dicts(xlsx_resp.content)

    # Aggregate multiple delinquent tax years per parcel (keep latest year + total due sum!)
    by_pin: dict[str, dict[str, Any]] = {}
    for r in rows:
        pin = re.sub(r"[^0-9A-Za-z]", "", r.get("Pin_Number") or r.get("REID") or "")
        if not pin:
            continue
        amt = _to_float(r.get("TOTAL_DUE")) or _to_float(r.get("TOTAL_PRINCIPAL_DUE")) or 0.0
        if amt <= 0:
            continue
        yr = _to_int(r.get("TAX_YEAR"))
        street = " ".join(
            x for x in (r.get("Street_Prefix"), r.get("Street_Number"), r.get("STREET_NAME"), r.get("ST_TYPE")) if x
        ).strip()
        cur = by_pin.get(pin)
        if cur is None:
            by_pin[pin] = {
                "pin": pin,
                "reid": (r.get("REID") or "").strip(),
                "tax_year": yr,
                "years": [yr] if yr else [],
                "amount_due": amt,
                "owner_name": (r.get("Primary_Owner") or "").strip() or None,
                "trade_name": (r.get("TRADE_NAME") or "").strip() or None,
                "site_address": street or None,
                "city": (r.get("CITY") or "").strip() or None,
                "zip5": re.sub(r"[^0-9]", "", r.get("ZIP_CODE") or "")[:5] or None,
            }
        else:
            cur["amount_due"] = round(cur["amount_due"] + amt, 2)
            if yr and yr not in cur["years"]:
                cur["years"].append(yr)
                if cur["tax_year"] is None or yr > cur["tax_year"]:
                    cur["tax_year"] = yr

    batch: list[tuple[Any, ...]] = []
    for pin, rec in by_pin.items():
        uid = "wake_delq:" + hashlib.sha256(pin.encode()).hexdigest()[:20]
        yr_cnt = len(rec["years"])
        status = "multi_year_delinquent" if yr_cnt >= 2 else "delinquent"
        batch.append(
            (
                uid, "wake_tax_delinquent_daily", "37", "183", pin,
                rec["tax_year"], round(rec["amount_due"], 2), status,
                rec["owner_name"], rec["site_address"],
                json.dumps({"reid": rec["reid"], "delinquent_years": sorted(rec["years"]), "trade_name": rec["trade_name"], "city": rec["city"], "zip5": rec["zip5"]}),
            )
        )
        if len(batch) >= 2000:
            _upsert_batch(conn, batch)
    _upsert_batch(conn, batch)
    return len(by_pin)


def _ingest_meck_foreclosures(client: httpx.Client, conn: Any) -> int:
    offset = 0
    total = 0
    batch: list[tuple[Any, ...]] = []
    while True:
        resp = client.get(
            MECK_FORECLOSURE_URL,
            params={
                "where": "1=1",
                "outFields": "objectid,parcel_id,gis_parcel_id,situs,due_amount,status,zip,po_name,name,attorney,bill_count,amt_totalvalue,proptype",
                "returnGeometry": "false",
                "resultOffset": offset,
                "resultRecordCount": 500,
                "f": "json",
            },
        )
        resp.raise_for_status()
        data = resp.json()
        feats = data.get("features") or []
        if not feats:
            break
        for f in feats:
            a = f.get("attributes") or {}
            pid = re.sub(r"[^0-9A-Za-z]", "", str(a.get("parcel_id") or a.get("gis_parcel_id") or ""))
            if not pid:
                continue
            uid = "meck_fc:" + pid
            amt = _to_float(a.get("due_amount"))
            batch.append(
                (
                    uid, "mecklenburg_tax_foreclosures", "37", "119", pid,
                    None, amt, "tax_foreclosure",
                    (a.get("name") or "").strip() or None,
                    (a.get("situs") or "").strip() or None,
                    json.dumps({
                        "gis_parcel_id": a.get("gis_parcel_id"),
                        "raw_status": a.get("status"),
                        "bill_count": a.get("bill_count"),
                        "attorney": a.get("attorney"),
                        "proptype": a.get("proptype"),
                        "city": a.get("po_name"),
                        "zip5": str(a.get("zip") or "")[:5],
                    }),
                )
            )
            total += 1
        if len(feats) < 500:
            break
        offset += 500
    _upsert_batch(conn, batch)
    return total


def _ingest_chatham_foreclosures(client: httpx.Client, conn: Any) -> int:
    resp = client.get(
        CHATHAM_FORECLOSURE_URL,
        params={"where": "1=1", "outFields": "*", "returnGeometry": "false", "resultRecordCount": 1000, "f": "json"},
    )
    resp.raise_for_status()
    feats = resp.json().get("features") or []
    batch: list[tuple[Any, ...]] = []
    for f in feats:
        a = f.get("attributes") or {}
        st_raw = str(a.get("STATUS") or "").upper()
        if "SOLD" in st_raw or "PAID" in st_raw or "DISMISSED" in st_raw:
            continue
        pid = re.sub(r"[^0-9A-Za-z]", "", str(a.get("AKPAR") or a.get("OBJECTID") or ""))
        if not pid:
            continue
        uid = "chatham_fc:" + pid
        batch.append(
            (
                uid, "chatham_tax_foreclosures", "37", "037", pid,
                _to_int(a.get("DEED_YEAR")), None, "tax_foreclosure",
                (a.get("DEED_NAME") or a.get("BILLING_NAME") or "").strip() or None,
                (a.get("PHYS_ADDRE") or "").strip() or None,
                json.dumps({"raw_status": a.get("STATUS"), "deed_book": a.get("DEED_BOOK"), "deed_page": a.get("DEED_PAGE")}),
            )
        )
    _upsert_batch(conn, batch)
    return len(batch)


def ingest_nc_tax_delinquency(db: Database) -> dict[str, Any]:
    """Ingests live NC County Tax Delinquency & Foreclosures and matches them to `core.parcels_37`."""
    stats: dict[str, Any] = {
        "wake_delinquent_rows": 0,
        "mecklenburg_foreclosure_rows": 0,
        "chatham_foreclosure_rows": 0,
        "matched_parcels_pid": 0,
        "matched_parcels_addr": 0,
        "parcels_flagged": 0,
    }

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        with httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            stats["wake_delinquent_rows"] = _ingest_wake_delinquent(client, conn)
            stats["mecklenburg_foreclosure_rows"] = _ingest_meck_foreclosures(client, conn)
            stats["chatham_foreclosure_rows"] = _ingest_chatham_foreclosures(client, conn)

        # Pass 1: Match by exact parcel_id or alt_parcel_id within county
        r1 = conn.execute(
            """
            WITH p_lookup AS (
                SELECT county_fips, regexp_replace(parcel_id, '[^0-9A-Za-z]', '', 'g') AS pid_clean, canonical_id
                FROM core.parcels_37
                WHERE county_fips IN ('183', '119', '037') AND parcel_id IS NOT NULL
                UNION ALL
                SELECT county_fips, regexp_replace(alt_parcel_id, '[^0-9A-Za-z]', '', 'g') AS pid_clean, canonical_id
                FROM core.parcels_37
                WHERE county_fips IN ('183', '119', '037') AND alt_parcel_id IS NOT NULL
            ),
            uniq_p AS (
                SELECT DISTINCT ON (county_fips, pid_clean) county_fips, pid_clean, canonical_id
                FROM p_lookup
                WHERE length(pid_clean) >= 5
            )
            UPDATE core.tax_delinquency AS td
            SET canonical_id = up.canonical_id
            FROM uniq_p AS up
            WHERE td.state_fips = '37'
              AND td.canonical_id IS NULL
              AND td.county_fips = up.county_fips
              AND regexp_replace(td.parcel_id, '[^0-9A-Za-z]', '', 'g') = up.pid_clean
            """
        )
        stats["matched_parcels_pid"] = r1.rowcount or 0

        # Pass 2: Match remaining by normalized site_address within county
        r2 = conn.execute(
            """
            WITH addr_p AS (
                SELECT DISTINCT ON (county_fips, upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')))
                    county_fips,
                    upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')) AS saddr,
                    canonical_id
                FROM core.parcels_37
                WHERE county_fips IN ('183', '119', '037')
                  AND situs_address IS NOT NULL AND length(trim(situs_address)) >= 8
                ORDER BY county_fips, upper(regexp_replace(trim(situs_address), '[^A-Za-z0-9 ]', ' ', 'g')), assessed_total DESC NULLS LAST
            )
            UPDATE core.tax_delinquency AS td
            SET canonical_id = ap.canonical_id
            FROM addr_p AS ap
            WHERE td.state_fips = '37'
              AND td.canonical_id IS NULL
              AND td.county_fips = ap.county_fips
              AND td.site_address IS NOT NULL
              AND upper(regexp_replace(trim(td.site_address), '[^A-Za-z0-9 ]', ' ', 'g')) = ap.saddr
            """
        )
        stats["matched_parcels_addr"] = r2.rowcount or 0

        # Flag matched parcels on core.parcels_37
        r_flag = conn.execute(
            """
            UPDATE core.parcels_37 AS p
            SET tax_delinquent_flag = TRUE
            FROM (SELECT DISTINCT canonical_id FROM core.tax_delinquency WHERE state_fips = '37' AND canonical_id IS NOT NULL) AS td
            WHERE p.canonical_id = td.canonical_id
              AND COALESCE(p.tax_delinquent_flag, FALSE) = FALSE
            """
        )
        stats["parcels_flagged"] = r_flag.rowcount or 0
        conn.commit()

    return stats
