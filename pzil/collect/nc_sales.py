"""Multi-County North Carolina Official Sales & Deed Transfer Collectors.

Pulls verified public county assessor/GIS sales records for North Carolina's
major metros into the multi-parcel-safe ``core.parcel_transfers`` and
``core.parcel_transfer_members`` tables, then updates each parcel's latest sale
rollup without ever copying multi-parcel bundle prices onto individual parcels.

Counties covered (NC-first):
  - Mecklenburg (37-119): TaxParcelSales (1.6M+ historical records)
  - Wake (37-183): Wake County Property/Parcels (359k+ priced sales + HEATEDAREA)
  - Buncombe (37-021): Buncombe County saledata (394k+ full historical sales)
  - Durham (37-063): Durham County Parcels_NEW (package & land sales + deed refs)
"""

from __future__ import annotations

import gzip
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from pzil.collect.arcgis import pull_arcgis_to_raw_landing
from pzil.collect.http import PoliteHttpClient
from pzil.collect.nconemap import _to_date, _to_dec
from pzil.db import Database
from pzil.identity import canonical_parcel_id, canonical_transfer_id
from pzil.provenance import resolve_parcel_sale_price

BUNCOMBE_SALES_URL = "https://services6.arcgis.com/VLA0ImJ33zhtGEaP/arcgis/rest/services/saledata/FeatureServer/0"
MECKLENBURG_SALES_URL = "https://meckgis.mecklenburgcountync.gov/server/rest/services/TaxParcelSales/FeatureServer/0"
WAKE_PARCELS_URL = "https://maps.wakegov.com/arcgis/rest/services/Property/Parcels/MapServer/0"
DURHAM_PARCELS_URL = "https://services2.arcgis.com/G5vR3cOjh6g2Ed8E/arcgis/rest/services/Parcels_NEW/FeatureServer/0"


def _persist_county_transfers(
    db: Database,
    *,
    county_fips: str,
    source_id: str,
    groups: dict[str, list[dict[str, Any]]],
) -> dict[str, int]:
    """Writes grouped county transfers + members and updates parcel latest-sale rollups."""
    co = county_fips.zfill(3)
    now = datetime.now(timezone.utc)
    transfers_loaded = 0
    members_loaded = 0

    transfer_batch: list[tuple[Any, ...]] = []
    member_batch: list[tuple[Any, ...]] = []

    upsert_transfer_sql = """
        INSERT INTO core.parcel_transfers (
            transfer_id, state_fips, county_fips, instrument_number, deed_book, deed_page,
            recording_date, sale_date, total_consideration, parcel_count,
            deed_type, grantor_name, grantee_name, is_arms_length, source_id, retrieved_at
        )
        VALUES (%s, '37', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (transfer_id) DO UPDATE SET
            parcel_count = EXCLUDED.parcel_count,
            total_consideration = COALESCE(EXCLUDED.total_consideration, core.parcel_transfers.total_consideration),
            grantor_name = COALESCE(EXCLUDED.grantor_name, core.parcel_transfers.grantor_name),
            grantee_name = COALESCE(EXCLUDED.grantee_name, core.parcel_transfers.grantee_name),
            is_arms_length = COALESCE(EXCLUDED.is_arms_length, core.parcel_transfers.is_arms_length),
            retrieved_at = EXCLUDED.retrieved_at
    """
    upsert_member_sql = """
        INSERT INTO core.parcel_transfer_members (
            transfer_id, state_fips, county_fips, parcel_id, canonical_id,
            allocated_price, price_basis, match_lane, match_confidence
        )
        VALUES (%s, '37', %s, %s, %s, %s, %s, 'direct_parcel_id', 1.000)
        ON CONFLICT (transfer_id, state_fips, county_fips, parcel_id) DO UPDATE SET
            allocated_price = EXCLUDED.allocated_price,
            price_basis = EXCLUDED.price_basis
    """

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        for inst_key, items in groups.items():
            pids = sorted({it["parcel_id"] for it in items if it.get("parcel_id")})
            if not pids:
                continue
            first = items[0]
            total_cons: Decimal | None = first.get("sale_price")
            if total_cons is not None and total_cons <= 0:
                total_cons = None
            tid = canonical_transfer_id("37", co, source_id, inst_key)

            transfer_batch.append(
                (
                    str(tid),
                    co,
                    first.get("instrument_number") or inst_key,
                    first.get("deed_book"),
                    first.get("deed_page"),
                    first.get("recording_date") or first.get("sale_date"),
                    first.get("sale_date"),
                    total_cons,
                    len(pids),
                    first.get("deed_type"),
                    first.get("grantor"),
                    first.get("grantee"),
                    first.get("is_arms_length"),
                    source_id,
                    now,
                )
            )
            transfers_loaded += 1

            p_price, p_basis, _, _ = resolve_parcel_sale_price(
                total_consideration=total_cons,
                parcel_count=len(pids),
            )
            for pid in pids:
                cid = canonical_parcel_id("37", co, pid)
                member_batch.append((str(tid), co, pid, str(cid), p_price, p_basis))
                members_loaded += 1

            if len(transfer_batch) >= 2000:
                with conn.cursor() as cur:
                    cur.executemany(upsert_transfer_sql, transfer_batch)
                    cur.executemany(upsert_member_sql, member_batch)
                conn.commit()
                transfer_batch.clear()
                member_batch.clear()

        if transfer_batch:
            with conn.cursor() as cur:
                cur.executemany(upsert_transfer_sql, transfer_batch)
                cur.executemany(upsert_member_sql, member_batch)
            conn.commit()

        # Transfer-aware rollup onto core.parcels (split into indexed parcel_id & alt_parcel_id passes)
        r1 = conn.execute(
            """
            UPDATE core.parcels AS p
            SET last_transfer_id = latest.transfer_id,
                last_sale_date = latest.sale_date,
                last_sale_price = latest.allocated_price,
                last_sale_price_basis = latest.price_basis,
                last_transfer_total_price = latest.total_consideration,
                last_transfer_parcel_count = latest.parcel_count
            FROM (
                SELECT DISTINCT ON (m.parcel_id)
                    m.parcel_id, t.transfer_id, t.sale_date,
                    m.allocated_price, m.price_basis, t.total_consideration, t.parcel_count
                FROM core.parcel_transfer_members AS m
                JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
                WHERE m.state_fips = '37' AND m.county_fips = %s
                ORDER BY m.parcel_id, t.sale_date DESC NULLS LAST
            ) AS latest
            WHERE p.state_fips = '37'
              AND p.county_fips = %s
              AND p.parcel_id = latest.parcel_id
            """,
            (co, co),
        )
        r2 = conn.execute(
            """
            UPDATE core.parcels AS p
            SET last_transfer_id = latest.transfer_id,
                last_sale_date = latest.sale_date,
                last_sale_price = latest.allocated_price,
                last_sale_price_basis = latest.price_basis,
                last_transfer_total_price = latest.total_consideration,
                last_transfer_parcel_count = latest.parcel_count
            FROM (
                SELECT DISTINCT ON (m.parcel_id)
                    m.parcel_id, t.transfer_id, t.sale_date,
                    m.allocated_price, m.price_basis, t.total_consideration, t.parcel_count
                FROM core.parcel_transfer_members AS m
                JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
                WHERE m.state_fips = '37' AND m.county_fips = %s
                ORDER BY m.parcel_id, t.sale_date DESC NULLS LAST
            ) AS latest
            WHERE p.state_fips = '37'
              AND p.county_fips = %s
              AND p.last_transfer_id IS NULL
              AND p.alt_parcel_id = latest.parcel_id
            """,
            (co, co),
        )
        conn.commit()
        rollup_updated = int((r1.rowcount or 0) + (r2.rowcount or 0))

    return {
        "county_fips": co,
        "source_id": source_id,
        "transfers_loaded": transfers_loaded,
        "members_loaded": members_loaded,
        "parcels_updated": rollup_updated,
    }


def ingest_buncombe_sales(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
    since_year: int = 1900,
    max_records: int | None = None,
) -> dict[str, Any]:
    """Pulls Buncombe County (Asheville, 37-021) full historical saledata FeatureServer (394k+ deeds)."""
    where = "1=1" if since_year <= 1900 else f"DeedDate >= TIMESTAMP '{since_year}-01-01 00:00:00'"
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
        receipt = pull_arcgis_to_raw_landing(
            client,
            source_id="deed_nc_buncombe_county_asheville",
            endpoint=BUNCOMBE_SALES_URL,
            raw_dir=data_dir,
            where=where,
            return_geometry=False,
            max_records=max_records,
        )

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            attrs = json.loads(line).get("attributes") or {}
            # Strip dashes from Buncombe PINN (8697-07-1176-00000 -> 869707117600000) to match core.parcels_37
            pid = re.sub(r"[^A-Za-z0-9]", "", str(attrs.get("PINN") or "")).strip()
            if not pid:
                continue
            sdate = _to_date(attrs.get("DeedDate"))
            book = str(attrs.get("DeedBook") or "").strip() or None
            page = str(attrs.get("DeedPage") or "").strip() or None
            price = _to_dec(attrs.get("AdjustedSalePrice")) or _to_dec(attrs.get("SellingPrice"))
            qual_raw = str(attrs.get("QualifiedSale") or "").strip().upper()
            is_arms = True if qual_raw in ("Y", "YES", "Q", "1", "TRUE") else (False if qual_raw in ("N", "NO", "U", "0", "FALSE") else None)
            inst_key = f"BP:{book}-{page}:{sdate.isoformat() if sdate else ''}" if (book and page) else f"ROW:{pid}:{sdate.isoformat() if sdate else ''}:{price or ''}"
            groups[inst_key].append(
                {
                    "parcel_id": pid,
                    "sale_date": sdate,
                    "recording_date": sdate,
                    "sale_price": price,
                    "deed_book": book,
                    "deed_page": page,
                    "instrument_number": f"{book}-{page}" if (book and page) else inst_key,
                    "grantor": str(attrs.get("Grantor1") or "").strip() or None,
                    "grantee": str(attrs.get("Grantee1") or "").strip() or None,
                    "is_arms_length": is_arms,
                }
            )

    return _persist_county_transfers(
        db,
        county_fips="021",
        source_id="deed_nc_buncombe_county_asheville",
        groups=groups,
    )


def ingest_wake_sales(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
    since_year: int = 2018,
    max_records: int | None = None,
) -> dict[str, Any]:
    """Pulls Wake County (Raleigh, 37-183) priced sales from Wake Property/Parcels."""
    where = f"TOTSALPRICE > 0 AND SALE_DATE >= TIMESTAMP '{since_year}-01-01 00:00:00'"
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
        receipt = pull_arcgis_to_raw_landing(
            client,
            source_id="deed_nc_wake_county",
            endpoint=WAKE_PARCELS_URL,
            raw_dir=data_dir,
            where=where,
            return_geometry=False,
            max_records=max_records,
        )

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    heated_updates: list[tuple[Any, ...]] = []
    with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            attrs = json.loads(line).get("attributes") or {}
            pid = str(attrs.get("PIN_NUM") or attrs.get("REID") or "").strip()
            if not pid:
                continue
            sdate = _to_date(attrs.get("SALE_DATE") or attrs.get("DEED_DATE"))
            ddate = _to_date(attrs.get("DEED_DATE")) or sdate
            book = str(attrs.get("DEED_BOOK") or "").strip() or None
            page = str(attrs.get("DEED_PAGE") or "").strip() or None
            price = _to_dec(attrs.get("TOTSALPRICE"))
            inst_key = f"BP:{book}-{page}:{sdate.isoformat() if sdate else ''}" if (book and page) else f"WAKE:{pid}:{sdate.isoformat() if sdate else ''}"
            groups[inst_key].append(
                {
                    "parcel_id": pid,
                    "sale_date": sdate,
                    "recording_date": ddate,
                    "sale_price": price,
                    "deed_book": book,
                    "deed_page": page,
                    "instrument_number": f"{book}-{page}" if (book and page) else inst_key,
                    "grantee": str(attrs.get("OWNER") or "").strip() or None,
                }
            )
            heated = _to_dec(attrs.get("HEATEDAREA"))
            if heated is not None and heated > 0:
                heated_updates.append((heated, pid))

    res = _persist_county_transfers(
        db,
        county_fips="183",
        source_id="deed_nc_wake_county",
        groups=groups,
    )

    # Also backfill building_sqft on Wake parcels where NC OneMap left it NULL (fast set-based temp-table join)
    if heated_updates:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            conn.execute("CREATE TEMP TABLE _wake_heated (parcel_key TEXT, heated NUMERIC(12,2)) ON COMMIT DROP")
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO _wake_heated (parcel_key, heated) VALUES (%s, %s)",
                    [(p, h) for h, p in heated_updates],
                )
            conn.execute("CREATE INDEX ON _wake_heated (parcel_key)")
            conn.execute(
                """
                UPDATE core.parcels AS p
                SET building_sqft = COALESCE(p.building_sqft, w.heated)
                FROM _wake_heated AS w
                WHERE p.state_fips = '37' AND p.county_fips = '183'
                  AND p.parcel_id = w.parcel_key
                  AND p.building_sqft IS NULL
                """
            )
            conn.execute(
                """
                UPDATE core.parcels AS p
                SET building_sqft = COALESCE(p.building_sqft, w.heated)
                FROM _wake_heated AS w
                WHERE p.state_fips = '37' AND p.county_fips = '183'
                  AND p.alt_parcel_id = w.parcel_key
                  AND p.building_sqft IS NULL
                """
            )
            conn.commit()
    res["wake_heated_candidates"] = len(heated_updates)
    return res


def ingest_durham_sales(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
    since_year: int = 2018,
    max_records: int | None = None,
) -> dict[str, Any]:
    """Pulls Durham County (37-063) priced package & land sales from Parcels_NEW."""
    where = (
        f"(PKG_SALE_PRICE > 0 AND PKG_SALE_DATE >= TIMESTAMP '{since_year}-01-01 00:00:00') "
        f"OR (LAND_SALE_PRICE > 0 AND LAND_SALE_DATE >= TIMESTAMP '{since_year}-01-01 00:00:00')"
    )
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
        receipt = pull_arcgis_to_raw_landing(
            client,
            source_id="deed_nc_durham_county",
            endpoint=DURHAM_PARCELS_URL,
            raw_dir=data_dir,
            where=where,
            return_geometry=False,
            max_records=max_records,
        )

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            attrs = json.loads(line).get("attributes") or {}
            pid = str(attrs.get("PIN") or attrs.get("REID") or "").strip()
            if not pid:
                continue
            pkg_price = _to_dec(attrs.get("PKG_SALE_PRICE"))
            pkg_date = _to_date(attrs.get("PKG_SALE_DATE"))
            land_price = _to_dec(attrs.get("LAND_SALE_PRICE"))
            land_date = _to_date(attrs.get("LAND_SALE_DATE"))
            if pkg_price and pkg_price > 0:
                price, sdate = pkg_price, pkg_date or _to_date(attrs.get("DEED_DATE"))
            else:
                price, sdate = land_price, land_date or _to_date(attrs.get("DEED_DATE"))
            if not price or price <= 0:
                continue
            book = str(attrs.get("DEED_BOOK") or "").strip() or None
            page = str(attrs.get("DEED_PAGE") or "").strip() or None
            inst_key = f"BP:{book}-{page}:{sdate.isoformat() if sdate else ''}" if (book and page) else f"DUR:{pid}:{sdate.isoformat() if sdate else ''}"
            groups[inst_key].append(
                {
                    "parcel_id": pid,
                    "sale_date": sdate,
                    "recording_date": _to_date(attrs.get("DEED_DATE")) or sdate,
                    "sale_price": price,
                    "deed_book": book,
                    "deed_page": page,
                    "instrument_number": f"{book}-{page}" if (book and page) else inst_key,
                    "grantee": str(attrs.get("PROPERTY_OWNER") or "").strip() or None,
                }
            )

    return _persist_county_transfers(
        db,
        county_fips="063",
        source_id="deed_nc_durham_county",
        groups=groups,
    )


def ingest_mecklenburg_full_sales(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
    since_year: int = 1900,
    max_records: int | None = None,
) -> dict[str, Any]:
    """Pulls Mecklenburg County (Charlotte, 37-119) full historical TaxParcelSales using batched upserts."""
    where = "1=1" if since_year <= 1900 else f"saledate >= TIMESTAMP '{since_year}-01-01 00:00:00'"
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.15, timeout_sec=90.0) as client:
        receipt = pull_arcgis_to_raw_landing(
            client,
            source_id="deed_nc_mecklenburg_sales",
            endpoint=MECKLENBURG_SALES_URL,
            raw_dir=data_dir,
            where=where,
            return_geometry=False,
            max_records=max_records,
        )

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            attrs = json.loads(line).get("attributes") or {}
            pid = str(attrs.get("parcelid") or attrs.get("pid") or "").strip()
            if not pid:
                continue
            sdate = _to_date(attrs.get("saledate"))
            legref = str(attrs.get("legalreference") or "").strip()
            book, page = (legref.split("-", 1) + [""])[:2] if "-" in legref else (legref, "")
            tid_raw = attrs.get("transferid")
            inst_key = f"TID:{tid_raw}" if tid_raw is not None else f"REF:{legref}:{sdate.isoformat() if sdate else pid}"
            groups[inst_key].append(
                {
                    "parcel_id": pid,
                    "sale_date": sdate,
                    "recording_date": sdate,
                    "sale_price": _to_dec(attrs.get("saleprice")),
                    "deed_book": book or None,
                    "deed_page": page or None,
                    "instrument_number": legref or inst_key,
                    "deed_type": str(attrs.get("deeddescription") or "").strip() or None,
                    "grantor": str(attrs.get("grantor") or "").strip() or None,
                    "grantee": str(attrs.get("grantee") or "").strip() or None,
                }
            )

    return _persist_county_transfers(
        db,
        county_fips="119",
        source_id="deed_nc_mecklenburg_sales",
        groups=groups,
    )


def backfill_nconemap_baseline_deeds(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Backfills baseline recorded deeds from `core.parcels` (`last_sale_date`/`deedbook`/`deedpage`)
    across all 100 NC counties for parcels that do not yet have a deed record on that date.
    """
    st = state_fips.zfill(2)
    with db.connection() as conn:
        counties = [
            r["county_fips"]
            for r in conn.execute(
                "SELECT DISTINCT county_fips FROM core.parcels WHERE state_fips = %s ORDER BY county_fips",
                (st,),
            ).fetchall()
        ]

    inserted_transfers = 0
    inserted_members = 0
    for co in counties:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            # Insert deterministic baseline deed per parcel where last_sale_date exists & no county transfer covers it
            c_t = conn.execute(
                """
                WITH src AS (
                    SELECT
                        p.canonical_id,
                        p.county_fips,
                        p.parcel_id,
                        p.last_sale_date AS sdate,
                        CASE WHEN p.last_sale_price > 0 THEN p.last_sale_price ELSE NULL END AS sprice,
                        NULLIF(TRIM(p.owner_name), '') AS grantee,
                        NULLIF(TRIM(COALESCE(p.raw_attributes->>'deedbook', p.raw_attributes->>'DEEDBOOK')), '') AS dbook,
                        NULLIF(TRIM(COALESCE(p.raw_attributes->>'deedpage', p.raw_attributes->>'DEEDPAGE')), '') AS dpage,
                        md5('nconemap_deed:' || p.canonical_id::text || ':' || p.last_sale_date::text)::uuid AS tid
                    FROM core.parcels AS p
                    WHERE p.state_fips = %s
                      AND p.county_fips = %s
                      AND p.last_sale_date IS NOT NULL
                      AND p.last_sale_date >= DATE '1900-01-01'
                      AND p.last_sale_date <= CURRENT_DATE
                      AND NOT EXISTS (
                          SELECT 1
                          FROM core.parcel_transfer_members m
                          JOIN core.parcel_transfers t ON t.transfer_id = m.transfer_id
                          WHERE m.canonical_id = p.canonical_id
                            AND t.sale_date = p.last_sale_date
                      )
                ),
                ins_t AS (
                    INSERT INTO core.parcel_transfers (
                        transfer_id, state_fips, county_fips, instrument_number,
                        deed_book, deed_page, recording_date, sale_date,
                        total_consideration, parcel_count, grantee_name,
                        source_id, retrieved_at
                    )
                    SELECT
                        tid, %s, county_fips,
                        COALESCE(NULLIF(CONCAT_WS('-', dbook, dpage), ''), 'NCOM:' || parcel_id || ':' || sdate::text),
                        dbook, dpage, sdate, sdate,
                        sprice, 1, grantee,
                        'nconemap_parcel_deed', now()
                    FROM src
                    ON CONFLICT (transfer_id) DO NOTHING
                    RETURNING transfer_id
                ),
                ins_m AS (
                    INSERT INTO core.parcel_transfer_members (
                        transfer_id, state_fips, county_fips, parcel_id, canonical_id,
                        allocated_price, price_basis, match_lane, match_confidence
                    )
                    SELECT
                        tid, %s, county_fips, parcel_id, canonical_id,
                        sprice, CASE WHEN sprice IS NOT NULL THEN 'single_parcel' ELSE 'unpriced' END,
                        'direct_parcel_id', 1.000
                    FROM src
                    ON CONFLICT (transfer_id, state_fips, county_fips, parcel_id) DO NOTHING
                    RETURNING transfer_id
                )
                SELECT
                    (SELECT count(*) FROM ins_t) AS t_cnt,
                    (SELECT count(*) FROM ins_m) AS m_cnt
                """,
                (st, co, st, st),
            ).fetchone()
            conn.commit()
            if c_t:
                inserted_transfers += int(c_t["t_cnt"] or 0)
                inserted_members += int(c_t["m_cnt"] or 0)
        if inserted_transfers and int(co) % 25 == 1:
            print(f"  [nconemap_deeds] through {st}-{co}: transfers={inserted_transfers:,}", flush=True)

    return {
        "stage": "nconemap_baseline_deeds",
        "state_fips": st,
        "counties_processed": len(counties),
        "transfers_inserted": inserted_transfers,
        "members_inserted": inserted_members,
    }
