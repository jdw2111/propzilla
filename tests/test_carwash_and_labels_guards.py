"""Regression tests ensuring skyscrapers, corporate HQs, apartments & lobby c-stores
are NEVER misclassified as car washes or gas stations (e.g. 550 S Tryon St, Charlotte NC).
"""

from __future__ import annotations

from pzil.analysis.carwash_formats import classify_single_carwash, is_false_positive_carwash
from pzil.analysis.land_use_labels import classify_poi_label_type


def test_550_s_tryon_wells_fargo_hq_rejected_as_car_wash():
    row = {
        "name": "Clearwater Auto Spa",
        "brand_name": None,
        "owner_name": "WELLS FARGO PROPERTIES INC",
        "land_use_desc": "AIR RIGHTS PARCEL",
        "use_category": "mixed_use",
        "gov_level": None,
        "assessed_total": 356_586_800.0,
        "occ_cnt": 38,
    }
    reason = is_false_positive_carwash(row)
    assert reason is not None


def test_rally_convention_center_gov_parcel_rejected():
    row = {
        "name": "Diamond Details",
        "owner_name": "RALEIGH CITY OF",
        "land_use_desc": "E",
        "use_category": "government",
        "gov_level": "municipal",
        "assessed_total": 296_996_706.0,
        "occ_cnt": 15,
    }
    assert is_false_positive_carwash(row) == "government_parcel:municipal"


def test_north_hills_pressure_washing_and_investing_office_rejected():
    for name, owner, val, occ in [
        ("Bartholomew Pressure Washing", "NORTH HILLS TOWER II LLC", 103_774_192.0, 114),
        ("Links Car Wash Investing", "HRLP MORROCROFT LP", 33_931_100.0, 15),
        ("Wakefield Glen Apartments Carwash", "BEL WAKEFIELD LIMITED PARTNERSHIP", 57_650_175.0, 3),
        ("Car Wash (OSM)", "HENDRICK AUTOMOTIVE GROUP LLC", 20_522_810.0, 7),
    ]:
        row = {
            "name": name,
            "owner_name": owner,
            "land_use_desc": "OFFICE",
            "use_category": "commercial",
            "gov_level": None,
            "assessed_total": val,
            "occ_cnt": occ,
        }
        assert is_false_positive_carwash(row) is not None, f"Should reject {name}"


def test_real_standalone_express_tunnel_still_passes():
    row = {
        "name": "Zips Car Wash",
        "brand_name": "Zips Car Wash",
        "owner_name": "ZIPS REALTY LLC",
        "land_use_desc": "COMMERCIAL",
        "use_category": "commercial",
        "gov_level": None,
        "assessed_total": 2_450_000.0,
        "lot_acres": 1.4,
        "building_sqft": 4200,
        "year_built": 2021,
        "occ_cnt": 1,
    }
    assert is_false_positive_carwash(row) is None
    fmt, tf, ust, conf, _ = classify_single_carwash(row)
    assert fmt == "express_tunnel"
    assert ust is False


def test_mobil_detailing_typo_is_not_exxonmobil_gas_station():
    row = {
        "name": "Splash brothers Mobil detailing lab",
        "brand_name": None,
        "owner_name": "COMMERCIAL LLC",
        "assessed_total": 500_000.0,
        "occ_cnt": 1,
        "has_ust": False,
        "has_gas_poi": False,
    }
    fmt, tf, ust, conf, _ = classify_single_carwash(row)
    assert fmt == "mobile_detail"
    assert ust is False


def test_high_value_tower_backup_ust_does_not_trigger_gas_station_wash():
    row = {
        "name": "Some Valet Wash",
        "owner_name": "TOWER LLC",
        "assessed_total": 50_000_000.0,
        "lot_acres": 2.5,
        "occ_cnt": 25,
        "has_ust": True,
        "has_gas_poi": False,
    }
    fmt, tf, ust, conf, _ = classify_single_carwash(row)
    assert fmt != "gas_station_wash"
    assert fmt != "express_tunnel"


def test_raw_overture_car_wash_poi_cannot_outrank_bank_or_museum():
    _, cw_prio = classify_poi_label_type("car_wash", "Clearwater Auto Spa", None)
    _, bank_prio = classify_poi_label_type("bank", "Wells Fargo", "Wells Fargo")
    _, mus_prio = classify_poi_label_type("art_museum", "Mint Museum Uptown", None)
    assert cw_prio < bank_prio
    assert cw_prio < mus_prio


def test_harris_teeter_beats_instore_starbucks_and_pharmacy():
    from pzil.analysis.land_use_labels import format_anchor_label_with_count

    _, ht_prio = classify_poi_label_type("grocery_store", "Harris Teeter", "Harris Teeter")
    _, mall_prio = classify_poi_label_type("shopping_mall", "Sedgefield Shopping Center", None)
    _, sb_prio = classify_poi_label_type("coffee_shop", "Starbucks", "Starbucks")
    _, ph_prio = classify_poi_label_type("pharmacy", "Harris Teeter Pharmacy", None)
    _, wu_prio = classify_poi_label_type("money_transfer_service", "HARRIS TEETER #305", "Western Union")

    assert ht_prio > mall_prio > sb_prio > ph_prio > wu_prio
    assert format_anchor_label_with_count("Harris Teeter", 19, "retail_gas") == "Harris Teeter (+18)"


def test_strip_mall_swim_school_recruiter_and_pooper_scooper_cannot_hijack_grocery_anchor():
    _, ht_prio = classify_poi_label_type("grocery_store", "Harris Teeter", "Harris Teeter")
    _, swim_prio = classify_poi_label_type("school", "Aqua-Tots Swim School", None)
    _, bart_prio = classify_poi_label_type("school", "ABC Bartending School of Charlotte", None)
    _, navy_prio = classify_poi_label_type("military", "America's Navy Jobs Carolina", None)
    _, poop_prio = classify_poi_label_type("public_service", "Carolina Pooper Scoopers", None)
    _, urg_prio = classify_poi_label_type("urgent_care_clinic", "Atrium Health Urgent Care", None)

    assert ht_prio > swim_prio
    assert ht_prio > bart_prio
    assert ht_prio > navy_prio
    assert ht_prio > poop_prio
    assert ht_prio > urg_prio
