"""Unit tests for Schema 30 Multi-Use Parcel Components & Summary Formatter."""

from __future__ import annotations

from pzil.analysis.use_components import format_use_mix_summary, parse_project_components


def test_parse_200_unit_mixed_use_retail_parking_public_plaza():
    comps = parse_project_components(
        project_name="South End Station Mixed-Use Tower",
        description=(
            "10-story mixed-use tower with 200 multi-family units (including 20 affordable housing units), "
            "18,000 sf ground floor retail, a 260-space structured parking deck with shared parking, "
            "and 12,000 sf public plaza with public access easement."
        ),
        project_category="commercial_mixed",
        growth_pillar="mixed_use",
    )
    by_use = {c.component_use: c for c in comps}
    assert set(by_use.keys()) == {"multifamily", "retail", "parking", "public_space"}

    assert by_use["multifamily"].units_or_spaces == 200
    assert by_use["multifamily"].unit_label == "units"
    assert by_use["multifamily"].floor_range == "2–10"
    assert by_use["multifamily"].affordability_notes is not None

    assert by_use["retail"].area_sqft == 18000.0
    assert by_use["retail"].sub_use == "ground_floor_retail"
    assert by_use["retail"].floor_range == "1"

    assert by_use["parking"].units_or_spaces == 260
    assert by_use["parking"].unit_label == "spaces"
    assert by_use["parking"].sub_use == "structured_podium"
    assert by_use["parking"].access_type == "shared_public_private"

    assert by_use["public_space"].area_sqft == 12000.0
    assert by_use["public_space"].sub_use == "privately_owned_plaza"
    assert by_use["public_space"].access_type == "easement"

    summary = format_use_mix_summary(comps)
    assert summary == "MF 200u · Retail 18k sf · Parking 260sp · Public Space 12k sf"


def test_parse_real_nc_stadium_drive_mixed_use():
    comps = parse_project_components(
        project_name="Stadium Drive Mixed Use",
        description=(
            "One 20,000sf medical office building, retail, and 307 multi-family units "
            "proposed on approximately 19.30 acres. The proposed rezoning is Neighborhood Mixed-Use (NMX)."
        ),
        project_category="commercial_mixed",
        growth_pillar="mixed_use",
    )
    by_use = {c.component_use: c for c in comps}
    assert "multifamily" in by_use and by_use["multifamily"].units_or_spaces == 307
    assert "medical" in by_use and by_use["medical"].area_sqft == 20000.0
    assert "retail" in by_use
    # Must NOT double-count medical office as generic office
    assert "office" not in by_use


def test_shopping_plaza_name_does_not_trigger_public_space():
    comps = parse_project_components(
        project_name="Oak Stump Plaza",
        description="State Stormwater · NPDES Stormwater",
        project_category="qsr_retail",
        growth_pillar="retail_gravity",
    )
    uses = {c.component_use for c in comps}
    assert "retail" in uses
    assert "public_space" not in uses


def test_denied_rezoning_is_skipped():
    comps = parse_project_components(
        project_name="3832 Rogers Road Rezoning",
        description="Rezoning to Neighborhood Mixed-Use to permit a day care and office uses. Rezoning was denied.",
        project_category="commercial_mixed",
        project_status="Closed",
    )
    assert comps == []


def test_hotel_retail_parking_mix():
    comps = parse_project_components(
        project_name="Downtown Boutique Hotel",
        description="150-room hotel with 8,500 sq ft retail and 180-space parking garage plus 0.5 acres of public park.",
    )
    by_use = {c.component_use: c for c in comps}
    assert by_use["hospitality"].units_or_spaces == 150
    assert by_use["hospitality"].unit_label == "keys"
    assert by_use["retail"].area_sqft == 8500.0
    assert by_use["parking"].units_or_spaces == 180
    assert by_use["public_space"].area_acres == 0.5
    summary = format_use_mix_summary(comps)
    assert "Retail 8.5k sf" in summary
    assert "Hotel 150k" in summary
    assert "Parking 180sp" in summary
    assert "Public Space 0.5 ac" in summary
