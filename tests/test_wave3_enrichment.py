"""Unit tests for NC-first Wave 3 Enrichment Engine (Health, Portfolios, Deal Tiers)."""

from __future__ import annotations

from pzil.collect.nc_enrichment_wave3 import (
    _clean_svi,
    classify_deal_tier,
    classify_portfolio_tier,
)


def test_clean_svi_filters_cdc_sentinels() -> None:
    assert _clean_svi(0.75321) == 0.7532
    assert _clean_svi(-999) is None
    assert _clean_svi(1.5) is None
    assert _clean_svi(None) is None


def test_classify_deal_tier() -> None:
    assert classify_deal_tier(82.5) == "A"
    assert classify_deal_tier(64.0) == "B"
    assert classify_deal_tier(50.0) == "C"
    assert classify_deal_tier(32.0) == "D"
    assert classify_deal_tier(None) is None


def test_classify_portfolio_tier() -> None:
    assert classify_portfolio_tier(120) == ("institutional", True)
    assert classify_portfolio_tier(15) == ("regional", True)
    assert classify_portfolio_tier(3) == ("multi_asset", False)
    assert classify_portfolio_tier(1) == ("single", False)
