"""Official North Carolina Building Codes & Statutory Collector (NC OSFM + ncleg.gov).

Primary public authorities ONLY (Propzilla Lesson L51: never scrape ICC/Municode):
  1. NC Office of State Fire Marshal (ncosfm.gov) — official PDFs for all 9 NC State Building
     Code volumes' cumulative amendments + 2024 NC State Building Code RRC adoption package.
  2. NC General Assembly (ncleg.gov) — official HTML for G.S. Chapter 143 Article 9 (Building
     Code Council & State Building Code) and Chapter 160D Articles 7 & 11 (Zoning Preemption &
     Building Code Enforcement / Permits).
"""

from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from pzil.collect.http import PoliteHttpClient
from pzil.db import Database


@dataclass(frozen=True)
class CodeSourceSpec:
    doc_id: str
    state_fips: str
    code_family: str
    edition: str
    title: str
    authority: str
    url: str
    kind: str  # 'pdf' | 'ncleg_html'


NC_BUILDING_CODE_SOURCES: list[CodeSourceSpec] = [
    # --- Official NC OSFM Cumulative Amendments (2018 NC State Building Codes) ---
    CodeSourceSpec(
        doc_id="nc_osfm_2018_residential",
        state_fips="37",
        code_family="residential",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Residential Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314residential-code-0/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_building",
        state_fips="37",
        code_family="building",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Building Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314building-code-0/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_administrative",
        state_fips="37",
        code_family="administrative",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Administrative Code & Policies — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314administrative-code-0/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_existing_building",
        state_fips="37",
        code_family="existing_building",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Existing Building Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314existingbuilding-code/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_energy",
        state_fips="37",
        code_family="energy",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Energy Conservation Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314energy-conservation-code/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_fire",
        state_fips="37",
        code_family="fire",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Fire Prevention Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314fire-code-0/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_fuel_gas",
        state_fips="37",
        code_family="fuel_gas",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Fuel Gas Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314fuel-gas-code-1/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_mechanical",
        state_fips="37",
        code_family="mechanical",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Mechanical Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314mechanical-code-0/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2018_plumbing",
        state_fips="37",
        code_family="plumbing",
        edition="2018 NC State Building Code (Approved Amendments)",
        title="2018 North Carolina Plumbing Code — Approved Amendments",
        authority="NC OSFM / Building Code Council",
        url="https://www.ncosfm.gov/2017-2023-approved-amendments-230314plumbing-code-0/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2020_electrical_compact",
        state_fips="37",
        code_family="electrical",
        edition="2020 NC State Electrical Code (NEC Amendments)",
        title="2020 North Carolina State Electrical Code — Approved Amendments (Compact)",
        authority="NC OSFM / State Electrical Division",
        url="https://www.ncosfm.gov/electrical/2020-state-electrical-code-amendments-compact-version/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2020_electrical_additional",
        state_fips="37",
        code_family="electrical",
        edition="2020 NC State Electrical Code (Additional Amendments)",
        title="2020 North Carolina Electrical Code (NEC) — Additional Amendments",
        authority="NC OSFM / State Electrical Division",
        url="https://www.ncosfm.gov/electrical/2020-nec-additional-amendments/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2024_rrc_links",
        state_fips="37",
        code_family="building",
        edition="2024 NC State Building Code",
        title="2024 North Carolina State Building Code — Rules Review Commission Package",
        authority="NC OSFM / Rules Review Commission",
        url="https://www.ncosfm.gov/2025-0403-rules-review-commission-links-2024-north-carolina-state-building-code/open",
        kind="pdf",
    ),
    CodeSourceSpec(
        doc_id="nc_osfm_2024_effective_date",
        state_fips="37",
        code_family="administrative",
        edition="2024 NC State Building Code",
        title="NC OSFM Official Letter — 2024 State Building Code Effective Date",
        authority="NC OSFM",
        url="https://www.ncosfm.gov/letter-re-2024-state-building-code-effective-date/open",
        kind="pdf",
    ),
    # --- Official NC General Statutes (ncleg.gov) ---
    CodeSourceSpec(
        doc_id="nc_gs_143_art9_building_code",
        state_fips="37",
        code_family="statute",
        edition="NC General Statutes (Current)",
        title="N.C.G.S. Chapter 143, Article 9 — Building Code Council and Building Code (§ 143-136 to § 143-143.2)",
        authority="North Carolina General Assembly (ncleg.gov)",
        url="https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/ByArticle/Chapter_143/Article_9.html",
        kind="ncleg_html",
    ),
    CodeSourceSpec(
        doc_id="nc_gs_160d_art7_zoning",
        state_fips="37",
        code_family="statute",
        edition="NC General Statutes (Current)",
        title="N.C.G.S. Chapter 160D, Article 7 — Zoning Regulation & Residential Design Preemption (§ 160D-702)",
        authority="North Carolina General Assembly (ncleg.gov)",
        url="https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/ByArticle/Chapter_160D/Article_7.html",
        kind="ncleg_html",
    ),
    CodeSourceSpec(
        doc_id="nc_gs_160d_art11_enforcement",
        state_fips="37",
        code_family="statute",
        edition="NC General Statutes (Current)",
        title="N.C.G.S. Chapter 160D, Article 11 — Building Code Enforcement, Permits & Inspections",
        authority="North Carolina General Assembly (ncleg.gov)",
        url="https://www.ncleg.gov/EnactedLegislation/Statutes/HTML/ByArticle/Chapter_160D/Article_11.html",
        kind="ncleg_html",
    ),
]

_SECTION_REF_RE = re.compile(
    r"(?:SECTION\s+|TABLE\s+|§\s*)([A-Z]?\d{1,4}[A-Z]?(?:[-.]\d+[A-Z0-9.-]*)?)",
    re.IGNORECASE,
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip = True
        elif tag in ("p", "div", "br", "h1", "h2", "h3", "h4", "li", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def parse_pdf_sections(pdf_bytes: bytes) -> tuple[int, list[dict[str, Any]]]:
    """Extracts clean page-indexed sections from an official NC OSFM building code PDF."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    num_pages = len(reader.pages)
    sections: list[dict[str, Any]] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        txt = re.sub(r"[ \t]+", " ", txt)
        txt = re.sub(r"\n{3,}", "\n\n", txt)
        if len(txt) < 25:
            continue
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        heading = lines[0][:200] if lines else f"Page {idx}"
        refs = sorted(set(m.group(1).upper() for m in _SECTION_REF_RE.finditer(txt)))
        section_ref = ", ".join(refs[:6]) if refs else f"Page {idx}"
        sections.append(
            {
                "ordinal": idx,
                "section_ref": section_ref[:160],
                "heading": heading,
                "body_text": txt,
                "page_start": idx,
                "page_end": idx,
            }
        )
    return num_pages, sections


def parse_ncleg_html_sections(html_text: str) -> list[dict[str, Any]]:
    """Splits official ncleg.gov Article HTML cleanly by statutory section (§ 143-138, § 160D-702, etc.)."""
    parser = _TextExtractor()
    parser.feed(html_text)
    full = "".join(parser.parts)
    full = re.sub(r"[ \t]+", " ", full)
    full = re.sub(r"\n{3,}", "\n\n", full).strip()

    # Split on NC General Statute section headings: "§ 143-138." or "§ 160D-702."
    parts = re.split(r"(?=(?:^|\n)§\s*\d+[A-Z]?-\d+(?:\.\d+)?\.)", full)
    sections: list[dict[str, Any]] = []
    ordinal = 0
    for chunk in parts:
        chunk = chunk.strip()
        if len(chunk) < 40:
            continue
        m = re.match(r"§\s*(\d+[A-Z]?-\d+(?:\.\d+)?)\.\s*([^\n]+)", chunk)
        if not m:
            continue
        ordinal += 1
        sec_ref = f"G.S. {m.group(1)}"
        heading = m.group(2).strip()[:240]
        sections.append(
            {
                "ordinal": ordinal,
                "section_ref": sec_ref,
                "heading": heading,
                "body_text": chunk,
                "page_start": None,
                "page_end": None,
            }
        )
    return sections


def ingest_nc_building_codes(
    db: Database,
    *,
    data_dir: Path,
    user_agent: str,
) -> dict[str, Any]:
    """Downloads and indexes all official NC OSFM building code PDFs and ncleg.gov statutes."""
    raw_root = data_dir / "raw_landing" / "building_codes" / "nc"
    raw_root.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"docs_loaded": 0, "docs_failed": 0, "total_sections": 0, "docs": []}

    with PoliteHttpClient(user_agent=user_agent, min_interval_sec=0.5, timeout_sec=60.0) as client:
        for spec in NC_BUILDING_CODE_SOURCES:
            try:
                resp = client.get(spec.url)
                raw_bytes = resp.content
                sha = hashlib.sha256(raw_bytes).hexdigest()
                ext = "pdf" if spec.kind == "pdf" else "html"
                local_path = raw_root / f"{spec.doc_id}_{sha[:12]}.{ext}"
                if not local_path.exists():
                    local_path.write_bytes(raw_bytes)

                if spec.kind == "pdf":
                    page_count, sections = parse_pdf_sections(raw_bytes)
                    ctype = "application/pdf"
                else:
                    page_count = None
                    sections = parse_ncleg_html_sections(resp.text)
                    ctype = "text/html"

                with db.connection() as conn:
                    conn.execute(
                        """
                        INSERT INTO codes.documents (
                            doc_id, state_fips, code_family, edition, title, authority,
                            source_url, content_type, sha256, byte_size, page_count,
                            section_count, retrieved_at, local_path
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (doc_id) DO UPDATE SET
                            sha256 = EXCLUDED.sha256,
                            byte_size = EXCLUDED.byte_size,
                            page_count = EXCLUDED.page_count,
                            section_count = EXCLUDED.section_count,
                            retrieved_at = EXCLUDED.retrieved_at,
                            local_path = EXCLUDED.local_path
                        """,
                        (
                            spec.doc_id,
                            spec.state_fips,
                            spec.code_family,
                            spec.edition,
                            spec.title,
                            spec.authority,
                            spec.url,
                            ctype,
                            sha,
                            len(raw_bytes),
                            page_count,
                            len(sections),
                            datetime.now(timezone.utc),
                            str(local_path),
                        ),
                    )
                    conn.execute("DELETE FROM codes.sections WHERE doc_id = %s", (spec.doc_id,))
                    for sec in sections:
                        suid = hashlib.sha256(f"{spec.doc_id}:{sec['ordinal']}".encode("utf-8")).hexdigest()[:40]
                        conn.execute(
                            """
                            INSERT INTO codes.sections (
                                section_uid, doc_id, state_fips, code_family, ordinal,
                                section_ref, heading, body_text, page_start, page_end
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                suid,
                                spec.doc_id,
                                spec.state_fips,
                                spec.code_family,
                                sec["ordinal"],
                                sec["section_ref"],
                                sec["heading"],
                                sec["body_text"],
                                sec["page_start"],
                                sec["page_end"],
                            ),
                        )
                    conn.commit()

                summary["docs_loaded"] += 1
                summary["total_sections"] += len(sections)
                summary["docs"].append(
                    {"doc_id": spec.doc_id, "family": spec.code_family, "sections": len(sections), "pages": page_count, "sha256": sha[:12]}
                )
            except Exception as exc:
                summary["docs_failed"] += 1
                summary["docs"].append({"doc_id": spec.doc_id, "status": "error", "error": str(exc)[:180]})

    # Also load staged NC municipal UDO zoning ordinances if present (Charlotte & Raleigh)
    for cand_dir in (Path("/app/seeds/ordinances"), Path(__file__).resolve().parents[2] / "seeds" / "ordinances"):
        if cand_dir.is_dir():
            udo_res = ingest_nc_municipal_udos(db, cand_dir)
            summary["docs_loaded"] += udo_res["docs_loaded"]
            summary["total_sections"] += udo_res["total_sections"]
            summary["docs"].extend(udo_res["docs"])
            break

    return summary


NC_MUNICIPAL_UDO_SPECS: list[dict[str, str]] = [
    {
        "doc_id": "nc_charlotte_udo",
        "filename": "nc_charlotte_udo_sections.jsonl",
        "edition": "2026-03-23 Unified Development Ordinance",
        "title": "City of Charlotte Unified Development Ordinance (UDO) — Full Zoning & Development Text",
        "authority": "City of Charlotte Planning, Design & Development (charlotteudo.org)",
        "source_url": "https://charlotteudo.org/",
    },
    {
        "doc_id": "nc_raleigh_udo",
        "filename": "nc_raleigh_udo_sections.jsonl",
        "edition": "2026-10-27 Part 10 Unified Development Ordinance",
        "title": "City of Raleigh Unified Development Ordinance (UDO) — Full Zoning & Development Text",
        "authority": "City of Raleigh Planning & Development (udo.raleighnc.gov)",
        "source_url": "https://udo.raleighnc.gov/",
    },
]


def ingest_nc_municipal_udos(db: Database, ordinances_dir: Path) -> dict[str, Any]:
    """Indexes official Charlotte & Raleigh UDO JSONL sections into codes.documents & codes.sections."""
    out: dict[str, Any] = {"docs_loaded": 0, "total_sections": 0, "docs": []}
    for spec in NC_MUNICIPAL_UDO_SPECS:
        fpath = ordinances_dir / spec["filename"]
        if not fpath.exists():
            continue
        raw_bytes = fpath.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        sections: list[dict[str, Any]] = []
        for idx, line in enumerate(raw_bytes.decode("utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            row = json.loads(line)
            txt = (row.get("text") or "").strip()
            if len(txt) < 20:
                continue
            art = (row.get("article_title") or "").strip()
            hdg = (row.get("heading") or "").strip()
            sec_ref = hdg.split()[0] if hdg and any(ch.isdigit() for ch in hdg.split()[0]) else (row.get("section_id") or f"Sec-{idx}")
            full_heading = f"{art} — {hdg}" if (art and hdg) else (hdg or art or sec_ref)
            sections.append(
                {
                    "ordinal": idx,
                    "section_ref": sec_ref[:160],
                    "heading": full_heading[:240],
                    "body_text": txt,
                    "page_start": None,
                    "page_end": None,
                }
            )

        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            conn.execute(
                """
                INSERT INTO codes.documents (
                    doc_id, state_fips, code_family, edition, title, authority,
                    source_url, content_type, sha256, byte_size, page_count,
                    section_count, retrieved_at, local_path
                )
                VALUES (%s, '37', 'zoning_ordinance', %s, %s, %s, %s, 'application/x-ndjson', %s, %s, NULL, %s, %s, %s)
                ON CONFLICT (doc_id) DO UPDATE SET
                    sha256 = EXCLUDED.sha256,
                    byte_size = EXCLUDED.byte_size,
                    section_count = EXCLUDED.section_count,
                    retrieved_at = EXCLUDED.retrieved_at,
                    local_path = EXCLUDED.local_path
                """,
                (
                    spec["doc_id"],
                    spec["edition"],
                    spec["title"],
                    spec["authority"],
                    spec["source_url"],
                    sha,
                    len(raw_bytes),
                    len(sections),
                    datetime.now(timezone.utc),
                    str(fpath),
                ),
            )
            conn.execute("DELETE FROM codes.sections WHERE doc_id = %s", (spec["doc_id"],))
            batch = [
                (
                    hashlib.sha256(f"{spec['doc_id']}:{s['ordinal']}".encode("utf-8")).hexdigest()[:40],
                    spec["doc_id"],
                    "37",
                    "zoning_ordinance",
                    s["ordinal"],
                    s["section_ref"],
                    s["heading"],
                    s["body_text"],
                    None,
                    None,
                )
                for s in sections
            ]
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO codes.sections (
                        section_uid, doc_id, state_fips, code_family, ordinal,
                        section_ref, heading, body_text, page_start, page_end
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    batch,
                )
            conn.commit()
        out["docs_loaded"] += 1
        out["total_sections"] += len(sections)
        out["docs"].append({"doc_id": spec["doc_id"], "family": "zoning_ordinance", "sections": len(sections), "sha256": sha[:12]})
    return out
