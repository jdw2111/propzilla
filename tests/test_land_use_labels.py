"""Unit tests for NC Land-Use & On-Map Parcel Label classification."""

from __future__ import annotations

from pzil.analysis.land_use_labels import classify_poi_label_type, clean_short_label


def test_poi_label_priority_and_noise_suppression() -> None:
    ltype, prio = classify_poi_label_type("fast_food_restaurant", "McDonald's", "McDonald's")
    assert ltype == "qsr_food"
    assert prio >= 90

    ltype_sch, prio_sch = classify_poi_label_type("high_school", "Myers Park High School", None)
    assert ltype_sch == "school_edu"
    assert prio_sch >= 95

    ltype_gov, prio_gov = classify_poi_label_type("courthouse", "Mecklenburg County Courthouse", None)
    assert ltype_gov == "gov_building"
    assert prio_gov >= 94

    ltype_hosp, prio_hosp = classify_poi_label_type("hospital", "Atrium Health Carolinas Medical Center", None)
    assert ltype_hosp == "medical"
    assert prio_hosp >= 90

    # Generic ATMs / kiosks / Coinstar must never outrank real businesses
    _, prio_atm = classify_poi_label_type("atm", "Bitcoin Depot ATM", None)
    _, prio_coin = classify_poi_label_type("shopping", "Coinstar Kiosk", None)
    assert prio_atm == 10
    assert prio_coin == 10


def test_clean_short_label() -> None:
    assert clean_short_label("CITY OF CHARLOTTE") == "City Of Charlotte"
    assert clean_short_label("NCDOT") == "NCDOT"
    assert clean_short_label("McDonald's") == "McDonald's"
    assert len(clean_short_label("A Very Long Commercial Property Name That Exceeds Thirty Four Characters") or "") <= 34
