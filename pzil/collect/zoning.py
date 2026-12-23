"""Loader for archived NC (and optional SC/TN/VA) zoning Parquet batches AND live Charlotte/Mecklenburg UDO GIS."""

from __future__ import annotations

import gzip
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from pzil.collect.arcgis import pull_arcgis_to_raw_landing
from pzil.collect.http import PoliteHttpClient
from pzil.db import Database
from pzil.etl.publish_pg import _arcgis_rings_to_multipolygon_wkt
from pzil.identity import canonical_parcel_id

CHARLOTTE_ZONING_URL = "https://gis.charlottenc.gov/arcgis/rest/services/PLN/Zoning/MapServer/0"
MECK_TOWNS_ZONING_URL = "https://meckgis.mecklenburgcountync.gov/server/rest/services/UnincorporatedCountyandTownsZoning/FeatureServer/0"


def _normalize_base_code(raw_code: str) -> str:
    """Strips conditional/overlay suffixes like '(CD)', '(PED)', '-CD', ' SPA' to get the base district code."""
    s = (raw_code or "").strip().upper()
    s = re.split(r"[\s(/]", s)[0]
    s = re.sub(r"-(CD|CU|SPA|HDO|SHOD|PED|LLWCA)$", "", s)
    return s or (raw_code or "").strip().upper()


def _town_jurisdiction_id(munic: str | None) -> tuple[str, str]:
    m = (munic or "").strip().upper()
    mapping = {
        "CHARLOTTE": ("nc-37119-charlotte", "Charlotte"),
        "CORNELIUS": ("nc-37119-cornelius", "Cornelius"),
        "DAVIDSON": ("nc-37119-davidson", "Davidson"),
        "HUNTERSVILLE": ("nc-37119-huntersville", "Huntersville"),
        "MATTHEWS": ("nc-37119-matthews", "Matthews"),
        "MINT HILL": ("nc-37119-mint-hill", "Mint Hill"),
        "PINEVILLE": ("nc-37119-pineville", "Pineville"),
    }
    if m in mapping:
        return mapping[m]
    return ("nc-37119-mecklenburg-uninc", "Mecklenburg County (Unincorporated)")


def ingest_mecklenburg_charlotte_zoning(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
) -> dict[str, Any]:
    """Pulls live Charlotte UDO + Mecklenburg towns zoning polygons, joins onto all 37-119 parcels, and syncs."""
    now = datetime.now(timezone.utc)
    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.25, timeout_sec=60.0) as client:
        clt_receipt = pull_arcgis_to_raw_landing(
            client,
            source_id="clt_udo_zoning_polygons",
            endpoint=CHARLOTTE_ZONING_URL,
            raw_dir=data_dir,
            where="1=1",
            return_geometry=True,
        )
        towns_receipt = pull_arcgis_to_raw_landing(
            client,
            source_id="meck_towns_zoning_polygons",
            endpoint=MECK_TOWNS_ZONING_URL,
            raw_dir=data_dir,
            where="1=1",
            return_geometry=True,
        )

    poly_rows: list[tuple[Any, ...]] = []
    jurisdictions: dict[str, tuple[str, str]] = {
        "nc-37119-charlotte": ("Charlotte", CHARLOTTE_ZONING_URL),
    }
    districts_seen: dict[tuple[str, str], tuple[str, str | None, bool, int]] = {}
    overlays_seen: dict[tuple[str, str], int] = {}

    # 1. Parse City of Charlotte UDO polygons
    with gzip.open(clt_receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            feat = json.loads(line)
            attrs = feat.get("attributes") or {}
            raw_code = str(attrs.get("ZoneDes") or "").strip()
            if not raw_code:
                continue
            wkt = _arcgis_rings_to_multipolygon_wkt(json.dumps(feat.get("geometry")))
            if not wkt:
                continue
            base = _normalize_base_code(raw_code)
            overlay_raw = str(attrs.get("Overlay") or "").strip()
            overlays = [overlay_raw] if (overlay_raw and overlay_raw.lower() not in ("none", "no", "null", "n/a")) else []
            cond = "(CD)" in raw_code.upper() or raw_code.upper().endswith("-CD") or str(attrs.get("SPA") or "").lower() == "yes"
            jid = "nc-37119-charlotte"
            poly_rows.append((jid, raw_code, base, overlays, "clt_udo_zoning_polygons", CHARLOTTE_ZONING_URL, 1, wkt))

            dk = (jid, raw_code)
            prev = districts_seen.get(dk)
            districts_seen[dk] = (base, str(attrs.get("ZoneClass") or "") or None, cond, (prev[3] if prev else 0) + 1)
            for ov in overlays:
                ok = (jid, ov)
                overlays_seen[ok] = overlays_seen.get(ok, 0) + 1

    # 2. Parse Mecklenburg Towns & Unincorporated polygons
    with gzip.open(towns_receipt.local_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            feat = json.loads(line)
            attrs = feat.get("attributes") or {}
            raw_code = str(attrs.get("zone_des") or "").strip()
            if not raw_code:
                continue
            wkt = _arcgis_rings_to_multipolygon_wkt(json.dumps(feat.get("geometry")))
            if not wkt:
                continue
            jid, jname = _town_jurisdiction_id(attrs.get("munic"))
            jurisdictions[jid] = (jname, MECK_TOWNS_ZONING_URL)
            base = _normalize_base_code(raw_code)
            cond = "(CD)" in raw_code.upper() or raw_code.upper().endswith("-CD")
            poly_rows.append((jid, raw_code, base, [], "meck_towns_zoning_polygons", MECK_TOWNS_ZONING_URL, 2, wkt))

            dk = (jid, raw_code)
            prev = districts_seen.get(dk)
            districts_seen[dk] = (base, None, cond, (prev[3] if prev else 0) + 1)

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")

        # Upsert jurisdictions
        for jid, (jname, jurl) in jurisdictions.items():
            jtype = "county" if "uninc" in jid else "city"
            conn.execute(
                """
                INSERT INTO zoning.jurisdictions (
                    jurisdiction_id, name, jurisdiction_type, state_fips,
                    county_fips, zoning_home_url, serving_status, notes
                )
                VALUES (%s, %s, %s, '37', ARRAY['119'], %s, 'loaded', 'Live official Charlotte/Mecklenburg GIS')
                ON CONFLICT (jurisdiction_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    zoning_home_url = EXCLUDED.zoning_home_url,
                    serving_status = 'loaded',
                    updated_at = now()
                """,
                (jid, jname, jtype, jurl),
            )

        # Upsert districts & overlays
        for (jid, raw_code), (base, pub_name, cond, cnt) in districts_seen.items():
            conn.execute(
                """
                INSERT INTO zoning.districts (
                    jurisdiction_id, raw_code, base_code, name_as_published,
                    conditional_flag, polygon_count
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (jurisdiction_id, raw_code) DO UPDATE SET
                    base_code = EXCLUDED.base_code,
                    name_as_published = COALESCE(EXCLUDED.name_as_published, zoning.districts.name_as_published),
                    polygon_count = EXCLUDED.polygon_count
                """,
                (jid, raw_code, base, pub_name, cond, cnt),
            )
        for (jid, ov_code), cnt in overlays_seen.items():
            conn.execute(
                """
                INSERT INTO zoning.overlays (jurisdiction_id, raw_code, kind, name, polygon_count)
                VALUES (%s, %s, 'overlay', %s, %s)
                ON CONFLICT (jurisdiction_id, raw_code) DO UPDATE SET polygon_count = EXCLUDED.polygon_count
                """,
                (jid, ov_code, ov_code, cnt),
            )
        conn.commit()

        # Load polygons subdivided to <=128 vertices for 50x faster PostGIS GiST intersection!
        conn.execute(
            """
            CREATE TEMP TABLE tmp_meck_zoning (
                id SERIAL PRIMARY KEY,
                jurisdiction_id TEXT NOT NULL,
                raw_code TEXT NOT NULL,
                base_code TEXT NOT NULL,
                overlay_codes TEXT[] NOT NULL,
                source_id TEXT NOT NULL,
                source_url TEXT NOT NULL,
                priority INT NOT NULL,
                geom geometry(Geometry, 4326) NOT NULL
            ) ON COMMIT DROP
            """
        )
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO tmp_meck_zoning (
                    jurisdiction_id, raw_code, base_code, overlay_codes, source_id, source_url, priority, geom
                )
                SELECT %s, %s, %s, %s, %s, %s, %s,
                       ST_Subdivide(ST_MakeValid(ST_GeomFromText(%s::text, 4326)), 128)
                """,
                poly_rows,
            )
        conn.execute("CREATE INDEX idx_tmp_meck_zoning_geom ON tmp_meck_zoning USING GIST (geom)")
        conn.execute("ANALYZE tmp_meck_zoning")

        # Fast GiST-indexed spatial join (no OR in ON clause; ST_Covers short-circuits ~97% of parcels!)
        res = conn.execute(
            """
            WITH raw_hits AS (
                SELECT
                    p.parcel_id,
                    p.canonical_id,
                    z.jurisdiction_id,
                    z.raw_code,
                    z.base_code,
                    z.overlay_codes,
                    z.source_id,
                    z.source_url,
                    z.priority,
                    CASE
                        WHEN ST_Covers(z.geom, p.geom) THEN 1.0
                        WHEN ST_Area(p.geom) > 0
                        THEN ST_Area(ST_Intersection(p.geom, z.geom)) / NULLIF(ST_Area(p.geom), 0)
                        ELSE 1.0
                    END AS piece_share
                FROM core.parcels AS p
                JOIN tmp_meck_zoning AS z
                  ON p.geom && z.geom AND ST_Intersects(p.geom, z.geom)
                WHERE p.state_fips = '37'
                  AND p.county_fips = '119'
                  AND p.geom IS NOT NULL
            ),
            hits AS (
                SELECT
                    parcel_id,
                    canonical_id,
                    jurisdiction_id,
                    raw_code,
                    base_code,
                    COALESCE(
                        string_to_array(NULLIF(MAX(array_to_string(overlay_codes, ',')), ''), ','),
                        ARRAY[]::text[]
                    ) AS overlay_codes,
                    MIN(source_id) AS source_id,
                    MIN(source_url) AS source_url,
                    MIN(priority) AS priority,
                    LEAST(1.0, SUM(COALESCE(piece_share, 0))) AS area_share
                FROM raw_hits
                GROUP BY parcel_id, canonical_id, jurisdiction_id, raw_code, base_code
            ),
            significant AS (
                SELECT * FROM hits WHERE COALESCE(area_share, 0) >= 0.05
            ),
            per_parcel AS (
                SELECT
                    parcel_id,
                    COUNT(DISTINCT raw_code) AS distinct_zones,
                    ARRAY_AGG(DISTINCT raw_code ORDER BY raw_code) AS all_zones
                FROM significant
                GROUP BY parcel_id
            ),
            ranked AS (
                SELECT
                    s.parcel_id,
                    s.canonical_id,
                    s.jurisdiction_id,
                    s.raw_code,
                    s.base_code,
                    s.overlay_codes,
                    s.source_id,
                    s.source_url,
                    s.area_share,
                    pp.distinct_zones,
                    pp.all_zones,
                    ROW_NUMBER() OVER (PARTITION BY s.parcel_id ORDER BY s.priority ASC, s.area_share DESC NULLS LAST, s.raw_code ASC) AS rn
                FROM significant AS s
                JOIN per_parcel AS pp ON pp.parcel_id = s.parcel_id
            )
            INSERT INTO zoning.parcel_zoning (
                state_fips, county_fips, parcel_id, canonical_id,
                jurisdiction_id, raw_code, base_code, overlay_codes,
                match_method, match_confidence, split_zoned, split_source,
                alt_codes, source_id, source_url, harvested_at
            )
            SELECT
                '37',
                '119',
                r.parcel_id,
                r.canonical_id,
                r.jurisdiction_id,
                r.raw_code,
                r.base_code,
                r.overlay_codes,
                'polygon_area_intersection',
                LEAST(1.000, GREATEST(0.500, COALESCE(r.area_share, 0.950)))::numeric(4,3),
                (r.distinct_zones > 1),
                CASE WHEN r.distinct_zones > 1 THEN 'polygon_area_gte_5pct' ELSE NULL END,
                CASE WHEN r.distinct_zones > 1 THEN array_remove(r.all_zones, r.raw_code) ELSE ARRAY[]::text[] END,
                r.source_id,
                r.source_url,
                %s
            FROM ranked AS r
            WHERE r.rn = 1
            ON CONFLICT (state_fips, county_fips, parcel_id, jurisdiction_id) DO UPDATE SET
                raw_code = EXCLUDED.raw_code,
                base_code = EXCLUDED.base_code,
                overlay_codes = EXCLUDED.overlay_codes,
                match_method = EXCLUDED.match_method,
                match_confidence = EXCLUDED.match_confidence,
                split_zoned = EXCLUDED.split_zoned,
                split_source = EXCLUDED.split_source,
                alt_codes = EXCLUDED.alt_codes,
                harvested_at = EXCLUDED.harvested_at
            """,
            (now,),
        )
        zoned_count = int(res.rowcount or 0)
        conn.commit()

    return {
        "charlotte_polygons": clt_receipt.row_count,
        "meck_town_polygons": towns_receipt.row_count,
        "jurisdictions_loaded": len(jurisdictions),
        "districts_loaded": len(districts_seen),
        "overlays_loaded": len(overlays_seen),
        "mecklenburg_parcels_zoned": zoned_count,
    }


def load_zoning_batch_dir(db: Database, batch_dir: Path, *, state_prefixes: tuple[str, ...] = ("nc-",)) -> dict[str, int]:
    """Loads jurisdictions, districts, overlays, and parcel_zoning from Propzilla zoning Parquet batches."""
    stats = {"jurisdictions": 0, "districts": 0, "overlays": 0, "parcel_zoning": 0}
    if not batch_dir.exists():
        return stats

    with db.connection() as conn:
        for city_dir in sorted(batch_dir.iterdir()):
            if not city_dir.is_dir() or not city_dir.name.startswith(state_prefixes):
                continue
            # Pick newest hash subfolder containing jurisdictions.parquet
            sub_dirs = sorted(p.parent for p in city_dir.glob("*/jurisdictions.parquet"))
            if not sub_dirs:
                continue
            src = sub_dirs[-1]

            # 1. Jurisdictions
            j_tbl = pq.read_table(src / "jurisdictions.parquet")
            for row in j_tbl.to_pylist():
                conn.execute(
                    """
                    INSERT INTO zoning.jurisdictions (
                        jurisdiction_id, name, jurisdiction_type, state_fips,
                        place_fips, county_fips, zoning_home_url, serving_status, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (jurisdiction_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        serving_status = EXCLUDED.serving_status,
                        updated_at = now()
                    """,
                    (
                        row["jurisdiction_id"],
                        row["name"],
                        row.get("jurisdiction_type") or "city",
                        str(row["state_fips"]).zfill(2),
                        row.get("place_fips"),
                        list(row.get("county_fips") or []),
                        row.get("zoning_home_url"),
                        row.get("serving_status") or "loaded",
                        row.get("notes"),
                    ),
                )
                stats["jurisdictions"] += 1

            # 2. Districts
            d_path = src / "districts.parquet"
            if d_path.exists():
                for row in pq.read_table(d_path).to_pylist():
                    conn.execute(
                        """
                        INSERT INTO zoning.districts (
                            jurisdiction_id, raw_code, base_code, name_as_published,
                            ordinance_ref, ordinance_url, conditional_flag, polygon_count
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (jurisdiction_id, raw_code) DO UPDATE SET
                            base_code = EXCLUDED.base_code,
                            polygon_count = EXCLUDED.polygon_count
                        """,
                        (
                            row["jurisdiction_id"],
                            row["raw_code"],
                            row.get("base_code"),
                            row.get("name_as_published"),
                            row.get("ordinance_ref"),
                            row.get("ordinance_url"),
                            bool(row.get("conditional_flag")),
                            row.get("polygon_count"),
                        ),
                    )
                    stats["districts"] += 1

            # 3. Overlays
            o_path = src / "overlays.parquet"
            if o_path.exists():
                for row in pq.read_table(o_path).to_pylist():
                    conn.execute(
                        """
                        INSERT INTO zoning.overlays (
                            jurisdiction_id, raw_code, kind, name, ordinance_url, polygon_count
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (jurisdiction_id, raw_code) DO NOTHING
                        """,
                        (
                            row["jurisdiction_id"],
                            row["raw_code"],
                            row.get("kind"),
                            row.get("name"),
                            row.get("ordinance_url"),
                            row.get("polygon_count"),
                        ),
                    )
                    stats["overlays"] += 1

            # 4. Parcel zoning assignments (strict composite key + deterministic canonical_id)
            pz_path = src / "parcel_zoning.parquet"
            if pz_path.exists():
                pz_rows = pq.read_table(pz_path).to_pylist()
                batch_params: list[tuple[Any, ...]] = []
                for row in pz_rows:
                    st = str(row["state_fips"]).zfill(2)
                    co = str(row["county_fips"]).zfill(3)
                    pid = str(row["parcel_id"]).strip()
                    raw_code = str(row.get("raw_code") or "").strip()
                    if not pid or not raw_code:
                        continue
                    cid = str(canonical_parcel_id(st, co, pid))
                    batch_params.append(
                        (
                            st,
                            co,
                            pid,
                            cid,
                            row["jurisdiction_id"],
                            raw_code,
                            row.get("base_code"),
                            list(row.get("overlay_codes") or []),
                            row.get("match_method"),
                            row.get("match_confidence"),
                            row.get("split_zoned"),  # Preserve NULL as unknown!
                            row.get("split_source"),
                            list(row.get("alt_codes") or []),
                            row.get("source_id"),
                            row.get("source_url"),
                            row.get("harvested_at"),
                        )
                    )
                if batch_params:
                    with conn.cursor() as cur:
                        cur.executemany(
                            """
                            INSERT INTO zoning.parcel_zoning (
                                state_fips, county_fips, parcel_id, canonical_id,
                                jurisdiction_id, raw_code, base_code, overlay_codes,
                                match_method, match_confidence, split_zoned, split_source,
                                alt_codes, source_id, source_url, harvested_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (state_fips, county_fips, parcel_id, jurisdiction_id) DO UPDATE SET
                                raw_code = EXCLUDED.raw_code,
                                base_code = EXCLUDED.base_code,
                                overlay_codes = EXCLUDED.overlay_codes,
                                split_zoned = EXCLUDED.split_zoned,
                                harvested_at = EXCLUDED.harvested_at
                            """,
                            batch_params,
                        )
                    stats["parcel_zoning"] += len(batch_params)
            conn.commit()
    return stats
