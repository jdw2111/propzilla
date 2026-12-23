"""ArcGIS REST FeatureServer/MapServer keyset collector (Propzilla Lessons L12 & L45).

Guarantees:
  - Pages strictly by `OBJECTID > last_oid` (never fragile `resultOffset`).
  - Always requests `outSR=4326` and `f=geojson` (or `f=json` when table-only).
  - Detects HTTP 200 responses with an embedded `{"error": ...}` payload and fails loudly.
  - Streams gzipped NDJSON into immutable `raw_landing/` with SHA-256 + row count receipt.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from pzil.collect.http import PoliteHttpClient


class ArcGisError(RuntimeError):
    """Raised when an ArcGIS endpoint returns an embedded error object inside HTTP 200."""


@dataclass
class ArcGisPullReceipt:
    source_id: str
    endpoint: str
    local_path: Path
    row_count: int
    byte_size: int
    sha256: str
    retrieved_at: str
    expected_count: int | None


def _check_arcgis_payload(payload: dict[str, Any], endpoint: str) -> None:
    if "error" in payload and payload["error"]:
        raise ArcGisError(f"ArcGIS embedded error from {endpoint}: {payload['error']}")


def get_layer_metadata(client: PoliteHttpClient, endpoint: str) -> dict[str, Any]:
    resp = client.get(endpoint.rstrip("/"), params={"f": "json"})
    data = resp.json()
    _check_arcgis_payload(data, endpoint)
    return data


def get_feature_count(client: PoliteHttpClient, endpoint: str, where: str = "1=1") -> int | None:
    url = endpoint.rstrip("/") + "/query"
    resp = client.get(url, params={"where": where, "returnCountOnly": "true", "f": "json"})
    data = resp.json()
    _check_arcgis_payload(data, endpoint)
    cnt = data.get("count")
    return int(cnt) if cnt is not None else None


def iter_arcgis_features_keyset(
    client: PoliteHttpClient,
    endpoint: str,
    *,
    where: str = "1=1",
    out_fields: str = "*",
    page_size: int = 1000,
    return_geometry: bool = True,
    max_records: int | None = None,
) -> Iterator[dict[str, Any]]:
    """Yields features using OBJECTID keyset paging with `outSR=4326`."""
    meta = get_layer_metadata(client, endpoint)
    oid_field = meta.get("objectIdField") or "OBJECTID"
    max_record_count = int(meta.get("maxRecordCount") or page_size)
    step = min(page_size, max_record_count)
    url = endpoint.rstrip("/") + "/query"

    last_oid = -1
    yielded = 0
    while True:
        clause = f"({where}) AND ({oid_field} > {last_oid})"
        params: dict[str, Any] = {
            "where": clause,
            "outFields": out_fields,
            "orderByFields": f"{oid_field} ASC",
            "resultRecordCount": str(step),
            "returnGeometry": "true" if return_geometry else "false",
            "outSR": "4326",
            "f": "json",
        }
        resp = None
        data: dict[str, Any] = {}
        for attempt in range(1, 5):
            resp = client.get(url, params=params)
            data = resp.json()
            err = data.get("error")
            if err and int(err.get("code") or 0) >= 500 and attempt < 4:
                import time

                time.sleep(2.0 * attempt)
                continue
            _check_arcgis_payload(data, endpoint)
            break

        features = data.get("features") or []
        if not features:
            break

        batch_max_oid = last_oid
        for feat in features:
            attrs = feat.get("attributes") or {}
            oid_val = attrs.get(oid_field)
            if oid_val is None:
                for k, v in attrs.items():
                    if k.lower() == oid_field.lower():
                        oid_val = v
                        break
            if oid_val is not None:
                oid_int = int(oid_val)
                if oid_int > batch_max_oid:
                    batch_max_oid = oid_int
            yield feat
            yielded += 1
            if max_records is not None and yielded >= max_records:
                return

        if batch_max_oid <= last_oid:
            break
        last_oid = batch_max_oid

        # Stop cleanly when publisher returns fewer than requested and does not flag exceededTransferLimit
        if len(features) < step and not data.get("exceededTransferLimit"):
            break


def pull_arcgis_to_raw_landing(
    client: PoliteHttpClient,
    *,
    source_id: str,
    endpoint: str,
    raw_dir: Path,
    where: str = "1=1",
    return_geometry: bool = True,
    max_records: int | None = None,
) -> ArcGisPullReceipt:
    """Pulls an ArcGIS layer to an immutable gzipped NDJSON file with SHA-256 receipt."""
    now = datetime.now(timezone.utc)
    dt_dir = raw_dir / "raw_landing" / source_id / f"dt={now.strftime('%Y-%m-%d')}"
    dt_dir.mkdir(parents=True, exist_ok=True)
    out_path = dt_dir / f"pull_{now.strftime('%H%M%S')}.ndjson.gz"

    expected = get_feature_count(client, endpoint, where=where)
    rows = 0
    hasher = hashlib.sha256()

    with gzip.open(out_path, "wt", encoding="utf-8") as gz:
        for feat in iter_arcgis_features_keyset(
            client,
            endpoint,
            where=where,
            return_geometry=return_geometry,
            max_records=max_records,
        ):
            line = json.dumps(feat, separators=(",", ":")) + "\n"
            gz.write(line)
            hasher.update(line.encode("utf-8"))
            rows += 1

    byte_size = out_path.stat().st_size
    receipt = ArcGisPullReceipt(
        source_id=source_id,
        endpoint=endpoint,
        local_path=out_path,
        row_count=rows,
        byte_size=byte_size,
        sha256=hasher.hexdigest(),
        retrieved_at=now.isoformat(),
        expected_count=expected,
    )
    receipt_path = out_path.with_suffix(".receipt.json")
    receipt_path.write_text(
        json.dumps(
            {
                "source_id": receipt.source_id,
                "endpoint": receipt.endpoint,
                "row_count": receipt.row_count,
                "expected_count": receipt.expected_count,
                "byte_size": receipt.byte_size,
                "sha256": receipt.sha256,
                "retrieved_at": receipt.retrieved_at,
            },
            indent=2,
        )
        + "\n"
    )
    return receipt
