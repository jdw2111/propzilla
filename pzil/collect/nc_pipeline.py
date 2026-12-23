"""End-to-end resumable North Carolina ingestion pipeline (NC OneMap + FEMA + Sales + Zoning + Voters)."""

from __future__ import annotations

import gzip
import json
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from pzil.collect.arcgis import iter_arcgis_features_keyset, pull_arcgis_to_raw_landing
from pzil.collect.http import PoliteHttpClient
from pzil.collect.identity_sources import load_ncsbe_zip
from pzil.collect.nconemap import _to_date, _to_dec, map_nc_parcel_feature
from pzil.db import Database
from pzil.etl.gates import run_parcel_gates
from pzil.etl.publish_pg import _arcgis_rings_to_multipolygon_wkt
from pzil.identity import canonical_parcel_id, canonical_transfer_id
from pzil.identity_graph.resolver import rebuild_nc_identity_graph
from pzil.provenance import resolve_parcel_sale_price

NCONEMAP_PARCELS_URL = "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/MapServer/1"
MECK_SALES_URL = "https://meckgis.mecklenburgcountync.gov/server/rest/services/TaxParcelSales/FeatureServer/0"
FEMA_NFHL_URL = "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28"
NCSBE_VOTER_ZIP_URL = "https://s3.amazonaws.com/dl.ncsbe.gov/data/ncvoter_Statewide.zip"

# All 100 North Carolina 3-digit county FIPS codes (001..199 odd numbers)
NC_COUNTY_FIPS: list[str] = [f"{i:03d}" for i in range(1, 200, 2)]

# Priority metro counties first so Charlotte/Raleigh/Triad/Asheville/Durham go live immediately
NC_PRIORITY_COUNTIES: list[str] = [
    "119",  # Mecklenburg (Charlotte)
    "183",  # Wake (Raleigh)
    "081",  # Guilford (Greensboro)
    "067",  # Forsyth (Winston-Salem)
    "063",  # Durham
    "021",  # Buncombe (Asheville)
    "025",  # Cabarrus
    "179",  # Union
    "071",  # Gaston
    "097",  # Iredell (Mooresville/Statesville)
    "129",  # New Hanover (Wilmington)
    "135",  # Orange (Chapel Hill)
]


def _strip_county_sentinels(rows: list[dict[str, Any]]) -> None:
    """Coerces obvious county-wide upstream sentinel placeholders (e.g. lot_sqft=0, 2001-01-01) to NULL."""
    if not rows:
        return
    # 1. Zero, negative, or sub-50-sqft placeholder lot_sqft (e.g. Cumberland 0.0001 ac = 4.36 sqft) -> NULL
    for r in rows:
        lsq = r.get("lot_sqft")
        if lsq is not None and Decimal(str(lsq)) <= Decimal("50"):
            r["lot_sqft"] = None
            r["lot_acres"] = None
            wf = dict(r.get("withheld_fields") or {})
            wf["lot_sqft"] = "sentinel_nonpositive_or_tiny"
            r["withheld_fields"] = wf

    # 2. Detect county-wide date placeholders (e.g. Camden County 2001-01-01 on 66.7% of rows)
    from collections import Counter

    date_counts = Counter(str(r["last_sale_date"]) for r in rows if r.get("last_sale_date") is not None)
    total_dated = sum(date_counts.values())
    if total_dated >= 200:
        top_date, top_cnt = date_counts.most_common(1)[0]
        if (top_cnt / total_dated) >= 0.45:
            for r in rows:
                if r.get("last_sale_date") is not None and str(r["last_sale_date"]) == top_date:
                    r["last_sale_date"] = None
                    wf = dict(r.get("withheld_fields") or {})
                    wf["last_sale_date"] = f"sentinel_date_{top_date}"
                    r["withheld_fields"] = wf


def ingest_nconemap_county(
    db: Database,
    *,
    county_fips: str,
    data_dir: Path,
    user_agent: str,
    build_id: str,
    max_records: int | None = None,
) -> dict[str, Any]:
    """Pulls one NC county from NC OneMap (3-digit cntyfips), gates it, and upserts into core.parcels_37."""
    co = county_fips.strip().zfill(3)
    co_nozero = co.lstrip("0") or "0"
    source_id = f"nconemap_37{co}"
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
        receipt = pull_arcgis_to_raw_landing(
            client,
            source_id=source_id,
            endpoint=NCONEMAP_PARCELS_URL,
            raw_dir=data_dir,
            where=f"cntyfips IN ('{co}','{co_nozero}')",
            return_geometry=True,
            max_records=max_records,
        )

    # Stream-map & dedupe on canonical_id (prevents case/punctuation collisions)
    dedup: dict[str, dict[str, Any]] = {}
    retrieved_at = datetime.now(timezone.utc)
    with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            feat = json.loads(line)
            mapped = map_nc_parcel_feature(
                feat,
                county_fips=co,
                source_id=source_id,
                retrieved_at=retrieved_at,
                build_id=build_id,
                is_mecklenburg_direct=False,
            )
            if mapped:
                dedup[mapped["canonical_id"]] = mapped

    rows = list(dedup.values())
    _strip_county_sentinels(rows)
    gate = run_parcel_gates(
        rows,
        state_fips="37",
        max_out_of_bbox_pct=0.02,
        sentinel_share_threshold=0.50,  # Some rural counties legitimately have uniform tax/lot blanks
    )
    if not gate.passed:
        return {
            "county_fips": co,
            "status": "gated_failed",
            "row_count": len(rows),
            "gate_report": gate.to_dict(),
        }

    upsert_sql = """
        INSERT INTO core.parcels (
            state_fips, county_fips, parcel_id, canonical_id, alt_parcel_id,
            geom, centroid, latitude, longitude,
            situs_address, situs_city, situs_state, situs_zip5, normalized_address,
            owner_name, owner_name_norm, owner_type, mail_address, mail_city, mail_state, mail_zip5, is_absentee,
            land_value, improvement_value, assessed_total, tax_year,
            lot_sqft, lot_acres, building_sqft, year_built, bedrooms, bathrooms, stories,
            property_class, land_use_code, land_use_desc, subdivision, legal_description,
            last_sale_date, last_sale_price, last_sale_price_basis,
            zoning_code, split_zoned, permit_count,
            source_id, effective_date, retrieved_at, built_at, build_id,
            withheld_fields, raw_attributes
        )
        VALUES (
            %s, %s, %s, %s, %s,
            CASE WHEN %s::text IS NOT NULL THEN ST_Multi(ST_MakeValid(ST_GeomFromText(%s::text, 4326))) ELSE NULL END,
            CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END,
            %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s::jsonb, %s::jsonb
        )
        ON CONFLICT (state_fips, county_fips, parcel_id) DO UPDATE SET
            alt_parcel_id = EXCLUDED.alt_parcel_id,
            geom = COALESCE(EXCLUDED.geom, core.parcels.geom),
            centroid = COALESCE(EXCLUDED.centroid, core.parcels.centroid),
            latitude = COALESCE(EXCLUDED.latitude, core.parcels.latitude),
            longitude = COALESCE(EXCLUDED.longitude, core.parcels.longitude),
            situs_address = EXCLUDED.situs_address,
            situs_city = EXCLUDED.situs_city,
            situs_zip5 = EXCLUDED.situs_zip5,
            normalized_address = EXCLUDED.normalized_address,
            owner_name = EXCLUDED.owner_name,
            owner_name_norm = EXCLUDED.owner_name_norm,
            owner_type = EXCLUDED.owner_type,
            mail_address = EXCLUDED.mail_address,
            mail_city = EXCLUDED.mail_city,
            mail_state = EXCLUDED.mail_state,
            mail_zip5 = EXCLUDED.mail_zip5,
            is_absentee = EXCLUDED.is_absentee,
            land_value = EXCLUDED.land_value,
            improvement_value = EXCLUDED.improvement_value,
            assessed_total = EXCLUDED.assessed_total,
            lot_sqft = EXCLUDED.lot_sqft,
            lot_acres = EXCLUDED.lot_acres,
            building_sqft = COALESCE(EXCLUDED.building_sqft, core.parcels.building_sqft),
            year_built = COALESCE(EXCLUDED.year_built, core.parcels.year_built),
            property_class = EXCLUDED.property_class,
            land_use_code = EXCLUDED.land_use_code,
            land_use_desc = EXCLUDED.land_use_desc,
            subdivision = EXCLUDED.subdivision,
            legal_description = EXCLUDED.legal_description,
            source_id = EXCLUDED.source_id,
            effective_date = EXCLUDED.effective_date,
            retrieved_at = EXCLUDED.retrieved_at,
            built_at = EXCLUDED.built_at,
            served_at = now(),
            build_id = EXCLUDED.build_id,
            withheld_fields = EXCLUDED.withheld_fields,
            raw_attributes = EXCLUDED.raw_attributes
    """

    batch: list[tuple[Any, ...]] = []
    with db.connection() as conn:
        for r in rows:
            geom_json = json.dumps(r.get("_arcgis_geometry"))
            wkt = _arcgis_rings_to_multipolygon_wkt(geom_json)
            lon, lat = r.get("longitude"), r.get("latitude")
            batch.append(
                (
                    r["state_fips"], r["county_fips"], r["parcel_id"], r["canonical_id"], r.get("alt_parcel_id"),
                    wkt, wkt,
                    lon, lat, lon, lat,
                    lat, lon,
                    r.get("situs_address"), r.get("situs_city"), r.get("situs_state"), r.get("situs_zip5"), r.get("normalized_address"),
                    r.get("owner_name"), r.get("owner_name_norm"), r.get("owner_type"), r.get("mail_address"), r.get("mail_city"), r.get("mail_state"), r.get("mail_zip5"), r.get("is_absentee"),
                    r.get("land_value"), r.get("improvement_value"), r.get("assessed_total"), r.get("tax_year"),
                    r.get("lot_sqft"), r.get("lot_acres"), r.get("building_sqft"), r.get("year_built"), r.get("bedrooms"), r.get("bathrooms"), r.get("stories"),
                    r.get("property_class"), r.get("land_use_code"), r.get("land_use_desc"), r.get("subdivision"), r.get("legal_description"),
                    r.get("last_sale_date"), r.get("last_sale_price"), r.get("last_sale_price_basis"),
                    r.get("zoning_code"), r.get("split_zoned"), r.get("permit_count"),
                    r["source_id"], r.get("effective_date"), r["retrieved_at"], r["built_at"], build_id,
                    json.dumps(r.get("withheld_fields") or {}), json.dumps(r.get("raw_attributes") or {}, default=str),
                )
            )
            if len(batch) >= 1500:
                with conn.cursor() as cur:
                    cur.executemany(upsert_sql, batch)
                conn.commit()
                batch.clear()
        if batch:
            with conn.cursor() as cur:
                cur.executemany(upsert_sql, batch)
            conn.commit()

        # Record build status & pull ledger
        conn.execute(
            """
            INSERT INTO ops.build_runs (build_id, state_fips, finished_at, status, parcel_count, gate_report, notes)
            VALUES (%s, '37', now(), 'serving', %s, %s::jsonb, %s)
            ON CONFLICT (build_id) DO UPDATE SET
                finished_at = now(),
                status = 'serving',
                parcel_count = (SELECT count(*) FROM core.parcels WHERE state_fips = '37')
            """,
            (build_id, len(rows), json.dumps(gate.to_dict()), f"county={co}"),
        )
        conn.commit()

    return {
        "county_fips": co,
        "status": "serving",
        "pulled_rows": receipt.row_count,
        "upserted_rows": len(rows),
        "expected_count": receipt.expected_count,
        "sha256": receipt.sha256[:16],
    }


def sync_zoning_onto_parcels(db: Database, *, state_fips: str = "37") -> int:
    """Propagates loaded `zoning.parcel_zoning` districts onto `core.parcels` via indexed composite-key joins."""
    st = state_fips.zfill(2)
    with db.connection() as conn:
        with conn.transaction():
            conn.execute("SET LOCAL statement_timeout = 0")
            r1 = conn.execute(
                """
                UPDATE core.parcels AS p
                SET zoning_code = COALESCE(pz.base_code, pz.raw_code),
                    zoning_jurisdiction_id = pz.jurisdiction_id,
                    split_zoned = pz.split_zoned
                FROM zoning.parcel_zoning AS pz
                WHERE p.state_fips = %s
                  AND pz.state_fips = p.state_fips
                  AND pz.county_fips = p.county_fips
                  AND pz.parcel_id = p.parcel_id
                """,
                (st,),
            )
            r2 = conn.execute(
                """
                UPDATE core.parcels AS p
                SET zoning_code = COALESCE(pz.base_code, pz.raw_code),
                    zoning_jurisdiction_id = pz.jurisdiction_id,
                    split_zoned = pz.split_zoned
                FROM zoning.parcel_zoning AS pz
                WHERE p.state_fips = %s
                  AND p.zoning_code IS NULL
                  AND p.alt_parcel_id IS NOT NULL
                  AND pz.state_fips = p.state_fips
                  AND pz.county_fips = p.county_fips
                  AND pz.parcel_id = p.alt_parcel_id
                """,
                (st,),
            )
            updated = (r1.rowcount or 0) + (r2.rowcount or 0)
    return updated


def ingest_fema_county_and_join(
    db: Database,
    *,
    county_fips: str,
    data_dir: Path,
    user_agent: str,
    max_records: int | None = None,
) -> dict[str, int]:
    """Pulls live FEMA NFHL flood polygons for an NC county, loads PostGIS, and joins to parcels."""
    co = county_fips.strip().zfill(3)
    dfirm_prefix = f"37{co}C"
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
        receipt = pull_arcgis_to_raw_landing(
            client,
            source_id=f"fema_nfhl_37{co}",
            endpoint=FEMA_NFHL_URL,
            raw_dir=data_dir,
            where=f"DFIRM_ID LIKE '{dfirm_prefix}%'",
            return_geometry=True,
            max_records=max_records,
        )

    batch: list[tuple[Any, ...]] = []
    loaded = 0
    with db.connection() as conn:
        conn.execute("DELETE FROM enrichment.fema_flood_zones WHERE state_fips = '37' AND county_fips = %s", (co,))
        with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                feat = json.loads(line)
                attrs = feat.get("attributes") or {}
                wkt = _arcgis_rings_to_multipolygon_wkt(json.dumps(feat.get("geometry")))
                if not wkt:
                    continue
                fld_zone = str(attrs.get("FLD_ZONE") or "").strip()
                if not fld_zone:
                    continue
                sfha_raw = str(attrs.get("SFHA_TF") or "").strip().upper()
                is_sfha = sfha_raw == "T" or fld_zone.startswith(("A", "V"))
                batch.append(
                    (
                        "37",
                        co,
                        str(attrs.get("DFIRM_ID") or ""),
                        fld_zone,
                        str(attrs.get("ZONE_SUBTY") or "") or None,
                        is_sfha,
                        _to_dec(attrs.get("STATIC_BFE")),
                        wkt,
                    )
                )
                if len(batch) >= 1000:
                    _insert_fema_batch(conn, batch)
                    loaded += len(batch)
                    batch.clear()
        if batch:
            _insert_fema_batch(conn, batch)
            loaded += len(batch)

        # Spatial join flood zone onto parcels in this county
        conn.execute("SET statement_timeout = 0")
        r_upd = conn.execute(
            """
            UPDATE core.parcels AS p
            SET fema_flood_zone = f.fld_zone,
                is_sfha = f.is_sfha
            FROM (
                SELECT DISTINCT ON (p2.canonical_id)
                    p2.canonical_id,
                    fz.fld_zone,
                    fz.is_sfha
                FROM core.parcels AS p2
                JOIN enrichment.fema_flood_zones AS fz
                  ON fz.state_fips = '37'
                 AND fz.county_fips = %s
                 AND ST_Intersects(fz.geom, p2.centroid)
                WHERE p2.state_fips = '37'
                  AND p2.county_fips = %s
                  AND p2.centroid IS NOT NULL
                ORDER BY p2.canonical_id, fz.is_sfha DESC, fz.fld_zone
            ) AS f
            WHERE p.state_fips = '37'
              AND p.county_fips = %s
              AND p.canonical_id = f.canonical_id
            """,
            (co, co, co),
        )
        joined = r_upd.rowcount or 0
        conn.commit()
    return {"fema_polygons_loaded": loaded, "parcels_joined": joined}


def _insert_fema_batch(conn: Any, batch: list[tuple[Any, ...]]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO enrichment.fema_flood_zones (
                state_fips, county_fips, dfirm_id, fld_zone, zone_subty, is_sfha, static_bfe, geom
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, ST_Multi(ST_MakeValid(ST_GeomFromText(%s::text, 4326))))
            """,
            batch,
        )
    conn.commit()


def ingest_mecklenburg_sales(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
    since_year: int = 2022,
    max_records: int | None = None,
) -> dict[str, int]:
    """Pulls Mecklenburg TaxParcelSales and builds multi-parcel-safe `core.parcel_transfers`."""
    where = f"saledate >= TIMESTAMP '{since_year}-01-01 00:00:00'"
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
        receipt = pull_arcgis_to_raw_landing(
            client,
            source_id="deed_nc_mecklenburg_sales",
            endpoint=MECK_SALES_URL,
            raw_dir=data_dir,
            where=where,
            return_geometry=False,
            max_records=max_records,
        )

    # Group by Mecklenburg's own `transferid` (or legalreference+saledate) for exact multi-parcel bundle detection!
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            attrs = (json.loads(line).get("attributes") or {})
            pid = str(attrs.get("parcelid") or attrs.get("pid") or "").strip()
            if not pid:
                continue
            tid_raw = attrs.get("transferid")
            legref = str(attrs.get("legalreference") or "").strip()
            sdate = _to_date(attrs.get("saledate"))
            key = f"TID:{tid_raw}" if tid_raw is not None else f"REF:{legref}:{sdate.isoformat() if sdate else pid}"
            groups[key].append(attrs)

    now = datetime.now(timezone.utc)
    transfers_loaded = 0
    members_loaded = 0

    with db.connection() as conn:
        for inst_key, items in groups.items():
            pids = sorted({str(it.get("parcelid") or it.get("pid")).strip() for it in items})
            first = items[0]
            sdate = _to_date(first.get("saledate"))
            total_cons = _to_dec(first.get("saleprice"))
            legref = str(first.get("legalreference") or "").strip()
            book, page = (legref.split("-", 1) + [""])[:2] if "-" in legref else (legref, "")
            tid = canonical_transfer_id("37", "119", "deed_nc_mecklenburg_sales", inst_key)

            conn.execute(
                """
                INSERT INTO core.parcel_transfers (
                    transfer_id, state_fips, county_fips, instrument_number, deed_book, deed_page,
                    recording_date, sale_date, total_consideration, parcel_count,
                    deed_type, grantor_name, grantee_name, source_id, retrieved_at
                )
                VALUES (%s, '37', '119', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'deed_nc_mecklenburg_sales', %s)
                ON CONFLICT (transfer_id) DO UPDATE SET
                    parcel_count = EXCLUDED.parcel_count,
                    total_consideration = EXCLUDED.total_consideration,
                    retrieved_at = EXCLUDED.retrieved_at
                """,
                (
                    str(tid),
                    legref or inst_key,
                    book or None,
                    page or None,
                    sdate,
                    sdate,
                    total_cons,
                    len(pids),
                    str(first.get("deeddescription") or "") or None,
                    str(first.get("grantor") or "") or None,
                    str(first.get("grantee") or "") or None,
                    now,
                ),
            )
            transfers_loaded += 1

            p_price, p_basis, _, _ = resolve_parcel_sale_price(
                total_consideration=total_cons,
                parcel_count=len(pids),
            )
            for pid in pids:
                cid = canonical_parcel_id("37", "119", pid)
                conn.execute(
                    """
                    INSERT INTO core.parcel_transfer_members (
                        transfer_id, state_fips, county_fips, parcel_id, canonical_id,
                        allocated_price, price_basis, match_lane, match_confidence
                    )
                    VALUES (%s, '37', '119', %s, %s, %s, %s, 'direct_parcel_id', 1.000)
                    ON CONFLICT (transfer_id, state_fips, county_fips, parcel_id) DO UPDATE SET
                        allocated_price = EXCLUDED.allocated_price,
                        price_basis = EXCLUDED.price_basis
                    """,
                    (str(tid), pid, str(cid), p_price, p_basis),
                )
                members_loaded += 1
        conn.commit()

        # Update parcels' latest sale strictly via transfer-aware logic (no bundle price leak!)
        conn.execute("SET statement_timeout = 0")
        conn.execute(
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
                    m.parcel_id,
                    t.transfer_id,
                    t.sale_date,
                    m.allocated_price,
                    m.price_basis,
                    t.total_consideration,
                    t.parcel_count
                FROM core.parcel_transfer_members AS m
                JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
                WHERE m.state_fips = '37' AND m.county_fips = '119'
                ORDER BY m.parcel_id, t.sale_date DESC NULLS LAST
            ) AS latest
            WHERE p.state_fips = '37'
              AND p.county_fips = '119'
              AND (p.parcel_id = latest.parcel_id OR p.alt_parcel_id = latest.parcel_id)
            """
        )
        conn.commit()

    return {"transfers_loaded": transfers_loaded, "members_loaded": members_loaded}


def download_and_load_ncsbe_voters(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
    max_rows: int | None = None,
) -> dict[str, Any]:
    """Downloads free official NC SBE public voter file ZIP and rebuilds the NC Identity Graph."""
    out_dir = data_dir / "raw_landing" / "nc_sbe"
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = out_dir / "ncvoter_Statewide.zip"

    if not zip_path.exists() or zip_path.stat().st_size < 10_000_000:
        tmp_path = out_dir / "ncvoter_Statewide.zip.part"
        with httpx.Client(headers={"User-Agent": user_agent}, timeout=300.0, follow_redirects=True) as client:
            with client.stream("GET", NCSBE_VOTER_ZIP_URL) as resp:
                resp.raise_for_status()
                with tmp_path.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                        fh.write(chunk)
        tmp_path.replace(zip_path)

    loaded = load_ncsbe_zip(db, zip_path, max_rows=max_rows)
    graph = rebuild_nc_identity_graph(db, state_fips="37")
    return {"voters_loaded": loaded, "identity_graph": graph}
