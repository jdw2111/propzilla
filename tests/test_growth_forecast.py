"""Unit tests for Wave 5 NC 2-3 Year Predictive Growth & Wealth-Shift Forecast."""

from __future__ import annotations

from pzil.collect.growth_forecast import classify_project_predictive


def test_residential_wealth_tier_inference() -> None:
    lux = classify_project_predictive(
        "The Estates at Lake Norman", "Custom luxury homes", "Toll Brothers",
        "subdivision", units=85, valuation=None, status="Approved Site Plan",
    )
    assert lux["growth_pillar"] == "residential_neighborhood"
    assert lux["wealth_tier"] == "luxury_move_up"
    assert lux["est_new_residents"] >= 200
    assert lux["est_delivery_window"] == "2027–2028"

    vol = classify_project_predictive(
        "Cedar Crossing Phase 2", "Single family subdivision", "D.R. Horton",
        "subdivision", units=180, valuation=None, status="Under Construction",
    )
    assert vol["growth_pillar"] == "residential_neighborhood"
    assert vol["wealth_tier"] == "attainable_volume"
    assert vol["est_delivery_window"] == "2026–2027"


def test_commercial_jobs_and_retail_gravity() -> None:
    ind = classify_project_predictive(
        "Holly Springs Biotech Manufacturing Campus", "Life sciences plant", "Fujifilm",
        "industrial_logistics", units=None, valuation=45_000_000, status="Issued Permit",
    )
    assert ind["growth_pillar"] == "industrial_jobs"
    assert ind["est_jobs_created"] >= 200
    assert ind["est_delivery_window"] == "2026–2027"

    ret = classify_project_predictive(
        "Publix Marketplace & Chick-fil-A Outparcel", "Grocery anchored retail", "Regency Centers",
        "qsr_retail", units=None, valuation=12_000_000, status="Active Stormwater",
    )
    assert ret["growth_pillar"] == "retail_gravity"
    assert ret["est_jobs_created"] >= 50
    assert ret["est_delivery_window"] == "2027–2028"
