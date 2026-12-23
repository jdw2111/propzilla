"""Optional Read-Only Public Real Estate Market Intelligence Bridge (SEC EDGAR Warehouse -> Propzilla).

Architecture (Hub-and-Spoke Isolation):
  - An optional external SEC EDGAR warehouse (e.g., self-hosted Bud Fox Capital OSS) holds 10-K/10-Q/8-K & transcript data.
  - Propzilla NEVER writes to the external Postgres. Instead, this sync reads distilled
    quarterly filings & earnings call transcripts for 15 public real-estate operators & REITs
    (Car Wash: MCW, DRVN; Net-Lease Car Wash REITs: EPRT, GTY, FCPT, NNN;
     Self-Storage REITs: PSA, EXR, CUBE, NSA, UHAL; SFR/Multifamily REITs: INVH, AMH, MAA, CPT)
    into `pzil`'s own `enrichment.public_sector_intel` table.
"""

from __future__ import annotations

import json
import re
from typing import Any

import psycopg
from psycopg.rows import dict_row

from pzil.db import Database

PUBLIC_RE_TICKERS: dict[str, tuple[str, str]] = {
    # ticker -> (re_sector, display_fallback)
    "MCW": ("car_wash_operator", "Mister Car Wash, Inc."),
    "DRVN": ("car_wash_operator", "Driven Brands Holdings Inc."),
    "EPRT": ("car_wash_net_lease_reit", "Essential Properties Realty Trust"),
    "GTY": ("car_wash_net_lease_reit", "Getty Realty Corp."),
    "FCPT": ("car_wash_net_lease_reit", "Four Corners Property Trust"),
    "NNN": ("car_wash_net_lease_reit", "NNN REIT, Inc."),
    "PSA": ("self_storage_reit", "Public Storage"),
    "EXR": ("self_storage_reit", "Extra Space Storage Inc."),
    "CUBE": ("self_storage_reit", "CubeSmart"),
    "NSA": ("self_storage_reit", "National Storage Affiliates Trust"),
    "UHAL": ("self_storage_reit", "U-Haul Holding Company"),
    "INVH": ("sfr_landlord_reit", "Invitation Homes Inc."),
    "AMH": ("sfr_landlord_reit", "American Homes 4 Rent"),
    "MAA": ("multifamily_reit", "Mid-America Apartment Communities"),
    "CPT": ("multifamily_reit", "Camden Property Trust"),
    # Industrial / Flex / Large Building CRE REITs
    "PLD": ("industrial_cre_reit", "Prologis, Inc."),
    "EGP": ("industrial_cre_reit", "EastGroup Properties, Inc."),
    "STAG": ("industrial_cre_reit", "STAG Industrial, Inc."),
    "FR": ("industrial_cre_reit", "First Industrial Realty Trust"),
    # Retail / NNN CRE REITs
    "O": ("retail_nnn_reit", "Realty Income Corporation"),
    "KIM": ("retail_nnn_reit", "Kimco Realty Corporation"),
    # National Homebuilders (Flip / Land-Banking Macro Signals)
    "DHI": ("homebuilder", "D.R. Horton, Inc."),
    "LEN": ("homebuilder", "Lennar Corporation"),
    "PHM": ("homebuilder", "PulteGroup, Inc."),
}

_THEME_PATTERNS: dict[str, re.Pattern[str]] = {
    "same_store_growth": re.compile(r"same[- ]store(?:[^.]|\.(?=\d)){0,180}(?:\d+(?:\.\d+)?%|basis points|positive|negative|growth)", re.I),
    "occupancy_or_membership": re.compile(r"(?:occupancy|unlimited wash club|uwc|member(?:ship)?|retention)(?:[^.]|\.(?=\d)){0,180}(?:\d+(?:\.\d+)?%|basis points)", re.I),
    "supply_or_competition": re.compile(r"(?:new supply|construction|competi(?:tion|tive)|development pipeline|oversupply|moderating supply)(?:[^.]|\.(?=\d)){0,180}\.", re.I),
    "cap_rate_or_rent_cov": re.compile(r"(?:cap rate|rent coverage|unit[- ]level|sale[- ]leaseback|acquisition yield)(?:[^.]|\.(?=\d)){0,180}\.", re.I),
    "carolinas_sunbelt": re.compile(r"(?:north carolina|charlotte|raleigh|carolinas|sunbelt|southeast)(?:[^.]|\.(?=\d)){0,180}\.", re.I),
}


def extract_sector_signals(texts: list[str]) -> dict[str, Any]:
    """Deterministically extracts high-signal real-estate KPI quotes from recent transcripts & 10-K/10-Qs."""
    joined = "\n".join(t for t in texts if t)
    signals: dict[str, list[str]] = {}
    for key, pat in _THEME_PATTERNS.items():
        hits: list[str] = []
        seen: set[str] = set()
        for m in pat.finditer(joined):
            snip = re.sub(r"\s+", " ", m.group(0)).strip()
            low = snip[:60].lower()
            if len(snip) >= 18 and low not in seen:
                seen.add(low)
                hits.append(snip[:260])
            if len(hits) >= 3:
                break
        if hits:
            signals[key] = hits
    return signals


def sync_public_sector_intel_from_bfcap(
    pzil_db: Database,
    *,
    bfcap_dsn: str,
) -> dict[str, Any]:
    """Reads 10y SEC 10-K/10-Q metadata + recent transcripts from bfcap (read-only) and caches distilled intel in pzil."""
    tickers = sorted(PUBLIC_RE_TICKERS.keys())
    synced: list[dict[str, Any]] = []

    with psycopg.connect(bfcap_dsn, row_factory=dict_row, autocommit=True) as bfc_conn:
        bfc_conn.execute("SET default_transaction_read_only = on")
        macro_rows = bfc_conn.execute(
            """
            SELECT DISTINCT ON (series_id) series_id, obs_date, value::float8 AS val
            FROM macro_series_daily
            WHERE series_id = ANY(%s) AND value IS NOT NULL
            ORDER BY series_id, obs_date DESC
            """,
            (["DGS10", "DGS2", "DFF", "T10Y2Y", "BAA10Y", "CPIAUCSL", "UNRATE", "VIXCLS"],),
        ).fetchall()
        companies = bfc_conn.execute(
            "SELECT id, ticker, name FROM companies WHERE ticker = ANY(%s) ORDER BY ticker",
            (tickers,),
        ).fetchall()

        for comp in companies:
            cid = comp["id"]
            sym = str(comp["ticker"]).upper()
            re_sector, fallback_name = PUBLIC_RE_TICKERS[sym]
            cname = comp["name"] or fallback_name

            f_stats = bfc_conn.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE form_type = '10-K')::int AS k_cnt,
                    COUNT(*) FILTER (WHERE form_type = '10-Q')::int AS q_cnt,
                    MIN(filing_date) AS min_dt,
                    MAX(filing_date) AS max_dt
                FROM sec_filings
                WHERE company_id = %s AND form_type IN ('10-K', '10-Q')
                """,
                (cid,),
            ).fetchone()

            recent_filings = [
                {
                    "form_type": r["form_type"],
                    "filing_date": str(r["filing_date"]),
                    "report_date": str(r["report_date"]) if r["report_date"] else None,
                    "accession_number": r["accession_number"],
                    "source_url": r["source_url"],
                    "char_count": r["char_count"],
                }
                for r in bfc_conn.execute(
                    """
                    SELECT form_type, filing_date, report_date, accession_number, source_url, char_count
                    FROM sec_filings
                    WHERE company_id = %s AND form_type IN ('10-K', '10-Q')
                    ORDER BY filing_date DESC
                    LIMIT 40
                    """,
                    (cid,),
                ).fetchall()
            ]

            # Latest 10-K/10-Q MD&A / business snippets for theme extraction
            filing_snips = [
                str(r["snip"] or "")
                for r in bfc_conn.execute(
                    """
                    SELECT LEFT(full_text, 45000) AS snip
                    FROM sec_filings
                    WHERE company_id = %s AND form_type IN ('10-K', '10-Q')
                    ORDER BY filing_date DESC
                    LIMIT 2
                    """,
                    (cid,),
                ).fetchall()
            ]

            tr_cnt_row = bfc_conn.execute(
                "SELECT COUNT(*)::int AS cnt FROM earnings_transcripts WHERE company_id = %s",
                (cid,),
            ).fetchone()
            recent_tr_rows = bfc_conn.execute(
                """
                SELECT fiscal_year, fiscal_quarter, report_date, tone_score::float8 AS tone_score,
                       guidance_raised_flag, key_quotes_json,
                       LEFT(transcript_text, 4500) AS excerpt
                FROM earnings_transcripts
                WHERE company_id = %s
                ORDER BY fiscal_year DESC, fiscal_quarter DESC
                LIMIT 8
                """,
                (cid,),
            ).fetchall()

            tr_texts = [str(r["excerpt"] or "") for r in recent_tr_rows[:4]]
            signals = extract_sector_signals(tr_texts + filing_snips)
            latest_tr = recent_tr_rows[0] if recent_tr_rows else None

            recent_transcripts = [
                {
                    "fiscal_year": r["fiscal_year"],
                    "fiscal_quarter": r["fiscal_quarter"],
                    "report_date": str(r["report_date"]) if r["report_date"] else None,
                    "tone_score": r["tone_score"],
                    "guidance_raised_flag": bool(r["guidance_raised_flag"]),
                    "key_quotes": r["key_quotes_json"] or [],
                    "excerpt": (r["excerpt"] or "")[:1200],
                }
                for r in recent_tr_rows
            ]

            synced.append(
                {
                    "ticker": sym,
                    "company_name": cname,
                    "re_sector": re_sector,
                    "filings_10k_count": int(f_stats["k_cnt"] or 0) if f_stats else 0,
                    "filings_10q_count": int(f_stats["q_cnt"] or 0) if f_stats else 0,
                    "transcripts_count": int(tr_cnt_row["cnt"] or 0) if tr_cnt_row else 0,
                    "earliest_filing_date": f_stats["min_dt"] if f_stats else None,
                    "latest_filing_date": f_stats["max_dt"] if f_stats else None,
                    "latest_transcript_date": latest_tr["report_date"] if latest_tr else None,
                    "latest_tone_score": latest_tr["tone_score"] if latest_tr else None,
                    "guidance_raised_flag": bool(latest_tr["guidance_raised_flag"]) if latest_tr else False,
                    "key_quotes_json": (latest_tr["key_quotes_json"] or []) if latest_tr else [],
                    "sector_metrics_json": signals,
                    "recent_filings_json": recent_filings,
                    "recent_transcripts_json": recent_transcripts,
                }
            )

    with pzil_db.connection() as conn:
        for item in synced:
            conn.execute(
                """
                INSERT INTO enrichment.public_sector_intel (
                    ticker, company_name, re_sector,
                    filings_10k_count, filings_10q_count, transcripts_count,
                    earliest_filing_date, latest_filing_date, latest_transcript_date,
                    latest_tone_score, guidance_raised_flag, key_quotes_json,
                    sector_metrics_json, recent_filings_json, recent_transcripts_json,
                    updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, now()
                )
                ON CONFLICT (ticker) DO UPDATE SET
                    company_name = EXCLUDED.company_name,
                    re_sector = EXCLUDED.re_sector,
                    filings_10k_count = EXCLUDED.filings_10k_count,
                    filings_10q_count = EXCLUDED.filings_10q_count,
                    transcripts_count = EXCLUDED.transcripts_count,
                    earliest_filing_date = EXCLUDED.earliest_filing_date,
                    latest_filing_date = EXCLUDED.latest_filing_date,
                    latest_transcript_date = EXCLUDED.latest_transcript_date,
                    latest_tone_score = EXCLUDED.latest_tone_score,
                    guidance_raised_flag = EXCLUDED.guidance_raised_flag,
                    key_quotes_json = EXCLUDED.key_quotes_json,
                    sector_metrics_json = EXCLUDED.sector_metrics_json,
                    recent_filings_json = EXCLUDED.recent_filings_json,
                    recent_transcripts_json = EXCLUDED.recent_transcripts_json,
                    updated_at = now()
                """,
                (
                    item["ticker"], item["company_name"], item["re_sector"],
                    item["filings_10k_count"], item["filings_10q_count"], item["transcripts_count"],
                    item["earliest_filing_date"], item["latest_filing_date"], item["latest_transcript_date"],
                    item["latest_tone_score"], item["guidance_raised_flag"],
                    json.dumps(item["key_quotes_json"]),
                    json.dumps(item["sector_metrics_json"]),
                    json.dumps(item["recent_filings_json"]),
                    json.dumps(item["recent_transcripts_json"]),
                ),
            )
        # Also persist latest macro & derived CRE financing rates (10Y, Prime, SBA 504 Est, 30Y Mortgage)
        macro_labels = {
            "DGS10": ("10-Year Treasury Yield", "%"),
            "DGS2": ("2-Year Treasury Yield", "%"),
            "DFF": ("Fed Funds Effective Rate", "%"),
            "T10Y2Y": ("10Y-2Y Yield Spread", "%"),
            "BAA10Y": ("Baa Corporate Spread", "%"),
            "CPIAUCSL": ("US CPI Index", "idx"),
            "UNRATE": ("US Unemployment Rate", "%"),
            "VIXCLS": ("CBOE VIX", "idx"),
        }
        macro_map = {str(r["series_id"]): r for r in macro_rows}
        rate_upserts: list[tuple[Any, ...]] = []
        for sid, r in macro_map.items():
            lbl, unit = macro_labels.get(sid, (sid, "%"))
            rate_upserts.append((sid, lbl, r["obs_date"], round(float(r["val"]), 4), unit, "bfcap_fred"))
        if "DFF" in macro_map:
            dff_val = float(macro_map["DFF"]["val"])
            rate_upserts.append(("BANK_PRIME", "US Bank Prime Rate (Est.)", macro_map["DFF"]["obs_date"], round(dff_val + 3.00, 2), "%", "derived_dff"))
        if "DGS10" in macro_map:
            t10_val = float(macro_map["DGS10"]["val"])
            rate_upserts.append(("SBA_504_20Y_EST", "SBA 504 20-Yr Debenture (Est.)", macro_map["DGS10"]["obs_date"], round(t10_val + 2.35, 2), "%", "derived_dgs10"))
            # Live 30Y Fixed Mortgage from FRED CSV (with DGS10 + 2.45% fallback)
            mtg_val, mtg_dt, mtg_src = round(t10_val + 2.45, 2), macro_map["DGS10"]["obs_date"], "derived_dgs10"
            try:
                import httpx as _httpx
                mr = _httpx.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=MORTGAGE30US", timeout=12.0, follow_redirects=True)
                if mr.status_code == 200:
                    lines = [ln for ln in mr.text.strip().splitlines() if ln and not ln.endswith(".") and "," in ln]
                    if len(lines) >= 2:
                        dt_s, v_s = lines[-1].split(",", 1)
                        mtg_val, mtg_dt, mtg_src = round(float(v_s), 2), dt_s.strip(), "fred_csv"
            except Exception:
                pass
            rate_upserts.append(("MORTGAGE30US", "30-Year Fixed Mortgage", mtg_dt, mtg_val, "%", mtg_src))

        for ru in rate_upserts:
            conn.execute(
                """
                INSERT INTO enrichment.macro_financing_rates (series_id, label, obs_date, value_num, unit, source, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (series_id) DO UPDATE SET
                    label = EXCLUDED.label,
                    obs_date = EXCLUDED.obs_date,
                    value_num = EXCLUDED.value_num,
                    unit = EXCLUDED.unit,
                    source = EXCLUDED.source,
                    updated_at = now()
                """,
                ru,
            )
        conn.commit()

    return {
        "tickers_synced": len(synced),
        "macro_rates_synced": len(rate_upserts),
        "total_10k": sum(x["filings_10k_count"] for x in synced),
        "total_10q": sum(x["filings_10q_count"] for x in synced),
        "total_transcripts": sum(x["transcripts_count"] for x in synced),
        "by_ticker": [
            {
                "ticker": x["ticker"],
                "sector": x["re_sector"],
                "10k": x["filings_10k_count"],
                "10q": x["filings_10q_count"],
                "transcripts": x["transcripts_count"],
                "tone": x["latest_tone_score"],
            }
            for x in synced
        ],
    }
