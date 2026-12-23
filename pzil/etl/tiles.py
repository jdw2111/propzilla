"""PMTiles vector-tile builder using `tippecanoe` with atomic symlink swap."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from pzil.db import Database
from pzil.identity import STATE_ABBR


def build_state_pmtiles(db: Database, *, state_fips: str, tiles_dir: Path, work_dir: Path) -> Path:
    """Exports parcel polygons for `state_fips` to GeoJSONSeq and compiles `<abbr>.pmtiles`."""
    st = state_fips.zfill(2)
    abbr = STATE_ABBR.get(st, st).lower()
    tiles_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    geojson_seq = work_dir / f"{abbr}_parcels.geojsonseq"
    tmp_pmtiles = tiles_dir / f"{abbr}.next.pmtiles"
    final_pmtiles = tiles_dir / f"{abbr}.pmtiles"

    with db.connection() as conn, geojson_seq.open("w", encoding="utf-8") as fh:
        conn.execute("SET statement_timeout = 0")
        with conn.cursor(name=f"tiles_export_{st}") as cur:
            cur.itersize = 5000
            cur.execute(
                """
                SELECT
                    canonical_id::text AS canonical_id,
                    county_fips,
                    parcel_id,
                    situs_address,
                    owner_name,
                    assessed_total::float8 AS assessed_total,
                    zoning_code,
                    fema_flood_zone,
                    ST_AsGeoJSON(geom, 6) AS geom_json
                FROM core.parcels
                WHERE state_fips = %s AND geom IS NOT NULL
                """,
                (st,),
            )
            for row in cur:
                if not row["geom_json"]:
                    continue
                feat = {
                    "type": "Feature",
                    "geometry": json.loads(row["geom_json"]),
                    "properties": {
                        "id": row["canonical_id"],
                        "co": row["county_fips"],
                        "pid": row["parcel_id"],
                        "addr": row["situs_address"],
                        "owner": row["owner_name"],
                        "val": row["assessed_total"],
                        "zone": row["zoning_code"],
                        "flood": row["fema_flood_zone"],
                    },
                }
                fh.write(json.dumps(feat, separators=(",", ":")) + "\n")

    subprocess.run(
        [
            "tippecanoe",
            "-o",
            str(tmp_pmtiles),
            "--force",
            "--read-parallel",
            "--layer=parcels",
            "--minimum-zoom=10",
            "--maximum-zoom=16",
            "--drop-densest-as-needed",
            "--extend-zooms-if-still-dropping",
            str(geojson_seq),
        ],
        check=True,
    )
    os.replace(tmp_pmtiles, final_pmtiles)
    geojson_seq.unlink(missing_ok=True)
    return final_pmtiles
