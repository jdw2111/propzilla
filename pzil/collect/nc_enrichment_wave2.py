"""NC-First Wave 2 Live Enrichment Engine (Macro, Econ, Debt, Climate, Infra, Zillow & Archive Layers).

Populates the Wave 2 columns & tables defined in `db/10_schema_enrichment_wave2.sql`:
  1. `census_pep`            — Census PEP 2024 county population & domestic/international migration
  2. `census_bps`            — Census Building Permits Survey (2024 + 2023 YoY SF/MF supply)
  3. `bls_qcew`              — BLS QCEW 2024 county establishments, employment & annual pay
  4. `irs_soi`               — IRS SOI TY2022 county income + 2021-2022 county-to-county migration
  5. `census_econ_acs`       — Census SAIPE + CBP + ZBP + Expanded ACS 5-Year tract demographics
  6. `fhfa_hpi`              — FHFA House Price Index (latest, 1y/5y/10y appreciation)
  7. `epa_aqi_walk_superfund`— EPA AQI 2024 + Smart Location Walkability (tracts) + Superfund NPL sites
  8. `fdic_faa`              — FDIC Bank Branches + FAA US Airports & Heliports
  9. `openfema_nfip`         — OpenFEMA v3 NFIP Flood Claims (tract-level historical flood payouts)
 10. `zillow_research`       — Zillow Research public CSVs (ZIP-level ZHVI home value & ZORI rent trends)
 11. `local_distress`        — Propzilla Distress Index (tract-level scores from local R2 archive)
 12. `local_data_centers`    — Propzilla Data Center Sites (existing & pipeline sites from local archive)
 13. `local_cmbs`            — SEC EDGAR ABS-EE CMBS Commercial Loans & Properties + parcel address match
 14. `parcel_wave2_spatial`  — County-by-county PostGIS KNN (Airports, Superfund, Data Centers) + CMBS join

100% $0 free public primary sources + verified local R2 archive layers (zero Snowflake queries).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import re
import time
import zipfile
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import duckdb

from pzil.collect.http import PoliteHttpClient
from pzil.collect.nc_enrichment_wave1 import (
    STATE_FIPS_TO_ABBR,
    STATE_FIPS_TO_NAME,
    _clean_str,
    _paginate_arcgis_geojson,
    _to_float,
    _to_int,
)
from pzil.db import Database
from pzil.identity import normalize_address

log = logging.getLogger(__name__)

# Verified HTTP 200 $0 public URLs
CENSUS_PEP_2024_URL = "https://www2.census.gov/programs-surveys/popest/datasets/2020-2024/counties/totals/co-est2024-alldata.csv"
CENSUS_BPS_2024_URL = "https://www2.census.gov/econ/bps/County/co2024a.txt"
CENSUS_BPS_2023_URL = "https://www2.census.gov/econ/bps/County/co2023a.txt"
BLS_QCEW_2024_TMPL = "https://data.bls.gov/cew/data/api/2024/a/area/{county_geoid}.csv"
IRS_SOI_2022_URL = "https://www.irs.gov/pub/irs-soi/22incyallnoagi.csv"
IRS_MIG_INFLOW_URL = "https://www.irs.gov/pub/irs-soi/countyinflow2122.csv"
IRS_MIG_OUTFLOW_URL = "https://www.irs.gov/pub/irs-soi/countyoutflow2122.csv"
FHFA_HPI_CSV_URL = "https://www.fhfa.gov/hpi/download/monthly/hpi_master.csv"
EPA_AQI_2024_ZIP_URL = "https://aqs.epa.gov/aqsweb/airdata/annual_aqi_by_county_2024.zip"
EPA_WALKABILITY_URL = "https://geodata.epa.gov/arcgis/rest/services/OA/WalkabilityIndex/MapServer/0/query"
EPA_SUPERFUND_URL = "https://services.arcgis.com/cJ9YHowT8TU7DUyn/arcgis/rest/services/Superfund_National_Priorities_List_(NPL)_Sites_with_Status_Information/FeatureServer/0/query"
FDIC_LOCATIONS_URL = "https://banks.data.fdic.gov/api/locations"
FAA_AIRPORTS_URL = "https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/arcgis/rest/services/US_Airport/FeatureServer/0/query"
OPENFEMA_NFIP_CLAIMS_URL = "https://www.fema.gov/api/open/v3/NfipClaims"
ZILLOW_ZHVI_ZIP_URL = "https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv"
ZILLOW_ZORI_ZIP_URL = "https://files.zillowstatic.com/research/public_csvs/zori/Zip_zori_uc_sfrcondomfr_sm_month.csv"

STATE_ABBR_TO_FIPS: dict[str, str] = {v: k for k, v in STATE_FIPS_TO_ABBR.items()}


def _clean_county_name(name: str | None) -> str:
    if not name:
        return ""
    s = re.sub(r"\s+(county|parish|city|borough|municipality)$", "", name.strip(), flags=re.I)
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _safe_pct(num: float | None, den: float | None, cap: float = 999.99) -> float | None:
    if num is None or den is None or den <= 0:
        return None
    val = round((num / den) * 100.0, 2)
    return max(-cap, min(cap, val))


def _walkability_tier(score: float | None) -> str | None:
    if score is None:
        return None
    if score >= 15.26:
        return "Most Walkable"
    if score >= 10.51:
        return "Above Average"
    if score >= 5.76:
        return "Below Average"
    return "Least Walkable"


# ---------------------------------------------------------------------------
# Stage 1: Census PEP 2024 County Population & Migration
# ---------------------------------------------------------------------------
def stage_census_pep(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    resp = client.get(CENSUS_PEP_2024_URL)
    reader = csv.DictReader(io.StringIO(resp.content.decode("latin-1", errors="ignore")))
    now = datetime.now(timezone.utc)
    prov = json.dumps({"census_pep": {"source": "census_pep_2024", "retrieved_at": now.isoformat()}})
    updated = 0
    with db.connection() as conn:
        for row in reader:
            s = str(row.get("STATE") or "").strip().zfill(2)
            c = str(row.get("COUNTY") or "").strip().zfill(3)
            if s != st or c == "000":
                continue
            geoid = f"{s}{c}"
            p20 = _to_int(row.get("POPESTIMATE2020"))
            p24 = _to_int(row.get("POPESTIMATE2024"))
            growth = round(((p24 - p20) / p20) * 100.0, 2) if (p20 and p20 > 0 and p24 is not None) else None
            nat = sum((_to_int(row.get(f"NATURALCHG{y}")) or 0) for y in (2021, 2022, 2023, 2024))
            dom = sum((_to_int(row.get(f"DOMESTICMIG{y}")) or 0) for y in (2021, 2022, 2023, 2024))
            intl = sum((_to_int(row.get(f"INTERNATIONALMIG{y}")) or 0) for y in (2021, 2022, 2023, 2024))
            net = sum((_to_int(row.get(f"NETMIG{y}")) or 0) for y in (2021, 2022, 2023, 2024))
            conn.execute(
                """
                INSERT INTO enrichment.county_intel (
                    county_geoid, state_fips, county_fips, county_name,
                    pep_population_2024, pep_population_2020, pep_pop_growth_4y_pct,
                    pep_natural_change, pep_domestic_mig, pep_intl_mig, pep_net_mig,
                    provenance, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
                ON CONFLICT (county_geoid) DO UPDATE SET
                    county_name = COALESCE(enrichment.county_intel.county_name, EXCLUDED.county_name),
                    pep_population_2024 = EXCLUDED.pep_population_2024,
                    pep_population_2020 = EXCLUDED.pep_population_2020,
                    pep_pop_growth_4y_pct = EXCLUDED.pep_pop_growth_4y_pct,
                    pep_natural_change = EXCLUDED.pep_natural_change,
                    pep_domestic_mig = EXCLUDED.pep_domestic_mig,
                    pep_intl_mig = EXCLUDED.pep_intl_mig,
                    pep_net_mig = EXCLUDED.pep_net_mig,
                    provenance = enrichment.county_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (geoid, s, c, _clean_str(row.get("CTYNAME"), 100), p24, p20, growth, nat, dom, intl, net, prov),
            )
            updated += 1
        conn.commit()
    return {"stage": "census_pep", "state_fips": st, "counties_updated": updated}


# ---------------------------------------------------------------------------
# Stage 2: Census Building Permits Survey (2024 + 2023 YoY)
# ---------------------------------------------------------------------------
def _parse_bps_county_txt(text: str, state_fips: str) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    st = state_fips.zfill(2)
    for line in text.splitlines()[2:]:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 18:
            continue
        s = parts[1].zfill(2)
        c = parts[2].zfill(3)
        if s != st or not c.isdigit():
            continue
        u1 = _to_int(parts[7]) or 0
        v1 = _to_int(parts[8]) or 0
        u2 = _to_int(parts[10]) or 0
        v2 = _to_int(parts[11]) or 0
        u34 = _to_int(parts[13]) or 0
        v34 = _to_int(parts[14]) or 0
        u5 = _to_int(parts[16]) or 0
        v5 = _to_int(parts[17]) or 0
        out[f"{s}{c}"] = {
            "sf_units": u1,
            "sf_value": v1,
            "mf_units": u2 + u34 + u5,
            "mf_value": v2 + v34 + v5,
            "total_units": u1 + u2 + u34 + u5,
            "total_value": v1 + v2 + v34 + v5,
        }
    return out


def stage_census_bps(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    d24 = _parse_bps_county_txt(client.get(CENSUS_BPS_2024_URL).text, st)
    d23 = _parse_bps_county_txt(client.get(CENSUS_BPS_2023_URL).text, st)
    now = datetime.now(timezone.utc)
    prov = json.dumps({"census_bps": {"source": "census_bps_2023_2024", "retrieved_at": now.isoformat()}})
    updated = 0
    with db.connection() as conn:
        for geoid, r24 in d24.items():
            u23 = (d23.get(geoid) or {}).get("total_units")
            yoy = round(((r24["total_units"] - u23) / u23) * 100.0, 2) if (u23 and u23 > 0) else None
            if yoy is not None:
                yoy = max(-999.99, min(999.99, yoy))
            conn.execute(
                """
                INSERT INTO enrichment.county_intel (
                    county_geoid, state_fips, county_fips,
                    bps_sf_units_2024, bps_sf_value_2024,
                    bps_mf_units_2024, bps_mf_value_2024,
                    bps_total_units_2024, bps_total_value_2024,
                    bps_total_units_2023, bps_yoy_unit_growth_pct,
                    provenance, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
                ON CONFLICT (county_geoid) DO UPDATE SET
                    bps_sf_units_2024 = EXCLUDED.bps_sf_units_2024,
                    bps_sf_value_2024 = EXCLUDED.bps_sf_value_2024,
                    bps_mf_units_2024 = EXCLUDED.bps_mf_units_2024,
                    bps_mf_value_2024 = EXCLUDED.bps_mf_value_2024,
                    bps_total_units_2024 = EXCLUDED.bps_total_units_2024,
                    bps_total_value_2024 = EXCLUDED.bps_total_value_2024,
                    bps_total_units_2023 = EXCLUDED.bps_total_units_2023,
                    bps_yoy_unit_growth_pct = EXCLUDED.bps_yoy_unit_growth_pct,
                    provenance = enrichment.county_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (
                    geoid,
                    geoid[:2],
                    geoid[2:5],
                    r24["sf_units"],
                    r24["sf_value"],
                    r24["mf_units"],
                    r24["mf_value"],
                    r24["total_units"],
                    r24["total_value"],
                    u23,
                    yoy,
                    prov,
                ),
            )
            updated += 1
        conn.commit()
    return {"stage": "census_bps", "state_fips": st, "counties_updated": updated}


# ---------------------------------------------------------------------------
# Stage 3: BLS QCEW 2024 Annual Employment & Wages
# ---------------------------------------------------------------------------
def stage_bls_qcew(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        counties = [
            r["county_geoid"]
            for r in conn.execute(
                "SELECT county_geoid FROM enrichment.county_intel WHERE state_fips = %s ORDER BY county_geoid",
                (st,),
            ).fetchall()
        ]
    now = datetime.now(timezone.utc)
    prov = json.dumps({"bls_qcew": {"source": "bls_qcew_2024_annual", "retrieved_at": now.isoformat()}})
    updated = 0
    failed = 0
    with db.connection() as conn:
        for geoid in counties:
            try:
                resp = client.get(BLS_QCEW_2024_TMPL.format(county_geoid=geoid))
                tot = None
                for row in csv.DictReader(io.StringIO(resp.text)):
                    if row.get("own_code") == "0" and row.get("industry_code") == "10":
                        tot = row
                        break
                if not tot:
                    failed += 1
                    continue
                conn.execute(
                    """
                    UPDATE enrichment.county_intel
                    SET qcew_establishments = %s,
                        qcew_employment = %s,
                        qcew_avg_annual_pay = %s,
                        qcew_yoy_emp_chg_pct = %s,
                        qcew_yoy_pay_chg_pct = %s,
                        provenance = provenance || %s::jsonb,
                        updated_at = now()
                    WHERE county_geoid = %s
                    """,
                    (
                        _to_int(tot.get("annual_avg_estabs")),
                        _to_int(tot.get("annual_avg_emplvl")),
                        _to_int(tot.get("avg_annual_pay")),
                        _to_float(tot.get("oty_annual_avg_emplvl_pct_chg")),
                        _to_float(tot.get("oty_avg_annual_pay_pct_chg")),
                        prov,
                        geoid,
                    ),
                )
                updated += 1
            except Exception as exc:
                log.warning("BLS QCEW failed for %s: %s", geoid, exc)
                failed += 1
        conn.commit()
    return {"stage": "bls_qcew", "state_fips": st, "counties_updated": updated, "failed": failed}


# ---------------------------------------------------------------------------
# Stage 4: IRS SOI Income (TY2022) & County Migration (2021-2022)
# ---------------------------------------------------------------------------
def stage_irs_soi(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    now = datetime.now(timezone.utc)
    prov = json.dumps({"irs_soi": {"source": "irs_soi_ty2022_mig2122", "retrieved_at": now.isoformat()}})

    # 1) County income aggregates (all AGI combined)
    soi_resp = client.get(IRS_SOI_2022_URL)
    soi_by_county: dict[str, dict[str, Any]] = {}
    for row in csv.DictReader(io.StringIO(soi_resp.content.decode("latin-1", errors="ignore"))):
        s = str(row.get("STATEFIPS") or "").strip().zfill(2)
        c = str(row.get("COUNTYFIPS") or "").strip().zfill(3)
        if s != st or c == "000":
            continue
        n1 = _to_int(row.get("N1"))
        a00100 = _to_float(row.get("A00100"))  # thousands $
        n00200 = _to_int(row.get("N00200"))
        a00200 = _to_float(row.get("A00200"))
        n18500 = _to_int(row.get("N18500"))
        a18500 = _to_float(row.get("A18500"))
        n19300 = _to_int(row.get("N19300"))
        a19300 = _to_float(row.get("A19300"))
        soi_by_county[f"{s}{c}"] = {
            "irs_returns": n1,
            "irs_avg_agi": round((a00100 * 1000.0) / n1, 2) if (a00100 is not None and n1 and n1 > 0) else None,
            "irs_avg_salary": round((a00200 * 1000.0) / n00200, 2) if (a00200 is not None and n00200 and n00200 > 0) else None,
            "irs_avg_re_tax": round((a18500 * 1000.0) / n18500, 2) if (a18500 is not None and n18500 and n18500 > 0) else None,
            "irs_avg_mortgage_int": round((a19300 * 1000.0) / n19300, 2) if (a19300 is not None and n19300 and n19300 > 0) else None,
        }

    # 2) County-to-county inflow (y1_statefips='96' & y1_countyfips='000' = Total Migration-US and Foreign)
    inflow_by_county: dict[str, tuple[int, int, int]] = {}
    in_resp = client.get(IRS_MIG_INFLOW_URL)
    for row in csv.DictReader(io.StringIO(in_resp.content.decode("latin-1", errors="ignore"))):
        s = str(row.get("y2_statefips") or "").strip().zfill(2)
        c = str(row.get("y2_countyfips") or "").strip().zfill(3)
        o_s = str(row.get("y1_statefips") or "").strip().zfill(2)
        o_c = str(row.get("y1_countyfips") or "").strip().zfill(3)
        if s == st and c != "000" and o_s == "96" and o_c == "000":
            inflow_by_county[f"{s}{c}"] = (
                _to_int(row.get("n1")) or 0,
                _to_int(row.get("n2")) or 0,
                _to_int(row.get("agi")) or 0,
            )

    outflow_by_county: dict[str, tuple[int, int, int]] = {}
    out_resp = client.get(IRS_MIG_OUTFLOW_URL)
    for row in csv.DictReader(io.StringIO(out_resp.content.decode("latin-1", errors="ignore"))):
        s = str(row.get("y1_statefips") or "").strip().zfill(2)
        c = str(row.get("y1_countyfips") or "").strip().zfill(3)
        d_s = str(row.get("y2_statefips") or "").strip().zfill(2)
        d_c = str(row.get("y2_countyfips") or "").strip().zfill(3)
        if s == st and c != "000" and d_s == "96" and d_c == "000":
            outflow_by_county[f"{s}{c}"] = (
                _to_int(row.get("n1")) or 0,
                _to_int(row.get("n2")) or 0,
                _to_int(row.get("agi")) or 0,
            )

    all_geoids = sorted(set(soi_by_county) | set(inflow_by_county) | set(outflow_by_county))
    updated = 0
    with db.connection() as conn:
        for geoid in all_geoids:
            inc = soi_by_county.get(geoid) or {}
            inf = inflow_by_county.get(geoid)
            outf = outflow_by_county.get(geoid)
            net_r = (inf[0] - outf[0]) if (inf and outf) else None
            net_p = (inf[1] - outf[1]) if (inf and outf) else None
            net_a = (inf[2] - outf[2]) if (inf and outf) else None
            conn.execute(
                """
                UPDATE enrichment.county_intel
                SET irs_returns = %s,
                    irs_avg_agi = %s,
                    irs_avg_salary = %s,
                    irs_avg_re_tax = %s,
                    irs_avg_mortgage_int = %s,
                    irs_inflow_returns = %s,
                    irs_inflow_people = %s,
                    irs_inflow_agi_k = %s,
                    irs_outflow_returns = %s,
                    irs_outflow_people = %s,
                    irs_outflow_agi_k = %s,
                    irs_net_mig_returns = %s,
                    irs_net_mig_people = %s,
                    irs_net_mig_agi_k = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE county_geoid = %s
                """,
                (
                    inc.get("irs_returns"),
                    inc.get("irs_avg_agi"),
                    inc.get("irs_avg_salary"),
                    inc.get("irs_avg_re_tax"),
                    inc.get("irs_avg_mortgage_int"),
                    inf[0] if inf else None,
                    inf[1] if inf else None,
                    inf[2] if inf else None,
                    outf[0] if outf else None,
                    outf[1] if outf else None,
                    outf[2] if outf else None,
                    net_r,
                    net_p,
                    net_a,
                    prov,
                    geoid,
                ),
            )
            updated += 1
        conn.commit()
    return {"stage": "irs_soi", "state_fips": st, "counties_updated": updated}


# ---------------------------------------------------------------------------
# Stage 5: Census API (SAIPE 2023 + CBP 2022 + ZBP 2022 + Expanded ACS 5Y)
# ---------------------------------------------------------------------------
def stage_census_econ_acs(
    db: Database,
    client: PoliteHttpClient,
    *,
    state_fips: str = "37",
    census_api_key: str = "",
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    if not census_api_key:
        return {"stage": "census_econ_acs", "skipped": "CENSUS_API_KEY not configured"}
    now = datetime.now(timezone.utc)
    prov = json.dumps({"census_econ_acs": {"source": "census_api_saipe_cbp_zbp_acs5", "retrieved_at": now.isoformat()}})
    stats = {"saipe_counties": 0, "cbp_counties": 0, "zbp_zips": 0, "acs_tracts": 0}

    # 1) SAIPE 2023 (county poverty + median HH income)
    r_saipe = client.get(
        "https://api.census.gov/data/timeseries/poverty/saipe",
        params={"get": "NAME,SAEPOVRTALL_PT,SAEPOVRT0_17_PT,SAEMHI_PT", "for": "county:*", "in": f"state:{st}", "time": "2023", "key": census_api_key},
    ).json()
    with db.connection() as conn:
        hdr = r_saipe[0]
        for raw in r_saipe[1:]:
            rec = dict(zip(hdr, raw))
            geoid = f"{str(rec['state']).zfill(2)}{str(rec['county']).zfill(3)}"
            conn.execute(
                """
                UPDATE enrichment.county_intel
                SET saipe_poverty_pct_all = %s,
                    saipe_poverty_pct_under18 = %s,
                    saipe_median_hh_income = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE county_geoid = %s
                """,
                (_to_float(rec.get("SAEPOVRTALL_PT")), _to_float(rec.get("SAEPOVRT0_17_PT")), _to_int(rec.get("SAEMHI_PT")), prov, geoid),
            )
            stats["saipe_counties"] += 1
        conn.commit()

    # 2) CBP 2022 (County Business Patterns)
    r_cbp = client.get(
        "https://api.census.gov/data/2022/cbp",
        params={"get": "NAME,ESTAB,EMP,PAYANN", "for": "county:*", "in": f"state:{st}", "NAICS2017": "00", "key": census_api_key},
    ).json()
    with db.connection() as conn:
        hdr = r_cbp[0]
        for raw in r_cbp[1:]:
            rec = dict(zip(hdr, raw))
            geoid = f"{str(rec['state']).zfill(2)}{str(rec['county']).zfill(3)}"
            conn.execute(
                """
                UPDATE enrichment.county_intel
                SET cbp_establishments = %s,
                    cbp_employment = %s,
                    cbp_annual_payroll_k = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE county_geoid = %s
                """,
                (_to_int(rec.get("ESTAB")), _to_int(rec.get("EMP")), _to_int(rec.get("PAYANN")), prov, geoid),
            )
            stats["cbp_counties"] += 1
        conn.commit()

    # 3) ZBP 2022 (ZIP Business Patterns — all US ZIPs, fast batch update for loaded ZIPs!)
    r_zbp = client.get(
        "https://api.census.gov/data/2022/cbp",
        params={"get": "ESTAB,EMP,PAYANN", "for": "zipcode:*", "NAICS2017": "00", "key": census_api_key},
    ).json()
    zbp_rows: list[tuple[Any, ...]] = []
    hdr = r_zbp[0]
    for raw in r_zbp[1:]:
        rec = dict(zip(hdr, raw))
        z = str(rec.get("zip code") or rec.get("zipcode") or "").strip().zfill(5)[:5]
        if not z.isdigit() or len(z) != 5:
            continue
        estab = _to_int(rec.get("ESTAB"))
        emp = _to_int(rec.get("EMP"))
        pay_k = _to_int(rec.get("PAYANN"))
        avg_pay = int(round((pay_k * 1000.0) / emp)) if (pay_k and emp and emp > 0) else None
        zbp_rows.append((z, estab, emp, pay_k, avg_pay, prov))
    with db.connection() as conn:
        with conn.cursor() as cur:
            sql = """
                INSERT INTO enrichment.zip_intel (zip5, zbp_establishments, zbp_employment, zbp_annual_payroll_k, zbp_avg_annual_pay, provenance, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, now())
                ON CONFLICT (zip5) DO UPDATE SET
                    zbp_establishments = EXCLUDED.zbp_establishments,
                    zbp_employment = EXCLUDED.zbp_employment,
                    zbp_annual_payroll_k = EXCLUDED.zbp_annual_payroll_k,
                    zbp_avg_annual_pay = EXCLUDED.zbp_avg_annual_pay,
                    provenance = enrichment.zip_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
            """
            for i in range(0, len(zbp_rows), 2000):
                cur.executemany(sql, zbp_rows[i : i + 2000])
        conn.commit()
    stats["zbp_zips"] = len(zbp_rows)

    # 4) Expanded ACS 5-Year 2023 Tracts (Education, Broadband, 65+, Median Yr Built, Long Commute, Poverty)
    acs_vars = [
        "B15003_001E", "B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E",  # Bachelor's+
        "B28002_001E", "B28002_004E",  # Broadband
        "B01001_001E", "B01001_020E", "B01001_021E", "B01001_022E", "B01001_023E", "B01001_024E", "B01001_025E",
        "B01001_044E", "B01001_045E", "B01001_046E", "B01001_047E", "B01001_048E", "B01001_049E",  # Age 65+
        "B25035_001E",  # Median year built
        "B08303_001E", "B08303_011E", "B08303_012E", "B08303_013E",  # Commute 45+ min
        "B17001_001E", "B17001_002E",  # Poverty
    ]
    r_acs = client.get(
        "https://api.census.gov/data/2023/acs/acs5",
        params={"get": ",".join(acs_vars), "for": "tract:*", "in": f"state:{st} county:*", "key": census_api_key},
    ).json()

    def _c(rec: dict[str, Any], k: str) -> float | None:
        v = _to_float(rec.get(k))
        return None if (v is None or v <= -1_000_000) else v

    with db.connection() as conn:
        hdr = r_acs[0]
        for raw in r_acs[1:]:
            rec = dict(zip(hdr, raw))
            geoid = f"{str(rec['state']).zfill(2)}{str(rec['county']).zfill(3)}{str(rec['tract']).zfill(6)}"
            ed_tot = _c(rec, "B15003_001E")
            ed_bach = sum(_c(rec, k) or 0.0 for k in ("B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E"))
            bb_tot = _c(rec, "B28002_001E")
            bb_yes = _c(rec, "B28002_004E")
            pop_tot = _c(rec, "B01001_001E")
            age65 = sum(
                _c(rec, k) or 0.0
                for k in (
                    "B01001_020E", "B01001_021E", "B01001_022E", "B01001_023E", "B01001_024E", "B01001_025E",
                    "B01001_044E", "B01001_045E", "B01001_046E", "B01001_047E", "B01001_048E", "B01001_049E",
                )
            )
            med_yr = _to_int(_c(rec, "B25035_001E"))
            if med_yr is not None and not (1800 <= med_yr <= 2026):
                med_yr = None
            com_tot = _c(rec, "B08303_001E")
            com_long = sum(_c(rec, k) or 0.0 for k in ("B08303_011E", "B08303_012E", "B08303_013E"))
            pov_tot = _c(rec, "B17001_001E")
            pov_yes = _c(rec, "B17001_002E")
            conn.execute(
                """
                UPDATE enrichment.tract_intel
                SET acs_bachelors_plus_pct = %s,
                    acs_broadband_pct = %s,
                    acs_age_65plus_pct = %s,
                    acs_median_year_built = %s,
                    acs_long_commute_pct = %s,
                    acs_poverty_pct = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE tract_geoid = %s
                """,
                (
                    _safe_pct(ed_bach, ed_tot),
                    _safe_pct(bb_yes, bb_tot),
                    _safe_pct(age65, pop_tot),
                    med_yr,
                    _safe_pct(com_long, com_tot),
                    _safe_pct(pov_yes, pov_tot),
                    prov,
                    geoid,
                ),
            )
            stats["acs_tracts"] += 1
        conn.commit()
    return {"stage": "census_econ_acs", "state_fips": st, **stats}


# ---------------------------------------------------------------------------
# Stage 6: FHFA House Price Index (State + MSA mapped to Counties)
# ---------------------------------------------------------------------------
def stage_fhfa_hpi(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    resp = client.get(FHFA_HPI_CSV_URL)

    # Parse all-transactions quarterly HPI for State + all MSAs matching this state
    series: dict[str, dict[int, float]] = defaultdict(dict)
    place_names: dict[str, str] = {}
    for row in csv.DictReader(io.StringIO(resp.text)):
        if row.get("hpi_type") != "traditional" or row.get("hpi_flavor") != "all-transactions":
            continue
        lvl = row.get("level") or ""
        pid = (row.get("place_id") or "").strip()
        pname = (row.get("place_name") or "").strip()
        if lvl == "State" and pid == abbr:
            pass
        elif lvl == "MSA" and abbr in pname:
            pass
        else:
            continue
        yr = _to_int(row.get("yr"))
        per = _to_int(row.get("period")) or 0
        idx = _to_float(row.get("index_nsa"))
        if yr and idx:
            # keep latest quarter for each year
            key = yr * 10 + per
            prev_k = series[pid].get(yr)
            if prev_k is None or key > int(prev_k * 0 + key):
                series[pid][yr] = idx
            place_names[pid] = pname

    def _calc(yr_map: dict[int, float]) -> tuple[float | None, int | None, float | None, float | None, float | None]:
        if not yr_map:
            return (None, None, None, None, None)
        ly = max(yr_map.keys())
        lv = yr_map[ly]
        def _chg(lag: int) -> float | None:
            pv = yr_map.get(ly - lag)
            return round(((lv - pv) / pv) * 100.0, 2) if (pv and pv > 0) else None
        return (round(lv, 2), ly, _chg(1), _chg(5), _chg(10))

    st_vals = _calc(series.get(abbr, {}))
    msa_vals = {pid: (_calc(ym), place_names.get(pid, "").lower()) for pid, ym in series.items() if pid != abbr}

    now = datetime.now(timezone.utc)
    prov = json.dumps({"fhfa_hpi": {"source": "fhfa_hpi_master", "retrieved_at": now.isoformat()}})
    updated = 0
    with db.connection() as conn:
        counties = conn.execute(
            "SELECT county_geoid, county_name, hud_area_name FROM enrichment.county_intel WHERE state_fips = %s",
            (st,),
        ).fetchall()
        for co in counties:
            chosen = st_vals
            hud_name = (co.get("hud_area_name") or "").lower()
            # Match county's HUD Metro Area name to FHFA MSA name when available
            if hud_name and "msa" in hud_name:
                city_token = hud_name.split(",")[0].split("-")[0].strip()
                if len(city_token) >= 4:
                    for _pid, (vals, mname) in msa_vals.items():
                        if city_token in mname and vals[0] is not None:
                            chosen = vals
                            break
            if chosen[0] is None:
                continue
            conn.execute(
                """
                UPDATE enrichment.county_intel
                SET fhfa_hpi_latest = %s,
                    fhfa_hpi_year = %s,
                    fhfa_hpi_1y_pct = %s,
                    fhfa_hpi_5y_pct = %s,
                    fhfa_hpi_10y_pct = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE county_geoid = %s
                """,
                (*chosen, prov, co["county_geoid"]),
            )
            updated += 1
        conn.commit()
    return {"stage": "fhfa_hpi", "state_fips": st, "msas_parsed": len(msa_vals), "counties_updated": updated}


# ---------------------------------------------------------------------------
# Stage 7: EPA AQI 2024 + EPA Walkability Index + EPA Superfund NPL
# ---------------------------------------------------------------------------
def stage_epa_aqi_walk_superfund(
    db: Database,
    client: PoliteHttpClient,
    *,
    state_fips: str = "37",
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    st_name_title = STATE_FIPS_TO_NAME.get(st, "NORTH CAROLINA").title()
    now = datetime.now(timezone.utc)
    prov = json.dumps({"epa_wave2": {"source": "epa_aqi2024_walkability_superfund", "retrieved_at": now.isoformat()}})

    # 1) EPA AQI 2024 ZIP
    aqi_updated = 0
    zresp = client.get(EPA_AQI_2024_ZIP_URL)
    zf = zipfile.ZipFile(io.BytesIO(zresp.content))
    with zf.open(zf.namelist()[0]) as fh:
        aqi_rows = list(csv.DictReader(io.StringIO(fh.read().decode("utf-8", errors="ignore"))))
    with db.connection() as conn:
        county_lookup = {
            _clean_county_name(r["county_name"]): r["county_geoid"]
            for r in conn.execute(
                "SELECT county_geoid, county_name FROM enrichment.county_intel WHERE state_fips = %s AND county_name IS NOT NULL",
                (st,),
            ).fetchall()
        }
        for r in aqi_rows:
            if (r.get("State") or "").strip().lower() != st_name_title.lower():
                continue
            geoid = county_lookup.get(_clean_county_name(r.get("County")))
            if not geoid:
                continue
            days_tot = _to_int(r.get("Days with AQI")) or 0
            good_d = _to_int(r.get("Good Days")) or 0
            unh = sum(
                _to_int(r.get(k)) or 0
                for k in ("Unhealthy for Sensitive Groups Days", "Unhealthy Days", "Very Unhealthy Days", "Hazardous Days")
            )
            conn.execute(
                """
                UPDATE enrichment.county_intel
                SET aqi_median = %s,
                    aqi_max = %s,
                    aqi_p90 = %s,
                    aqi_unhealthy_days = %s,
                    aqi_pct_good_days = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE county_geoid = %s
                """,
                (
                    _to_int(r.get("Median AQI")),
                    _to_int(r.get("Max AQI")),
                    _to_int(r.get("90th Percentile AQI")),
                    unh,
                    _safe_pct(good_d, days_tot),
                    prov,
                    geoid,
                ),
            )
            aqi_updated += 1
        conn.commit()

    # 2) EPA Walkability Index (block groups aggregated to Census Tract!)
    walk_feats = _paginate_arcgis_geojson(
        client,
        EPA_WALKABILITY_URL,
        where=f"STATEFP='{st}'",
        out_fields="GEOID20,GEOID10,NatWalkInd",
        return_geometry=False,
        page_size=2000,
        max_pages=20,
    )
    by_tract: dict[str, list[float]] = defaultdict(list)
    for f in walk_feats:
        a = f.get("attributes") or {}
        g = _clean_str(a.get("GEOID20") or a.get("GEOID10"), 12)
        val = _to_float(a.get("NatWalkInd"))
        if g and len(g) >= 11 and val is not None:
            by_tract[g[:11]].append(val)
    walk_updated = 0
    with db.connection() as conn:
        for tgeoid, vals in by_tract.items():
            avg_w = round(sum(vals) / len(vals), 2)
            conn.execute(
                """
                UPDATE enrichment.tract_intel
                SET walkability_index = %s,
                    walkability_tier = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE tract_geoid = %s
                """,
                (avg_w, _walkability_tier(avg_w), prov, tgeoid),
            )
            walk_updated += 1
        conn.commit()

    # 3) EPA Superfund NPL Sites (points)
    sf_feats = _paginate_arcgis_geojson(
        client,
        EPA_SUPERFUND_URL,
        where=f"State='{st_name_title}'",
        out_fields="Site_Name,State,County,City,Status,Site_EPA_ID",
        return_geometry=True,
        page_size=1000,
        max_pages=10,
    )
    sf_loaded = 0
    with db.connection() as conn:
        for idx, f in enumerate(sf_feats):
            p = f.get("properties") or {}
            g = f.get("geometry") or {}
            coords = g.get("coordinates")
            if not coords or len(coords) < 2:
                continue
            lon, lat = _to_float(coords[0]), _to_float(coords[1])
            if lon is None or lat is None:
                continue
            epa_id = _clean_str(p.get("Site_EPA_ID"), 40) or f"sf_{idx}"
            uid = f"{st}:superfund:{epa_id}"
            conn.execute(
                """
                INSERT INTO enrichment.env_sites (
                    site_uid, state_fips, program, site_name, status, county_name, city, epa_id,
                    source_id, retrieved_at, geom
                )
                VALUES (%s, %s, 'superfund_npl', %s, %s, %s, %s, %s, 'epa_superfund_npl', now(), ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                ON CONFLICT (site_uid) DO UPDATE SET
                    site_name = EXCLUDED.site_name,
                    status = EXCLUDED.status,
                    retrieved_at = now(),
                    geom = EXCLUDED.geom
                """,
                (
                    uid,
                    st,
                    _clean_str(p.get("Site_Name"), 200),
                    _clean_str(p.get("Status"), 80),
                    _clean_str(p.get("County"), 100),
                    _clean_str(p.get("City"), 100),
                    epa_id,
                    lon,
                    lat,
                ),
            )
            sf_loaded += 1
        conn.commit()

    return {
        "stage": "epa_aqi_walk_superfund",
        "state_fips": st,
        "aqi_counties": aqi_updated,
        "walkability_tracts": walk_updated,
        "superfund_sites": sf_loaded,
    }


# ---------------------------------------------------------------------------
# Stage 8: FDIC Bank Branches + FAA US Airports
# ---------------------------------------------------------------------------
def stage_fdic_faa(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    now = datetime.now(timezone.utc)
    prov = json.dumps({"fdic_faa": {"source": "fdic_locations_and_faa_airports", "retrieved_at": now.isoformat()}})

    # 1) FDIC Bank Branches (paginated up to 10k)
    branch_counts: dict[str, int] = defaultdict(int)
    bank_certs: dict[str, set[str]] = defaultdict(set)
    offset = 0
    total_branches = 0
    while offset < 15000:
        r = client.get(
            FDIC_LOCATIONS_URL,
            params={"filters": f"STALP:{abbr}", "fields": "CERT,STCNTY,COUNTY", "limit": 1000, "offset": offset},
        ).json()
        rows = r.get("data") or []
        if not rows:
            break
        for item in rows:
            d = item.get("data") or {}
            stcnty = str(d.get("STCNTY") or "").strip().zfill(5)
            if len(stcnty) == 5 and stcnty.startswith(st):
                branch_counts[stcnty] += 1
                if d.get("CERT"):
                    bank_certs[stcnty].add(str(d["CERT"]))
                total_branches += 1
        if len(rows) < 1000:
            break
        offset += len(rows)

    with db.connection() as conn:
        for geoid, cnt in branch_counts.items():
            conn.execute(
                """
                UPDATE enrichment.county_intel
                SET fdic_county_branches = %s,
                    fdic_unique_banks = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE county_geoid = %s
                """,
                (cnt, len(bank_certs[geoid]), prov, geoid),
            )
        conn.commit()

    # 2) FAA US Airports (points + county rollup via spatial join onto tracts!)
    air_feats = _paginate_arcgis_geojson(
        client,
        FAA_AIRPORTS_URL,
        where=f"STATE='{abbr}'",
        out_fields="GLOBAL_ID,IDENT,NAME,TYPE_CODE,STATE,SERVCITY,ELEVATION,OPERSTATUS,MIL_CODE",
        return_geometry=True,
        page_size=1000,
        max_pages=10,
    )
    airports_loaded = 0
    with db.connection() as conn:
        for idx, f in enumerate(air_feats):
            p = f.get("properties") or {}
            g = f.get("geometry") or {}
            coords = g.get("coordinates")
            if not coords or len(coords) < 2:
                continue
            lon, lat = _to_float(coords[0]), _to_float(coords[1])
            if lon is None or lat is None:
                continue
            ident = _clean_str(p.get("IDENT"), 20)
            uid = f"{st}:{_clean_str(p.get('GLOBAL_ID'), 60) or ident or idx}"
            tcode = (_clean_str(p.get("TYPE_CODE"), 20) or "").upper()
            name = _clean_str(p.get("NAME"), 160) or ""
            # Major commercial / regional scheduled-service airports in NC/SE
            is_sched = bool(
                tcode == "AD"
                and (
                    "INTL" in name.upper()
                    or "INTERNATIONAL" in name.upper()
                    or "RGNL" in name.upper()
                    or "REGIONAL" in name.upper()
                    or ident in ("CLT", "RDU", "GSO", "AVL", "ILM", "FAY", "OAJ", "EWN", "PGV", "USA", "ATL", "SAV", "CHS", "GSP", "CAE", "MYR", "BNA", "MEM", "TYS", "CHA", "RIC", "ORF", "IAD", "DCA", "ROA", "CHO")
                )
            )
            conn.execute(
                """
                INSERT INTO enrichment.airports (
                    airport_uid, state_fips, state_abbr, ident, name, facility_type,
                    has_scheduled_service, elevation_ft, source_id, retrieved_at, geom
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'faa_us_airports', now(), ST_SetSRID(ST_MakePoint(%s, %s), 4326))
                ON CONFLICT (airport_uid) DO UPDATE SET
                    name = EXCLUDED.name,
                    facility_type = EXCLUDED.facility_type,
                    has_scheduled_service = EXCLUDED.has_scheduled_service,
                    retrieved_at = now(),
                    geom = EXCLUDED.geom
                """,
                (uid, st, abbr, ident, name, tcode, is_sched, _to_int(p.get("ELEVATION")), lon, lat),
            )
            airports_loaded += 1

        # Roll up airport counts to county_intel via tract_intel geometries
        conn.execute(
            """
            UPDATE enrichment.county_intel AS ci
            SET airport_count = COALESCE(sub.tot, 0),
                scheduled_airport_count = COALESCE(sub.sched, 0),
                heliport_count = COALESCE(sub.heli, 0),
                provenance = ci.provenance || %s::jsonb,
                updated_at = now()
            FROM (
                SELECT
                    (ti.state_fips || ti.county_fips) AS county_geoid,
                    COUNT(DISTINCT a.airport_uid)::int AS tot,
                    COUNT(DISTINCT a.airport_uid) FILTER (WHERE a.has_scheduled_service IS TRUE)::int AS sched,
                    COUNT(DISTINCT a.airport_uid) FILTER (WHERE a.facility_type = 'HP')::int AS heli
                FROM enrichment.airports AS a
                JOIN enrichment.tract_intel AS ti
                  ON ti.state_fips = a.state_fips
                 AND ti.geom IS NOT NULL
                 AND ST_Intersects(ti.geom, a.geom)
                WHERE a.state_fips = %s
                GROUP BY ti.state_fips, ti.county_fips
            ) AS sub
            WHERE ci.county_geoid = sub.county_geoid
            """,
            (prov, st),
        )
        conn.commit()
    return {
        "stage": "fdic_faa",
        "state_fips": st,
        "fdic_branches": total_branches,
        "fdic_counties": len(branch_counts),
        "faa_airports": airports_loaded,
    }


# ---------------------------------------------------------------------------
# Stage 9: OpenFEMA v3 NFIP Flood Claims (Tract-Grain Historical Payouts)
# ---------------------------------------------------------------------------
def stage_openfema_nfip(
    db: Database,
    client: PoliteHttpClient,
    *,
    state_fips: str = "37",
    max_pages: int = 120,
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    abbr = STATE_FIPS_TO_ABBR.get(st, "NC")
    cutoff_5y = date.today().year - 5
    agg: dict[str, dict[str, Any]] = {}
    skip = 0
    total_claims = 0
    for _ in range(max_pages):
        resp = client.get(
            OPENFEMA_NFIP_CLAIMS_URL,
            params={
                "$filter": f"state eq '{abbr}' and yearOfLoss ge 2010",
                "$top": 1000,
                "$skip": skip,
            },
        )
        batch = resp.json().get("NfipClaims") or []
        if not batch:
            break
        for c in batch:
            tr = _clean_str(c.get("censusTract"), 11)
            if not tr or len(tr) != 11 or not tr.startswith(st):
                continue
            paid = (
                (_to_float(c.get("amountPaidOnBuildingClaim")) or 0.0)
                + (_to_float(c.get("amountPaidOnContentsClaim")) or 0.0)
                + (_to_float(c.get("amountPaidOnIncreasedCostOfComplianceClaim")) or 0.0)
            )
            yr = _to_int(c.get("yearOfLoss"))
            d = agg.setdefault(tr, {"cnt": 0, "paid": 0.0, "c5": 0, "max_yr": None})
            d["cnt"] += 1
            d["paid"] += paid
            if yr and yr >= cutoff_5y:
                d["c5"] += 1
            if yr and (d["max_yr"] is None or yr > d["max_yr"]):
                d["max_yr"] = yr
            total_claims += 1
        if len(batch) < 1000:
            break
        skip += len(batch)

    now = datetime.now(timezone.utc)
    prov = json.dumps({"openfema_nfip": {"source": "openfema_v3_nfip_claims", "retrieved_at": now.isoformat()}})
    tracts_updated = 0
    with db.connection() as conn:
        for tr, d in agg.items():
            avg_p = round(d["paid"] / d["cnt"], 2) if d["cnt"] > 0 else None
            cur = conn.execute(
                """
                UPDATE enrichment.tract_intel
                SET nfip_claim_count = %s,
                    nfip_total_paid_usd = %s,
                    nfip_avg_paid_usd = %s,
                    nfip_claims_last_5y = %s,
                    nfip_latest_claim_year = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE tract_geoid = %s
                """,
                (d["cnt"], round(d["paid"], 2), avg_p, d["c5"], d["max_yr"], prov, tr),
            )
            tracts_updated += max(cur.rowcount, 0)
        conn.commit()
    return {"stage": "openfema_nfip", "state_fips": st, "claims_scanned": total_claims, "tracts_updated": tracts_updated}


# ---------------------------------------------------------------------------
# Stage 10: Zillow Research Public CSVs (ZIP-Level ZHVI & ZORI)
# ---------------------------------------------------------------------------
def _parse_zillow_zip_csv(text: str, allowed_states: set[str]) -> dict[str, dict[str, Any]]:
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header:
        return {}
    date_cols = [(i, h) for i, h in enumerate(header) if re.match(r"^\d{4}-\d{2}-\d{2}$", h)]
    if not date_cols:
        return {}
    idx_zip = header.index("RegionName")
    idx_st = header.index("State") if "State" in header else header.index("StateName")
    out: dict[str, dict[str, Any]] = {}
    for row in reader:
        if len(row) <= idx_st:
            continue
        st_abbr = row[idx_st].strip().upper()
        if allowed_states and st_abbr not in allowed_states:
            continue
        z = row[idx_zip].strip().zfill(5)[:5]
        if not z.isdigit() or len(z) != 5:
            continue
        # Walk backwards from newest date to find latest non-empty value
        latest_pos = None
        for pos in range(len(date_cols) - 1, -1, -1):
            col_i, dt_s = date_cols[pos]
            if col_i < len(row) and row[col_i].strip():
                val = _to_float(row[col_i])
                if val and val > 0:
                    latest_pos = (pos, dt_s, val)
                    break
        if not latest_pos:
            continue
        pos, dt_s, val = latest_pos
        v_1y = _to_float(row[date_cols[pos - 12][0]]) if pos >= 12 else None
        v_5y = _to_float(row[date_cols[pos - 60][0]]) if pos >= 60 else None
        out[z] = {
            "latest": round(val, 2),
            "as_of": dt_s,
            "chg_1y": round(((val - v_1y) / v_1y) * 100.0, 2) if (v_1y and v_1y > 0) else None,
            "chg_5y": round(((val - v_5y) / v_5y) * 100.0, 2) if (v_5y and v_5y > 0) else None,
        }
    return out


def stage_zillow_research(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    allowed = set(STATE_FIPS_TO_ABBR.values())  # Load NC + GA/SC/TN/VA together in one pass!
    zhvi = _parse_zillow_zip_csv(client.get(ZILLOW_ZHVI_ZIP_URL).text, allowed)
    zori = _parse_zillow_zip_csv(client.get(ZILLOW_ZORI_ZIP_URL).text, allowed)
    all_zips = sorted(set(zhvi) | set(zori))
    now = datetime.now(timezone.utc)
    prov = json.dumps({"zillow_research": {"source": "zillow_public_zhvi_zori", "retrieved_at": now.isoformat()}})
    rows = []
    for z in all_zips:
        hv = zhvi.get(z) or {}
        or_ = zori.get(z) or {}
        rows.append(
            (
                z,
                hv.get("latest"),
                hv.get("as_of"),
                hv.get("chg_1y"),
                hv.get("chg_5y"),
                or_.get("latest"),
                or_.get("as_of"),
                or_.get("chg_1y"),
                prov,
            )
        )
    sql = """
        INSERT INTO enrichment.zip_intel (
            zip5, zhvi_latest, zhvi_as_of, zhvi_1y_pct, zhvi_5y_pct,
            zori_latest, zori_as_of, zori_1y_pct, provenance, updated_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
        ON CONFLICT (zip5) DO UPDATE SET
            zhvi_latest = COALESCE(EXCLUDED.zhvi_latest, enrichment.zip_intel.zhvi_latest),
            zhvi_as_of = COALESCE(EXCLUDED.zhvi_as_of, enrichment.zip_intel.zhvi_as_of),
            zhvi_1y_pct = COALESCE(EXCLUDED.zhvi_1y_pct, enrichment.zip_intel.zhvi_1y_pct),
            zhvi_5y_pct = COALESCE(EXCLUDED.zhvi_5y_pct, enrichment.zip_intel.zhvi_5y_pct),
            zori_latest = COALESCE(EXCLUDED.zori_latest, enrichment.zip_intel.zori_latest),
            zori_as_of = COALESCE(EXCLUDED.zori_as_of, enrichment.zip_intel.zori_as_of),
            zori_1y_pct = COALESCE(EXCLUDED.zori_1y_pct, enrichment.zip_intel.zori_1y_pct),
            provenance = enrichment.zip_intel.provenance || EXCLUDED.provenance,
            updated_at = now()
    """
    with db.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(rows), 1000):
                cur.executemany(sql, rows[i : i + 1000])
        conn.commit()
    return {"stage": "zillow_research", "zhvi_zips": len(zhvi), "zori_zips": len(zori), "zips_upserted": len(rows)}


# ---------------------------------------------------------------------------
# Stage 11: Local Propzilla Distress Index (Tract Scores)
# ---------------------------------------------------------------------------
def stage_local_distress(db: Database, *, seeds_dir: Path, state_fips: str = "37") -> dict[str, Any]:
    pq = seeds_dir / "distress_scores.parquet"
    if not pq.exists():
        return {"stage": "local_distress", "skipped": f"missing {pq}"}
    st = state_fips.zfill(2)
    rows = duckdb.sql(
        f"""
        SELECT tract_geoid, AVG(score) AS score, AVG(score_percentile) AS pct, MAX(n_components) AS ncomp
        FROM read_parquet('{pq}')
        WHERE state_fips = '{st}' AND tract_geoid IS NOT NULL AND score IS NOT NULL
        GROUP BY tract_geoid
        """
    ).fetchall()
    now = datetime.now(timezone.utc)
    prov = json.dumps({"distress_index": {"source": "propzilla_distress_v1", "retrieved_at": now.isoformat()}})
    updated = 0
    with db.connection() as conn:
        for tr, sc, pct, ncomp in rows:
            cur = conn.execute(
                """
                UPDATE enrichment.tract_intel
                SET distress_score = %s,
                    distress_percentile = %s,
                    distress_n_components = %s,
                    provenance = provenance || %s::jsonb,
                    updated_at = now()
                WHERE tract_geoid = %s
                """,
                (round(float(sc), 2), round(float(pct), 2) if pct is not None else None, int(ncomp) if ncomp is not None else None, prov, str(tr)),
            )
            updated += max(cur.rowcount, 0)
        conn.commit()
    return {"stage": "local_distress", "state_fips": st, "tracts_updated": updated}


# ---------------------------------------------------------------------------
# Stage 12: Local Propzilla Data Center Sites
# ---------------------------------------------------------------------------
def stage_local_data_centers(db: Database, *, seeds_dir: Path, state_fips: str = "37") -> dict[str, Any]:
    pq = seeds_dir / "data_center_sites.parquet"
    if not pq.exists():
        return {"stage": "local_data_centers", "skipped": f"missing {pq}"}
    rows = duckdb.sql(
        f"""
        SELECT site_id, state, county_fips, name, operator, site_kind, stage_bucket,
               highest_kind, acres, operating_date, construction_date, n_records, lat, lon
        FROM read_parquet('{pq}')
        WHERE state IN ('NC', 'GA', 'SC', 'TN', 'VA')
        """
    ).fetchall()
    loaded = 0
    with db.connection() as conn:
        for r in rows:
            site_id, st_abbr, cf, name, op, skind, sbuck, hkind, acres, op_dt, con_dt, nrec, lat, lon = r
            sfips = STATE_ABBR_TO_FIPS.get(str(st_abbr or "").upper())
            cf_clean = str(cf or "").strip()[-3:].zfill(3) if cf else None
            has_pt = lat is not None and lon is not None and -90 <= float(lat) <= 90 and -180 <= float(lon) <= 180
            conn.execute(
                """
                INSERT INTO enrichment.data_center_sites (
                    site_id, state_fips, state_abbr, county_fips, name, operator,
                    site_kind, stage_bucket, highest_kind, acres, operating_date,
                    construction_date, n_records, retrieved_at, geom
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(),
                    CASE WHEN %s THEN ST_SetSRID(ST_MakePoint(%s, %s), 4326) ELSE NULL END
                )
                ON CONFLICT (site_id) DO UPDATE SET
                    name = EXCLUDED.name,
                    operator = EXCLUDED.operator,
                    stage_bucket = EXCLUDED.stage_bucket,
                    acres = EXCLUDED.acres,
                    geom = EXCLUDED.geom,
                    retrieved_at = now()
                """,
                (
                    str(site_id),
                    sfips,
                    _clean_str(st_abbr, 2),
                    cf_clean,
                    _clean_str(name, 200),
                    _clean_str(op, 160),
                    _clean_str(skind, 60),
                    _clean_str(sbuck, 60),
                    _clean_str(hkind, 60),
                    _to_float(acres),
                    _clean_str(op_dt, 30),
                    _clean_str(con_dt, 30),
                    _to_int(nrec),
                    has_pt,
                    float(lon) if has_pt else 0.0,
                    float(lat) if has_pt else 0.0,
                ),
            )
            loaded += 1
        # Update county_intel.data_center_count for target state
        conn.execute(
            """
            UPDATE enrichment.county_intel AS ci
            SET data_center_count = sub.cnt, updated_at = now()
            FROM (
                SELECT (state_fips || county_fips) AS county_geoid, COUNT(*)::int AS cnt
                FROM enrichment.data_center_sites
                WHERE state_fips IS NOT NULL AND county_fips IS NOT NULL
                GROUP BY state_fips, county_fips
            ) AS sub
            WHERE ci.county_geoid = sub.county_geoid
            """
        )
        conn.commit()
    return {"stage": "local_data_centers", "se_sites_loaded": loaded}


# ---------------------------------------------------------------------------
# Stage 13: Local SEC EDGAR ABS-EE CMBS Commercial Loans & Properties
# ---------------------------------------------------------------------------
def stage_local_cmbs(db: Database, *, seeds_dir: Path, state_fips: str = "37") -> dict[str, Any]:
    props_pq = seeds_dir / "cmbs_properties.parquet"
    loans_pq = seeds_dir / "cmbs_loans.parquet"
    if not props_pq.exists() or not loans_pq.exists():
        return {"stage": "local_cmbs", "skipped": f"missing CMBS parquet in {seeds_dir}"}

    rows = duckdb.sql(
        f"""
        SELECT
            p.CIK, p.LOAN_ID, l.DEAL_NAME, l.LOAN_NAME,
            p.PROPERTY_NAME, p.PROPERTY_ADDRESS, p.PROPERTY_CITY, p.PROPERTY_STATE, p.PROPERTY_ZIP,
            p.PROPERTY_TYPE, p.YEAR_BUILT, p.NET_RENTABLE_SF, p.NUMBER_OF_UNITS,
            p.APPRAISED_VALUE, p.ALLOCATED_LOAN_AMOUNT,
            l.ORIGINAL_BALANCE, l.CURRENT_BALANCE, l.NOTE_RATE,
            CAST(l.MATURITY_DATE AS VARCHAR) AS MATURITY_DATE,
            CAST(l.ORIGINATION_DATE AS VARCHAR) AS ORIGINATION_DATE,
            l.IS_INTEREST_ONLY, l.PAYMENT_STATUS, l.IS_ON_WATCHLIST, l.IS_SPECIALLY_SERVICED,
            l.BORROWER_NAME, l.SPONSOR_NAME, p.CURRENT_NOI, p.CURRENT_OCCUPANCY
        FROM read_parquet('{props_pq}') AS p
        LEFT JOIN read_parquet('{loans_pq}') AS l
          ON l.CIK = p.CIK AND l.LOAN_ID = p.LOAN_ID
        WHERE UPPER(TRIM(p.PROPERTY_STATE)) IN ('NC', 'GA', 'SC', 'TN', 'VA')
        """
    ).fetchall()

    def _pdate(v: Any) -> str | None:
        s = _clean_str(v, 20)
        if not s:
            return None
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
        return m.group(1) if m else None

    batch: list[tuple[Any, ...]] = []
    seen_uids: set[str] = set()
    for r in rows:
        (
            cik, loan_id, deal_name, loan_name, prop_name, prop_addr, prop_city, prop_st, prop_zip,
            prop_type, yr_built, nrsf, units, app_val, alloc_amt, orig_bal, curr_bal, note_rate,
            mat_dt, orig_dt, is_io, pay_stat, is_wl, is_ss, borrower, sponsor, curr_noi, curr_occ,
        ) = r
        st_abbr = str(prop_st or "").strip().upper()[:2]
        sfips = STATE_ABBR_TO_FIPS.get(st_abbr)
        if not sfips:
            continue
        zip5 = re.sub(r"[^0-9]", "", str(prop_zip or ""))[:5] or None
        norm_addr = normalize_address(str(prop_addr or "")) if prop_addr else None
        raw_key = f"{cik}|{loan_id}|{prop_addr or ''}|{prop_name or ''}|{zip5 or ''}"
        uid = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:32]
        if uid in seen_uids:
            continue
        seen_uids.add(uid)
        yb = _to_int(yr_built)
        if yb is not None and not (1700 <= yb <= 2030):
            yb = None
        occ = _to_float(curr_occ)
        if occ is not None and occ <= 1.0:
            occ = round(occ * 100.0, 2)
        if occ is not None:
            occ = max(0.0, min(100.0, round(occ, 2)))
        nr = _to_float(note_rate)
        if nr is not None and nr < 1.0:
            nr = round(nr * 100.0, 4)
        batch.append(
            (
                uid, _clean_str(cik, 40), _clean_str(loan_id, 80), _clean_str(deal_name, 160), _clean_str(loan_name, 160),
                _clean_str(prop_name, 200), _clean_str(prop_addr, 240), norm_addr, _clean_str(prop_city, 100),
                st_abbr, sfips, zip5, _clean_str(prop_type, 80), yb, _to_float(nrsf), _to_int(units),
                _to_float(app_val), _to_float(alloc_amt), _to_float(orig_bal), _to_float(curr_bal), nr,
                _pdate(mat_dt), _pdate(orig_dt),
                bool(is_io) if is_io is not None else None,
                _clean_str(pay_stat, 80),
                bool(is_wl) if is_wl is not None else None,
                bool(is_ss) if is_ss is not None else None,
                _clean_str(borrower, 200), _clean_str(sponsor, 200), _to_float(curr_noi), occ,
            )
        )

    sql = """
        INSERT INTO enrichment.cmbs_properties (
            cmbs_prop_uid, cik, loan_id, deal_name, loan_name,
            property_name, property_address, normalized_address, property_city,
            property_state, state_fips, property_zip5, property_type, year_built,
            net_rentable_sf, number_of_units, appraised_value, allocated_loan_amount,
            original_balance, current_balance, note_rate, maturity_date, origination_date,
            is_interest_only, payment_status, is_on_watchlist, is_specially_serviced,
            borrower_name, sponsor_name, current_noi, current_occupancy, retrieved_at
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now()
        )
        ON CONFLICT (cmbs_prop_uid) DO UPDATE SET
            current_balance = EXCLUDED.current_balance,
            is_on_watchlist = EXCLUDED.is_on_watchlist,
            is_specially_serviced = EXCLUDED.is_specially_serviced,
            current_noi = EXCLUDED.current_noi,
            current_occupancy = EXCLUDED.current_occupancy,
            retrieved_at = now()
    """
    matched = 0
    st = state_fips.zfill(2)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        with conn.cursor() as cur:
            for i in range(0, len(batch), 1000):
                cur.executemany(sql, batch[i : i + 1000])
        # Match NC CMBS properties directly to core.parcels via exact normalized_address + zip5
        cur = conn.execute(
            """
            UPDATE enrichment.cmbs_properties AS cm
            SET canonical_id = sub.canonical_id,
                match_method = 'exact_norm_addr_zip'
            FROM (
                SELECT DISTINCT ON (cm2.cmbs_prop_uid)
                    cm2.cmbs_prop_uid, p.canonical_id
                FROM enrichment.cmbs_properties AS cm2
                JOIN core.parcels AS p
                  ON p.state_fips = cm2.state_fips
                 AND p.situs_zip5 = cm2.property_zip5
                 AND p.normalized_address = cm2.normalized_address
                WHERE cm2.state_fips = %s
                  AND cm2.normalized_address IS NOT NULL
                  AND cm2.property_zip5 IS NOT NULL
                ORDER BY cm2.cmbs_prop_uid, p.assessed_total DESC NULLS LAST
            ) AS sub
            WHERE cm.cmbs_prop_uid = sub.cmbs_prop_uid
            """,
            (st,),
        )
        matched = max(cur.rowcount, 0)
        conn.commit()
    return {"stage": "local_cmbs", "se_cmbs_loaded": len(batch), "nc_parcel_matched": matched}


# ---------------------------------------------------------------------------
# Stage 14: County-by-County Wave 2 Parcel Spatial Joins (Airports, Superfund, DC, CMBS)
# ---------------------------------------------------------------------------
def stage_parcel_wave2_spatial(
    db: Database,
    *,
    state_fips: str = "37",
    county_fips: str | None = None,
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        if county_fips:
            counties = [county_fips.zfill(3)]
        else:
            counties = [
                r["county_fips"]
                for r in conn.execute(
                    "SELECT DISTINCT county_fips FROM enrichment.parcel_intel WHERE state_fips = %s ORDER BY county_fips",
                    (st,),
                ).fetchall()
            ]

    enriched_total = 0
    for cf in counties:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            cur = conn.execute(
                """
                UPDATE enrichment.parcel_intel AS pi
                SET nearest_airport_mi = sub.air_mi,
                    nearest_airport_name = sub.air_name,
                    nearest_scheduled_airport_mi = sub.sair_mi,
                    nearest_scheduled_airport_name = sub.sair_name,
                    has_superfund_nearby = (sub.sf_mi IS NOT NULL AND sub.sf_mi <= 2.0),
                    nearest_superfund_mi = sub.sf_mi,
                    nearest_superfund_name = sub.sf_name,
                    nearest_data_center_mi = sub.dc_mi,
                    nearest_data_center_name = sub.dc_name,
                    nearest_data_center_stage = sub.dc_stage,
                    updated_at = now()
                FROM (
                    SELECT
                        p.canonical_id,
                        ROUND((ST_Distance(p.centroid::geography, a.geom::geography) / 1609.344)::numeric, 2) AS air_mi,
                        a.name AS air_name,
                        ROUND((ST_Distance(p.centroid::geography, sa.geom::geography) / 1609.344)::numeric, 2) AS sair_mi,
                        sa.name AS sair_name,
                        ROUND((ST_Distance(p.centroid::geography, sf.geom::geography) / 1609.344)::numeric, 2) AS sf_mi,
                        sf.site_name AS sf_name,
                        ROUND((ST_Distance(p.centroid::geography, dc.geom::geography) / 1609.344)::numeric, 2) AS dc_mi,
                        dc.name AS dc_name,
                        dc.stage_bucket AS dc_stage
                    FROM core.parcels AS p
                    LEFT JOIN LATERAL (
                        SELECT name, geom FROM enrichment.airports
                        WHERE state_fips = %s
                        ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS a ON p.centroid IS NOT NULL
                    LEFT JOIN LATERAL (
                        SELECT name, geom FROM enrichment.airports
                        WHERE state_fips = %s AND has_scheduled_service IS TRUE
                        ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS sa ON p.centroid IS NOT NULL
                    LEFT JOIN LATERAL (
                        SELECT site_name, geom FROM enrichment.env_sites
                        WHERE state_fips = %s AND program = 'superfund_npl'
                        ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS sf ON p.centroid IS NOT NULL
                    LEFT JOIN LATERAL (
                        SELECT name, stage_bucket, geom FROM enrichment.data_center_sites
                        WHERE geom IS NOT NULL
                        ORDER BY geom <-> p.centroid LIMIT 1
                    ) AS dc ON p.centroid IS NOT NULL
                    WHERE p.state_fips = %s AND p.county_fips = %s AND p.centroid IS NOT NULL
                ) AS sub
                WHERE pi.canonical_id = sub.canonical_id
                """,
                (st, st, st, st, cf),
            )
            enriched_total += max(cur.rowcount, 0)
            conn.commit()
            print(f"  [wave2_spatial] {st}-{cf}: {max(cur.rowcount, 0)} parcels updated", flush=True)

    # Sync matched CMBS commercial loans onto parcel_intel
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        cmbs_cur = conn.execute(
            """
            UPDATE enrichment.parcel_intel AS pi
            SET has_cmbs_loan = TRUE,
                cmbs_deal_name = sub.deal_name,
                cmbs_loan_balance = COALESCE(sub.allocated_loan_amount, sub.current_balance),
                cmbs_note_rate = sub.note_rate,
                cmbs_maturity_date = sub.maturity_date,
                cmbs_is_watchlist = sub.is_on_watchlist,
                cmbs_is_specially_serviced = sub.is_specially_serviced,
                cmbs_borrower_name = sub.borrower_name,
                cmbs_sponsor_name = sub.sponsor_name,
                cmbs_current_noi = sub.current_noi,
                cmbs_occupancy = sub.current_occupancy,
                updated_at = now()
            FROM (
                SELECT DISTINCT ON (canonical_id)
                    canonical_id, deal_name, allocated_loan_amount, current_balance, note_rate,
                    maturity_date, is_on_watchlist, is_specially_serviced,
                    borrower_name, sponsor_name, current_noi, current_occupancy
                FROM enrichment.cmbs_properties
                WHERE state_fips = %s AND canonical_id IS NOT NULL
                ORDER BY canonical_id, COALESCE(allocated_loan_amount, current_balance) DESC NULLS LAST
            ) AS sub
            WHERE pi.canonical_id = sub.canonical_id
            """,
            (st,),
        )
        cmbs_synced = max(cmbs_cur.rowcount, 0)
        conn.commit()

    return {
        "stage": "parcel_wave2_spatial",
        "state_fips": st,
        "counties_processed": len(counties),
        "parcels_updated": enriched_total,
        "cmbs_parcels_synced": cmbs_synced,
    }


def run_wave2_pipeline(
    db: Database,
    *,
    state_fips: str = "37",
    stages: list[str] | None = None,
    county_fips: str | None = None,
    seeds_dir: Path | None = None,
    census_api_key: str = "",
    user_agent: str = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)",
) -> dict[str, Any]:
    all_stages = [
        "census_pep",
        "census_bps",
        "bls_qcew",
        "irs_soi",
        "census_econ_acs",
        "fhfa_hpi",
        "epa_aqi_walk_superfund",
        "fdic_faa",
        "openfema_nfip",
        "zillow_research",
        "local_distress",
        "local_data_centers",
        "local_cmbs",
        "parcel_wave2_spatial",
    ]
    selected = stages if stages else all_stages
    sdir = seeds_dir or Path("/data/seeds/wave2")
    results: dict[str, Any] = {"state_fips": state_fips.zfill(2), "stages": {}}

    with PoliteHttpClient(user_agent=user_agent, timeout_sec=90.0, min_interval_sec=0.12) as client:
        for stg in selected:
            t0 = time.monotonic()
            if stg == "census_pep":
                res = stage_census_pep(db, client, state_fips=state_fips)
            elif stg == "census_bps":
                res = stage_census_bps(db, client, state_fips=state_fips)
            elif stg == "bls_qcew":
                res = stage_bls_qcew(db, client, state_fips=state_fips)
            elif stg == "irs_soi":
                res = stage_irs_soi(db, client, state_fips=state_fips)
            elif stg == "census_econ_acs":
                res = stage_census_econ_acs(db, client, state_fips=state_fips, census_api_key=census_api_key)
            elif stg == "fhfa_hpi":
                res = stage_fhfa_hpi(db, client, state_fips=state_fips)
            elif stg == "epa_aqi_walk_superfund":
                res = stage_epa_aqi_walk_superfund(db, client, state_fips=state_fips)
            elif stg == "fdic_faa":
                res = stage_fdic_faa(db, client, state_fips=state_fips)
            elif stg == "openfema_nfip":
                res = stage_openfema_nfip(db, client, state_fips=state_fips)
            elif stg == "zillow_research":
                res = stage_zillow_research(db, client, state_fips=state_fips)
            elif stg == "local_distress":
                res = stage_local_distress(db, seeds_dir=sdir, state_fips=state_fips)
            elif stg == "local_data_centers":
                res = stage_local_data_centers(db, seeds_dir=sdir, state_fips=state_fips)
            elif stg == "local_cmbs":
                res = stage_local_cmbs(db, seeds_dir=sdir, state_fips=state_fips)
            elif stg == "parcel_wave2_spatial":
                res = stage_parcel_wave2_spatial(db, state_fips=state_fips, county_fips=county_fips)
            else:
                res = {"stage": stg, "error": f"Unknown stage: {stg}"}
            res["elapsed_s"] = round(time.monotonic() - t0, 2)
            results["stages"][stg] = res
            print(json.dumps({stg: res}, default=str), flush=True)
    return results
