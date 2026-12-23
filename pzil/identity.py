"""Canonical parcel identity, normalization, and regional bounding boxes.

Hard invariant (Propzilla Lesson L1):
  `parcel_id` is NEVER globally unique. Every identity key and join MUST include
  `(state_fips, county_fips, parcel_id)` or its deterministic UUIDv5 `canonical_id`.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

# Fixed UUID namespace for pzil canonical parcel identities (deterministic, no mint table)
PZIL_PARCEL_NAMESPACE = uuid.UUID("c3e7e68b-7f0c-4a38-8d95-9e6d8a64f037")
PZIL_TRANSFER_NAMESPACE = uuid.UUID("a81b1f4c-2a41-4719-9f7e-4e921c29b411")

# Regional WGS84 bounding boxes (min_lon, min_lat, max_lon, max_lat) with small buffer
STATE_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "13": (-85.65, 30.30, -80.75, 35.05),  # Georgia
    "37": (-84.35, 33.80, -75.40, 36.60),  # North Carolina
    "45": (-83.40, 32.00, -78.48, 35.25),  # South Carolina
    "47": (-90.35, 34.95, -81.60, 36.70),  # Tennessee
    "51": (-83.70, 36.50, -75.15, 39.50),  # Virginia
}

STATE_ABBR: dict[str, str] = {
    "13": "GA",
    "37": "NC",
    "45": "SC",
    "47": "TN",
    "51": "VA",
}

_STREET_SUFFIX_MAP = {
    "STREET": "ST",
    "AVENUE": "AVE",
    "ROAD": "RD",
    "DRIVE": "DR",
    "LANE": "LN",
    "COURT": "CT",
    "CIRCLE": "CIR",
    "BOULEVARD": "BLVD",
    "PARKWAY": "PKWY",
    "PLACE": "PL",
    "TERRACE": "TER",
    "TRAIL": "TRL",
    "HIGHWAY": "HWY",
    "NORTH": "N",
    "SOUTH": "S",
    "EAST": "E",
    "WEST": "W",
}

_LLC_PAT = re.compile(r"\b(LLC|L\.L\.C|LP|L\.P|LLP|LIMITED PARTNERSHIP)\b", re.IGNORECASE)
_CORP_PAT = re.compile(r"\b(INC|CORP|CORPORATION|CO\.|COMPANY|PROPERTIES|HOLDINGS|VENTURES|PARTNERS|REALTY|INVESTMENTS|CAPITAL)\b", re.IGNORECASE)
_TRUST_PAT = re.compile(r"\b(TRUST|TRUSTEE|REVOCABLE|IRREVOCABLE|ESTATE OF|LIVING TR)\b", re.IGNORECASE)
_GOV_PAT = re.compile(r"\b(CITY OF|COUNTY OF|TOWN OF|STATE OF|UNITED STATES|BOARD OF EDUCATION|HOUSING AUTHORITY|DOT|NCDOT)\b", re.IGNORECASE)
_HOA_PAT = re.compile(r"\b(HOA|HOMEOWNERS|PROPERTY OWNERS|ASSOCIATION|CONDOMINIUM ASSOC)\b", re.IGNORECASE)


@dataclass(frozen=True)
class ParcelKey:
    state_fips: str
    county_fips: str
    parcel_id: str

    def __post_init__(self) -> None:
        st = self.state_fips.strip().zfill(2)
        co = self.county_fips.strip()
        if len(co) == 5 and co.startswith(st):
            co = co[2:]
        co = co.zfill(3)
        pid = self.parcel_id.strip()
        if len(st) != 2 or not st.isdigit():
            raise ValueError(f"Invalid state_fips: {self.state_fips!r}")
        if len(co) != 3 or not co.isdigit():
            raise ValueError(f"Invalid county_fips: {self.county_fips!r}")
        if not pid:
            raise ValueError("parcel_id cannot be empty")
        object.__setattr__(self, "state_fips", st)
        object.__setattr__(self, "county_fips", co)
        object.__setattr__(self, "parcel_id", pid)

    @property
    def canonical_id(self) -> uuid.UUID:
        return canonical_parcel_id(self.state_fips, self.county_fips, self.parcel_id)


def canonical_parcel_id(state_fips: str, county_fips: str, parcel_id: str) -> uuid.UUID:
    """Deterministic UUIDv5 from composite key (state_fips, county_fips, parcel_id)."""
    st = str(state_fips).strip().zfill(2)
    co = str(county_fips).strip()
    if len(co) == 5 and co.startswith(st):
        co = co[2:]
    co = co.zfill(3)
    pid = str(parcel_id).strip().upper()
    if not pid:
        raise ValueError("parcel_id must be non-empty")
    return uuid.uuid5(PZIL_PARCEL_NAMESPACE, f"{st}:{co}:{pid}")


def canonical_transfer_id(state_fips: str, county_fips: str, source_id: str, instrument_key: str) -> uuid.UUID:
    """Deterministic UUIDv5 for a deed transfer event."""
    st = str(state_fips).strip().zfill(2)
    co = str(county_fips).strip().zfill(3)
    return uuid.uuid5(PZIL_TRANSFER_NAMESPACE, f"{st}:{co}:{source_id.strip()}:{instrument_key.strip().upper()}")


def normalize_address(raw: str | None) -> str | None:
    """Normalizes a street address for deterministic matching and trigram search."""
    if not raw:
        return None
    s = re.sub(r"[^A-Za-z0-9\s]", " ", raw.upper())
    tokens = [_STREET_SUFFIX_MAP.get(tok, tok) for tok in s.split()]
    out = " ".join(tokens).strip()
    return out or None


def normalize_zip5(raw: str | None) -> str | None:
    if not raw:
        return None
    digits = re.sub(r"\D", "", str(raw))
    return digits[:5] if len(digits) >= 5 else None


def normalize_owner_name(raw: str | None) -> str | None:
    if not raw:
        return None
    s = re.sub(r"[^A-Za-z0-9\s&]", " ", raw.upper())
    out = " ".join(s.split()).strip()
    return out or None


def classify_owner_type(owner_name: str | None) -> str:
    if not owner_name or not owner_name.strip():
        return "unknown"
    if _GOV_PAT.search(owner_name):
        return "gov"
    if _HOA_PAT.search(owner_name):
        return "hoa"
    if _TRUST_PAT.search(owner_name):
        return "trust"
    if _LLC_PAT.search(owner_name):
        return "llc"
    if _CORP_PAT.search(owner_name):
        return "corp"
    return "individual"


def coords_in_state_bbox(state_fips: str, lon: float | None, lat: float | None) -> bool:
    """Returns True only if (lon, lat) are finite WGS84 coordinates inside the state's bbox."""
    if lon is None or lat is None:
        return False
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        return False
    if abs(lon) < 1e-6 and abs(lat) < 1e-6:
        return False  # Null Island
    bbox = STATE_BBOXES.get(state_fips.zfill(2))
    if not bbox:
        return True
    min_lon, min_lat, max_lon, max_lat = bbox
    return (min_lon <= lon <= max_lon) and (min_lat <= lat <= max_lat)
