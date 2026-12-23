"""Example Optional Paid Data Connector (RentCast / RESO MLS / Regrid / Attom).

Propzilla works 100% free out of the box using public county GIS + federal APIs.
Subclass `DataConnector` to plug in your own API keys for active MLS listings,
rent AVMs, or nationwide parcel coverage — degrading gracefully when keys are absent.
"""

from __future__ import annotations

import os
from typing import Any

from pzil.plugins.base import DataConnector


class RentCastListingsConnector(DataConnector):
    connector_id = "rentcast_listings"
    display_name = "RentCast Active Sale & Rental Listings (Optional Paid Plug-In)"
    requires_env_vars = ("RENTCAST_API_KEY",)

    def sync(self, *, state_fips: str, county_fips: list[str] | None = None) -> dict[str, Any]:
        if not self.is_configured(dict(os.environ)):
            return {
                "connector": self.connector_id,
                "status": "skipped",
                "reason": "Set RENTCAST_API_KEY in .env to enable RentCast active sale/rental sync",
            }
        return {
            "connector": self.connector_id,
            "status": "ready",
            "state_fips": state_fips,
            "county_fips": county_fips or [],
        }
