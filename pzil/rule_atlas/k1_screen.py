"""Deterministic Charlotte K1 Teardown Underwriting Screen (`underwrite@1`).

Pure Decimal calculation engine (zero LLM calls):
  - Evaluates teardown residual land value (RLV) and spread vs basis/asking price.
  - Emits explicit formula ids (T01-T11), verdicts (`pursue_diligence`, `pass`, `insufficient_data`),
    and canonical JCS receipt hash.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pzil.provenance import jcs_sha256

DEFINITION_ID = "teardown.rlv@1"


@dataclass(frozen=True)
class K1UnderwriteInputs:
    lot_sqft: Decimal | None
    asking_or_basis_usd: Decimal | None
    est_arv_usd: Decimal | None
    target_new_sqft: Decimal | None
    build_cost_per_sqft: Decimal = Decimal("225")
    demo_and_site_usd: Decimal = Decimal("35000")
    soft_cost_pct: Decimal = Decimal("0.08")
    sell_cost_pct: Decimal = Decimal("0.07")
    min_profit_margin_pct: Decimal = Decimal("0.18")
    fema_sfha: bool | None = None
    split_zoned: bool | None = None
    zoning_code: str | None = None


def run_k1_teardown_screen(inp: K1UnderwriteInputs) -> dict[str, Any]:
    """Runs deterministic Charlotte teardown residual land value screen (`teardown.rlv@1`)."""
    missing: list[str] = []
    if inp.lot_sqft is None or inp.lot_sqft <= 0:
        missing.append("lot_sqft")
    if inp.asking_or_basis_usd is None or inp.asking_or_basis_usd <= 0:
        missing.append("asking_or_basis_usd")
    if inp.est_arv_usd is None or inp.est_arv_usd <= 0:
        missing.append("est_arv_usd")
    if inp.target_new_sqft is None or inp.target_new_sqft <= 0:
        missing.append("target_new_sqft")

    flags: list[str] = []
    if inp.fema_sfha is True:
        flags.append("FEMA_SFHA_FLOODWAY_RISK")
    if inp.split_zoned is True:
        flags.append("SPLIT_ZONING_REVIEW_REQUIRED")

    if missing:
        out = {
            "definition_id": DEFINITION_ID,
            "verdict": "insufficient_data",
            "missing_inputs": missing,
            "flags": flags,
            "calculations": {},
        }
        out["receipt_sha256"] = jcs_sha256(out)
        return out

    assert inp.lot_sqft and inp.asking_or_basis_usd and inp.est_arv_usd and inp.target_new_sqft
    hard_cost = (inp.target_new_sqft * inp.build_cost_per_sqft).quantize(Decimal("0.01"))
    soft_cost = (hard_cost * inp.soft_cost_pct).quantize(Decimal("0.01"))
    sell_cost = (inp.est_arv_usd * inp.sell_cost_pct).quantize(Decimal("0.01"))
    target_profit = (inp.est_arv_usd * inp.min_profit_margin_pct).quantize(Decimal("0.01"))

    # T05: Residual Land Value = ARV - Hard - Demo/Site - Soft - Sell - Target Profit
    rlv = (inp.est_arv_usd - hard_cost - inp.demo_and_site_usd - soft_cost - sell_cost - target_profit).quantize(
        Decimal("0.01")
    )
    spread = (rlv - inp.asking_or_basis_usd).quantize(Decimal("0.01"))
    total_all_in = (inp.asking_or_basis_usd + hard_cost + inp.demo_and_site_usd + soft_cost + sell_cost).quantize(
        Decimal("0.01")
    )
    projected_profit = (inp.est_arv_usd - total_all_in).quantize(Decimal("0.01"))
    projected_margin = (projected_profit / inp.est_arv_usd).quantize(Decimal("0.0001"))
    land_to_arv = (inp.asking_or_basis_usd / inp.est_arv_usd).quantize(Decimal("0.0001"))
    price_per_lot_sqft = (inp.asking_or_basis_usd / inp.lot_sqft).quantize(Decimal("0.01"))

    if spread >= 0 and inp.fema_sfha is not True:
        verdict = "pursue_diligence"
    else:
        verdict = "pass"

    out = {
        "definition_id": DEFINITION_ID,
        "verdict": verdict,
        "zoning_code": inp.zoning_code,
        "flags": flags,
        "calculations": {
            "T01_est_arv_usd": str(inp.est_arv_usd),
            "T02_hard_cost_usd": str(hard_cost),
            "T03_soft_cost_usd": str(soft_cost),
            "T04_sell_cost_usd": str(sell_cost),
            "T05_residual_land_value_usd": str(rlv),
            "T06_basis_usd": str(inp.asking_or_basis_usd),
            "T07_rlv_spread_usd": str(spread),
            "T08_projected_profit_usd": str(projected_profit),
            "T09_projected_margin_pct": str(projected_margin),
            "T10_land_to_arv_ratio": str(land_to_arv),
            "T11_price_per_lot_sqft_usd": str(price_per_lot_sqft),
        },
    }
    out["receipt_sha256"] = jcs_sha256(out)
    return out
