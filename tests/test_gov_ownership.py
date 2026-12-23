"""Unit tests for 7-tier NC Government Ownership classification."""

from __future__ import annotations

from pzil.analysis.gov_ownership import classify_gov_owner


def test_federal_government_classification() -> None:
    assert classify_gov_owner("UNITED STATES OF AMERICA") == ("federal", "federal_postal_gsa_other")
    assert classify_gov_owner("US FOREST SERVICE") == ("federal", "federal_land_forest_park")
    assert classify_gov_owner("U S OF AMERICA FOREST SERVICE") == ("federal", "federal_land_forest_park")
    assert classify_gov_owner("UNITED STATES ARMY CORPS OF ENGINEERS") == ("federal", "federal_military_dod")
    assert classify_gov_owner("SECRETARY OF VETERANS AFFAIRS") == ("federal", "federal_housing_va")
    assert classify_gov_owner("SECRETARY OF HOUSING AND URBAN DEVELOPMENT") == ("federal", "federal_housing_va")
    assert classify_gov_owner("UNITED STATES POSTAL SERVICE") == ("federal", "federal_postal_gsa_other")


def test_state_and_education_classification() -> None:
    assert classify_gov_owner("STATE OF NORTH CAROLINA") == ("state", "state_general_agency")
    assert classify_gov_owner("NORTH CAROLINA STATE OF") == ("state", "state_general_agency")
    assert classify_gov_owner("NC DEPT OF TRANSPORTATION") == ("state", "state_dot_highway")
    assert classify_gov_owner("N C DEPT OF TRANSPORATION") == ("state", "state_dot_highway")
    assert classify_gov_owner("NCDOT") == ("state", "state_dot_highway")
    assert classify_gov_owner("UNIVERSITY OF NORTH CAROLINA") == ("state", "state_university_college")
    assert classify_gov_owner("CAPE FEAR COMMUNITY COLLEGE") == ("state", "state_university_college")
    assert classify_gov_owner("NC WILDLIFE RESOURCES COMMISSION") == ("state", "state_parks_wildlife_forest")
    assert classify_gov_owner("CHARLOTTE MECKLENBURG BOARD OF EDUCATION") == ("school_district", "public_school_board")
    assert classify_gov_owner("DURHAM PUBLIC SCHOOLS") == ("school_district", "public_school_board")
    assert classify_gov_owner("ROWAN COUNTY BOARD OF ED") == ("school_district", "public_school_board")


def test_county_municipal_special_tribal_classification() -> None:
    assert classify_gov_owner("MECKLENBURG COUNTY") == ("county", "county_government")
    assert classify_gov_owner("COUNTY OF WAKE") == ("county", "county_government")
    assert classify_gov_owner("CITY OF CHARLOTTE") == ("municipal", "city_town_village")
    assert classify_gov_owner("RALEIGH CITY OF") == ("municipal", "city_town_village")
    assert classify_gov_owner("VILLAGE OF PINEHURST") == ("municipal", "city_town_village")
    assert classify_gov_owner("CARY TOWN OF") == ("municipal", "city_town_village")
    assert classify_gov_owner("PIEDMONT TRIAD AIRPORT AUTHORITY") == ("special_district", "airport_transit_port")
    assert classify_gov_owner("NEW HANOVER COUNTY AIRPORT AUTHORITY") == ("special_district", "airport_transit_port")
    assert classify_gov_owner("ORANGE WATER & SEWER AUTHORITY") == ("special_district", "water_sewer_sanitary")
    assert classify_gov_owner("MAGGIE VALLEY SANITARY DISTRICT") == ("special_district", "water_sewer_sanitary")
    assert classify_gov_owner("INLIVIAN") == ("special_district", "housing_authority")
    assert classify_gov_owner("RALEIGH HOUSING AUTHORITY") == ("special_district", "housing_authority")
    assert classify_gov_owner("EASTERN BAND OF CHEROKEE INDIANS") == ("tribal", "tribal_government")


def test_private_entities_never_false_positive() -> None:
    for private in [
        "REAL ESTATE OF NC INC",
        "US BANK NATIONAL ASSOCIATION",
        "FIRST FEDERAL SAVINGS BANK",
        "STATE FARM MUTUAL AUTOMOBILE INSURANCE",
        "STATE EMPLOYEES CREDIT UNION",
        "CHARLOTTE COUNTRY DAY SCHOOL",
        "CROSSNORE SCHOOL INC",
        "WAKE COUNTY REALTY LLC",
        "USA STORAGE CENTERS LLC",
        "FEDERAL EXPRESS CORP",
        "DUKE ENERGY CAROLINAS LLC",
        "SMITH JOHN & JANE",
    ]:
        assert classify_gov_owner(private) == (None, None), f"False positive on {private}"
