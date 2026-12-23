"""Idempotent seeder for `ops.sources` from extracted NC (+ staged GA/SC/TN/VA) JSON files."""

from __future__ import annotations

import json
from pathlib import Path

from pzil.db import Database


def seed_sources_db(db: Database, seeds_dir: Path, *, include_staged_regional: bool = True) -> dict[str, int]:
    files = [("nc", seeds_dir / "sources_nc.json")]
    if include_staged_regional:
        files.append(("ga_sc_tn_va", seeds_dir / "sources_regional.json"))

    counts: dict[str, int] = {}
    with db.connection() as conn:
        for label, path in files:
            if not path.exists():
                counts[label] = 0
                continue
            rows = json.loads(path.read_text())
            for r in rows:
                conn.execute(
                    """
                    INSERT INTO ops.sources (
                        source_id, state_fips, county_fips, jurisdiction_name,
                        feature_type, access_method, adapter, endpoint,
                        cadence_days, enabled, status, metadata
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (source_id) DO UPDATE SET
                        endpoint = EXCLUDED.endpoint,
                        adapter = EXCLUDED.adapter,
                        metadata = EXCLUDED.metadata,
                        updated_at = now()
                    """,
                    (
                        r["source_id"],
                        r["state_fips"],
                        r.get("county_fips"),
                        r["jurisdiction_name"],
                        r["feature_type"],
                        r["access_method"],
                        r["adapter"],
                        r["endpoint"],
                        int(r.get("cadence_days", 7)),
                        bool(r.get("enabled", False)),
                        r.get("status", "active"),
                        json.dumps(r.get("metadata") or {}),
                    ),
                )
            counts[label] = len(rows)
        conn.commit()
    return counts
