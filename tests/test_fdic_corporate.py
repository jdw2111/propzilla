"""Unit tests for FDIC branch deposit CAGR & corporate/PE shell-LLC pattern matching."""

from __future__ import annotations

import re

from pzil.collect.fdic_branches import _cagr_3y
from pzil.identity_graph.corporate_buyers import CORPORATE_PARENTS


def test_fdic_cagr_3y() -> None:
    assert _cagr_3y(1331_000, 1000_000) == 10.0
    assert _cagr_3y(1000_000, None) is None
    assert _cagr_3y(0, 1000_000) is None


def test_corporate_parent_shell_patterns() -> None:
    by_code = {s.parent_code: re.compile(s.regex_pattern, re.I) for s in CORPORATE_PARENTS}
    assert by_code["invitation_homes"].search("IH6 PROPERTY NORTH CAROLINA LP")
    assert by_code["firstkey_homes"].search("FKH SFR PROPCO A LP")
    assert by_code["amh"].search("AMH 2015-2 BORROWER LLC")
    assert by_code["progress_residential"].search("PROGRESS RESIDENTIAL BORROWER 11 LLC")
    assert by_code["dr_horton"].search("D.R. HORTON, INC.")
    assert by_code["lennar"].search("OHC LENNAR POOL II LLC")
    assert by_code["public_storage"].search("NSA OP LP")
    assert by_code["extra_space"].search("LIFE STORAGE LP")
    assert by_code["wawa"].search("WAWA INC")
    assert not by_code["amh"].search("GRAHAM HOUSEHOLD TRUST")
