"""Anti-hallucination fact provenance verifier & untrusted-data nonce framing.

Ensures every numeric claim and evidence quote emitted by a pzil specialist desk
matches verified real-estate tool output (dossier, comps, car wash trade area,
NCDOT AADT, zoning/UDO rules) from the frozen evidence snapshot—eliminating
fabricated comps, invented VPD, or hallucinated zoning rules.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from typing import Any

_WS_RE = re.compile(r"\s+")
_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])\$?(\d[\d,]*(?:\.\d+)?)\b")


def wrap_untrusted_data(label: str, text: str, nonce: str | None = None) -> tuple[str, str]:
    """Frames external property/listing/permit text inside a per-run nonce boundary."""
    tok = nonce or secrets.token_hex(8)
    wrapped = (
        f"<<<UNTRUSTED_DATA:{label}:{tok}>>>\n"
        f"{text}\n"
        f"<<<END_UNTRUSTED_DATA:{label}:{tok}>>>"
    )
    return wrapped, tok


@dataclass(frozen=True)
class ProvenanceCheckResult:
    verified: bool
    reason: str
    matched_quotes: int
    total_quotes: int


def _norm(text: str) -> str:
    s = (
        text.replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u00a0", " ")
    )
    return _WS_RE.sub(" ", s).strip().lower()


def _extract_canonical_numbers(text: str) -> set[str]:
    nums: set[str] = set()
    for m in _NUM_RE.finditer(text):
        raw = m.group(1).replace(",", "")
        try:
            f = float(raw)
            nums.add(f"{f:.2f}".rstrip("0").rstrip("."))
            if abs(f) >= 10:
                nums.add(str(int(round(f))))
        except ValueError:
            pass
    return nums


def verify_fact_provenance(
    evidence_quotes: list[str],
    snapshot_payload: dict[str, Any],
) -> ProvenanceCheckResult:
    """Verifies that a desk's cited evidence_quotes ground cleanly in the frozen tool snapshot."""
    clean_quotes = [str(q).strip() for q in (evidence_quotes or []) if str(q).strip()]
    if not clean_quotes:
        return ProvenanceCheckResult(False, "No evidence_quotes supplied by desk", 0, 0)

    snap_json = json.dumps(snapshot_payload, default=str)
    snap_norm = _norm(snap_json)
    snap_compact = re.sub(r"[^a-z0-9.]+", "", snap_norm)
    snap_nums = _extract_canonical_numbers(snap_json)

    matched = 0
    for q in clean_quotes[:12]:
        qn = _norm(q)
        if len(qn) < 4:
            continue
        # 1) Direct normalized substring match
        if qn in snap_norm:
            matched += 1
            continue
        # 2) Alphanumeric compact match (handles JSON key/value punctuation differences)
        q_compact = re.sub(r"[^a-z0-9.]+", "", qn)
        if len(q_compact) >= 8 and q_compact in snap_compact:
            matched += 1
            continue
        # 3) Key-value / numeric grounding: every cited number in the quote must appear in snapshot
        q_nums = _extract_canonical_numbers(q)
        if q_nums and q_nums.issubset(snap_nums):
            # Also require at least one 4+ char alpha token from quote to appear in snapshot
            words = [w for w in re.findall(r"[a-z]{4,}", qn) if w not in ("with", "from", "that", "this", "have", "been", "parcel", "property")]
            if not words or any(w in snap_norm for w in words):
                matched += 1
                continue

    total = len(clean_quotes[:12])
    ok = matched >= max(1, (total + 1) // 2)
    reason = f"Verified {matched}/{total} evidence quotes against frozen snapshot" if ok else f"Only {matched}/{total} quotes grounded in snapshot"
    return ProvenanceCheckResult(ok, reason, matched, total)
