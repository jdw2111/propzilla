"""Official Free FDIC Summary of Deposits (SOD) Branch Collector & Market-Share Engine ($0).

Ingests every geocoded bank branch in a state from `https://api.fdic.gov/banks/sod`
(latest SOD year + 3-year-prior snapshot for CAGR), computes:
  - Per-branch deposits (USD), 3-year deposit CAGR, and county branch share
  - Per-bank county deposit market share (%), county Deposit HHI, rank in county,
    and statewide bank market share (%)
  - Fast GIST spatial match onto `core.parcels` (`canonical_id`)
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from pzil.db import Database

log = logging.getLogger("pzil.collect.fdic")

FDIC_SOD_URL = "https://api.fdic.gov/banks/sod"
STATE_FIPS_TO_ABBR = {"37": "NC", "13": "GA", "45": "SC", "47": "TN", "51": "VA"}
SOD_FIELDS = (
    "CERT,NAMEFULL,UNINUMBR,NAMEBR,ADDRESBR,CITYBR,CNTYNAMB,STCNTYBR,ZIPBR,"
    "DEPSUMBR,SIMS_LATITUDE,SIMS_LONGITUDE,BKMO,YEAR,ASSET"
)


def _fetch_fdic_sod_year(client: httpx.Client, state_abbr: str, year: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    limit = 1000
    while True:
        r = client.get(
            FDIC_SOD_URL,
            params={
                "filters": f"STALPBR:{state_abbr} AND YEAR:{year}",
                "fields": SOD_FIELDS,
                "limit": limit,
                "offset": offset,
                "sort_by": "DEPSUMBR",
                "sort_order": "DESC",
            },
        )
        r.raise_for_status()
        payload = r.json()
        batch = [x.get("data") or {} for x in (payload.get("data") or [])]
        if not batch:
            break
        rows.extend(batch)
        total = int((payload.get("meta") or {}).get("total") or 0)
        offset += len(batch)
        if offset >= total or len(batch) < limit:
            break
    return rows


def _safe_int(val: Any) -> int:
    try:
        if val is None or val == "":
            return 0
        return int(round(float(val)))
    except Exception:
        return 0


def _safe_float(val: Any) -> float | None:
    try:
        if val is None or val == "":
            return None
        return float(val)
    except Exception:
        return None


def _cagr_3y(now_usd: int, prior_usd: int | None) -> float | None:
    if not prior_usd or prior_usd <= 0 or now_usd <= 0:
        return None
    ratio = now_usd / prior_usd
    if ratio <= 0:
        return None
    val = (ratio ** (1.0 / 3.0) - 1.0) * 100.0
    return round(max(-99.9, min(999.9, val)), 2)


def ingest_fdic_branches(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Pulls latest FDIC SOD branches + 3y-prior history and computes bank market share & county HHI."""
    st = state_fips.strip().zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")

    with httpx.Client(follow_redirects=True, timeout=30.0) as client:
        sod_year = 2026
        cur_rows: list[dict[str, Any]] = []
        for yr in (2026, 2025, 2024):
            cur_rows = _fetch_fdic_sod_year(client, abbr, yr)
            if cur_rows:
                sod_year = yr
                break
        if not cur_rows:
            raise RuntimeError(f"No FDIC SOD records returned for {abbr}")
        prior_year = sod_year - 3
        prior_rows = _fetch_fdic_sod_year(client, abbr, prior_year)

    # Index 3-year-prior branch deposits & county-bank deposits for CAGR
    prior_branch_dep: dict[int, int] = {}
    prior_county_bank_dep: dict[tuple[str, int], int] = {}
    prior_state_bank_dep: dict[int, int] = {}
    for pr in prior_rows:
        uni = _safe_int(pr.get("UNINUMBR"))
        cert = _safe_int(pr.get("CERT"))
        dep_usd = _safe_int(pr.get("DEPSUMBR")) * 1000
        stcnty = str(pr.get("STCNTYBR") or "").zfill(5)
        cfips = stcnty[2:5] if len(stcnty) == 5 else "000"
        if uni:
            prior_branch_dep[uni] = dep_usd
        if cert:
            prior_county_bank_dep[(cfips, cert)] = prior_county_bank_dep.get((cfips, cert), 0) + dep_usd
            prior_state_bank_dep[cert] = prior_state_bank_dep.get(cert, 0) + dep_usd

    # Aggregate county totals, statewide totals, and per-bank county/statewide totals
    county_total_dep: dict[str, int] = {}
    state_total_dep = 0
    county_bank_agg: dict[tuple[str, int], dict[str, Any]] = {}
    state_bank_agg: dict[int, dict[str, Any]] = {}

    cleaned: list[dict[str, Any]] = []
    for r in cur_rows:
        uni = _safe_int(r.get("UNINUMBR"))
        cert = _safe_int(r.get("CERT"))
        if not uni or not cert:
            continue
        stcnty = str(r.get("STCNTYBR") or "").zfill(5)
        cfips = stcnty[2:5] if len(stcnty) == 5 and stcnty.startswith(st) else "000"
        dep_usd = _safe_int(r.get("DEPSUMBR")) * 1000
        assets_usd = _safe_int(r.get("ASSET")) * 1000
        inst = str(r.get("NAMEFULL") or "Unknown Bank").strip()
        lat = _safe_float(r.get("SIMS_LATITUDE"))
        lon = _safe_float(r.get("SIMS_LONGITUDE"))
        if lat is not None and not (24.0 <= lat <= 42.0):
            lat = None
        if lon is not None and not (-90.0 <= lon <= -70.0):
            lon = None

        county_total_dep[cfips] = county_total_dep.get(cfips, 0) + dep_usd
        state_total_dep += dep_usd

        cb = county_bank_agg.setdefault(
            (cfips, cert), {"inst": inst, "branches": 0, "dep": 0}
        )
        cb["branches"] += 1
        cb["dep"] += dep_usd

        sb = state_bank_agg.setdefault(cert, {"inst": inst, "branches": 0, "dep": 0})
        sb["branches"] += 1
        sb["dep"] += dep_usd

        cleaned.append(
            {
                "branch_uid": f"{st}_{uni}",
                "state_fips": st,
                "county_fips": cfips,
                "county_name": str(r.get("CNTYNAMB") or "").strip() or None,
                "sod_year": sod_year,
                "cert": cert,
                "uninumbr": uni,
                "institution_name": inst,
                "branch_name": str(r.get("NAMEBR") or "").strip() or None,
                "address": str(r.get("ADDRESBR") or "").strip() or None,
                "city": str(r.get("CITYBR") or "").strip() or None,
                "zip5": str(r.get("ZIPBR") or "").strip()[:5] or None,
                "is_main_office": _safe_int(r.get("BKMO")) == 1,
                "deposits_usd": dep_usd,
                "deposits_3y_ago_usd": prior_branch_dep.get(uni),
                "deposits_3y_cagr_pct": _cagr_3y(dep_usd, prior_branch_dep.get(uni)),
                "bank_total_assets_usd": assets_usd or None,
                "lat": lat,
                "lon": lon,
            }
        )

    # Compute county bank ranks, market share %, and county HHI
    ms_rows: list[tuple[Any, ...]] = []
    county_bank_share_lookup: dict[tuple[str, int], tuple[float, int]] = {}
    state_bank_share_lookup: dict[int, float] = {}

    by_county: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for (cfips, cert), agg in county_bank_agg.items():
        by_county.setdefault(cfips, []).append((cert, agg))

    for cfips, banks in by_county.items():
        ctot = county_total_dep.get(cfips, 0)
        banks.sort(key=lambda x: (-x[1]["dep"], x[0]))
        hhi = 0.0
        for cert, agg in banks:
            sh = (100.0 * agg["dep"] / ctot) if ctot > 0 else 0.0
            hhi += sh * sh
        hhi_int = int(round(hhi))
        for rank, (cert, agg) in enumerate(banks, start=1):
            sh = round((100.0 * agg["dep"] / ctot), 2) if ctot > 0 else 0.0
            county_bank_share_lookup[(cfips, cert)] = (sh, rank)
            cagr = _cagr_3y(agg["dep"], prior_county_bank_dep.get((cfips, cert)))
            ms_rows.append(
                (st, cfips, sod_year, cert, agg["inst"], agg["branches"], agg["dep"], sh, ctot, hhi_int, cagr, rank)
            )

    # Statewide ('000') rollup
    state_banks = sorted(state_bank_agg.items(), key=lambda x: (-x[1]["dep"], x[0]))
    st_hhi = 0.0
    for cert, agg in state_banks:
        sh = (100.0 * agg["dep"] / state_total_dep) if state_total_dep > 0 else 0.0
        st_hhi += sh * sh
    st_hhi_int = int(round(st_hhi))
    for rank, (cert, agg) in enumerate(state_banks, start=1):
        sh = round((100.0 * agg["dep"] / state_total_dep), 2) if state_total_dep > 0 else 0.0
        state_bank_share_lookup[cert] = sh
        cagr = _cagr_3y(agg["dep"], prior_state_bank_dep.get(cert))
        ms_rows.append(
            (st, "000", sod_year, cert, agg["inst"], agg["branches"], agg["dep"], sh, state_total_dep, st_hhi_int, cagr, rank)
        )

    # Persist into Postgres
    branch_params: list[tuple[Any, ...]] = []
    for b in cleaned:
        cfips = b["county_fips"]
        cert = b["cert"]
        ctot = county_total_dep.get(cfips, 0)
        cb_sh, cb_rank = county_bank_share_lookup.get((cfips, cert), (0.0, 99))
        br_sh = round((100.0 * b["deposits_usd"] / ctot), 2) if ctot > 0 else 0.0
        st_sh = state_bank_share_lookup.get(cert, 0.0)
        branch_params.append(
            (
                b["branch_uid"],
                st,
                cfips,
                b["county_name"],
                sod_year,
                cert,
                b["uninumbr"],
                b["institution_name"],
                b["branch_name"],
                b["address"],
                b["city"],
                b["zip5"],
                b["is_main_office"],
                b["deposits_usd"],
                b["deposits_3y_ago_usd"],
                b["deposits_3y_cagr_pct"],
                b["bank_total_assets_usd"],
                cb_sh,
                br_sh,
                st_sh,
                cb_rank,
                b["lon"],
                b["lat"],
            )
        )

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        conn.execute("DELETE FROM enrichment.fdic_branches WHERE state_fips = %s", (st,))
        conn.execute("DELETE FROM enrichment.fdic_bank_market_share WHERE state_fips = %s", (st,))
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.fdic_branches (
                    branch_uid, state_fips, county_fips, county_name, sod_year,
                    cert, uninumbr, institution_name, branch_name, address, city, zip5,
                    is_main_office, deposits_usd, deposits_3y_ago_usd, deposits_3y_cagr_pct,
                    bank_total_assets_usd, county_bank_market_share_pct, county_branch_market_share_pct,
                    state_bank_market_share_pct, bank_rank_in_county, geom
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s,
                    CASE WHEN %s IS NOT NULL AND %s IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%s, %s), 4326) ELSE NULL END
                )
                """,
                [p + (p[-2], p[-1]) for p in branch_params],
            )
            cur.executemany(
                """
                INSERT INTO enrichment.fdic_bank_market_share (
                    state_fips, county_fips, sod_year, cert, institution_name,
                    branch_count, total_deposits_usd, market_share_pct,
                    county_total_deposits_usd, county_hhi, deposits_3y_cagr_pct, rank_in_county
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                ms_rows,
            )

        # Fast spatial parcel match onto core.parcels_<st>
        matched = conn.execute(
            f"""
            UPDATE enrichment.fdic_branches AS fb
            SET canonical_id = m.canonical_id
            FROM (
                SELECT DISTINCT ON (b.branch_uid) b.branch_uid, p.canonical_id
                FROM enrichment.fdic_branches AS b
                JOIN core.parcels_{st} AS p
                  ON p.geom && b.geom AND ST_Contains(p.geom, b.geom)
                WHERE b.state_fips = %s AND b.geom IS NOT NULL
                ORDER BY b.branch_uid, p.assessed_total DESC NULLS LAST
            ) AS m
            WHERE fb.branch_uid = m.branch_uid
            """,
            (st,),
        ).rowcount
        conn.commit()

    return {
        "state_fips": st,
        "sod_year": sod_year,
        "prior_year": prior_year,
        "branches_ingested": len(branch_params),
        "branches_matched_to_parcel": matched,
        "unique_banks": len(state_bank_agg),
        "counties_covered": len(by_county),
        "state_total_deposits_usd": state_total_dep,
        "state_hhi": st_hhi_int,
        "top_5_banks": [
            {
                "institution_name": agg["inst"],
                "branches": agg["branches"],
                "deposits_bn": round(agg["dep"] / 1e9, 2),
                "share_pct": state_bank_share_lookup.get(cert, 0.0),
            }
            for cert, agg in state_banks[:5]
        ],
    }
