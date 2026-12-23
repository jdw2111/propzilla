"""Unit tests for NC Tenants, Car Wash Lifecycle, Planned Projects & Resolved Use."""

from __future__ import annotations

from datetime import date

from pzil.collect.nc_occupants_projects import (
    _epoch_ms_to_date,
    classify_project_category,
    normalize_business_name,
)


def test_normalize_business_name() -> None:
    assert normalize_business_name("McDonald's #1422") == "MCDONALD S 1422"
    assert normalize_business_name("Sam's Xpress Car Wash") == "SAM S XPRESS CAR WASH"
    assert normalize_business_name(None) == ""


def test_classify_project_category_and_false_positives() -> None:
    assert classify_project_category("New Autobell Car Wash Express Tunnel") == "car_wash"
    assert classify_project_category("Whistle Express Car Wash — Charlotte") == "car_wash"
    # False positives must NEVER classify as car_wash
    assert classify_project_category("WASHED OUT LOT REGRADING") != "car_wash"
    assert classify_project_category("Self-Serve Dog Wash Retail") != "car_wash"
    assert classify_project_category("New Chick-fil-A Drive-Thru Restaurant") == "qsr_retail"
    assert classify_project_category("Wawa Convenience Store & Fuel") == "qsr_retail"
    assert classify_project_category("240-Unit Multifamily Apartment Complex") == "multifamily"
    assert classify_project_category("500k SF Logistics Distribution Warehouse") == "industrial_logistics"


def test_epoch_ms_to_date() -> None:
    assert _epoch_ms_to_date(1704067200000) == date(2024, 1, 1)
    assert _epoch_ms_to_date("2026-07-11") == date(2026, 7, 11)
    assert _epoch_ms_to_date(None) is None
