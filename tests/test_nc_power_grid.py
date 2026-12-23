"""Unit tests for Schema 36 — NC Power, Grid & Electrification Intelligence."""

from __future__ import annotations

import io
import zipfile

from pzil.collect.nc_power_grid import _clean_str, _col_letters_to_idx, _to_float, _to_int, iter_xlsx_rows


def _make_minimal_xlsx(sheet_name: str, rows_xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Plant State</t></si>"
            "<si><t>NC</t></si>"
            "<si><t>Montgomery Solar</t></si>"
            "</sst>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{rows_xml}</sheetData></worksheet>",
        )
    return buf.getvalue()


def test_col_letters_to_idx() -> None:
    assert _col_letters_to_idx("A1") == 0
    assert _col_letters_to_idx("G4") == 6
    assert _col_letters_to_idx("Z10") == 25
    assert _col_letters_to_idx("AA1") == 26
    assert _col_letters_to_idx("AJ5") == 35


def test_iter_xlsx_rows_preserves_sparse_columns() -> None:
    xlsx = _make_minimal_xlsx(
        "Planned",
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="D1" t="s"><v>2</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="D2"><v>75.5</v></c></row>',
    )
    rows = list(iter_xlsx_rows(xlsx, sheet_name="Planned"))
    assert len(rows) == 2
    assert rows[0] == ["Plant State", None, None, "Montgomery Solar"]
    assert rows[1] == ["NC", None, None, "75.5"]


def test_numeric_and_string_normalizers() -> None:
    assert _to_float("-999999") is None
    assert _to_float("230.0") == 230.0
    assert _to_float(".") is None
    assert _to_int("12,450") == 12450
    assert _clean_str("NOT AVAILABLE") is None
    assert _clean_str("  Duke Energy Carolinas  ") == "Duke Energy Carolinas"
