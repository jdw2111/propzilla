"""Unit tests for residential/commercial listings normalization and Zoning x Building Codes advisor."""

from decimal import Decimal

from pzil.analysis.improvements import classify_zoning_regime
from pzil.collect.listings import (
    classify_asset_class,
    normalize_address,
    parse_generic_listing,
    parse_rentcast_item,
    parse_reso_item,
)
from pzil.collect.nc_pipeline import _strip_county_sentinels


def test_listing_asset_class_classification() -> None:
    assert classify_asset_class("Single Family") == "residential"
    assert classify_asset_class("Industrial Warehouse / Flex") == "industrial"
    assert classify_asset_class("NNN Retail Strip Center") == "retail"
    assert classify_asset_class("Medical Office Building") == "office"
    assert classify_asset_class("Apartment / Multifamily 24 Units") == "multifamily"
    assert classify_asset_class("Vacant Commercial Land") == "land"
    assert classify_asset_class("Mixed-Use Retail/Lofts") == "mixed_use"


def test_parse_rentcast_and_generic_cre_listing() -> None:
    rc = parse_rentcast_item(
        {
            "id": "rc-101",
            "formattedAddress": "123 S Tryon St, Charlotte, NC 28202",
            "city": "Charlotte",
            "state": "NC",
            "zipCode": "28202",
            "price": 625000,
            "propertyType": "Single Family",
            "status": "Active",
            "squareFootage": 2400,
            "listingAgent": {"name": "Jane Broker", "email": "jane@nc.example", "phone": "704-555-0100"},
            "listingOffice": {"name": "Queen City Realty"},
            "mlsNumber": "CMLS-9911",
        }
    )
    assert rc is not None
    assert rc.state_fips == "37"
    assert rc.asset_class == "residential"
    assert rc.asking_price == Decimal("625000")
    assert rc.agent_name == "Jane Broker"
    assert rc.brokerage_name == "Queen City Realty"
    assert normalize_address("123 S. Tryon Street") == "123 S TRYON ST"

    cre = parse_generic_listing(
        {
            "Property Address": "4100 South Blvd",
            "City": "Charlotte",
            "State": "NC",
            "ZIP": "28209",
            "Asking Price": "$3,450,000",
            "Property Type": "Retail NNN",
            "Cap Rate": "6.25%",
            "Building Size": "11,500",
            "Lot Acres": "1.25",
            "Broker": "Sam Commercial",
            "Brokerage": "Carolina CRE Partners",
            "Phone": "704-555-0199",
        },
        source_name="crexi_csv",
    )
    assert cre is not None
    assert cre.asset_class == "retail"
    assert cre.asking_price == Decimal("3450000")
    assert cre.cap_rate == Decimal("6.25")
    assert cre.lot_sqft == Decimal("54450.00")
    assert cre.agent_name == "Sam Commercial"
    assert cre.brokerage_name == "Carolina CRE Partners"


def test_parse_reso_listing() -> None:
    rec = parse_reso_item(
        {
            "ListingKey": "RESO-55",
            "ListingId": "4123456",
            "UnparsedAddress": "800 E Trade St",
            "City": "Charlotte",
            "StateOrProvince": "NC",
            "PostalCode": "28202",
            "StandardStatus": "Active",
            "PropertySubType": "Office",
            "ListPrice": 1850000,
            "ListAgentFullName": "Alex Agent",
            "ListOfficeName": "Piedmont Commercial",
        }
    )
    assert rec is not None
    assert rec.asset_class == "office"
    assert rec.agent_name == "Alex Agent"
    assert rec.mls_number == "4123456"


def test_zoning_regime_classifier() -> None:
    assert classify_zoning_regime("N1-A")["regime"] == "residential_missing_middle"
    assert classify_zoning_regime("N1-C(CD)")["regime"] == "residential_missing_middle"
    assert classify_zoning_regime("CG")["regime"] == "commercial"
    assert classify_zoning_regime("TOD-UC")["regime"] == "mixed_use"
    assert classify_zoning_regime("ML-2")["regime"] == "industrial"
    assert classify_zoning_regime("R-4")["regime"] == "residential_sfr"


def test_strip_county_sentinels() -> None:
    rows = [{"lot_sqft": Decimal("0.00"), "lot_acres": Decimal("0"), "last_sale_date": "2001-01-01"} for _ in range(250)]
    rows.append({"lot_sqft": Decimal("8500"), "lot_acres": Decimal("0.195"), "last_sale_date": "2024-05-10"})
    _strip_county_sentinels(rows)
    assert rows[0]["lot_sqft"] is None
    assert rows[0]["last_sale_date"] is None
    assert rows[-1]["lot_sqft"] == Decimal("8500")
    assert rows[-1]["last_sale_date"] == "2024-05-10"


