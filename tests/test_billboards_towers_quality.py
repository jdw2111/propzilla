"""Unit tests for Schema 31: NC Billboards, Cell Towers, Ordinances & Cross-Asset Property Quality Grading."""

from __future__ import annotations

from pzil.analysis.listing_quality import score_single_listing
from pzil.collect.billboards_towers import (
    estimate_billboard_rent,
    estimate_cell_tower_rent,
    normalize_ooh_operator,
    normalize_towerco_group,
)


def test_billboard_rent_and_scarcity_tier():
    # Digital billboard in moratorium/cap city -> trophy scarce
    lo, hi, sc = estimate_billboard_rent(
        is_digital=True, structure_type="Monopole", nearby_vpd=45000, jurisdiction_status="CAP_AND_REPLACE_DIGITAL"
    )
    assert sc == "TROPHY_SCARCE"
    assert lo >= 2500 and hi >= 5000

    # Rural wooden static sign -> standard
    lo2, hi2, sc2 = estimate_billboard_rent(
        is_digital=False, structure_type="Wooden Pole", nearby_vpd=4000, jurisdiction_status="ALLOWED_RESTRICTED"
    )
    assert sc2 == "STANDARD"
    assert lo2 < lo


def test_cell_tower_rent_distinguishes_landowner_lease_vs_towerco_owned():
    # Private landowner leasing to American Tower in Charlotte -> strong passive rent
    lo, hi = estimate_cell_tower_rent(
        height_agl_ft=180.0, towerco_group="American Tower", parcel_owner_is_towerco=False, county_fips="119"
    )
    assert lo >= 1500 and hi >= 3000

    # TowerCo owns fee simple -> $0 third-party landowner lease
    assert estimate_cell_tower_rent(
        height_agl_ft=180.0, towerco_group="American Tower", parcel_owner_is_towerco=True, county_fips="119"
    ) == (0, 0)


def test_operator_and_towerco_normalization():
    assert normalize_ooh_operator("LAMAR ADVERTISING OF CHARLOTTE") == "Lamar Advertising"
    assert normalize_ooh_operator("OUTFRONT MEDIA LLC") == "Outfront Media"
    assert normalize_towerco_group("AMERICAN TOWER ASSET SUB II LLC") == "American Tower"
    assert normalize_towerco_group("CROWN CASTLE GT COMPANY LLC") == "Crown Castle"
    assert normalize_towerco_group("SBA TOWERS IV LLC") == "SBA Communications"


def test_cross_asset_quality_grader_separates_trophy_from_mediocre():
    trophy_cre = score_single_listing(
        {
            "listing_uid": "l1",
            "asset_class": "industrial",
            "asking_price": 1_800_000,
            "avm_value": 2_400_000,
            "building_sqft": 20_000,
            "cap_rate": 8.0,
            "direct_vpd": 38_000,
            "growth_forecast_score": 92,
            "forecast_tier": "BOOM_AFFLUENT",
            "has_cell_tower": True,
            "tower_rent_mid": 2400,
            "has_billboard": True,
            "billboard_rent_mid": 1500,
            "billboard_jurisdiction_status": "PROHIBITED_MORATORIUM",
            "is_opportunity_zone": True,
            "nearest_substation_mi": 1.1,
            "nearest_substation_kv": 230,
        }
    )
    assert trophy_cre["quality_grade"] == "A+"
    assert trophy_cre["quality_tier"] == "TROPHY_TOP_TIER"
    assert trophy_cre["est_passive_rent_mo"] == 3900

    mediocre_sfha = score_single_listing(
        {
            "listing_uid": "l2",
            "asset_class": "residential",
            "asking_price": 620_000,
            "avm_value": 410_000,
            "days_on_market": 210,
            "forecast_tier": "HEADWIND_WARN",
            "is_sfha": True,
            "fema_flood_zone": "AE",
            "crime_tier": "high",
            "near_warn_closure_3mi": True,
        }
    )
    assert mediocre_sfha["quality_grade"] in ("C", "D")
    assert mediocre_sfha["quality_tier"] in ("MEDIOCRE", "PASS_RISK")
    assert len(mediocre_sfha["red_flags_json"]) >= 3
