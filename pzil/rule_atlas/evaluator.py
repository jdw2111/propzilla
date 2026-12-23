"""Deterministic Rule Atlas Expression Evaluator (Python Decimal + 3-Valued Logic).

Ported cleanly from Propzilla's Rule Atlas contract:
  - Closed JSON expression language: zero eval/exec, zero LLM calls on served path.
  - Exact Decimal arithmetic (never float).
  - Automatic unit normalization (`sq ft` <-> `acres`, `ft`, `percent`).
  - Three-valued logic: missing input -> 'unknown' (never coerced to True/False or 0).
  - Scope guards: split_zoned / unknown district stop evaluation cleanly with reason codes.
  - Every evaluation returns a reproducible canonical SHA-256 receipt pinning bundle digest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from pzil.provenance import jcs_sha256

SQFT_PER_ACRE = Decimal("43560")

# Three-valued truth table helpers: True, False, None (= unknown)
TriBool = bool | None


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    unit: str | None = None


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        return None


def _normalize_unit(unit: str | None) -> str | None:
    if not unit:
        return None
    u = unit.strip().lower()
    if u in ("sq ft", "sqft", "sf", "square feet", "square_feet"):
        return "sq ft"
    if u in ("acre", "acres", "ac"):
        return "acres"
    if u in ("ft", "feet", "foot"):
        return "ft"
    if u in ("%", "pct", "percent"):
        return "percent"
    return u


def _align_quantities(a: Quantity, b: Quantity) -> tuple[Decimal, Decimal, str | None]:
    ua = _normalize_unit(a.unit)
    ub = _normalize_unit(b.unit)
    if ua == ub or ua is None or ub is None:
        return a.value, b.value, ua or ub
    if ua == "acres" and ub == "sq ft":
        return a.value * SQFT_PER_ACRE, b.value, "sq ft"
    if ua == "sq ft" and ub == "acres":
        return a.value, b.value * SQFT_PER_ACRE, "sq ft"
    raise ValueError(f"Incompatible units: {ua!r} vs {ub!r}")


def _extract_input(inputs: dict[str, Any], name: str) -> Any:
    if name not in inputs:
        return None
    val = inputs[name]
    if val is None:
        return None
    if isinstance(val, dict) and "value" in val:
        dec = _to_decimal(val["value"])
        if dec is not None:
            return Quantity(dec, _normalize_unit(val.get("unit")))
        return val["value"]
    return val


def _as_quantity(v: Any) -> Quantity | None:
    if isinstance(v, Quantity):
        return v
    dec = _to_decimal(v)
    if dec is not None:
        return Quantity(dec, None)
    return None


def eval_expr(expr: Any, inputs: dict[str, Any]) -> Any:
    """Evaluates a Rule Atlas JSON expression node using 3-valued Decimal logic."""
    if expr is None:
        return None

    if not isinstance(expr, dict):
        return expr

    # Leaf: input reference
    if "input" in expr and "op" not in expr:
        val = _extract_input(inputs, expr["input"])
        if val is None:
            return None
        if "unit" in expr and expr["unit"] and not isinstance(val, Quantity):
            dec = _to_decimal(val)
            if dec is not None:
                return Quantity(dec, _normalize_unit(expr["unit"]))
        return val

    # Leaf: literal value (possibly with unit)
    if "literal" in expr and "op" not in expr:
        lit = expr["literal"]
        unit = _normalize_unit(expr.get("unit"))
        if unit:
            dec = _to_decimal(lit)
            return Quantity(dec, unit) if dec is not None else lit
        if isinstance(lit, (int, float)):
            return Quantity(_to_decimal(lit), None)  # type: ignore[arg-type]
        if isinstance(lit, str):
            dec = _to_decimal(lit)
            # Only coerce numeric strings when compared numerically; keep string literals intact unless unit present
            return lit
        return lit

    op = expr.get("op")
    if not op:
        return None

    # --- Existence check ---
    if op == "exists":
        if "input" in expr:
            return _extract_input(inputs, expr["input"]) is not None
        arg = expr.get("arg")
        return eval_expr(arg, inputs) is not None

    # --- Logical operators (Kleene 3-valued logic) ---
    if op == "not":
        v = eval_expr(expr.get("arg"), inputs)
        if v is None:
            return None
        return not bool(v)

    if op == "and":
        args = [eval_expr(a, inputs) for a in expr.get("args", [])]
        if any(a is False for a in args):
            return False
        if any(a is None for a in args):
            return None
        return True

    if op == "or":
        args = [eval_expr(a, inputs) for a in expr.get("args", [])]
        if any(a is True for a in args):
            return True
        if any(a is None for a in args):
            return None
        return False

    # --- Membership ---
    if op == "in":
        left = eval_expr(expr.get("left", expr.get("value")), inputs)
        right = expr.get("right", expr.get("values"))
        if isinstance(right, dict):
            right = eval_expr(right, inputs)
        if left is None or right is None:
            return None
        if isinstance(left, Quantity):
            left = left.value
        if isinstance(left, str):
            norm_right = [r.upper() if isinstance(r, str) else r for r in right]
            return left.upper() in norm_right
        return left in right

    # --- Arithmetic (Decimal) ---
    if op in ("add", "sub", "mul", "div"):
        if "args" in expr and expr["args"]:
            vals = [_as_quantity(eval_expr(a, inputs)) for a in expr["args"]]
            if any(v is None for v in vals):
                return None
            acc = vals[0]
            assert acc is not None
            for nxt in vals[1:]:
                assert nxt is not None
                if op == "add":
                    av, bv, u = _align_quantities(acc, nxt)
                    acc = Quantity(av + bv, u)
                elif op == "sub":
                    av, bv, u = _align_quantities(acc, nxt)
                    acc = Quantity(av - bv, u)
                elif op == "mul":
                    acc = Quantity(acc.value * nxt.value, acc.unit or nxt.unit)
                elif op == "div":
                    if nxt.value == 0:
                        return None
                    if _normalize_unit(acc.unit) in ("sq ft", "acres") and _normalize_unit(nxt.unit) in ("sq ft", "acres"):
                        av, bv, _ = _align_quantities(acc, nxt)
                        acc = Quantity(av / bv, None)
                    else:
                        acc = Quantity(acc.value / nxt.value, None if acc.unit == nxt.unit else acc.unit)
            return acc

        lv = _as_quantity(eval_expr(expr.get("left"), inputs))
        rv = _as_quantity(eval_expr(expr.get("right"), inputs))
        if lv is None or rv is None:
            return None
        if op == "add":
            av, bv, u = _align_quantities(lv, rv)
            return Quantity(av + bv, u)
        if op == "sub":
            av, bv, u = _align_quantities(lv, rv)
            return Quantity(av - bv, u)
        if op == "mul":
            return Quantity(lv.value * rv.value, lv.unit or rv.unit)
        if op == "div":
            if rv.value == 0:
                return None
            if _normalize_unit(lv.unit) in ("sq ft", "acres") and _normalize_unit(rv.unit) in ("sq ft", "acres"):
                av, bv, _ = _align_quantities(lv, rv)
                return Quantity(av / bv, None)
            return Quantity(lv.value / rv.value, None if lv.unit == rv.unit else lv.unit)

    # --- Comparisons ---
    if op in ("eq", "ne", "gt", "gte", "lt", "lte"):
        left = eval_expr(expr.get("left"), inputs)
        right = eval_expr(expr.get("right"), inputs)
        if left is None or right is None:
            return None

        # Numeric comparison when either side is a Quantity or both parse as Decimal
        lq = _as_quantity(left)
        rq = _as_quantity(right)
        if lq is not None and rq is not None:
            av, bv, _ = _align_quantities(lq, rq)
            if op == "eq":
                return av == bv
            if op == "ne":
                return av != bv
            if op == "gt":
                return av > bv
            if op == "gte":
                return av >= bv
            if op == "lt":
                return av < bv
            if op == "lte":
                return av <= bv

        # Boolean or string equality
        if isinstance(left, bool) or isinstance(right, bool):
            lb, rb = bool(left), bool(right)
            if op == "eq":
                return lb == rb
            if op == "ne":
                return lb != rb
            return None

        ls = str(left).strip().upper()
        rs = str(right).strip().upper()
        if op == "eq":
            return ls == rs
        if op == "ne":
            return ls != rs
        return None

    raise ValueError(f"Unsupported Rule Atlas operator: {op!r}")


@dataclass
class RuleOutcome:
    rule_id: str
    family: str
    severity: str
    outcome: str  # pass, fail, unknown, not_applicable, manual_review
    review_status: str
    explanation: str
    citations: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class BundleEvaluation:
    jurisdiction_id: str
    project_type: str
    bundle_id: str
    bundle_digest: str
    district: str | None
    verdict: str  # pass, fail, unknown, manual_review, out_of_scope
    scope_reason: str | None
    evaluated_rules: list[RuleOutcome]
    not_evaluated_families: list[str]
    review_disclaimer: str
    receipt_sha256: str
    evaluated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "jurisdiction_id": self.jurisdiction_id,
            "project_type": self.project_type,
            "bundle_id": self.bundle_id,
            "bundle_digest": self.bundle_digest,
            "district": self.district,
            "verdict": self.verdict,
            "scope_reason": self.scope_reason,
            "review_disclaimer": self.review_disclaimer,
            "not_evaluated_families": self.not_evaluated_families,
            "evaluated_rules": [
                {
                    "rule_id": r.rule_id,
                    "family": r.family,
                    "severity": r.severity,
                    "outcome": r.outcome,
                    "review_status": r.review_status,
                    "explanation": r.explanation,
                    "citations": r.citations,
                }
                for r in self.evaluated_rules
            ],
            "receipt_sha256": self.receipt_sha256,
            "evaluated_at": self.evaluated_at,
        }


ALL_RULE_FAMILIES = ["use", "lot", "dimensional", "setback", "coverage", "parking", "frontage", "overlay"]


def evaluate_bundle(
    bundle: dict[str, Any],
    *,
    project_type: str,
    district: str | None,
    inputs: dict[str, Any],
    split_zoned: bool | None = None,
    overlays: list[str] | None = None,
) -> BundleEvaluation:
    """Evaluates a compiled Rule Atlas bundle deterministically against parcel/proposal inputs."""
    jid = str(bundle.get("jurisdiction_id", ""))
    bid = str(bundle.get("bundle_id", ""))
    digest = str(bundle.get("digest") or jcs_sha256(bundle))
    now_iso = datetime.now(timezone.utc).isoformat()

    # Scope guards (Propzilla Rule Atlas contract)
    if split_zoned is True:
        payload = {"bundle_digest": digest, "district": district, "inputs": inputs, "scope_reason": "SPLIT_ZONING"}
        return BundleEvaluation(
            jurisdiction_id=jid,
            project_type=project_type,
            bundle_id=bid,
            bundle_digest=digest,
            district=district,
            verdict="out_of_scope",
            scope_reason="SPLIT_ZONING",
            evaluated_rules=[],
            not_evaluated_families=list(ALL_RULE_FAMILIES),
            review_disclaimer="Stopped by scope guard: parcel is split across zoning districts.",
            receipt_sha256=jcs_sha256(payload),
            evaluated_at=now_iso,
        )

    if not district or not district.strip():
        payload = {"bundle_digest": digest, "district": None, "inputs": inputs, "scope_reason": "DISTRICT_UNCERTAIN"}
        return BundleEvaluation(
            jurisdiction_id=jid,
            project_type=project_type,
            bundle_id=bid,
            bundle_digest=digest,
            district=None,
            verdict="out_of_scope",
            scope_reason="DISTRICT_UNCERTAIN",
            evaluated_rules=[],
            not_evaluated_families=list(ALL_RULE_FAMILIES),
            review_disclaimer="Stopped by scope guard: zoning district is missing or uncertain.",
            receipt_sha256=jcs_sha256(payload),
            evaluated_at=now_iso,
        )

    dist_norm = district.strip().upper()
    overlay_set = {o.strip().upper() for o in (overlays or []) if o and o.strip()}
    outcomes: list[RuleOutcome] = []
    seen_families: set[str] = set()
    any_unverified = False

    for rule in bundle.get("rules", []):
        app = rule.get("applicability") or {}
        ptypes = app.get("project_types") or []
        if ptypes and project_type not in ptypes:
            continue

        dists = [str(d).upper() for d in (app.get("districts") or [])]
        if dists and dist_norm not in dists:
            continue

        req_overlays = app.get("overlays")
        if req_overlays:
            req_set = {str(o).upper() for o in req_overlays}
            if not (req_set & overlay_set):
                continue

        family = str(rule.get("family", "dimensional"))
        seen_families.add(family)
        severity = str(rule.get("severity", "mandatory"))
        review_status = str(rule.get("review_status", "unreviewed"))
        if review_status != "human_verified":
            any_unverified = True

        expr = rule.get("expression")
        res = eval_expr(expr, inputs) if expr is not None else None
        if res is True:
            outcome = "pass"
        elif res is False:
            outcome = "fail"
        else:
            outcome = "unknown"

        tpl = str(rule.get("explanation_template") or rule.get("title") or rule.get("rule_id", ""))
        safe_fmt = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in inputs.items()}
        try:
            explanation = tpl.format_map(_DefaultMissingDict(safe_fmt))
        except Exception:
            explanation = tpl

        outcomes.append(
            RuleOutcome(
                rule_id=str(rule.get("rule_id", "unknown")),
                family=family,
                severity=severity,
                outcome=outcome,
                review_status=review_status,
                explanation=explanation,
                citations=list(rule.get("citations") or []),
            )
        )

    # Aggregate verdict (3-valued: any mandatory fail -> fail; else any unknown -> unknown; else pass)
    if not outcomes:
        verdict = "out_of_scope"
        scope_reason = "NO_APPLICABLE_RULES"
    elif any(o.outcome == "fail" and o.severity == "mandatory" for o in outcomes):
        verdict = "fail"
        scope_reason = None
    elif any(o.outcome == "unknown" for o in outcomes):
        verdict = "unknown"
        scope_reason = None
    else:
        verdict = "pass"
        scope_reason = None

    not_eval = [f for f in ALL_RULE_FAMILIES if f not in seen_families]
    disclaimer = (
        "AI-reviewed / unverified rules present: verify citations against current municipal ordinance before committing capital."
        if any_unverified
        else "All evaluated mandatory rules are human-verified."
    )

    receipt_obj = {
        "bundle_digest": digest,
        "jurisdiction_id": jid,
        "project_type": project_type,
        "district": dist_norm,
        "inputs": inputs,
        "verdict": verdict,
        "outcomes": [(o.rule_id, o.outcome) for o in outcomes],
    }
    return BundleEvaluation(
        jurisdiction_id=jid,
        project_type=project_type,
        bundle_id=bid,
        bundle_digest=digest,
        district=dist_norm,
        verdict=verdict,
        scope_reason=scope_reason,
        evaluated_rules=outcomes,
        not_evaluated_families=not_eval,
        review_disclaimer=disclaimer,
        receipt_sha256=jcs_sha256(receipt_obj),
        evaluated_at=now_iso,
    )


class _DefaultMissingDict(dict[str, Any]):
    def __missing__(self, key: str) -> str:
        return f"<missing:{key}>"
