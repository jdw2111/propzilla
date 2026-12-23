"""Unit tests for NC-first Wave 2 Enrichment Engine (Macro, Econ, Debt, Climate, Zillow)."""

from __future__ import annotations

from pzil.collect.nc_enrichment_wave2 import (
    _parse_bps_county_txt,
    _parse_zillow_zip_csv,
    _safe_pct,
    _walkability_tier,
)


def test_parse_bps_county_txt() -> None:
    sample = (
        "Survey,FIPS,FIPS,Region,Division,County,,1-unit,,,2-units,,,3-4 units,,,5+ units\n"
        "Date,State,County,Code,Code,Name,Bldgs,Units,Value,Bldgs,Units,Value,Bldgs,Units,Value,Bldgs,Units,Value\n"
        "2024,37,119,3,5,Mecklenburg County,3000,3000,900000000,10,20,4000000,5,18,3000000,40,4500,600000000\n"
        "2024,13,121,3,5,Fulton County,1000,1000,300000000,0,0,0,0,0,0,0,0,0\n"
    )
    out = _parse_bps_county_txt(sample, "37")
    assert list(out.keys()) == ["37119"]
    assert out["37119"]["sf_units"] == 3000
    assert out["37119"]["mf_units"] == 4538
    assert out["37119"]["total_units"] == 7538


def test_parse_zillow_zip_csv() -> None:
    dates = [f"2020-{m:02d}-28" for m in range(1, 13)] + [f"2021-{m:02d}-28" for m in range(1, 13)] + [f"2025-{m:02d}-28" for m in range(1, 13)]
    hdr = ["RegionID", "SizeRank", "RegionName", "RegionType", "StateName", "State"] + dates
    vals = ["1", "1", "28202", "zip", "NC", "NC"] + ["300000"] * 12 + ["330000"] * 12 + ["450000"] * 12
    csv_text = ",".join(hdr) + "\n" + ",".join(vals) + "\n"
    res = _parse_zillow_zip_csv(csv_text, {"NC"})
    assert "28202" in res
    assert res["28202"]["latest"] == 450000.0
    assert res["28202"]["as_of"] == "2025-12-28"
    assert res["28202"]["chg_1y"] == 36.36


def test_walkability_tier_and_safe_pct() -> None:
    assert _walkability_tier(16.5) == "Most Walkable"
    assert _walkability_tier(12.0) == "Above Average"
    assert _walkability_tier(8.0) == "Below Average"
    assert _walkability_tier(3.0) == "Least Walkable"
    assert _walkability_tier(None) is None
    assert _safe_pct(25, 100) == 25.0
    assert _safe_pct(10, 0) is None
