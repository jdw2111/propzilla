"""Unit tests for deterministic NC car wash format classification."""

from __future__ import annotations

from pzil.analysis.carwash_formats import classify_single_carwash, esri_square_bbox


def test_express_tunnel_chains() -> None:
    fmt, tf, ust, conf, _ = classify_single_carwash(
        {"name": "Autobell Car Wash", "brand_name": "Autobell", "building_sqft": 4200, "lot_acres": 1.1}
    )
    assert fmt == "express_tunnel"
    assert not tf
    assert conf >= 0.95

    # Sam's Xpress must classify as express_tunnel, never misclassified as Sam's Club gas station
    fmt2, _, _, _, _ = classify_single_carwash(
        {"name": "Sam's Xpress Car Wash", "brand_name": "Sam's Xpress", "has_gas_poi": False}
    )
    assert fmt2 == "express_tunnel"


def test_gas_station_wash_and_touch_free_flag() -> None:
    # NC DEQ Active UST on parcel -> gas_station_wash
    fmt, tf, ust, conf, ev = classify_single_carwash(
        {"name": "Corner Car Wash", "has_ust": True, "has_gas_poi": False}
    )
    assert fmt == "gas_station_wash"
    assert ust is True
    assert not tf
    assert "UST" in ev
    assert conf >= 0.90

    # Gas station advertising touch-free -> gas_station_wash AND is_touch_free=True
    fmt2, tf2, ust2, _, _ = classify_single_carwash(
        {"name": "Sheetz Touch-Free Car Wash", "has_ust": True, "has_gas_poi": True}
    )
    assert fmt2 == "gas_station_wash"
    assert tf2 is True
    assert ust2 is True


def test_standalone_touch_free_iba() -> None:
    fmt, tf, ust, conf, _ = classify_single_carwash(
        {"name": "Carolina LaserWash Touchless Car Wash", "has_ust": False, "has_gas_poi": False}
    )
    assert fmt == "touch_free_iba"
    assert tf is True
    assert ust is False
    assert conf >= 0.90

    fmt2, tf2, _, _, _ = classify_single_carwash({"name": "Laser Clean Car Wash"})
    assert fmt2 == "touch_free_iba"
    assert tf2 is True


def test_self_serve_keyword_and_footprint() -> None:
    fmt, tf, _, _, _ = classify_single_carwash(
        {"name": "Self Service Car Wash"}
    )
    assert fmt == "self_serve"
    assert not tf

    # Older compact bay building heuristic
    fmt2, _, _, conf2, _ = classify_single_carwash(
        {
            "name": "Benson Car Wash",
            "building_sqft": 2100,
            "lot_acres": 0.42,
            "year_built": 1994,
            "assessed_total": 310000,
        }
    )
    assert fmt2 == "self_serve"
    assert conf2 >= 0.65


def test_mobile_detail_and_hand_wash() -> None:
    fmt, _, _, _, _ = classify_single_carwash(
        {"name": "Queen City Mobile Auto Detailing & Wash"}
    )
    assert fmt == "mobile_detail"

    fmt2, _, _, _, _ = classify_single_carwash(
        {"name": "Elite Hand Car Wash & Ceramic Coating"}
    )
    assert fmt2 == "full_service_hand"


def test_esri_square_bbox_aspect_ratio() -> None:
    x1, y1, x2, y2 = esri_square_bbox(-80.8431, 35.2271, half_meters=65.0)
    d_lon = x2 - x1
    d_lat = y2 - y1
    # At 35.2 deg N, cos(lat) ~ 0.817 so d_lon must be ~1.22x d_lat for true 1:1 ground scale
    ratio = d_lon / d_lat
    assert 1.20 < ratio < 1.25
