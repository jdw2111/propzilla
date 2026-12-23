"""Unit tests for Wave 2 (Self-Storage + Public Sector Bridge) & Wave 3 (Strategies)."""

from __future__ import annotations

from pzil.analysis.strategies import STRATEGY_CATALOG
from pzil.collect.public_sector_bridge import PUBLIC_RE_TICKERS, extract_sector_signals
from pzil.collect.self_storage import canonical_storage_brand, classify_storage_format_and_nrsf


def test_self_storage_brand_and_format() -> None:
    assert canonical_storage_brand(None, "Extra Space Storage") == "Extra Space (EXR)"
    assert canonical_storage_brand(None, "Life Storage #412") == "Extra Space (EXR)"
    assert canonical_storage_brand(None, "Public Storage") == "Public Storage (PSA)"
    assert canonical_storage_brand(None, "Carolina Family Mini Storage") == "Independent / Local"

    fmt, nrsf = classify_storage_format_and_nrsf(
        "Climate Controlled Multi-Story Storage",
        building_sqft=90000,
        lot_acres=2.1,
        year_built=2022,
        canonical_brand="CubeSmart (CUBE)",
    )
    assert fmt == "climate_controlled_multistory"
    assert 60000 <= nrsf <= 75000

    fmt2, nrsf2 = classify_storage_format_and_nrsf(
        "Lake Norman Boat & RV Storage",
        building_sqft=None,
        lot_acres=3.5,
        year_built=2010,
        canonical_brand="Independent / Local",
    )
    assert fmt2 == "rv_boat_outdoor"
    assert nrsf2 >= 35000


def test_public_sector_signal_extractor_and_strategy_catalog() -> None:
    assert {
        "MCW", "DRVN", "EPRT", "GTY", "PSA", "EXR", "CUBE", "INVH", "AMH", "MAA",
        "PLD", "EGP", "STAG", "FR", "O", "KIM", "DHI", "LEN", "PHM",
    } <= set(PUBLIC_RE_TICKERS)
    assert len(PUBLIC_RE_TICKERS) == 24
    sigs = extract_sector_signals(
        [
            "Same-store revenue grew 2.4% in Q3 as occupancy reached 94.2%. New supply in Charlotte and Raleigh is moderating.",
            "Car wash unit-level rent coverage averaged 2.2x at 7.4% cap rate across North Carolina.",
        ]
    )
    assert "same_store_growth" in sigs
    assert "occupancy_or_membership" in sigs
    assert "carolinas_sunbelt" in sigs
    assert len(STRATEGY_CATALOG) == 10
    codes = {s["code"] for s in STRATEGY_CATALOG}
    assert {"fix_and_flip", "large_building_cre_rental", "multifamily_value_add", "distressed_off_market"} <= codes
