"""Plugin contracts for Propzilla (pzil) State Packs and Third-Party Data Connectors.

Mirrors Bud Fox Capital's `bfc/plugins/base.py`:
- `StatePackConnector`: standard contract for adding any U.S. state (parcels, traffic VPD, permits).
- `DataConnector`: standard contract for free or optional paid overlays (Regrid, Attom, RentCast, RESO/MLS).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class StatePackSpec:
    """Declarative metadata loaded from `states/<state_code>/pack.yaml`."""

    state_code: str          # Two-letter postal code, e.g. "NC", "SC", "FL"
    state_fips: str          # Two-digit FIPS, e.g. "37", "45", "12"
    name: str                # Full state name, e.g. "North Carolina"
    status: str              # "reference" | "starter_template" | "community"
    parcel_source_name: str
    parcel_source_url: str
    traffic_source_name: str
    traffic_source_url: str
    default_counties: list[str] = field(default_factory=list)
    county_fips_map: dict[str, str] = field(default_factory=dict)
    notes: str = ""


def load_state_pack_spec(pack_yaml: Path) -> StatePackSpec:
    raw = yaml.safe_load(pack_yaml.read_text(encoding="utf-8")) or {}
    for req in ("state_code", "state_fips", "name", "status", "parcel_source_name", "parcel_source_url"):
        if not raw.get(req):
            raise ValueError(f"{pack_yaml}: missing required field '{req}'")
    return StatePackSpec(
        state_code=str(raw["state_code"]).upper(),
        state_fips=str(raw["state_fips"]).zfill(2),
        name=str(raw["name"]),
        status=str(raw["status"]),
        parcel_source_name=str(raw["parcel_source_name"]),
        parcel_source_url=str(raw["parcel_source_url"]),
        traffic_source_name=str(raw.get("traffic_source_name") or ""),
        traffic_source_url=str(raw.get("traffic_source_url") or ""),
        default_counties=list(raw.get("default_counties") or []),
        county_fips_map={str(k): str(v).zfill(3) for k, v in (raw.get("county_fips_map") or {}).items()},
        notes=str(raw.get("notes") or ""),
    )


def discover_state_packs(states_dir: Path) -> dict[str, StatePackSpec]:
    """Scan `states/*/pack.yaml` and return `{state_code: StatePackSpec}`."""
    packs: dict[str, StatePackSpec] = {}
    if not states_dir.exists():
        return packs
    for yml in sorted(states_dir.glob("*/pack.yaml")):
        spec = load_state_pack_spec(yml)
        packs[spec.state_code] = spec
    return packs


class StatePackConnector(ABC):
    """Base class for contributing a new U.S. State Pack to Propzilla."""

    spec: StatePackSpec

    def resolve_county_fips(self, county_names: list[str] | None = None) -> list[str]:
        targets = county_names or self.spec.default_counties
        resolved: list[str] = []
        lookup = {k.lower(): v for k, v in self.spec.county_fips_map.items()}
        for item in targets:
            s = item.strip()
            if not s:
                continue
            if s.isdigit():
                resolved.append(s.zfill(3))
            elif s.lower() in lookup:
                resolved.append(lookup[s.lower()])
            else:
                raise ValueError(f"Unknown county '{s}' for state {self.spec.state_code}")
        return resolved

    @abstractmethod
    def fetch_parcels(self, *, county_fips: list[str] | None = None, limit: int | None = None) -> dict[str, Any]:
        """Pull parcel polygons & tax assessment records for the requested counties."""

    @abstractmethod
    def fetch_traffic_vpd(self, *, county_fips: list[str] | None = None) -> dict[str, Any]:
        """Pull official State DOT AADT / VPD traffic count stations."""

    def fetch_permits(self, *, county_fips: list[str] | None = None) -> dict[str, Any]:
        """Optional: pull county/municipal building permits & new-build blueprints."""
        return {"status": "skipped", "reason": "No county permit adapter configured for this state pack"}


class DataConnector(ABC):
    """Base class for optional free or paid third-party data plug-ins (Regrid, Attom, RentCast, RESO/MLS)."""

    connector_id: str
    display_name: str
    requires_env_vars: tuple[str, ...] = ()

    def is_configured(self, env: dict[str, str]) -> bool:
        return all(bool(env.get(k, "").strip()) for k in self.requires_env_vars)

    @abstractmethod
    def sync(self, *, state_fips: str, county_fips: list[str] | None = None) -> dict[str, Any]:
        """Fetch records and write verifiable, timestamped rows into Graph 1."""
