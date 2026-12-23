"""Unit tests for Schema 32: 65-Brand QSR, Grocery/Fuel, Big-Box & Hotel Expansion Engine."""

from __future__ import annotations

from pzil.analysis.brand_expansion import (
    BRAND_BY_CODE,
    BRAND_CATALOG,
    classify_saturation_and_pace,
    match_brand_text,
)


def test_catalog_covers_top_30_qsrs_groceries_bigbox_and_hotels():
    by_sec: dict[str, int] = {}
    for b in BRAND_CATALOG:
        by_sec[b.sector] = by_sec.get(b.sector, 0) + 1
    assert by_sec["qsr"] >= 30
    assert by_sec["grocery_fuel"] >= 12
    assert by_sec["big_box_anchor"] >= 9
    assert by_sec["hotel"] >= 10
    # Verify both Lowe's Home Improvement AND Loews Hotels are tracked cleanly
    assert "lowes" in BRAND_BY_CODE
    assert "loews_hotels" in BRAND_BY_CODE
    assert "walmart" in BRAND_BY_CODE
    assert "home_depot" in BRAND_BY_CODE


def test_strict_brand_regex_guards_eliminate_false_substrings():
    cava = BRAND_BY_CODE["cava"]
    assert match_brand_text(cava, "CAVA", "mediterranean_restaurant", require_cat=True)
    assert not match_brand_text(cava, "Excavation Services LLC", "contractor", require_cat=True)
    assert not match_brand_text(cava, "Cavalier Wine Bar", "bar", require_cat=True)

    lowes = BRAND_BY_CODE["lowes"]
    assert match_brand_text(lowes, "Lowe's Home Improvement", "home_improvement_store", require_cat=True)
    assert not match_brand_text(lowes, "Lowes Foods #204", "grocery_store", require_cat=True)

    target = BRAND_BY_CODE["target"]
    assert match_brand_text(target, "Target", "department_store", require_cat=True)
    assert not match_brand_text(target, "Target Shooting Range", "sports", require_cat=True)
    assert not match_brand_text(target, "Target Pharmacy", "pharmacy", require_cat=True)

    sonic = BRAND_BY_CODE["sonic"]
    assert match_brand_text(sonic, "Sonic Drive-In", "fast_food_restaurant", require_cat=True)
    assert not match_brand_text(sonic, "Sonic Automotive Honda", "auto_dealer", require_cat=True)


def test_saturation_and_pace_classification():
    # Wawa early/expansion wave surging ahead of plan
    sat, pace, status = classify_saturation_and_pace(
        sector="grocery_fuel", existing_nc=25, recent_24m=10, planned=50, nc_annual_target=16
    )
    assert sat == "EXPANSION_WAVE"
    assert status == "SURGING_AHEAD"
    assert pace > 150.0

    # Raising Cane's early entry ramping white space
    sat2, pace2, status2 = classify_saturation_and_pace(
        sector="qsr", existing_nc=8, recent_24m=1, planned=2, nc_annual_target=8
    )
    assert sat2 == "EARLY_ENTRY"
    assert status2 == "RAMPING_WHITE_SPACE"
