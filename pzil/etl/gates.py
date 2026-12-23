"""Refusing in-pipeline quality gates (Propzilla Lessons L1, L2, L6, L12, L13, L14, L15).

Every gate ships with an explicit pass/fail verdict and refuses bad builds BEFORE
Postgres serving is ever touched.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pzil.identity import coords_in_state_bbox


@dataclass
class GateResult:
    name: str
    passed: bool
    severity: str  # 'refuse' | 'warn'
    detail: str
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass
class GateReport:
    state_fips: str
    row_count: int
    results: list[GateResult]

    @property
    def passed(self) -> bool:
        return all(r.passed or r.severity != "refuse" for r in self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state_fips": self.state_fips,
            "row_count": self.row_count,
            "passed": self.passed,
            "results": [
                {
                    "name": r.name,
                    "passed": r.passed,
                    "severity": r.severity,
                    "detail": r.detail,
                    "metrics": r.metrics,
                }
                for r in self.results
            ],
        }


def run_parcel_gates(
    rows: list[dict[str, Any]],
    *,
    state_fips: str,
    prior_row_count: int | None = None,
    min_retain_ratio: float = 0.85,
    max_inflation_ratio: float = 1.25,
    max_out_of_bbox_pct: float = 0.01,
    sentinel_share_threshold: float = 0.25,
    sentinel_min_county_rows: int = 50,
) -> GateReport:
    """Runs all refusing parcel build gates over a batch/state of mapped parcel rows."""
    results: list[GateResult] = []
    n = len(rows)

    # Gate 1: Non-empty build
    results.append(
        GateResult(
            name="non_empty",
            passed=n > 0,
            severity="refuse",
            detail=f"Row count = {n}",
            metrics={"row_count": n},
        )
    )
    if n == 0:
        return GateReport(state_fips=state_fips, row_count=0, results=results)

    # Gate 2: Composite key (state_fips, county_fips, parcel_id) uniqueness (Lesson L1)
    keys = [(r["state_fips"], r["county_fips"], r["parcel_id"]) for r in rows]
    uniq = len(set(keys))
    dups = n - uniq
    results.append(
        GateResult(
            name="composite_key_unique",
            passed=(dups == 0),
            severity="refuse",
            detail=f"Unique composite keys: {uniq}/{n} (duplicates={dups})",
            metrics={"unique_keys": uniq, "duplicates": dups},
        )
    )

    # Gate 3: State-FIPS match (no wrong-state rows, Lesson L6)
    wrong_state = sum(1 for r in rows if str(r.get("state_fips")) != state_fips.zfill(2))
    results.append(
        GateResult(
            name="state_fips_pure",
            passed=(wrong_state == 0),
            severity="refuse",
            detail=f"Wrong-state rows: {wrong_state}",
            metrics={"wrong_state_rows": wrong_state},
        )
    )

    # Gate 4: EPSG:4326 spatial bbox containment (Lesson L12)
    with_coords = [r for r in rows if r.get("longitude") is not None and r.get("latitude") is not None]
    out_of_bbox = sum(
        1 for r in with_coords if not coords_in_state_bbox(state_fips, r.get("longitude"), r.get("latitude"))
    )
    oob_pct = (out_of_bbox / len(with_coords)) if with_coords else 0.0
    results.append(
        GateResult(
            name="coords_in_state_bbox",
            passed=(oob_pct <= max_out_of_bbox_pct),
            severity="refuse",
            detail=f"Out-of-bbox coords: {out_of_bbox}/{len(with_coords)} ({oob_pct:.4%})",
            metrics={"with_coords": len(with_coords), "out_of_bbox": out_of_bbox, "out_of_bbox_pct": round(oob_pct, 6)},
        )
    )

    # Gate 5: Retain ratio floor & inflation ceiling against prior served build (Lessons L13 & L14)
    if prior_row_count is not None and prior_row_count > 0:
        ratio = n / prior_row_count
        ok = min_retain_ratio <= ratio <= max_inflation_ratio
        results.append(
            GateResult(
                name="retain_and_inflation_bounds",
                passed=ok,
                severity="refuse",
                detail=f"Row ratio vs prior ({prior_row_count}): {ratio:.4f} (allowed {min_retain_ratio}..{max_inflation_ratio})",
                metrics={"prior_count": prior_row_count, "current_count": n, "ratio": round(ratio, 4)},
            )
        )

    # Gate 6: Sentinel value top-frequency check per county (Lesson L2: catches 43560 sqft / 1.0000 acre spikes)
    by_county: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_county.setdefault(str(r["county_fips"]), []).append(r)

    sentinel_flags: list[dict[str, Any]] = []
    for co, crows in by_county.items():
        if len(crows) < sentinel_min_county_rows:
            continue
        for field_name in ("lot_sqft", "last_sale_date"):
            vals = [str(r[field_name]) for r in crows if r.get(field_name) is not None]
            if len(vals) < sentinel_min_county_rows:
                continue
            top_val, top_cnt = Counter(vals).most_common(1)[0]
            share = top_cnt / len(vals)
            if share >= sentinel_share_threshold:
                sentinel_flags.append(
                    {"county_fips": co, "field": field_name, "top_value": top_val, "share": round(share, 4), "count": top_cnt}
                )
    results.append(
        GateResult(
            name="sentinel_value_frequency",
            passed=(len(sentinel_flags) == 0),
            severity="refuse",
            detail=f"Sentinel spikes flagged: {len(sentinel_flags)}",
            metrics={"flags": sentinel_flags},
        )
    )

    return GateReport(state_fips=state_fips, row_count=n, results=results)
