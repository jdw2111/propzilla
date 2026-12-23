"""Live NC Building Permit & Code Violation Collector + Permit Rollup Updater.

Strictly collects verified North Carolina building/trade/demo permit layers (excluding
non-building environmental/landfill/out-of-state layers per Propzilla Lessons L50 & L55).
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pzil.collect.arcgis import pull_arcgis_to_raw_landing
from pzil.collect.http import PoliteHttpClient
from pzil.collect.nconemap import _first, _ring_centroid, _to_date, _to_dec
from pzil.db import Database
from pzil.etl.matcher import run_postgis_permit_matcher
from pzil.identity import coords_in_state_bbox

# Curated verified NC building/trade/demolition permit sources in ops.sources
VERIFIED_NC_PERMIT_SOURCES: list[tuple[str, str | None]] = [
    ("permit_14", "119"),    # Mecklenburg County / Charlotte Building Permits
    ("permit_1901", "183"),  # City of Raleigh Building Permits
    ("permit_1602", "183"),  # City of Raleigh (Past 31 Days)
    ("permit_3728", "183"),  # Wake County (Apex, Holly Springs, Fuquay-Varina, Wake Forest)
    ("permit_45", "063"),    # City/County of Durham Building Permits
    ("permit_2449", "063"),  # Durham Demolition Permits
    ("permit_2729", "081"),  # Greensboro Trade/Building Permits
    ("permit_2884", "021"),  # City of Asheville Permit Inspections
    ("permit_3730", "129"),  # New Hanover County (Wilmington) Building Permits
    ("permit_3126", "001"),  # Alamance County Building Permits
    ("permit_3020", "133"),  # Onslow County Residential Building Permits
    ("permit_1802", "147"),  # Pitt County Building Permits
]


def ingest_nc_permits(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
    source_ids: list[str] | None = None,
    max_records_per_source: int | None = None,
) -> dict[str, Any]:
    """Pulls verified NC building permit feeds, loads `core.permits`, runs PostGIS matcher, and updates parcel rollups."""
    targets = VERIFIED_NC_PERMIT_SOURCES
    if source_ids:
        wanted = set(source_ids)
        targets = [(sid, co) for sid, co in targets if sid in wanted]

    summary: dict[str, Any] = {"sources": {}, "total_loaded": 0}
    now = datetime.now(timezone.utc)

    with db.connection() as conn:
        src_map = {
            r["source_id"]: r
            for r in conn.execute(
                "SELECT source_id, county_fips, endpoint FROM ops.sources WHERE state_fips = '37' AND source_id = ANY(%s)",
                ([t[0] for t in targets],),
            ).fetchall()
        }

    upsert_sql = """
        INSERT INTO core.permits (
            permit_uid, source_id, source_record_id, state_fips, county_fips,
            permit_number, permit_type, work_class, status, description,
            issued_date, applied_date, completed_date, valuation,
            site_address, contractor_name, latitude, longitude, retrieved_at, raw_attributes
        )
        VALUES (%s, %s, %s, '37', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
        ON CONFLICT (permit_uid) DO UPDATE SET
            status = COALESCE(EXCLUDED.status, core.permits.status),
            completed_date = COALESCE(EXCLUDED.completed_date, core.permits.completed_date),
            valuation = COALESCE(EXCLUDED.valuation, core.permits.valuation),
            retrieved_at = EXCLUDED.retrieved_at
    """

    for sid, default_co in targets:
        row_meta = src_map.get(sid)
        if not row_meta:
            summary["sources"][sid] = {"status": "missing_in_registry"}
            continue
        endpoint = row_meta["endpoint"]
        co = row_meta.get("county_fips") or default_co
        try:
            with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
                receipt = pull_arcgis_to_raw_landing(
                    client,
                    source_id=sid,
                    endpoint=endpoint,
                    raw_dir=data_dir,
                    where="1=1",
                    return_geometry=True,
                    max_records=max_records_per_source,
                )
        except Exception as exc:
            summary["sources"][sid] = {"status": "failed", "error": str(exc)[:200]}
            continue

        loaded = 0
        batch: list[tuple[Any, ...]] = []
        with db.connection() as conn, gzip.open(receipt.local_path, "rt", encoding="utf-8") as fh:
            for idx, line in enumerate(fh):
                if not line.strip():
                    continue
                feat = json.loads(line)
                attrs = feat.get("attributes") or {}
                geom = feat.get("geometry")
                lon, lat = _ring_centroid(geom)
                if lon is not None and lat is not None and not coords_in_state_bbox("37", lon, lat):
                    lon, lat = None, None

                pnum = _first(attrs, "permitnum", "permit_number", "permit_no", "permitno", "permit_id", "case_number", "record_id", "b1_alt_id")
                rec_id = str(pnum or _first(attrs, "globalid", "objectid", "fid") or f"row_{idx}").strip()
                puid = hashlib.sha256(f"{sid}:{rec_id}".encode("utf-8")).hexdigest()[:40]

                ptype = _first(attrs, "permittype", "permit_type", "type", "permitclass", "workclass", "category")
                wclass = _first(attrs, "workclass", "work_class", "worktype", "work_type", "subtype")
                status = _first(attrs, "status", "statuscurrent", "permit_status", "current_status")
                desc = _first(attrs, "description", "project_desc", "work_desc", "scope", "comments", "projectname")
                issued = _to_date(_first(attrs, "issueddate", "issue_date", "issued_date", "dateissued", "date_issued"))
                applied = _to_date(_first(attrs, "applieddate", "apply_date", "applied_date", "application_date"))
                completed = _to_date(_first(attrs, "completeddate", "complete_date", "finaled_date", "co_date"))
                val = _to_dec(_first(attrs, "estprojectcost", "valuation", "est_cost", "project_cost", "value", "total_value", "const_cost"))
                addr = _first(attrs, "originaladdress1", "address", "site_address", "siteaddress", "full_address", "location", "street_address")
                contractor = _first(attrs, "contractorcompanyname", "contractor", "contractor_name", "applicant", "company_name")

                batch.append(
                    (
                        puid,
                        sid,
                        rec_id,
                        co,
                        str(pnum).strip() if pnum else None,
                        str(ptype).strip()[:120] if ptype else None,
                        str(wclass).strip()[:120] if wclass else None,
                        str(status).strip()[:80] if status else None,
                        str(desc).strip()[:1000] if desc else None,
                        issued,
                        applied,
                        completed,
                        val,
                        str(addr).strip()[:240] if addr else None,
                        str(contractor).strip()[:200] if contractor else None,
                        lat,
                        lon,
                        now,
                        json.dumps(attrs, default=str),
                    )
                )
                if len(batch) >= 1500:
                    with conn.cursor() as cur:
                        cur.executemany(upsert_sql, batch)
                    conn.commit()
                    loaded += len(batch)
                    batch.clear()
            if batch:
                with conn.cursor() as cur:
                    cur.executemany(upsert_sql, batch)
                conn.commit()
                loaded += len(batch)

            conn.execute(
                """
                INSERT INTO ops.pulls (source_id, state_fips, county_fips, finished_at, status, row_count, byte_size, sha256, local_path)
                VALUES (%s, '37', %s, now(), 'delivered', %s, %s, %s, %s)
                """,
                (sid, co, loaded, receipt.byte_size, receipt.sha256, str(receipt.local_path)),
            )
            conn.execute("UPDATE ops.sources SET last_attempt_at=now(), last_success_at=now(), consecutive_fails=0 WHERE source_id=%s", (sid,))
            conn.commit()

        summary["sources"][sid] = {"status": "ok", "loaded": loaded}
        summary["total_loaded"] += loaded

    # Match permits to parcels (PostGIS ST_Contains + county-bounded address) & refresh permit_count rollups!
    match_stats = run_postgis_permit_matcher(db, state_fips="37")
    rollup_updated = refresh_parcel_permit_rollups(db, state_fips="37")
    summary["matcher"] = match_stats
    summary["parcels_rollup_updated"] = rollup_updated
    return summary


def refresh_parcel_permit_rollups(db: Database, *, state_fips: str = "37") -> int:
    """Updates `core.parcels.permit_count` and `last_permit_date` ONLY for matched parcels (unknown stays NULL)."""
    st = state_fips.zfill(2)
    with db.connection() as conn:
        with conn.transaction():
            conn.execute("SET LOCAL statement_timeout = 0")
            res = conn.execute(
                """
                UPDATE core.parcels AS p
                SET permit_count = agg.cnt,
                    last_permit_date = agg.max_dt
                FROM (
                    SELECT canonical_id, COUNT(*)::int AS cnt, MAX(issued_date) AS max_dt
                    FROM core.permits
                    WHERE state_fips = %s AND canonical_id IS NOT NULL
                    GROUP BY canonical_id
                ) AS agg
                WHERE p.state_fips = %s
                  AND p.canonical_id = agg.canonical_id
                """,
                (st, st),
            )
            return res.rowcount or 0
