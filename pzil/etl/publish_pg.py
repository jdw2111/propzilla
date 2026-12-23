"""Atomic per-state Postgres partition swap + rollback-partition auto-expiry (Lessons L38, L42)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from pzil.db import Database


def _arcgis_rings_to_multipolygon_wkt(geom_json: str | None) -> str | None:
    if not geom_json or geom_json == "null":
        return None
    try:
        geom = json.loads(geom_json)
    except Exception:
        return None
    if not isinstance(geom, dict):
        return None
    rings = geom.get("rings")
    if not rings:
        return None
    poly_parts: list[str] = []
    for ring in rings:
        if len(ring) < 4:
            continue
        coords = ", ".join(f"{float(pt[0])} {float(pt[1])}" for pt in ring if len(pt) >= 2)
        if coords:
            poly_parts.append(f"(({coords}))")
    if not poly_parts:
        return None
    return f"MULTIPOLYGON({', '.join(poly_parts)})"


def publish_state_partition(
    db: Database,
    *,
    state_fips: str,
    build_id: str,
    parquet_path: Path,
    batch_size: int = 2000,
) -> int:
    """Stages a gated Parquet build into `core.parcels_<st>_stage`, indexes it, and swaps atomically."""
    st = state_fips.zfill(2)
    live_tbl = f"parcels_{st}"
    stage_tbl = f"parcels_{st}_stage"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
    prev_tbl = f"parcels_{st}_prev_{stamp}"

    tbl = pq.read_table(parquet_path)
    rows = tbl.to_pylist()
    if not rows:
        raise ValueError(f"Refusing to publish empty Parquet build: {parquet_path}")

    with db.connection() as conn:
        conn.execute("SELECT core.ensure_state_partition(%s)", (st,))
        conn.execute(f"DROP TABLE IF EXISTS core.{stage_tbl}")
        conn.execute(f"CREATE TABLE core.{stage_tbl} (LIKE core.parcels INCLUDING DEFAULTS INCLUDING CONSTRAINTS)")

        insert_sql = f"""
            INSERT INTO core.{stage_tbl} (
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
        """
        batch: list[tuple[Any, ...]] = []
        for r in rows:
            wkt = _arcgis_rings_to_multipolygon_wkt(r.get("arcgis_geometry_json"))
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
                    r.get("withheld_fields") or "{}", r.get("raw_attributes") or "{}",
                )
            )
            if len(batch) >= batch_size:
                with conn.cursor() as cur:
                    cur.executemany(insert_sql, batch)
                batch.clear()
        if batch:
            with conn.cursor() as cur:
                cur.executemany(insert_sql, batch)
        conn.commit()

        # Build indexes on stage table before atomic swap
        conn.execute(f"CREATE UNIQUE INDEX ON core.{stage_tbl} (canonical_id)")
        conn.execute(f"CREATE INDEX ON core.{stage_tbl} USING GIST (geom)")
        conn.execute(f"CREATE INDEX ON core.{stage_tbl} USING GIST (centroid)")
        conn.execute(f"CREATE INDEX ON core.{stage_tbl} (county_fips, situs_zip5)")
        conn.execute(f"CREATE INDEX ON core.{stage_tbl} USING GIN (normalized_address gin_trgm_ops) WHERE normalized_address IS NOT NULL")
        conn.execute(f"CREATE INDEX ON core.{stage_tbl} USING GIN (owner_name_norm gin_trgm_ops) WHERE owner_name_norm IS NOT NULL")
        conn.execute(f"CREATE INDEX ON core.{stage_tbl} (zoning_jurisdiction_id, zoning_code) WHERE zoning_code IS NOT NULL")
        conn.execute(f"CREATE INDEX ON core.{stage_tbl} (last_sale_date DESC NULLS LAST) WHERE last_sale_date IS NOT NULL")
        conn.execute(f"ANALYZE core.{stage_tbl}")
        conn.commit()

        # Atomic partition swap inside one transaction
        with conn.transaction():
            conn.execute(f"ALTER TABLE core.parcels DETACH PARTITION core.{live_tbl}")
            conn.execute(f"ALTER TABLE core.{live_tbl} RENAME TO {prev_tbl}")
            conn.execute(f"ALTER TABLE core.{stage_tbl} RENAME TO {live_tbl}")
            conn.execute(f"ALTER TABLE core.parcels ATTACH PARTITION core.{live_tbl} FOR VALUES IN (%s)", (st,))
            conn.execute(
                """
                UPDATE ops.build_runs SET status = 'superseded'
                WHERE state_fips = %s AND status = 'serving'
                """,
                (st,),
            )
            conn.execute(
                """
                INSERT INTO ops.build_runs (build_id, state_fips, finished_at, status, parcel_count, parquet_path)
                VALUES (%s, %s, now(), 'serving', %s, %s)
                ON CONFLICT (build_id) DO UPDATE SET status = 'serving', finished_at = now(), parcel_count = EXCLUDED.parcel_count
                """,
                (build_id, st, len(rows), str(parquet_path)),
            )

        # Keep only the 1 newest `_prev_` rollback partition (Lesson L42 / Ch. 12.6 #7)
        old_prevs = conn.execute(
            """
            SELECT tablename FROM pg_tables
            WHERE schemaname = 'core' AND tablename LIKE %s
            ORDER BY tablename DESC
            """,
            (f"parcels_{st}_prev_%",),
        ).fetchall()
        for extra in old_prevs[1:]:
            conn.execute(f"DROP TABLE IF EXISTS core.{extra['tablename']}")
        conn.commit()

    return len(rows)
