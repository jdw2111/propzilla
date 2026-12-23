"""Tests for Rule Atlas Python Decimal 3-valued evaluator against REAL Charlotte & Raleigh bundles,
plus Charlotte K1 teardown screen and NC SBE voter TSV parser.
"""

from __future__ import annotations

import io
from decimal import Decimal
from pathlib import Path

from pzil.collect.identity_sources import parse_ncsbe_voter_tsv
from pzil.rule_atlas.evaluator import eval_expr, evaluate_bundle
from pzil.rule_atlas.k1_screen import K1UnderwriteInputs, run_k1_teardown_screen
from pzil.rule_atlas.loader import load_local_bundles

SEEDS_DIR = Path(__file__).resolve().parent.parent / "seeds"


def test_rule_atlas_3_valued_logic_and_unit_conversion() -> None:
    # 0.25 acres == 10,890 sq ft >= 10,000 sq ft -> True
    expr = {
        "op": "gte",
        "left": {"input": "lot_area"},
        "right": {"literal": "10000", "unit": "sq ft"},
    }
    assert eval_expr(expr, {"lot_area": {"value": "0.25", "unit": "acres"}}) is True
    assert eval_expr(expr, {"lot_area": {"value": "0.20", "unit": "acres"}}) is False
    # Missing input -> None (unknown), NEVER False
    assert eval_expr(expr, {}) is None

    # Kleene 3-valued AND / OR
    assert eval_expr({"op": "and", "args": [True, None]}, {}) is None
    assert eval_expr({"op": "and", "args": [False, None]}, {}) is False
    assert eval_expr({"op": "or", "args": [True, None]}, {}) is True


def test_real_charlotte_and_raleigh_seed_bundles_evaluate_cleanly() -> None:
    bundles = load_local_bundles(SEEDS_DIR)
    assert len(bundles) == 11  # 5 Charlotte + 1 Raleigh + 5 staged Greenville SC

    clt_sf = next(
        b["bundle"]
        for b in bundles
        if b["meta"]["jurisdiction_id"] == "nc-37119-charlotte"
        and b["meta"]["project_type"] == "single_family_new_detached"
    )
    # Scope guard: split_zoned=True stops cleanly with SPLIT_ZONING
    ev_split = evaluate_bundle(
        clt_sf,
        project_type="single_family_new_detached",
        district="N1-A",
        inputs={"lot_area": {"value": "12000", "unit": "sq ft"}},
        split_zoned=True,
    )
    assert ev_split.verdict == "out_of_scope"
    assert ev_split.scope_reason == "SPLIT_ZONING"

    # Normal evaluation in N1-A: runs deterministically with non-empty rules, citations, and JCS receipt
    ev_ok = evaluate_bundle(
        clt_sf,
        project_type="single_family_new_detached",
        district="N1-A",
        inputs={
            "lot_area": {"value": "12000", "unit": "sq ft"},
            "net_lot_area": {"value": "11500", "unit": "sq ft"},
            "footprint_area": {"value": "3000", "unit": "sq ft"},
            "building_height": {"value": "34", "unit": "ft"},
        },
    )
    assert len(ev_ok.evaluated_rules) > 0
    assert ev_ok.verdict in ("pass", "fail", "unknown")
    assert len(ev_ok.receipt_sha256) == 64

    # Raleigh duplex bundle also evaluates cleanly
    ral_dup = next(
        b["bundle"]
        for b in bundles
        if b["meta"]["jurisdiction_id"] == "nc-37183-raleigh"
        and b["meta"]["project_type"] == "duplex_new_detached"
    )
    ev_ral = evaluate_bundle(
        ral_dup,
        project_type="duplex_new_detached",
        district="R-4",
        inputs={"lot_area": {"value": "10000", "unit": "sq ft"}},
    )
    assert ev_ral.jurisdiction_id == "nc-37183-raleigh"
    assert len(ev_ral.receipt_sha256) == 64


def test_k1_teardown_screen_deterministic_decimal() -> None:
    good = run_k1_teardown_screen(
        K1UnderwriteInputs(
            lot_sqft=Decimal("10000"),
            asking_or_basis_usd=Decimal("325000"),
            est_arv_usd=Decimal("1600000"),
            target_new_sqft=Decimal("3400"),
            zoning_code="N1-A",
        )
    )
    assert good["verdict"] == "pursue_diligence"
    assert Decimal(good["calculations"]["T07_rlv_spread_usd"]) > 0

    flood_blocked = run_k1_teardown_screen(
        K1UnderwriteInputs(
            lot_sqft=Decimal("10000"),
            asking_or_basis_usd=Decimal("325000"),
            est_arv_usd=Decimal("1600000"),
            target_new_sqft=Decimal("3400"),
            fema_sfha=True,
        )
    )
    assert flood_blocked["verdict"] == "pass"
    assert "FEMA_SFHA_FLOODWAY_RISK" in flood_blocked["flags"]

    missing = run_k1_teardown_screen(K1UnderwriteInputs(lot_sqft=None, asking_or_basis_usd=None, est_arv_usd=None, target_new_sqft=None))
    assert missing["verdict"] == "insufficient_data"


def test_ncsbe_voter_tsv_parser() -> None:
    sample = (
        "ncid\tcounty_desc\tfirst_name\tmiddle_name\tlast_name\tres_street_address\tres_city_desc\tstate_cd\tzip_code\tmail_addr1\tvoter_status_desc\tregistr_dt\tbirth_year\n"
        "NC12345\tMECKLENBURG\tJANE\tA\tDOE\t1234 East Trade Street\tCHARLOTTE\tNC\t28204-1111\t\tACTIVE\t05/14/2020\t1985\n"
    )
    rows = list(parse_ncsbe_voter_tsv(io.StringIO(sample)))
    assert len(rows) == 1
    assert rows[0]["ncid"] == "NC12345"
    assert rows[0]["res_addr_norm"] == "1234 E TRADE ST"
    assert rows[0]["res_zip5"] == "28204"
    assert rows[0]["birth_year"] == 1985
