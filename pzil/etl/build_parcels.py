"""DuckDB parcel build pipeline: raw_landing NDJSON -> deduped, gated Parquet on local NVMe."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from pzil.collect.nconemap import map_nc_parcel_feature
from pzil.etl.gates import GateReport, run_parcel_gates


def build_state_parcels_parquet(
    *,
    raw_files: list[tuple[str, str, Path, bool]],
    state_fips: str,
    build_id: str,
    out_parquet: Path,
    prior_row_count: int | None = None,
) -> tuple[Path, GateReport]:
    """Reads gzipped ArcGIS NDJSON files, dedupes on (state_fips, county_fips, parcel_id), gates, and writes Parquet.

    `raw_files` elements: (source_id, county_fips, ndjson_gz_path, is_mecklenburg_direct)
    Direct county sources listed AFTER NC OneMap override OneMap for the same composite key.
    """
    dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    retrieved_at = datetime.now(timezone.utc)

    for source_id, county_fips, path, is_meck in raw_files:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as fh:  # type: ignore[call-overload]
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                feat = json.loads(line)
                mapped = map_nc_parcel_feature(
                    feat,
                    county_fips=county_fips,
                    source_id=source_id,
                    retrieved_at=retrieved_at,
                    build_id=build_id,
                    is_mecklenburg_direct=is_meck,
                )
                if not mapped:
                    continue
                key = (mapped["state_fips"], mapped["county_fips"], mapped["parcel_id"])
                dedup[key] = mapped

    rows = list(dedup.values())
    report = run_parcel_gates(rows, state_fips=state_fips, prior_row_count=prior_row_count)

    if not report.passed:
        return out_parquet, report

    # Serialize complex JSON columns & Decimals cleanly for Parquet + Postgres COPY
    serializable: list[dict[str, Any]] = []
    for r in rows:
        rec = dict(r)
        rec["withheld_fields"] = json.dumps(rec.get("withheld_fields") or {})
        rec["raw_attributes"] = json.dumps(rec.get("raw_attributes") or {}, default=str)
        rec["arcgis_geometry_json"] = json.dumps(rec.pop("_arcgis_geometry", None))
        for k, v in list(rec.items()):
            if hasattr(v, "quantize"):  # Decimal
                rec[k] = float(v)
        serializable.append(rec)

    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(serializable)
    pq.write_table(table, out_parquet, compression="zstd")
    return out_parquet, report
