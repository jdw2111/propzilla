"""Free Federal Real Estate Syndication Collector: SEC EDGAR Form D ($0).

Downloads official SEC DERA quarterly Form D ZIP archives (`sec.gov`), filters
to North Carolina issuers/syndications (`STATEORCOUNTRY = 'NC'` or NC-domiciled),
extracts:
  - `ISSUERS.tsv`: LLC/LP name, street address, city, zip, phone, jurisdiction
  - `OFFERING.tsv`: industry group, total offering, total sold, investor count
  - `RELATEDPERSONS.tsv` + `SIGNATURES.tsv`: actual sponsor / managing member names!

Matches filings to `identity.entities` and writes verified sponsors into
`identity.persons` + `identity.edges` (`FORM_D_RELATED_PERSON`).
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
import zipfile
from collections import defaultdict
from datetime import datetime
from typing import Any

import httpx

from pzil.db import Database
from pzil.identity import normalize_owner_name
from pzil.identity_graph.owner_graph import (
    canonical_owner_key,
    canonical_person_key,
    normalize_street_key,
)

SEC_FORM_D_INDEX_URL = "https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets"
USER_AGENT = "PropzillaResearch contact@example.com"


def _parse_sec_date(val: str | None) -> str | None:
    if not val:
        return None
    s = val.strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_num(val: str | None) -> float | None:
    if not val:
        return None
    s = val.strip().replace(",", "")
    if not s or s.lower() in ("indefinite", "none", "n/a"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def discover_form_d_zip_urls(*, quarters: int = 20) -> list[tuple[str, str]]:
    """Discovers latest quarterly Form D ZIP URLs from sec.gov (default: 20 quarters = 5 yrs)."""
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
        resp = client.get(SEC_FORM_D_INDEX_URL)
        resp.raise_for_status()
        html = resp.text

    paths = sorted(set(re.findall(r"/files/structureddata/data/form-d-data-sets/\d{4}q[1-4]_d\.zip", html, re.I)))
    out: list[tuple[str, str]] = []
    for p in paths[-quarters:]:
        qlabel = p.rsplit("/", 1)[-1].replace("_d.zip", "").upper()
        out.append((qlabel, "https://www.sec.gov" + p))
    return out


def _read_tsv_from_zip(zf: zipfile.ZipFile, suffix: str) -> list[dict[str, str]]:
    target = next((n for n in zf.namelist() if n.upper().endswith(suffix.upper())), None)
    if not target:
        return []
    raw = zf.read(target).decode("utf-8", errors="replace")
    # Increase field size limit defensively
    csv.field_size_limit(10_000_000)
    return list(csv.DictReader(io.StringIO(raw), delimiter="\t"))


def ingest_nc_sec_form_d(
    db: Database,
    *,
    state_abbr: str = "NC",
    state_fips: str = "37",
    quarters: int = 20,
) -> dict[str, Any]:
    """Downloads SEC EDGAR Form D quarterly ZIPs, ingests NC filings, and links entities & sponsors."""
    st_abbr = state_abbr.upper().strip()
    st_fips = state_fips.zfill(2)
    zips = discover_form_d_zip_urls(quarters=quarters)
    if not zips:
        raise RuntimeError("No SEC Form D quarterly ZIPs discovered on sec.gov")

    stats: dict[str, Any] = {
        "quarters_processed": 0,
        "nc_filings_ingested": 0,
        "matched_entities_name": 0,
        "matched_entities_addr": 0,
        "sponsors_extracted": 0,
    }

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        with httpx.Client(timeout=90, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as client:
            for qlabel, url in zips:
                resp = client.get(url)
                if resp.status_code != 200:
                    continue
                zf = zipfile.ZipFile(io.BytesIO(resp.content))

                issuers = _read_tsv_from_zip(zf, "ISSUERS.tsv")
                nc_issuers: dict[str, dict[str, str]] = {}
                for row in issuers:
                    st_val = (row.get("STATEORCOUNTRY") or "").strip().upper()
                    jur = (row.get("JURISDICTIONOFINC") or "").strip().upper()
                    is_primary = (row.get("IS_PRIMARYISSUER_FLAG") or "YES").strip().upper() != "NO"
                    if (st_val == st_abbr or "NORTH CAROLINA" in jur) and is_primary:
                        acc = (row.get("ACCESSIONNUMBER") or "").strip()
                        if acc:
                            nc_issuers[acc] = row

                if not nc_issuers:
                    stats["quarters_processed"] += 1
                    time.sleep(0.15)
                    continue

                subs = {
                    (r.get("ACCESSIONNUMBER") or "").strip(): r
                    for r in _read_tsv_from_zip(zf, "FORMDSUBMISSION.tsv")
                    if (r.get("ACCESSIONNUMBER") or "").strip() in nc_issuers
                }
                offs = {
                    (r.get("ACCESSIONNUMBER") or "").strip(): r
                    for r in _read_tsv_from_zip(zf, "OFFERING.tsv")
                    if (r.get("ACCESSIONNUMBER") or "").strip() in nc_issuers
                }
                rel_by_acc: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for r in _read_tsv_from_zip(zf, "RELATEDPERSONS.tsv"):
                    acc = (r.get("ACCESSIONNUMBER") or "").strip()
                    if acc not in nc_issuers:
                        continue
                    fn = (r.get("FIRSTNAME") or "").strip()
                    mn = (r.get("MIDDLENAME") or "").strip()
                    ln = (r.get("LASTNAME") or "").strip()
                    if fn.lower() in ("n/a", "none", "-"):
                        fn = ""
                    full = " ".join(x for x in (fn, mn, ln) if x).strip()
                    if not full:
                        continue
                    roles = [x.strip() for x in (r.get("RELATIONSHIP_1"), r.get("RELATIONSHIP_2"), r.get("RELATIONSHIP_3")) if x and x.strip()]
                    rel_by_acc[acc].append(
                        {
                            "name": full,
                            "roles": roles,
                            "clarification": (r.get("RELATIONSHIPCLARIFICATION") or "").strip() or None,
                            "city": (r.get("CITY") or "").strip() or None,
                            "state": (r.get("STATEORCOUNTRY") or "").strip() or None,
                            "zip5": re.sub(r"[^0-9]", "", r.get("ZIPCODE") or "")[:5] or None,
                        }
                    )
                for r in _read_tsv_from_zip(zf, "SIGNATURES.tsv"):
                    acc = (r.get("ACCESSIONNUMBER") or "").strip()
                    if acc not in nc_issuers:
                        continue
                    signer = (r.get("NAMEOFSIGNER") or "").strip()
                    title = (r.get("SIGNATURETITLE") or "").strip()
                    if signer:
                        rel_by_acc[acc].append({"name": signer, "roles": ["Signer"], "clarification": title or None})

                batch: list[tuple[Any, ...]] = []
                for acc, iss in nc_issuers.items():
                    ename = (iss.get("ENTITYNAME") or "").strip()
                    if not ename:
                        continue
                    enorm = normalize_owner_name(ename) or ename.upper()
                    ckey = canonical_owner_key(ename)
                    sub = subs.get(acc, {})
                    off = offs.get(acc, {})
                    street = " ".join(x.strip() for x in (iss.get("STREET1") or "", iss.get("STREET2") or "") if x and x.strip())
                    street_norm = normalize_street_key(street)
                    zip5 = re.sub(r"[^0-9]", "", iss.get("ZIPCODE") or "")[:5] or None
                    inv_cnt = _parse_num(off.get("TOTALNUMBERALREADYINVESTED"))
                    rels = rel_by_acc.get(acc, [])[:15]
                    stats["sponsors_extracted"] += len(rels)

                    batch.append(
                        (
                            acc, st_fips,
                            (iss.get("CIK") or "").strip() or None,
                            ename, enorm, ckey,
                            (iss.get("ENTITYTYPE") or "").strip() or None,
                            (iss.get("JURISDICTIONOFINC") or "").strip() or None,
                            _parse_sec_date(sub.get("FILING_DATE")),
                            (off.get("ISAMENDMENT") or "").strip().lower() == "true",
                            (off.get("INDUSTRYGROUPTYPE") or "").strip() or None,
                            _parse_num(off.get("TOTALOFFERINGAMOUNT")),
                            _parse_num(off.get("TOTALAMOUNTSOLD")),
                            _parse_num(off.get("MINIMUMINVESTMENTACCEPTED")),
                            int(inv_cnt) if inv_cnt is not None else None,
                            street_norm,
                            (iss.get("CITY") or "").strip().upper() or None,
                            (iss.get("STATEORCOUNTRY") or "").strip().upper()[:2] or None,
                            zip5,
                            (iss.get("ISSUERPHONENUMBER") or "").strip() or None,
                            json.dumps(rels),
                            qlabel,
                        )
                    )

                if batch:
                    with conn.cursor() as cur:
                        cur.executemany(
                            """
                            INSERT INTO identity.sec_form_d (
                                accession_number, state_fips, cik,
                                entity_name, entity_name_norm, canonical_key,
                                entity_type, jurisdiction_of_inc, filing_date, is_amendment,
                                industry_group, total_offering_usd, total_sold_usd,
                                minimum_investment, investor_count,
                                street_addr_norm, city, state, zip5, phone,
                                related_persons_json, source_quarter, retrieved_at
                            )
                            VALUES (
                                %s, %s, %s,
                                %s, %s, %s,
                                %s, %s, %s, %s,
                                %s, %s, %s,
                                %s, %s,
                                %s, %s, %s, %s, %s,
                                %s::jsonb, %s, now()
                            )
                            ON CONFLICT (accession_number) DO UPDATE SET
                                total_sold_usd = COALESCE(EXCLUDED.total_sold_usd, identity.sec_form_d.total_sold_usd),
                                related_persons_json = EXCLUDED.related_persons_json,
                                retrieved_at = now()
                            """,
                            batch,
                        )
                    conn.commit()
                    stats["nc_filings_ingested"] += len(batch)

                stats["quarters_processed"] += 1
                time.sleep(0.15)  # Respect SEC EDGAR fair-access (< 10 req/s)

        # Match Form D issuers -> identity.entities by canonical_key (0.95 confidence)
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
            UPDATE identity.sec_form_d AS f
            SET
                matched_entity_id = u.entity_id,
                match_method = 'canonical_name_key',
                match_confidence = 0.950
            FROM unique_ents AS u
            WHERE f.state_fips = %s
              AND f.canonical_key = u.canonical_key
              AND f.matched_entity_id IS NULL
            """,
            (st_fips, st_fips),
        )
        stats["matched_entities_name"] = r_name.rowcount or 0

        # Also extract verified sponsor people from matched Form D filings directly into identity.persons!
        matched_rows = conn.execute(
            """
            SELECT matched_entity_id::text AS eid, accession_number, filing_date, zip5, city, related_persons_json
            FROM identity.sec_form_d
            WHERE state_fips = %s AND matched_entity_id IS NOT NULL
            """,
            (st_fips,),
        ).fetchall()

        for mr in matched_rows:
            rels = mr["related_persons_json"] or []
            for rp in rels:
                nm = (rp.get("name") or "").strip()
                if not nm or re.search(r"\b(LLC|LP|INC|CORP|FUND|PARTNERS|HOLDINGS|MANAGEMENT|CAPITAL|GROUP)\b", nm, re.I):
                    continue
                pkey = canonical_person_key(nm)
                if not pkey:
                    continue
                pnorm = re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", nm.upper())).strip()
                z5 = rp.get("zip5") or mr["zip5"]
                pid = conn.execute(
                    """
                    INSERT INTO identity.persons (
                        state_fips, full_name, full_name_norm, canonical_name_key,
                        primary_city, primary_state, primary_zip5,
                        confidence, source_id, redistribution_policy, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 0.950, 'sec_edgar_form_d', 'public_unrestricted', now())
                    ON CONFLICT (state_fips, canonical_name_key, COALESCE(primary_zip5, ''))
                    DO UPDATE SET updated_at = now()
                    RETURNING person_id::text AS pid
                    """,
                    (st_fips, nm, pnorm, pkey, rp.get("city") or mr["city"], rp.get("state") or "NC", z5),
                ).fetchone()["pid"]
                conn.execute(
                    """
                    INSERT INTO identity.edges (
                        state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                        evidence_tier, confidence, effective_from, source_id,
                        redistribution_policy, evidence_json
                    )
                    VALUES (%s, 'person', %s, 'entity', %s, 'FORM_D_RELATED_PERSON',
                            'proven_record', 0.950, %s, 'sec_edgar_form_d', 'public_unrestricted', %s::jsonb)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        st_fips, pid, mr["eid"], mr["filing_date"],
                        json.dumps({"accession_number": mr["accession_number"], "roles": rp.get("roles"), "clarification": rp.get("clarification")}),
                    ),
                )
        conn.commit()

    return stats
