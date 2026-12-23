"""Unit tests for car wash opening-date triangulation, Wayback tiling & brand market share."""

from __future__ import annotations

from datetime import date

from pzil.analysis.carwash_vintage import (
    canonical_wash_brand,
    compute_vintage_cohort,
    lonlat_to_tile_px,
    resolve_sql_opening,
)


def test_resolve_sql_opening_priority() -> None:
    # New-construction permit supersedes older assessor year_built (teardown & rebuild)
    yr, dt, pre14, src, conf, _ = resolve_sql_opening(
        {
            "lifecycle_status": "active",
            "wash_format": "express_tunnel",
            "year_built": 1986,
            "new_const_permit_date": date(2023, 2, 10),
            "new_const_completed": True,
            "new_const_permit_num": "B23-0192",
        }
    )
    assert yr == 2023
    assert src == "permit_completion"
    assert not pre14
    assert conf and conf >= 0.90

    # Standalone assessor year_built fallback
    yr2, _, _, src2, _, _ = resolve_sql_opening(
        {"lifecycle_status": "active", "wash_format": "self_serve", "year_built": 1997}
    )
    assert yr2 == 1997
    assert src2 == "assessor_year_built"
    assert compute_vintage_cohort(yr2) == "legacy_pre_2010"

    # Future planned wash
    yr3, _, _, src3, _, _ = resolve_sql_opening(
        {"lifecycle_status": "future_planned", "permit_date": date(2025, 9, 1)}
    )
    assert yr3 == 2026
    assert src3 == "planned_permit"
    assert compute_vintage_cohort(yr3, lifecycle_status="future_planned") == "planned"


def test_canonical_wash_brand_and_tile_px() -> None:
    assert canonical_wash_brand("Autobell Car Wash #42", None) == "Autobell"
    assert canonical_wash_brand(None, "Sam's Xpress Car Wash") == "Sam's Xpress"
    assert canonical_wash_brand(None, "Joe's Neighborhood Car Wash") == "Independent / Local"

    tx, ty, px, py = lonlat_to_tile_px(-80.8431, 35.2271, zoom=17)
    assert 0 <= px < 256
    assert 0 <= py < 256
    assert tx > 30000 and ty > 40000
