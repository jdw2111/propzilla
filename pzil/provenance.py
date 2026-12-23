"""Provenance, RFC 8785-style canonical JSON hashing, withholding, and transfer price rules.

Implements Propzilla v2.1 contracts:
  - Withhold-not-drop: never silently corrupt or delete a record; keep `<field>_raw` + `basis`.
  - Multi-parcel transfers (P2.7): never copy bundle consideration onto individual member parcels.
  - Canonical JSON SHA-256 hashing for reproducible Rule Atlas / K1 receipts.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID


def _canonical_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return format(obj.normalize(), "f") if obj == obj.to_integral() else str(obj.normalize())
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not canonical-JSON serializable")


def jcs_dumps(obj: Any) -> str:
    """Deterministic canonical JSON serialization (sorted keys, compact separators, UTF-8)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_canonical_default)


def jcs_sha256(obj: Any) -> str:
    """SHA-256 hex digest of canonical JSON."""
    return hashlib.sha256(jcs_dumps(obj).encode("utf-8")).hexdigest()


@dataclass
class WithholdTracker:
    """Collects withheld fields for a single parcel without dropping the parcel."""

    entries: dict[str, dict[str, Any]] = field(default_factory=dict)

    def withhold(self, field_name: str, raw_value: Any, basis: str) -> None:
        if raw_value is None:
            return
        self.entries[field_name] = {"raw": raw_value, "basis": basis}

    def to_dict(self) -> dict[str, dict[str, Any]]:
        return dict(self.entries)


def resolve_parcel_sale_price(
    *,
    total_consideration: Decimal | float | int | None,
    parcel_count: int,
    allocated_price: Decimal | float | int | None = None,
) -> tuple[Decimal | None, str, Decimal | None, int]:
    """Resolves a parcel's served sale price from a transfer without ever leaking bundle prices.

    Returns:
      (parcel_sale_price, price_basis, transfer_total_price, parcel_count)
    """
    pcount = max(1, int(parcel_count or 1))
    total = Decimal(str(total_consideration)) if total_consideration is not None else None
    alloc = Decimal(str(allocated_price)) if allocated_price is not None else None

    if pcount > 1:
        if alloc is not None and alloc > 0:
            return (alloc, "publisher_allocated", total, pcount)
        return (None, "multi_parcel_unallocated", total, pcount)

    if total is None:
        return (None, "missing", None, 1)
    if total <= 0:
        return (None, "non_positive_consideration", total, 1)
    return (total, "single_parcel", total, 1)
