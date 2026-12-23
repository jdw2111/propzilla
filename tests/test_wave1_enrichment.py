"""Unit tests for NC-first Wave 1 Enrichment Engine (583-field parity)."""

from __future__ import annotations

from pzil.collect.nc_enrichment_wave1 import (
    _extract_point_from_geojson_geom,
    _parse_chr_csv,
    compute_crime_score,
    parse_ncdot_aadt_history,
)


def test_extract_point_from_geojson_geom_point_and_linestring() -> None:
    assert _extract_point_from_geojson_geom({"type": "Point", "coordinates": [-80.84, 35.22]}) == (-80.84, 35.22)
    assert _extract_point_from_geojson_geom(
        {"type": "LineString", "coordinates": [[-84.0, 33.0], [-84.1, 33.1], [-84.2, 33.2]]}
    ) == (-84.1, 33.1)
    assert _extract_point_from_geojson_geom(None) == (None, None)


def test_parse_ncdot_aadt_history_latest_and_5y_growth() -> None:
    attrs = {
        "ROUTE": "US 74",
        "AADT_2015": "18000",
        "AADT_2016": " ",
        "AADT_2017": "20000",
        "AADT_2019": "22000",
        "AADT_2022": "25000",
    }
    res = parse_ncdot_aadt_history(attrs)
    assert res["latest_aadt"] == 25000
    assert res["latest_aadt_year"] == 2022
    assert res["prior_aadt"] == 20000
    assert res["prior_aadt_year"] == 2017
    assert res["aadt_5y_growth_pct"] == 25.0
    assert res["aadt_history"]["2022"] == 25000


def test_parse_ncdot_aadt_history_empty_returns_none() -> None:
    res = parse_ncdot_aadt_history({"AADT_2020": " ", "AADT_2021": None, "AADT_2022": "0"})
    assert res["latest_aadt"] is None
    assert res["aadt_5y_growth_pct"] is None
    assert res["aadt_history"] == {}


def test_compute_crime_score_scales_and_tiers() -> None:
    low_score, low_tier = compute_crime_score(100.0, vc_min=50.0, vc_max=1050.0)
    assert low_score == 95.0
    assert low_tier == "Low"

    high_score, high_tier = compute_crime_score(950.0, vc_min=50.0, vc_max=1050.0)
    assert high_score == 10.0
    assert high_tier == "High"

    none_score, none_tier = compute_crime_score(None, vc_min=50.0, vc_max=1050.0)
    assert none_score is None
    assert none_tier is None


def test_parse_chr_csv_skips_human_header() -> None:
    sample = (
        "State FIPS Code,County FIPS Code,5-digit FIPS Code,County,Violent crime raw value\n"
        "statecode,countycode,fipscode,county,v043_rawvalue\n"
        "37,119,37119,Mecklenburg County,645.2\n"
        "37,183,37183,Wake County,241.8\n"
    )
    rows = _parse_chr_csv(sample)
    assert len(rows) == 2
    assert rows[0]["fipscode"] == "37119"
    assert rows[0]["v043_rawvalue"] == "645.2"
    assert rows[1]["county"] == "Wake County"
