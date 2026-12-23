"""Seed loader for Rule Atlas bundles into Postgres (or local JSON lookup)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pzil.db import Database


def load_local_bundles(seeds_dir: Path) -> list[dict[str, Any]]:
    manifest_path = seeds_dir / "rule_atlas" / "manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text())
    loaded: list[dict[str, Any]] = []
    for entry in manifest:
        bpath = seeds_dir / "rule_atlas" / entry["file"]
        if not bpath.exists():
            continue
        bundle = json.loads(bpath.read_text())
        loaded.append({"meta": entry, "bundle": bundle})
    return loaded


def seed_rule_atlas_db(db: Database, seeds_dir: Path, *, include_sc: bool = False) -> int:
    """Loads Rule Atlas bundles and releases idempotently into `rule_atlas.*`."""
    items = load_local_bundles(seeds_dir)
    count = 0
    with db.connection() as conn:
        for item in items:
            meta = item["meta"]
            if not include_sc and not meta.get("enabled_in_nc_v1", False):
                continue
            bundle = item["bundle"]
            digest = bundle["digest"]
            conn.execute(
                """
                INSERT INTO rule_atlas.bundles (
                    digest, bundle_id, jurisdiction_id, project_types,
                    compiler_version, compiled_at, review_summary, bundle_json
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
                ON CONFLICT (digest) DO NOTHING
                """,
                (
                    digest,
                    bundle.get("bundle_id", meta["file"]),
                    bundle["jurisdiction_id"],
                    bundle.get("project_types", [meta["project_type"]]),
                    bundle.get("compiler_version"),
                    bundle.get("compiled_at"),
                    json.dumps(bundle.get("review_summary", {})),
                    json.dumps(bundle),
                ),
            )
            conn.execute(
                """
                INSERT INTO rule_atlas.bundle_releases (
                    jurisdiction_id, project_type, bundle_digest, release_state, notes
                )
                VALUES (%s, %s, %s, %s, 'seeded from Propzilla archive')
                ON CONFLICT (jurisdiction_id, project_type, bundle_digest) DO NOTHING
                """,
                (
                    bundle["jurisdiction_id"],
                    meta["project_type"],
                    digest,
                    meta.get("release_state", "shadow"),
                ),
            )
            count += 1
        conn.commit()
    return count
