"""Free Federal Commercial Debt Collector: SBA 504 & 7(a) NC Loans ($0 FOIA).

Streams official SBA Open Data FOIA CSVs (`data.sba.gov/dataset/7a-504-foia`)
directly into `identity.sba_loans`, filtering to North Carolina (`NC`) borrowers
or projects, then matches loans deterministically to `identity.entities` and
`core.parcels_37` (exact canonical name key OR exact street address + ZIP5).
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from datetime import datetime
from typing import Any

import httpx

from pzil.db import Database
from pzil.identity import normalize_owner_name
from pzil.identity_graph.owner_graph import canonical_owner_key, normalize_street_key

SBA_DATASET_URL = "https://data.sba.gov/dataset/7a-504-foia"
USER_AGENT = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)"


def _parse_date(val: str | None) -> str | None:
    if not val:
        return None
    s = val.strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_float(val: str | None) -> float | None:
    if not val:
        return None
    s = val.strip().replace(",", "").replace("$", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_int(val: str | None) -> int | None:
    f = _parse_float(val)
    return int(round(f)) if f is not None else None


def discover_sba_csv_urls(*, include_historical_7a: bool = True) -> list[tuple[str, str]]:
    """Discovers latest official SBA 504 and 7(a) FOIA CSV URLs from data.sba.gov."""
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
        resp = client.get(SBA_DATASET_URL)
        resp.raise_for_status()
        html = resp.text

    urls = sorted(set(re.findall(r"https://[^\"' <>]+\.csv", html, re.I)))
    selected: list[tuple[str, str]] = []
    for u in urls:
        lu = u.lower()
        if "foia_504_fy2010" in lu:
            selected.append(("504", u))
        elif "foia_7a_fy2020" in lu:
            selected.append(("7a", u))
        elif include_historical_7a and "foia_7a_fy2010" in lu:
            selected.append(("7a", u))
    return selected


def ingest_nc_sba_loans(
    db: Database,
    *,
    state_abbr: str = "NC",
    state_fips: str = "37",
    include_historical_7a: bool = True,
) -> dict[str, Any]:
    """Downloads official SBA 504 & 7(a) FOIA CSVs, ingests NC rows, and matches entities/parcels."""
    st_abbr = state_abbr.upper().strip()
    st_fips = state_fips.zfill(2)
    files = discover_sba_csv_urls(include_historical_7a=include_historical_7a)
    if not files:
        raise RuntimeError("No SBA 504/7(a) FOIA CSV URLs discovered on data.sba.gov")

    stats: dict[str, Any] = {
        "files_processed": [],
        "nc_rows_ingested": 0,
        "chargeoff_rows": 0,
        "matched_by_name": 0,
        "matched_by_address": 0,
    }

    batch: list[tuple[Any, ...]] = []

    def _flush(conn: Any) -> None:
        if not batch:
            return
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO identity.sba_loans (
                    loan_uid, program, state_fips,
                    borrower_name, borrower_name_norm, canonical_key,
                    borrower_street, street_addr_norm, borrower_city, borrower_state, borrower_zip5,
                    bank_or_cdc_name, gross_approval_usd, approval_date, term_in_months,
                    naics_code, naics_description, business_type,
                    loan_status, paid_in_full_date, chargeoff_date, chargeoff_usd, is_chargeoff,
                    jobs_supported, source_file, retrieved_at
                )
                VALUES (
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, now()
                )
                ON CONFLICT (loan_uid) DO UPDATE SET
                    loan_status = EXCLUDED.loan_status,
                    paid_in_full_date = EXCLUDED.paid_in_full_date,
                    chargeoff_date = EXCLUDED.chargeoff_date,
                    chargeoff_usd = EXCLUDED.chargeoff_usd,
                    is_chargeoff = EXCLUDED.is_chargeoff,
                    gross_approval_usd = EXCLUDED.gross_approval_usd,
                    retrieved_at = now()
                """,
                batch,
            )
        conn.commit()
        batch.clear()

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        with httpx.Client(timeout=180, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            for prog, url in files:
                fname = url.rsplit("/", 1)[-1]
                file_count = 0
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    text_stream = io.TextIOWrapper(
                        io.BytesIO(resp.read()), encoding="utf-8", errors="replace", newline=""
                    )
                    reader = csv.DictReader(text_stream)
                    for row in reader:
                        bstate = (row.get("BorrState") or "").strip().upper()
                        pstate = (row.get("ProjectState") or "").strip().upper()
                        if bstate != st_abbr and pstate != st_abbr:
                            continue

                        bname = (row.get("BorrName") or "").strip()
                        if not bname:
                            continue
                        bname_norm = normalize_owner_name(bname) or bname.upper()
                        ckey = canonical_owner_key(bname)
                        street = (row.get("BorrStreet") or "").strip()
                        street_norm = normalize_street_key(street)
                        city = (row.get("BorrCity") or "").strip().upper() or None
                        zip5 = re.sub(r"[^0-9]", "", row.get("BorrZip") or "")[:5] or None

                        # For SBA 504, include ThirdPartyDollars + GrossApproval as total project debt exposure
                        gross = _parse_float(row.get("GrossApproval")) or 0.0
                        third_party = _parse_float(row.get("ThirdPartyDollars")) or 0.0
                        total_debt = round(gross + third_party, 2) if prog == "504" else round(gross, 2)

                        bank = (
                            (row.get("ThirdPartyLender_Name") or row.get("CDC_Name") or "").strip()
                            if prog == "504"
                            else (row.get("BankName") or "").strip()
                        ) or None

                        app_dt = _parse_date(row.get("ApprovalDate"))
                        pif_dt = _parse_date(row.get("PaidInFullDate"))
                        chg_dt = _parse_date(row.get("ChargeOffDate"))
                        chg_usd = _parse_float(row.get("GrossChargeOffAmount"))
                        lstatus = (row.get("LoanStatus") or "").strip().upper() or None
                        is_chg = bool(chg_dt or (lstatus and "CHGOFF" in lstatus) or (chg_usd and chg_usd > 0))
                        if is_chg:
                            stats["chargeoff_rows"] += 1

                        uid_raw = f"{prog}|{row.get('LocationID','')}|{bname_norm}|{app_dt or ''}|{gross}"
                        loan_uid = hashlib.sha256(uid_raw.encode("utf-8")).hexdigest()[:24]

                        batch.append(
                            (
                                loan_uid, prog, st_fips,
                                bname, bname_norm, ckey,
                                street or None, street_norm, city, bstate or pstate, zip5,
                                bank, total_debt if total_debt > 0 else None, app_dt,
                                _parse_int(row.get("TermInMonths")),
                                (row.get("NaicsCode") or "").strip() or None,
                                (row.get("NaicsDescription") or "").strip() or None,
                                (row.get("BusinessType") or "").strip() or None,
                                lstatus, pif_dt, chg_dt, chg_usd, is_chg,
                                _parse_int(row.get("JobsSupported")), fname,
                            )
                        )
                        file_count += 1
                        stats["nc_rows_ingested"] += 1
                        if len(batch) >= 2000:
                            _flush(conn)
                _flush(conn)
                stats["files_processed"].append({"program": prog, "file": fname, "nc_rows": file_count})

        # Match SBA loans -> identity.entities by exact canonical_key (0.92 confidence)
        r_name = conn.execute(
            """
            WITH unique_ents AS (
                SELECT canonical_key, MIN(entity_id::text)::uuid AS entity_id
                FROM identity.entities
                WHERE state_fips = %s AND canonical_key IS NOT NULL AND length(canonical_key) >= 6
                  AND entity_kind IN ('llc', 'corp', 'trust')
                GROUP BY canonical_key
                HAVING COUNT(*) <= 3
            )
            UPDATE identity.sba_loans AS s
            SET
                matched_entity_id = u.entity_id,
                match_method = 'canonical_name_key',
                match_confidence = 0.920
            FROM unique_ents AS u
            WHERE s.state_fips = %s
              AND s.canonical_key = u.canonical_key
              AND s.matched_entity_id IS NULL
            """,
            (st_fips, st_fips),
        )
        stats["matched_by_name"] = r_name.rowcount or 0

        # Match remaining SBA loans -> core.parcels + identity.entities by exact street_addr_norm + zip5
        r_addr = conn.execute(
            """
            WITH parcel_addrs AS (
                SELECT DISTINCT ON (upper(regexp_replace(trim(p.situs_address), '[^A-Za-z0-9 ]', ' ', 'g')), p.situs_zip5)
                    upper(regexp_replace(trim(p.situs_address), '[^A-Za-z0-9 ]', ' ', 'g')) AS saddr,
                    p.situs_zip5 AS zip5,
                    p.canonical_id,
                    e.entity_id
                FROM core.parcels AS p
                LEFT JOIN identity.entities AS e
                  ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
                WHERE p.state_fips = %s
                  AND p.situs_address IS NOT NULL AND length(trim(p.situs_address)) >= 8
                  AND p.situs_zip5 IS NOT NULL
                  AND (p.property_class ILIKE 'comm%%' OR p.owner_type IN ('llc', 'corp', 'trust') OR p.assessed_total >= 250000)
                ORDER BY upper(regexp_replace(trim(p.situs_address), '[^A-Za-z0-9 ]', ' ', 'g')), p.situs_zip5, p.assessed_total DESC NULLS LAST
            )
            UPDATE identity.sba_loans AS s
            SET
                matched_canonical_id = COALESCE(s.matched_canonical_id, pa.canonical_id),
                matched_entity_id = COALESCE(s.matched_entity_id, pa.entity_id),
                match_method = COALESCE(s.match_method, 'situs_street_zip5'),
                match_confidence = COALESCE(s.match_confidence, 0.850)
            FROM parcel_addrs AS pa
            WHERE s.state_fips = %s
              AND s.street_addr_norm = pa.saddr
              AND s.borrower_zip5 = pa.zip5
              AND (s.matched_entity_id IS NULL OR s.matched_canonical_id IS NULL)
            """,
            (st_fips, st_fips, st_fips),
        )
        stats["matched_by_address"] = r_addr.rowcount or 0
        conn.commit()

    return stats
