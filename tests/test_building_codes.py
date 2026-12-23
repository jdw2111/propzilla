"""Tests for NC Building Codes PDF/HTML section parsers and MCP tool registration."""

from __future__ import annotations

from pzil.collect.building_codes import NC_BUILDING_CODE_SOURCES, parse_ncleg_html_sections
from pzil.mcp.server import TOOL_SCHEMAS


def test_nc_building_code_catalog_prioritizes_nc_primary_sources() -> None:
    assert len(NC_BUILDING_CODE_SOURCES) >= 14
    assert all(s.state_fips == "37" for s in NC_BUILDING_CODE_SOURCES)
    assert all("iccsafe.org" not in s.url for s in NC_BUILDING_CODE_SOURCES)
    families = {s.code_family for s in NC_BUILDING_CODE_SOURCES}
    assert {"residential", "building", "fire", "energy", "mechanical", "plumbing", "statute"} <= families


def test_ncleg_html_statute_splitter() -> None:
    sample_html = """
    <html><body>
    <p>§ 143-138. North Carolina State Building Code.</p>
    <p>(a) Preparation and Adoption. The Building Code Council may prepare and adopt a North Carolina State Building Code.</p>
    <p>§ 143-139. Enforcement of Building Code.</p>
    <p>(a) Procedural Requirements. The Commissioner of Insurance shall have general supervision of the administration and enforcement.</p>
    </body></html>
    """
    secs = parse_ncleg_html_sections(sample_html)
    assert len(secs) == 2
    assert secs[0]["section_ref"] == "G.S. 143-138"
    assert "North Carolina State Building Code" in secs[0]["heading"]
    assert secs[1]["section_ref"] == "G.S. 143-139"


def test_building_code_mcp_tools_registered() -> None:
    names = {t["name"] for t in TOOL_SCHEMAS}
    assert "list_building_codes" in names
    assert "search_building_codes" in names
