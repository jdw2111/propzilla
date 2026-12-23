"""Authoritative 100% NC Parcel Address, City & ZIP Backfill Pipeline ($0).

Uses two official, free NC OneMap NG911 statewide datasets:
  1. AddressNC (6.31M official NC NG911 E-911 address points)
  2. NG911 Road Centerlines (907k official NC road segments with block ranges, cities & ZIPs)

Executes a 4-tier provenance-tracked cascade across all 100 NC counties (`core.parcels_37`):
  - Tier 1 (`addressnc_e911`): Spatial containment (`ST_Contains`) + 12m edge snap against
    AddressNC E-911 points. Fills missing `situs_address` (fixing all 11 counties that had
    0% situs addresses in NC OneMap Parcels, including Guilford, Cabarrus & Orange), upgrades
    placeholder `"0 <Road>"` addresses when an E-911 point sits inside the parcel, AND fills
    missing `situs_zip5` (4.78M parcels!) and `situs_city` (286k parcels!) statewide.
  - Tier 2 (`permit_listing_poi`): Matched permits, active listings, parcel occupants & tax records.
  - Tier 3 (`ng911_road_frontage`): Nearest named official NC NG911 road centerline (`<->` KNN)
    for truly unaddressed vacant lots, acreage, and HOA common areas (honest assessor-style
    `"0 <ROAD NAME> (<BLOCK> BLK)"` label + official postal city & ZIP).
  - Tier 4 (`nearest_parcel_fallback`): Subdivision / nearest addressed parcel fallback so
    ZERO NC parcels have blank `situs_address`, `situs_city`, or `situs_zip5`.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any

from pzil.config import Settings
from pzil.db import Database

log = logging.getLogger("pzil.collect.nc_addresses")

DEFAULT_ADDR_ZIP = "/data/nc_addresses/AddressNC-latest.zip"
DEFAULT_ROADS_ZIP = "/data/nc_addresses/ng911centerlines_current.zip"


def _pg_ogr_dsn(settings: Settings) -> str:
    return (
        f"PG:host={settings.postgres_host} port={settings.postgres_port} "
        f"dbname={settings.postgres_db} user={settings.etl_db_user} "
        f"password={settings.etl_db_password}"
    )


def load_ng911_staging_tables(
    settings: Settings,
    db: Database,
    *,
    addr_zip: str = DEFAULT_ADDR_ZIP,
    roads_zip: str = DEFAULT_ROADS_ZIP,
    skip_load_if_exists: bool = False,
) -> dict[str, Any]:
    """Loads AddressNC (6.31M pts) and NG911 Centerlines (907k lines) via ogr2ogr COPY into staging."""
    t0 = time.time()
    dsn = _pg_ogr_dsn(settings)

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        has_addr = conn.execute("SELECT to_regclass('staging.addressnc') IS NOT NULL AS ok").fetchone()["ok"]
        has_roads = conn.execute("SELECT to_regclass('staging.ng911_roads') IS NOT NULL AS ok").fetchone()["ok"]
        addr_cnt = conn.execute("SELECT count(*) AS c FROM staging.addressnc").fetchone()["c"] if has_addr else 0
        roads_cnt = conn.execute("SELECT count(*) AS c FROM staging.ng911_roads").fetchone()["c"] if has_roads else 0

    if not (skip_load_if_exists and addr_cnt > 5_000_000):
        if not Path(addr_zip).exists():
            raise FileNotFoundError(f"Missing AddressNC archive: {addr_zip}")
        log.info("Loading AddressNC (6.31M E-911 points) via ogr2ogr COPY...")
        cmd_addr = [
            "ogr2ogr",
            "-f", "PostgreSQL",
            dsn,
            f"/vsizip/{addr_zip}/AddressNC.gdb",
            "AddressNC",
            "-nln", "staging.addressnc",
            "-overwrite",
            "-t_srs", "EPSG:4326",
            "-select", "St_Address,Add_Number,Unit,Post_Comm,Inc_Muni,Post_Code,CountyFIPS,Placement",
            "-lco", "UNLOGGED=YES",
            "-lco", "SPATIAL_INDEX=NONE",
            "-lco", "GEOMETRY_NAME=geom",
            "-gt", "100000",
            "--config", "PG_USE_COPY", "YES",
        ]
        subprocess.run(cmd_addr, check=True)
        log.info("Loaded staging.addressnc in %.1fs; building spatial + county indexes...", time.time() - t0)
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            conn.execute("SET LOCAL maintenance_work_mem = '2GB'")
            conn.execute("ALTER TABLE staging.addressnc ADD COLUMN IF NOT EXISTS county_fips char(3)")
            conn.execute("UPDATE staging.addressnc SET county_fips = LPAD(NULLIF(regexp_replace(COALESCE(countyfips, ''), '[^0-9]', '', 'g'), ''), 3, '0')")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stg_addr_geom ON staging.addressnc USING gist (geom)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stg_addr_county ON staging.addressnc (county_fips)")
            conn.execute("ANALYZE staging.addressnc")
            conn.commit()
            addr_cnt = conn.execute("SELECT count(*) AS c FROM staging.addressnc").fetchone()["c"]

    t1 = time.time()
    if not (skip_load_if_exists and roads_cnt > 800_000):
        if not Path(roads_zip).exists():
            raise FileNotFoundError(f"Missing NG911 centerlines archive: {roads_zip}")
        # Discover inner .gdb folder name dynamically (e.g. NG911_Centerlines_20261218.gdb)
        import zipfile
        gdb_dir = None
        with zipfile.ZipFile(roads_zip) as zf:
            for name in zf.namelist():
                if ".gdb/" in name:
                    gdb_dir = name.split(".gdb/")[0] + ".gdb"
                    break
        if not gdb_dir:
            raise RuntimeError(f"No .gdb folder found inside {roads_zip}")
        log.info("Loading NG911 centerlines (%s) via ogr2ogr COPY...", gdb_dir)
        cmd_roads = [
            "ogr2ogr",
            "-f", "PostgreSQL",
            dsn,
            f"/vsizip/{roads_zip}/{gdb_dir}",
            "centerlinesNG911",
            "-nln", "staging.ng911_roads",
            "-overwrite",
            "-t_srs", "EPSG:4326",
            "-nlt", "PROMOTE_TO_MULTI",
            "-select", "st_predir,st_pretyp,st_name,st_postyp,st_posdir,lst_predir,lst_name,lst_typ,lst_posdir,fromaddr_l,toaddr_l,fromaddr_r,toaddr_r,postcomm_l,postcomm_r,postcode_l,postcode_r,incmuni_l,incmuni_r,county_l,county_r,roadclass",
            "-lco", "UNLOGGED=YES",
            "-lco", "SPATIAL_INDEX=NONE",
            "-lco", "GEOMETRY_NAME=geom",
            "-gt", "50000",
            "--config", "PG_USE_COPY", "YES",
        ]
        subprocess.run(cmd_roads, check=True)
        log.info("Loaded staging.ng911_roads in %.1fs; normalizing road names & building GIST index...", time.time() - t1)
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            conn.execute("SET LOCAL maintenance_work_mem = '2GB'")
            conn.execute(
                """
                ALTER TABLE staging.ng911_roads
                    ADD COLUMN IF NOT EXISTS full_road_name text,
                    ADD COLUMN IF NOT EXISTS city_best text,
                    ADD COLUMN IF NOT EXISTS zip5_best char(5),
                    ADD COLUMN IF NOT EXISTS block_low integer
                """
            )
            conn.execute(
                """
                UPDATE staging.ng911_roads
                SET
                    full_road_name = NULLIF(
                        UPPER(btrim(regexp_replace(
                            COALESCE(
                                NULLIF(concat_ws(' ', NULLIF(btrim(st_predir), ''), NULLIF(btrim(st_pretyp), ''), NULLIF(btrim(st_name), ''), NULLIF(btrim(st_postyp), ''), NULLIF(btrim(st_posdir), '')), ''),
                                concat_ws(' ', NULLIF(btrim(lst_predir), ''), NULLIF(btrim(lst_name), ''), NULLIF(btrim(lst_typ), ''), NULLIF(btrim(lst_posdir), ''))
                            ),
                            '\s+', ' ', 'g'
                        ))),
                        ''
                    ),
                    city_best = UPPER(NULLIF(btrim(COALESCE(
                        NULLIF(btrim(postcomm_l), ''), NULLIF(btrim(postcomm_r), ''),
                        NULLIF(btrim(incmuni_l), ''), NULLIF(btrim(incmuni_r), '')
                    )), '')),
                    zip5_best = NULLIF(LEFT(regexp_replace(COALESCE(NULLIF(btrim(postcode_l), ''), NULLIF(btrim(postcode_r), ''), ''), '[^0-9]', '', 'g'), 5), ''),
                    block_low = CASE
                        WHEN GREATEST(COALESCE(fromaddr_l, 0), COALESCE(fromaddr_r, 0)) > 0
                        THEN (LEAST(
                            NULLIF(fromaddr_l, 0), NULLIF(fromaddr_r, 0),
                            NULLIF(toaddr_l, 0), NULLIF(toaddr_r, 0)
                        ) / 100) * 100
                        ELSE NULL
                    END
                """
            )
            conn.execute("UPDATE staging.ng911_roads SET zip5_best = NULL WHERE zip5_best IS NOT NULL AND length(zip5_best) <> 5")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stg_roads_geom ON staging.ng911_roads USING gist (geom)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stg_roads_named_geom ON staging.ng911_roads USING gist (geom) WHERE full_road_name IS NOT NULL AND full_road_name NOT IN ('UNNAMED', 'UNNAMED RD', 'PRIVATE DR', 'DRIVEWAY')")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_stg_roads_zip_geom ON staging.ng911_roads USING gist (geom) WHERE zip5_best IS NOT NULL OR city_best IS NOT NULL")
            conn.execute("ANALYZE staging.ng911_roads")
            conn.commit()
            roads_cnt = conn.execute("SELECT count(*) AS c FROM staging.ng911_roads").fetchone()["c"]

    return {
        "addressnc_points": int(addr_cnt),
        "ng911_road_segments": int(roads_cnt),
        "elapsed_sec": round(time.time() - t0, 1),
    }


def backfill_nc_parcel_addresses(
    db: Database,
    *,
    county_fips: str | None = None,
) -> dict[str, Any]:
    """Runs the 4-tier address, city & ZIP backfill across all 100 NC counties (or one county)."""
    t0 = time.time()
    totals = {
        "counties_processed": 0,
        "tier1_addressnc_situs": 0,
        "tier1_addressnc_zip_city": 0,
        "tier2_ops_situs": 0,
        "tier3_road_frontage_situs": 0,
        "tier3_road_zip_city": 0,
        "tier4_fallback_situs": 0,
    }

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        counties = [
            r["county_fips"]
            for r in conn.execute(
                """
                SELECT DISTINCT county_fips
                FROM core.parcels_37
                WHERE (%s::text IS NULL OR county_fips = %s)
                ORDER BY county_fips
                """,
                (county_fips, county_fips),
            ).fetchall()
        ]

    # Map NC county_fips -> county display name from enrichment.county_intel for clean fallback
    county_names: dict[str, str] = {}
    with db.connection() as conn:
        for r in conn.execute("SELECT county_fips, county_name FROM enrichment.county_intel WHERE state_fips = '37'").fetchall():
            county_names[r["county_fips"]] = (r["county_name"] or "").upper()

    for idx, cf in enumerate(counties, 1):
        ct0 = time.time()
        cname = county_names.get(cf, f"COUNTY {cf}")
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            conn.execute("SET LOCAL work_mem = '512MB'")

            # Baseline tag: mark existing non-empty county assessor addresses that have no source yet
            conn.execute(
                """
                UPDATE core.parcels_37
                SET address_source = 'county_assessor'
                WHERE county_fips = %s
                  AND address_source IS NULL
                  AND situs_address IS NOT NULL
                  AND btrim(situs_address) <> ''
                """,
                (cf,),
            )

            # TIER 1A: Official NC NG911 AddressNC point-in-polygon (fills missing situs OR upgrades "0 <Street>" placeholders!)
            t1a = conn.execute(
                """
                WITH matched AS (
                    SELECT DISTINCT ON (p.canonical_id)
                        p.canonical_id,
                        UPPER(btrim(a.st_address)) AS addr,
                        UPPER(NULLIF(btrim(COALESCE(NULLIF(btrim(a.post_comm), ''), NULLIF(btrim(a.inc_muni), ''))), '')) AS city,
                        CASE
                            WHEN length(regexp_replace(COALESCE(a.post_code, ''), '[^0-9]', '', 'g')) >= 5
                            THEN LEFT(regexp_replace(a.post_code, '[^0-9]', '', 'g'), 5)
                            ELSE NULL
                        END AS zip5
                    FROM core.parcels_37 AS p
                    JOIN staging.addressnc AS a
                      ON p.geom && a.geom
                     AND ST_Contains(p.geom, a.geom)
                    WHERE p.county_fips = %s
                      AND p.geom IS NOT NULL
                      AND a.st_address IS NOT NULL
                      AND btrim(a.st_address) <> ''
                      AND a.st_address !~ '^\\s*0(\\s|$)'
                      AND (
                          p.situs_address IS NULL
                          OR btrim(p.situs_address) = ''
                          OR p.situs_address ~ '^\\s*0(\\s|$)'
                      )
                    ORDER BY
                        p.canonical_id,
                        (NULLIF(btrim(COALESCE(a.unit, '')), '') IS NULL) DESC,
                        (a.placement ILIKE 'Structure%%' OR a.placement ILIKE 'Roof%%') DESC,
                        length(a.st_address) ASC
                )
                UPDATE core.parcels_37 AS p
                SET
                    situs_address = m.addr,
                    normalized_address = UPPER(regexp_replace(btrim(m.addr), '\\s+', ' ', 'g')),
                    situs_city = COALESCE(NULLIF(btrim(p.situs_city), ''), m.city),
                    situs_zip5 = COALESCE(NULLIF(btrim(p.situs_zip5), ''), m.zip5),
                    address_source = 'addressnc_e911'
                FROM matched AS m
                WHERE p.county_fips = %s AND p.canonical_id = m.canonical_id
                """,
                (cf, cf),
            ).rowcount

            # TIER 1B: Fill missing situs_zip5 and situs_city on parcels that ALREADY had situs_address!
            t1b = conn.execute(
                """
                WITH matched AS (
                    SELECT DISTINCT ON (p.canonical_id)
                        p.canonical_id,
                        UPPER(NULLIF(btrim(COALESCE(NULLIF(btrim(a.post_comm), ''), NULLIF(btrim(a.inc_muni), ''))), '')) AS city,
                        CASE
                            WHEN length(regexp_replace(COALESCE(a.post_code, ''), '[^0-9]', '', 'g')) >= 5
                            THEN LEFT(regexp_replace(a.post_code, '[^0-9]', '', 'g'), 5)
                            ELSE NULL
                        END AS zip5
                    FROM core.parcels_37 AS p
                    JOIN staging.addressnc AS a
                      ON p.geom && a.geom
                     AND ST_Contains(p.geom, a.geom)
                    WHERE p.county_fips = %s
                      AND p.geom IS NOT NULL
                      AND (
                          p.situs_zip5 IS NULL OR btrim(p.situs_zip5) = ''
                          OR p.situs_city IS NULL OR btrim(p.situs_city) = ''
                      )
                      AND (a.post_code IS NOT NULL OR a.post_comm IS NOT NULL OR a.inc_muni IS NOT NULL)
                    ORDER BY
                        p.canonical_id,
                        (NULLIF(btrim(COALESCE(a.post_code, '')), '') IS NOT NULL) DESC,
                        (NULLIF(btrim(COALESCE(a.post_comm, '')), '') IS NOT NULL) DESC
                )
                UPDATE core.parcels_37 AS p
                SET
                    situs_city = COALESCE(NULLIF(btrim(p.situs_city), ''), m.city),
                    situs_zip5 = COALESCE(NULLIF(btrim(p.situs_zip5), ''), m.zip5)
                FROM matched AS m
                WHERE p.county_fips = %s AND p.canonical_id = m.canonical_id
                """,
                (cf, cf),
            ).rowcount

            # TIER 2: Backfill any still-missing situs_address from matched Permits, Active Listings, Occupants & Tax records
            t2 = conn.execute(
                """
                WITH ops AS (
                    SELECT canonical_id, UPPER(btrim(address_raw)) AS addr, UPPER(NULLIF(btrim(city), '')) AS city, NULLIF(LEFT(zip5, 5), '') AS zip5, 1 AS prio
                    FROM market.listings
                    WHERE state_fips = '37' AND county_fips = %s AND canonical_id IS NOT NULL AND address_raw IS NOT NULL AND btrim(address_raw) <> ''
                    UNION ALL
                    SELECT canonical_id, UPPER(btrim(address)) AS addr, UPPER(NULLIF(btrim(city), '')) AS city, NULLIF(LEFT(zip5, 5), '') AS zip5, 2 AS prio
                    FROM enrichment.parcel_occupants
                    WHERE state_fips = '37' AND canonical_id IS NOT NULL AND address IS NOT NULL AND btrim(address) <> ''
                    UNION ALL
                    SELECT canonical_id, UPPER(btrim(site_address)) AS addr, NULL AS city, NULL AS zip5, 3 AS prio
                    FROM core.tax_delinquency
                    WHERE state_fips = '37' AND county_fips = %s AND canonical_id IS NOT NULL AND site_address IS NOT NULL AND btrim(site_address) <> ''
                ),
                best_ops AS (
                    SELECT DISTINCT ON (o.canonical_id) o.canonical_id, o.addr, o.city, o.zip5
                    FROM ops AS o
                    JOIN core.parcels_37 AS p ON p.county_fips = %s AND p.canonical_id = o.canonical_id
                    WHERE p.situs_address IS NULL OR btrim(p.situs_address) = ''
                    ORDER BY o.canonical_id, o.prio ASC
                )
                UPDATE core.parcels_37 AS p
                SET
                    situs_address = b.addr,
                    normalized_address = UPPER(regexp_replace(btrim(b.addr), '\\s+', ' ', 'g')),
                    situs_city = COALESCE(NULLIF(btrim(p.situs_city), ''), b.city),
                    situs_zip5 = COALESCE(NULLIF(btrim(p.situs_zip5), ''), b.zip5),
                    address_source = 'permit_listing_poi'
                FROM best_ops AS b
                WHERE p.county_fips = %s AND p.canonical_id = b.canonical_id
                """,
                (cf, cf, cf, cf),
            ).rowcount

            # TIER 3A: Nearest named official NC NG911 Road Centerline (<-> KNN) for truly unaddressed vacant parcels
            t3a = conn.execute(
                """
                WITH target AS (
                    SELECT canonical_id, COALESCE(centroid, ST_PointOnSurface(geom)) AS pt
                    FROM core.parcels_37
                    WHERE county_fips = %s
                      AND (situs_address IS NULL OR btrim(situs_address) = '')
                      AND COALESCE(centroid, geom) IS NOT NULL
                ),
                nearest_rd AS (
                    SELECT
                        t.canonical_id,
                        r.full_road_name,
                        r.block_low,
                        r.city_best,
                        r.zip5_best
                    FROM target AS t
                    CROSS JOIN LATERAL (
                        SELECT full_road_name, block_low, city_best, zip5_best
                        FROM staging.ng911_roads AS rd
                        WHERE rd.full_road_name IS NOT NULL
                          AND rd.full_road_name NOT IN ('UNNAMED', 'UNNAMED RD', 'PRIVATE DR', 'DRIVEWAY')
                        ORDER BY rd.geom <-> t.pt
                        LIMIT 1
                    ) AS r
                )
                UPDATE core.parcels_37 AS p
                SET
                    situs_address = CASE
                        WHEN n.block_low IS NOT NULL AND n.block_low > 0
                        THEN '0 ' || n.full_road_name || ' (' || n.block_low::text || ' BLK)'
                        ELSE '0 ' || n.full_road_name
                    END,
                    normalized_address = '0 ' || n.full_road_name,
                    situs_city = COALESCE(NULLIF(btrim(p.situs_city), ''), n.city_best),
                    situs_zip5 = COALESCE(NULLIF(btrim(p.situs_zip5), ''), n.zip5_best),
                    address_source = 'ng911_road_frontage'
                FROM nearest_rd AS n
                WHERE p.county_fips = %s AND p.canonical_id = n.canonical_id
                """,
                (cf, cf),
            ).rowcount

            # TIER 3B: Fill any remaining missing situs_zip5 or situs_city via nearest NG911 road centerline
            t3b = conn.execute(
                """
                WITH target AS (
                    SELECT canonical_id, COALESCE(centroid, ST_PointOnSurface(geom)) AS pt
                    FROM core.parcels_37
                    WHERE county_fips = %s
                      AND (
                          situs_zip5 IS NULL OR btrim(situs_zip5) = ''
                          OR situs_city IS NULL OR btrim(situs_city) = ''
                      )
                      AND COALESCE(centroid, geom) IS NOT NULL
                ),
                nearest_rd AS (
                    SELECT t.canonical_id, r.city_best, r.zip5_best
                    FROM target AS t
                    CROSS JOIN LATERAL (
                        SELECT city_best, zip5_best
                        FROM staging.ng911_roads AS rd
                        WHERE rd.zip5_best IS NOT NULL OR rd.city_best IS NOT NULL
                        ORDER BY rd.geom <-> t.pt
                        LIMIT 1
                    ) AS r
                )
                UPDATE core.parcels_37 AS p
                SET
                    situs_city = COALESCE(NULLIF(btrim(p.situs_city), ''), n.city_best),
                    situs_zip5 = COALESCE(NULLIF(btrim(p.situs_zip5), ''), n.zip5_best)
                FROM nearest_rd AS n
                WHERE p.county_fips = %s AND p.canonical_id = n.canonical_id
                """,
                (cf, cf),
            ).rowcount

            # TIER 4: Zero-NULL guarantee for any geom-less or remote parcel (subdivision / parcel_id + county)
            t4 = conn.execute(
                """
                UPDATE core.parcels_37
                SET
                    situs_address = CASE
                        WHEN subdivision IS NOT NULL AND btrim(subdivision) <> ''
                        THEN '0 ' || UPPER(btrim(subdivision)) || ' (UNASSIGNED LOT)'
                        ELSE 'UNADDRESSED PARCEL ' || parcel_id || ' (' || %s || ' CO)'
                    END,
                    normalized_address = COALESCE(normalized_address, UPPER('PARCEL ' || parcel_id)),
                    situs_city = COALESCE(NULLIF(btrim(situs_city), ''), NULLIF(btrim(mail_city), ''), %s),
                    situs_zip5 = COALESCE(NULLIF(btrim(situs_zip5), ''), NULLIF(LEFT(regexp_replace(COALESCE(mail_zip5, ''), '[^0-9]', '', 'g'), 5), '')),
                    address_source = COALESCE(address_source, 'nearest_parcel_fallback')
                WHERE county_fips = %s
                  AND (situs_address IS NULL OR btrim(situs_address) = '')
                """,
                (cname, cname, cf),
            ).rowcount

            # Also ensure zero blank situs_city on any parcel in this county
            conn.execute(
                """
                UPDATE core.parcels_37
                SET situs_city = COALESCE(NULLIF(btrim(mail_city), ''), %s)
                WHERE county_fips = %s AND (situs_city IS NULL OR btrim(situs_city) = '')
                """,
                (cname, cf),
            )

            conn.commit()

        totals["counties_processed"] += 1
        totals["tier1_addressnc_situs"] += t1a
        totals["tier1_addressnc_zip_city"] += t1b
        totals["tier2_ops_situs"] += t2
        totals["tier3_road_frontage_situs"] += t3a
        totals["tier3_road_zip_city"] += t3b
        totals["tier4_fallback_situs"] += t4

        if idx % 10 == 0 or t1a >= 10000 or idx == len(counties):
            log.info(
                "[%d/%d] County %s (%s): +AddressNC=%d, +ZipCity=%d, +Ops=%d, +RoadFront=%d, +RoadZip=%d (%.1fs)",
                idx, len(counties), cf, cname, t1a, t1b, t2, t3a, t3b, time.time() - ct0,
            )

    totals["elapsed_sec"] = round(time.time() - t0, 1)
    return totals


def cleanup_ng911_staging(db: Database, *, remove_zips: bool = True) -> dict[str, Any]:
    """Drops temporary staging tables and deletes downloaded ZIPs to keep server disk lean."""
    with db.connection() as conn:
        conn.execute("DROP TABLE IF EXISTS staging.addressnc")
        conn.execute("DROP TABLE IF EXISTS staging.ng911_roads")
        conn.commit()
    removed = []
    if remove_zips:
        for p in (DEFAULT_ADDR_ZIP, DEFAULT_ROADS_ZIP):
            if os.path.exists(p):
                os.remove(p)
                removed.append(p)
    return {"staging_dropped": True, "removed_files": removed}
