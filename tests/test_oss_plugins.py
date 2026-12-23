"""Contract tests for Propzilla OSS State Packs, YAML strategies, and Data Connectors."""

from __future__ import annotations

from pathlib import Path
import yaml

from pzil.plugins import DataConnector, StatePackConnector, discover_state_packs
from states.nc.connector import NorthCarolinaStatePack
from states.sc.connector import SouthCarolinaStatePack
from connectors.example_listings import RentCastListingsConnector


def test_state_packs_discover_and_resolve_counties() -> None:
    packs = discover_state_packs(Path("states"))
    assert "NC" in packs and "SC" in packs
    assert packs["NC"].state_fips == "37"
    assert packs["SC"].state_fips == "45"

    nc = NorthCarolinaStatePack()
    assert isinstance(nc, StatePackConnector)
    assert nc.resolve_county_fips(["Mecklenburg", "Cabarrus"]) == ["119", "025"]

    sc = SouthCarolinaStatePack()
    assert isinstance(sc, StatePackConnector)
    assert sc.resolve_county_fips(["York", "Greenville"]) == ["091", "045"]


def test_yaml_strategies_are_valid() -> None:
    files = sorted(Path("strategies").glob("*.yaml"))
    assert len(files) >= 6
    for f in files:
        spec = yaml.safe_load(f.read_text(encoding="utf-8"))
        for req in ("code", "name", "asset_class", "criteria", "desks_enabled"):
            assert spec.get(req), f"{f.name} missing required key '{req}'"


def test_optional_paid_connector_degrades_gracefully() -> None:
    conn = RentCastListingsConnector()
    assert isinstance(conn, DataConnector)
    assert conn.is_configured({}) is False
    assert conn.is_configured({"RENTCAST_API_KEY": "demo"}) is True


def test_no_private_voter_or_scraper_modules_in_oss() -> None:
    assert not Path("pzil/collect/nc_politics_overlays.py").exists()
    assert not Path("pzil/collect/nc_fec_occupations.py").exists()
    assert not Path("pzil/collect/free_listings.py").exists()
