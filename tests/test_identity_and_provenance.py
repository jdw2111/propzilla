"""Tests for composite identity, multi-parcel transfers, and Mecklenburg/NC mapper guards."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from pzil.collect.nconemap import map_nc_parcel_feature
from pzil.identity import (
    ParcelKey,
    canonical_parcel_id,
    classify_owner_type,
    coords_in_state_bbox,
    normalize_address,
)
from pzil.provenance import jcs_sha256, resolve_parcel_sale_price


def test_composite_identity_prevents_cross_county_collision() -> None:
    # Lesson L1: same parcel_id in Mecklenburg (119) vs Wake (183) MUST produce different canonical IDs
    cid_meck = canonical_parcel_id("37", "119", "123456")
    cid_wake = canonical_parcel_id("37", "183", "123456")
    assert cid_meck != cid_wake
    assert ParcelKey("37", "37119", "123456").canonical_id == cid_meck


def test_multi_parcel_transfer_never_leaks_bundle_price() -> None:
    # Architecture v2.1 P2.7: multi-parcel unallocated consideration stays NULL on the parcel
    price, basis, total, pcount = resolve_parcel_sale_price(total_consideration=2_500_000, parcel_count=4)
    assert price is None
    assert basis == "multi_parcel_unallocated"
    assert total == Decimal("2500000")
    assert pcount == 4

    # Single-parcel negative control
    s_price, s_basis, s_total, s_count = resolve_parcel_sale_price(total_consideration=485_000, parcel_count=1)
    assert s_price == Decimal("485000")
    assert s_basis == "single_parcel"
    assert s_total == Decimal("485000")
    assert s_count == 1


def test_mecklenburg_lot_unit_and_billing_zip_guards() -> None:
    # Lessons L2 & L3:
    #   - txt_landunittype='LOT' with totalac=1.0 is a lot count, NOT 1 acre (43,560 sqft) -> withhold!
    #   - bare `zipcode` on Mecklenburg direct layer is owner billing ZIP -> must NOT populate situs_zip5!
    #   - `ZoneDes` beats `ZoneClass`.
    feat = {
        "attributes": {
            "pid": "14911205",
            "siteadd": "2401 Park Road",
            "scity": "Charlotte",
            "zipcode": "85261",  # Scottsdale owner billing ZIP trap!
            "ownname": "QUEEN CITY INFILL LLC",
            "mailadd": "7000 E Camelback Rd",
            "mstate": "AZ",
            "totalac": 1.0,
            "txt_landunittype": "LOT",
            "ZoneClass": "RES",
            "ZoneDes": "N1-A",
            "parval": 620000,
        },
        "geometry": {"rings": [[[-80.85, 35.20], [-80.84, 35.20], [-80.84, 35.21], [-80.85, 35.21], [-80.85, 35.20]]]},
    }
    row = map_nc_parcel_feature(
        feat,
        county_fips="119",
        source_id="parcel_nc_mecklenburg",
        retrieved_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
        build_id="v=test",
        is_mecklenburg_direct=True,
    )
    assert row is not None
    assert row["lot_acres"] is None
    assert row["lot_sqft"] is None
    assert row["withheld_fields"]["lot_acres"]["basis"] == "land_unit_is_lot_count_not_acres"
    assert row["situs_zip5"] is None  # Scottsdale billing ZIP blocked from situs!
    assert row["mail_zip5"] == "85261"
    assert row["zoning_code"] == "N1-A"
    assert row["owner_type"] == "llc"
    assert row["is_absentee"] is True
    assert row["split_zoned"] is None  # Lesson L9: unknown is NULL, never False
    assert row["permit_count"] is None  # Lesson L9: uncovered is NULL, never 0


def test_coords_bbox_catches_web_mercator_and_wrong_state() -> None:
    assert coords_in_state_bbox("37", -80.8431, 35.2271) is True  # Charlotte, NC
    assert coords_in_state_bbox("13", -84.3880, 33.7490) is True  # Atlanta, GA
    assert coords_in_state_bbox("13", -80.8431, 35.2271) is False  # Charlotte rejected for GA
    assert coords_in_state_bbox("37", 0.0, 0.0) is False  # Null Island
    assert coords_in_state_bbox("37", -9000000.0, 4190000.0) is False  # Web Mercator meters
    assert coords_in_state_bbox("37", -118.24, 34.05) is False  # Los Angeles in NC


def test_normalize_and_jcs_determinism() -> None:
    assert normalize_address("1234 East Trade Street, Apt 2") == "1234 E TRADE ST APT 2"
    assert classify_owner_type("WRAY FAMILY REVOCABLE TRUST") == "trust"
    assert jcs_sha256({"b": 2, "a": 1}) == jcs_sha256({"a": 1, "b": 2})
