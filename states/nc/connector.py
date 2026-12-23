"""North Carolina Reference State Pack — wraps Propzilla's NC OneMap + NCDOT collectors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pzil.plugins.base import StatePackConnector, load_state_pack_spec


class NorthCarolinaStatePack(StatePackConnector):
    spec = load_state_pack_spec(Path(__file__).with_name("pack.yaml"))

    def fetch_parcels(self, *, county_fips: list[str] | None = None, limit: int | None = None) -> dict[str, Any]:
        counties = self.resolve_county_fips(county_fips)
        return {
            "state_code": self.spec.state_code,
            "state_fips": self.spec.state_fips,
            "county_fips": counties,
            "source": self.spec.parcel_source_url,
            "collector": "pzil.collect.nconemap",
            "limit": limit,
        }

    def fetch_traffic_vpd(self, *, county_fips: list[str] | None = None) -> dict[str, Any]:
        counties = self.resolve_county_fips(county_fips)
        return {
            "state_code": self.spec.state_code,
            "state_fips": self.spec.state_fips,
            "county_fips": counties,
            "source": self.spec.traffic_source_url,
            "collector": "pzil.collect.nc_enrichment_wave1",
        }
