"""Unit tests for Schema 37 (Public Assistance) & Schema 38 (Alt Micro-Location Alpha)."""

from __future__ import annotations

from pzil.collect.nc_alt_microlocation import decode_epa_dms
from pzil.collect.nc_public_assistance import classify_snap_store_bucket


def test_classify_snap_store_bucket() -> None:
    assert classify_snap_store_bucket("Supermarket") == "supermarket"
    assert classify_snap_store_bucket("Super Store") == "supermarket"
    assert classify_snap_store_bucket("Convenience Store") == "convenience_dollar"
    assert classify_snap_store_bucket("Combination Grocery/Other") == "convenience_dollar"
    assert classify_snap_store_bucket("Small Grocery Store") == "small_grocery"
    assert classify_snap_store_bucket("Farmers' Market") == "farmers_other"


def test_decode_epa_dms() -> None:
    assert decode_epa_dms(355700, is_lon=False) == 35.95
    assert decode_epa_dms(802700, is_lon=True) == -80.45
    assert decode_epa_dms("35.2271", is_lon=False) == 35.2271
    assert decode_epa_dms("-80.8431", is_lon=True) == -80.8431
    assert decode_epa_dms(0, is_lon=False) is None


def test_retail_quality_scoring() -> None:
    from pzil.analysis.retail_quality import compute_bayesian_retail_score, score_to_retail_grade

    prime = compute_bayesian_retail_score(25.0, 10)  # +2.5 avg weight
    distress = compute_bayesian_retail_score(-25.0, 10)  # -2.5 avg weight
    sparse = compute_bayesian_retail_score(-3.0, 1)  # 1 pawn shop shrunk toward 50
    assert prime >= 80.0
    assert score_to_retail_grade(prime) == "A+"
    assert distress <= 25.0
    assert score_to_retail_grade(distress) == "D"
    assert 35.0 <= sparse <= 48.0


def test_classify_samhsa_facility_no_false_opioid_positive() -> None:
    from pzil.collect.nc_public_assistance import classify_samhsa_facility

    # Dilworth Center explicitly states "Does not use MAT for opioid use disorders" + Private Insurance only
    cat, sub = classify_samhsa_facility(
        "Dilworth Center",
        [
            {"f2": "OT", "f3": "Does not use MAT for opioid use disorders"},
            {"f2": "PAY", "f3": "Private health insurance; Cash or self-payment"},
        ],
    )
    assert cat == "outpatient_counseling"
    assert "Private" in sub

    # True federally-certified Methadone / OTP clinic
    cat2, sub2 = classify_samhsa_facility(
        "Charlotte Treatment Center",
        [{"f2": "OT", "f3": "Buprenorphine maintenance; Federally-certified Opioid Treatment Program; Methadone maintenance"}],
    )
    assert cat2 == "opioid_otp_clinic"
    assert "Methadone" in sub2
