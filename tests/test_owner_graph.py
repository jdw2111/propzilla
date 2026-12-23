"""Unit tests for the NC Owner Identity & Knowledge Graph module."""

from pzil.identity_graph.owner_graph import (
    canonical_owner_key,
    canonical_person_key,
    normalize_street_key,
)
from pzil.mcp.server import TOOL_SCHEMAS


def test_canonical_owner_key_unifies_dr_horton() -> None:
    assert canonical_owner_key("D.R. HORTON, INC.") == "DRHORTON"
    assert canonical_owner_key("DR HORTON INC") == "DRHORTON"
    assert canonical_owner_key("D R HORTON, L.L.C.") == "DRHORTON"
    assert canonical_owner_key("5400 JEFF GORDON LLC") == "5400JEFFGORDON"


def test_canonical_person_key_handles_last_first_and_suffixes() -> None:
    assert canonical_person_key("SMITH, JOHN A JR") == "JOHN_SMITH"
    assert canonical_person_key("John Smith") == "JOHN_SMITH"
    assert canonical_person_key("DOE, JANE MARIE") == "JANE_DOE"
    assert canonical_person_key("SINGLE") is None


def test_normalize_street_key() -> None:
    assert normalize_street_key("  5400 Jeff Gordon Dr., ") == "5400 JEFF GORDON DR"
    assert normalize_street_key("123") is None


def test_mcp_includes_owner_network_tool() -> None:
    names = {t["name"] for t in TOOL_SCHEMAS}
    assert "get_owner_network" in names
    assert "analyze_carwash_market" in names
    assert len(TOOL_SCHEMAS) >= 22
