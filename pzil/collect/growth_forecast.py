"""Wave 5: NC 2–3 Year Predictive Growth, Incoming Wealth Shift, Jobs & Retail Pipeline ($0).

Ingests 6 official NC future-development feeds (all 100 NC counties via DEQ Stormwater + Wake,
Union, Apex/Triangle municipal residential & nonresidential trackers), classifies every planned
project into 3 predictive pillars:
  1. `residential_neighborhood` (subdivisions, multifamily, builder land banks -> population & wealth shift)
  2. `commercial_jobs` / `industrial_jobs` (offices, plants, logistics, biotech -> new jobs & wages)
  3. `retail_gravity` (shopping centers, QSRs, grocery, car washes -> traffic & retail magnetism)

Then computes a precomputed 2–3 Year Submarket Forecast (`enrichment.zip_growth_forecast_2_3yr`)
for every NC ZIP code combining incoming roofs, wealth-tier calibration (luxury/move-up vs.
volume builders + 24m new-home permit valuation vs. baseline tract median income), net new jobs
(estimated commercial/industrial jobs minus 2026 NC WARN layoffs), retail pipeline, and funded
NCDOT 2026–2035 STIP highway corridors.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from pzil.db import Database

log = logging.getLogger("pzil.collect.growth_forecast")

NC_STATE_SW_URL = "https://services2.arcgis.com/kCu40SDxsCGcuUWO/arcgis/rest/services/STATE_Stormwater_Permits/FeatureServer/0/query"
NC_NPDES_SW_URL = "https://services2.arcgis.com/kCu40SDxsCGcuUWO/arcgis/rest/services/NPDES_Stormwater_Permits/FeatureServer/0/query"
WAKE_RES_URL = "https://services2.arcgis.com/oqISN6Dt6ax5xklN/arcgis/rest/services/Residential_Developments_in_Wake_County/FeatureServer/0/query"
WAKE_DEV_URL = "https://maps.wakegov.com/arcgis/rest/services/Planning/Wake_County_Development/FeatureServer/0/query"
NONRES_URL = "https://services1.arcgis.com/nry3yyvaEfskMEXA/arcgis/rest/services/NonResidential_Data/FeatureServer/0/query"
ACTIVE_DEV_2026_URL = "https://services1.arcgis.com/gqTCvanrwF2z2HEu/arcgis/rest/services/Active_Developments_2026/FeatureServer/0/query"
UNION_REZ_URL = "https://services2.arcgis.com/Z7YhSKLuj0a3XHN6/arcgis/rest/services/Union_County_Rezonings_2017_to_Present/FeatureServer/0/query"

_LUXURY_BUILDERS_RE = re.compile(
    r"\b(TOLL BROTHERS|TRI POINTE|DAVID WEEKLEY|ASHTON WOODS|JOHN WIELAND|SAUSSY BURBANK|"
    r"WEEKLEY HOMES|ARTHUR RUTENBERG|CUSTOM HOME|ESTATE HOMES|LUXURY|COUNTRY CLUB|GOLF CLUB|WATERFRONT)\b",
    re.IGNORECASE,
)
_MOVEUP_BUILDERS_RE = re.compile(
    r"\b(PULTE|TAYLOR MORRISON|MATTAMY|MERITAGE|M/I HOMES|MI HOMES|STANLEY MARTIN|"
    r"SHEA HOMES|DREAM FINDERS|CHESMAR|BEAZER|KOVAL|GARMAN|HOMES BY DICKERSON|PRESTON)\b",
    re.IGNORECASE,
)
_VOLUME_BUILDERS_RE = re.compile(
    r"\b(D\.?R\.? HORTON|DR HORTON|LENNAR|LGI HOMES|NVR|RYAN HOMES|SMITH DOUGLAS|KB HOME|"
    r"EASTWOOD HOMES|TRUE HOMES|CLAYTON|CENTURY COMMUNITIES|STARLIGHT|AFFORDABLE|LIHTC|WORKFORCE|APARTMENT|TOWNHOME)\b",
    re.IGNORECASE,
)

_RETAIL_RE = re.compile(
    r"\b(RETAIL|SHOPPING|PLAZA|MARKETPLACE|GROCERY|PUBLIX|HARRIS TEETER|WALMART|TARGET|COSTCO|ALDI|LIDL|WEGMANS|FOOD LION|"
    r"WAWA|SHEETZ|QUIKTRIP|CIRCLE K|CHICK-?FIL-?A|STARBUCKS|MCDONALD|BOJANGLES|COOK ?OUT|WENDY|TACO BELL|CHIPOTLE|"
    r"RESTAURANT|QSR|CAR ?WASH|DRIVE.?THRU|OUTPARCEL|COFFEE|HOTEL|MARRIOTT|HILTON|HAMPTON INN|SELF.?STORAGE|STORAGE|PHARMACY|CVS|WALGREENS|DOLLAR)\b",
    re.IGNORECASE,
)
_IND_JOBS_RE = re.compile(
    r"\b(INDUSTRIAL|WAREHOUSE|LOGISTICS|DISTRIBUTION|MANUFACTUR|PLANT|FACTORY|BIOTECH|PHARMA|LAB|LIFE SCIENCE|"
    r"DATA CENTER|CAMPUS|HEADQUARTERS|HQ\b|BUSINESS PARK|COMMERCE PARK|TECH PARK|CORPORATE|FLEX SPACE|COLD STORAGE|AVIATION|AEROSPACE|SEMI.?CONDUCTOR|BATTERY|AUTO PLANT)\b",
    re.IGNORECASE,
)
_RES_RE = re.compile(
    r"\b(SUBDIVISION|RESIDENTIAL|SINGLE.?FAMILY|TOWNHOME|TOWNHOUSE|APARTMENT|MULTIFAMILY|MULTI.?FAMILY|"
    r"PHASE \d|ESTATES|PRESERVE|RESERVE|COMMONS|CROSSING|LANDING|VILLAGE|MEADOWS|RIDGE|WOODS|CREEK|GLEN|HOMES|LOTS|DWELLING|PLANNED UNIT|PUD|BTR|BUILD TO RENT)\b",
    re.IGNORECASE,
)


def classify_project_predictive(
    name: str | None,
    description: str | None,
    developer: str | None,
    category: str | None,
    units: int | None,
    valuation: float | None,
    status: str | None,
) -> dict[str, Any]:
    """Classifies a planned project into growth_pillar, wealth_tier, est_jobs, est_residents & delivery window."""
    txt = f"{name or ''} {description or ''} {developer or ''}".strip()
    cat = (category or "").lower()
    st_low = (status or "").lower()

    # 1. Growth Pillar
    if cat in ("subdivision", "multifamily") or (units and units >= 4):
        pillar = "residential_neighborhood"
    elif cat in ("qsr_retail", "car_wash") or _RETAIL_RE.search(txt):
        pillar = "retail_gravity"
    elif cat == "industrial_logistics" or _IND_JOBS_RE.search(txt):
        pillar = "industrial_jobs"
    elif _RES_RE.search(txt) and not re.search(r"\b(OFFICE|HOSPITAL|CLINIC|SCHOOL|MEDICAL)\b", txt, re.I):
        pillar = "residential_neighborhood"
    elif re.search(r"\b(MIXED.?USE|TOWN CENTER|DOWNTOWN)\b", txt, re.I):
        pillar = "mixed_use"
    else:
        pillar = "commercial_jobs"

    # 2. Wealth Tier (for residential / mixed-use)
    wealth = "unknown"
    if pillar in ("residential_neighborhood", "mixed_use"):
        per_unit_val = (valuation / units) if (valuation and units and units > 0) else None
        if _LUXURY_BUILDERS_RE.search(txt) or (per_unit_val and per_unit_val >= 450000):
            wealth = "luxury_move_up"
        elif _MOVEUP_BUILDERS_RE.search(txt) or (per_unit_val and per_unit_val >= 280000):
            wealth = "upper_middle"
        elif _VOLUME_BUILDERS_RE.search(txt) or cat == "multifamily" or (per_unit_val and per_unit_val < 280000):
            wealth = "attainable_volume"
        else:
            wealth = "upper_middle" if cat == "subdivision" else "attainable_volume"

    # 3. Estimated Residents & Jobs
    est_res = None
    est_jobs = None
    if pillar == "residential_neighborhood":
        u = int(units) if (units and units > 0) else (25 if cat == "subdivision" else 40 if cat == "multifamily" else 18)
        mult = 2.55 if cat == "subdivision" else 1.95
        est_res = int(round(u * mult))
    elif pillar == "mixed_use":
        u = int(units) if (units and units > 0) else 60
        est_res = int(round(u * 1.95))
        est_jobs = max(25, int(round((valuation or 3_000_000) / 140_000)))
    elif pillar == "industrial_jobs":
        est_jobs = max(20, min(2500, int(round((valuation or 4_000_000) / 180_000))))
    elif pillar == "commercial_jobs":
        est_jobs = max(12, min(1500, int(round((valuation or 2_000_000) / 130_000))))
    elif pillar == "retail_gravity":
        est_jobs = max(8, min(400, int(round((valuation or 1_200_000) / 95_000))))

    # 4. Delivery Window (2–3 year horizon)
    if any(k in st_low for k in ("under construction", "issued", "active permit", "in progress", "building")):
        window = "2026–2027"
    elif any(k in st_low for k in ("approved", "active", "site plan", "final", "stormwater")):
        window = "2027–2028"
    else:
        window = "2028–2029"

    return {
        "growth_pillar": pillar,
        "wealth_tier": wealth,
        "est_jobs_created": est_jobs,
        "est_new_residents": est_res,
        "est_delivery_window": window,
    }


def _ms_to_date(val: Any) -> str | None:
    try:
        if val is None:
            return None
        if isinstance(val, (int, float)) and val > 1e10:
            return datetime.fromtimestamp(val / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        s = str(val).strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}", s):
            return s[:10]
        return None
    except Exception:
        return None


def _geom_centroid(g: dict[str, Any] | None, attrs: dict[str, Any] | None = None) -> tuple[float | None, float | None]:
    lon = lat = None
    if g:
        if g.get("x") is not None and g.get("y") is not None:
            lon, lat = float(g["x"]), float(g["y"])
        elif isinstance(g.get("rings"), list) and g["rings"] and g["rings"][0]:
            ring = g["rings"][0]
            lon = sum(pt[0] for pt in ring) / len(ring)
            lat = sum(pt[1] for pt in ring) / len(ring)
        elif isinstance(g.get("points"), list) and g["points"]:
            pts = g["points"]
            lon = sum(pt[0] for pt in pts) / len(pts)
            lat = sum(pt[1] for pt in pts) / len(pts)
    if (lon is None or lat is None) and attrs:
        if attrs.get("FAC_LONGIT") and attrs.get("FAC_LATITU"):
            try:
                lon, lat = float(attrs["FAC_LONGIT"]), float(attrs["FAC_LATITU"])
            except Exception:
                pass
    if lon is not None and lat is not None and (-85.0 <= lon <= -74.0 and 33.0 <= lat <= 37.5):
        return (lon, lat)
    return (None, None)


def _paginate_arcgis(client: httpx.Client, url: str, *, where: str = "1=1", page_size: int = 1000, max_rows: int = 25000) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    offset = 0
    while len(out) < max_rows:
        r = client.get(
            url,
            params={
                "where": where,
                "outFields": "*",
                "outSR": "4326",
                "returnGeometry": "true",
                "resultOffset": offset,
                "resultRecordCount": page_size,
                "f": "json",
            },
        )
        r.raise_for_status()
        d = r.json()
        feats = d.get("features") or []
        if not feats:
            break
        out.extend(feats)
        offset += len(feats)
        if not d.get("exceededTransferLimit") and len(feats) < page_size:
            break
    return out


def ingest_nc_future_development_feeds(db: Database) -> dict[str, Any]:
    """Ingests 6 official NC future-development feeds into `enrichment.planned_projects` ($0)."""
    t0 = time.time()
    # Map NC county names -> county_fips
    co_map: dict[str, str] = {}
    with db.connection() as conn:
        for r in conn.execute("SELECT county_fips, county_name FROM enrichment.county_intel WHERE state_fips = '37'").fetchall():
            cn = re.sub(r"\s+COUNTY$", "", (r["county_name"] or "").upper()).strip()
            co_map[cn] = r["county_fips"]

    rows_to_upsert: list[tuple[Any, ...]] = []
    counts: dict[str, int] = {}

    def _add(
        src: str,
        pnum: str,
        name: str,
        cat: str,
        status: str,
        sdate: str | None,
        dev: str | None,
        addr: str | None,
        city: str | None,
        cf: str | None,
        zip5: str | None,
        desc: str | None,
        units: int | None,
        val: float | None,
        lon: float | None,
        lat: float | None,
    ) -> None:
        uid = f"{src}_{hashlib.sha1(f'{src}|{pnum}|{name}'.encode()).hexdigest()[:16]}"
        pred = classify_project_predictive(name, desc, dev, cat, units, val, status)
        z = re.sub(r"[^0-9]", "", zip5 or "")[:5] or None
        if z and len(z) != 5:
            z = None
        rows_to_upsert.append((
            uid, src, pnum[:80] or None, "37", cf,
            name[:220], cat, status[:80] or None,
            sdate, dev[:180] if dev else None,
            addr[:200] if addr else None, city[:80] if city else None,
            desc[:500] if desc else None, units, val,
            pred["growth_pillar"], pred["wealth_tier"],
            pred["est_jobs_created"], pred["est_new_residents"], pred["est_delivery_window"],
            z, lon, lat, lon, lat,
        ))
        counts[src] = counts.get(src, 0) + 1

    with httpx.Client(follow_redirects=True, timeout=35.0, headers={"User-Agent": "pzil-collector/1.0"}) as client:
        # 1. NC DEQ Active State Stormwater Permits (2023-2026 — all 100 NC counties!)
        try:
            feats = _paginate_arcgis(client, NC_STATE_SW_URL, where="STATUS='Active' AND ISSUED >= DATE '2023-01-01'")
            for f in feats:
                a = f.get("attributes") or {}
                name = str(a.get("FACILITY") or "").strip()
                if not name:
                    continue
                lon, lat = _geom_centroid(f.get("geometry"), a)
                cf = co_map.get(str(a.get("COUNTY") or "").upper().strip())
                dev = " · ".join(x for x in (str(a.get("OWNER_NAME") or "").strip(), str(a.get("OWNER_AFFIL") or "").strip()) if x)
                cat = "subdivision" if _RES_RE.search(name) else ("qsr_retail" if _RETAIL_RE.search(name) else ("industrial_logistics" if _IND_JOBS_RE.search(name) else "commercial_mixed"))
                _add(
                    "ncdeq_state_stormwater", str(a.get("PERMIT_NO") or a.get("ObjectId") or ""),
                    name, cat, "Active Stormwater", _ms_to_date(a.get("ISSUED")),
                    dev or None, str(a.get("FACIL_ADDR") or "").strip() or None,
                    str(a.get("CITY") or "").strip() or None, cf, str(a.get("ZIP") or ""),
                    f"{a.get('PERMIT_TYP') or 'State Stormwater'} · {a.get('PROG_CATEG') or ''}",
                    None, None, lon, lat,
                )
        except Exception as exc:
            log.warning("NC_STATE_SW failed: %s", exc)

        # 2. NC DEQ Active NPDES Stormwater Permits (2023-2026 — industrial & large construction!)
        try:
            feats = _paginate_arcgis(client, NC_NPDES_SW_URL, where="STATUS='Active' AND ISSUED >= DATE '2023-01-01'")
            for f in feats:
                a = f.get("attributes") or {}
                name = str(a.get("FACILITY") or "").strip()
                if not name:
                    continue
                lon, lat = _geom_centroid(f.get("geometry"), a)
                cf = co_map.get(str(a.get("COUNTY") or "").upper().strip())
                dev = " · ".join(x for x in (str(a.get("OWNER_NAME") or "").strip(), str(a.get("OWNER_AFFIL") or "").strip()) if x)
                cat = "industrial_logistics" if _IND_JOBS_RE.search(name) else ("subdivision" if _RES_RE.search(name) else "commercial_mixed")
                _add(
                    "ncdeq_npdes_stormwater", str(a.get("PERMIT_NO") or a.get("ObjectId") or ""),
                    name, cat, "Active NPDES Stormwater", _ms_to_date(a.get("ISSUED")),
                    dev or None, str(a.get("FACIL_ADDR") or "").strip() or None,
                    str(a.get("CITY") or "").strip() or None, cf, str(a.get("ZIP") or ""),
                    f"{a.get('PERMIT_TYP') or 'NPDES Stormwater'} · {a.get('PROG_CATEG') or ''}",
                    None, None, lon, lat,
                )
        except Exception as exc:
            log.warning("NC_NPDES_SW failed: %s", exc)

        # 3. Wake County Residential Developments (765 official neighborhoods with developer contact & completion!)
        try:
            for f in _paginate_arcgis(client, WAKE_RES_URL):
                a = f.get("attributes") or {}
                name = str(a.get("sub_name") or "").strip()
                if not name:
                    continue
                lon, lat = _geom_centroid(f.get("geometry"))
                dev = " · ".join(x for x in (str(a.get("company_name") or "").strip(), str(a.get("dev_rep_name") or "").strip(), str(a.get("dev_rep_phone") or "").strip()) if x)
                st_txt = f"Complete: {a.get('sub_complete') or 'In Progress'} / Occ: {a.get('sub_occupancy') or 'TBD'}"
                _add(
                    "wake_residential_devs", str(a.get("objectid") or name),
                    name, "subdivision", st_txt, _ms_to_date(a.get("sub_date") or a.get("CreationDate")),
                    dev or None, str(a.get("sub_address") or "").strip() or None,
                    str(a.get("sub_jurisdiction") or "Wake").strip(), "183", None,
                    f"Wake County Residential Neighborhood · {st_txt}",
                    None, None, lon, lat,
                )
        except Exception as exc:
            log.warning("WAKE_RES failed: %s", exc)

        # 4. Wake County Development Cases (408 subdivisions with exact PROPOSED_NO_LOTS & acres!)
        try:
            for f in _paginate_arcgis(client, WAKE_DEV_URL):
                a = f.get("attributes") or {}
                name = str(a.get("SUBDIVISION_NAME") or a.get("CASENUMBER") or "").strip()
                if not name:
                    continue
                lon, lat = _geom_centroid(f.get("geometry"))
                lots = None
                try:
                    if a.get("PROPOSED_NO_LOTS") is not None:
                        lots = int(round(float(a["PROPOSED_NO_LOTS"])))
                except Exception:
                    pass
                _add(
                    "wake_county_dev", str(a.get("CASENUMBER") or a.get("OBJECTID") or ""),
                    name, "subdivision" if (lots and lots >= 2) else "commercial_mixed",
                    str(a.get("PLAN_STATUS") or "Active"), _ms_to_date(a.get("APPLICATIONDATE")),
                    None, None, "Wake County", "183", None,
                    str(a.get("DESCRIPTION") or "")[:400] or None,
                    lots, None, lon, lat,
                )
        except Exception as exc:
            log.warning("WAKE_DEV failed: %s", exc)

        # 5. Union County Rezonings (104 cases with exact Proposed_Units & land use!)
        try:
            for f in _paginate_arcgis(client, UNION_REZ_URL):
                a = f.get("attributes") or {}
                name = str(a.get("Rezoning_Name") or f"Union Rezoning #{a.get('OBJECTID')}").strip()
                lon, lat = _geom_centroid(f.get("geometry"))
                units = None
                try:
                    if a.get("Proposed_Units") is not None:
                        units = int(round(float(a["Proposed_Units"])))
                except Exception:
                    pass
                desc = f"Proposed: {a.get('Proposed_LU') or ''} · {a.get('Description_of_Use') or ''} · Decision: {a.get('County_Commission_Decision') or 'Pending'}"
                cat = "subdivision" if (units and units >= 2) else "rezoning"
                yr = a.get("Year_Proposed")
                sdate = f"{int(yr)}-01-01" if yr and str(yr).isdigit() else _ms_to_date(a.get("CreationDate"))
                _add(
                    "union_rezonings", str(a.get("OBJECTID") or name),
                    name, cat, str(a.get("County_Commission_Decision") or "Proposed"),
                    sdate, None, None, "Union County", "179", None,
                    desc, units, None, lon, lat,
                )
        except Exception as exc:
            log.warning("UNION_REZ failed: %s", exc)

        # 6. Active Developments 2026 + Nonresidential Future Developments (Apex/Wake)
        try:
            for f in _paginate_arcgis(client, ACTIVE_DEV_2026_URL):
                a = f.get("attributes") or {}
                name = str(a.get("development_name") or "").strip()
                if not name:
                    continue
                lon, lat = _geom_centroid(f.get("geometry"))
                dtype = str(a.get("development_type") or "")
                cat = "subdivision" if "res" in dtype.lower() else ("qsr_retail" if _RETAIL_RE.search(name + " " + dtype) else "commercial_mixed")
                _add(
                    "nc_active_dev_2026", str(a.get("case_number") or a.get("OBJECTID") or name),
                    name, cat, str(a.get("status") or "Active 2026"), "2026-01-01",
                    None, str(a.get("location") or "").strip() or None,
                    None, "183", None,
                    str(a.get("description") or dtype)[:400] or None,
                    None, None, lon, lat,
                )
        except Exception as exc:
            log.warning("ACTIVE_DEV_2026 failed: %s", exc)

        try:
            for f in _paginate_arcgis(client, NONRES_URL, where="Status <> 'Existing'"):
                a = f.get("attributes") or {}
                name = str(a.get("ProjectNam") or a.get("CurrentNam") or "").strip()
                if not name:
                    continue
                lon, lat = _geom_centroid(f.get("geometry"))
                utype = f"{a.get('Use_Type') or ''} {a.get('SubUse') or ''} {a.get('SubSubUse') or ''}".strip()
                cat = "industrial_logistics" if "industrial" in utype.lower() else ("qsr_retail" if _RETAIL_RE.search(name + " " + utype) else "commercial_mixed")
                _add(
                    "wake_nonres_pipeline", str(a.get("OBJECTID") or name),
                    name, cat, str(a.get("Status") or "Planned"), "2025-06-01",
                    None, str(a.get("Location") or "").strip() or None,
                    "Apex", "183", None,
                    f"{utype} · {a.get('NOTES') or ''}".strip(),
                    None, None, lon, lat,
                )
        except Exception as exc:
            log.warning("NONRES failed: %s", exc)

    # Bulk upsert into enrichment.planned_projects
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.planned_projects (
                    project_uid, project_source, project_number, state_fips, county_fips,
                    project_name, project_category, project_status,
                    submitted_date, applicant_or_developer, address, city,
                    description, units_or_lots, valuation,
                    growth_pillar, wealth_tier, est_jobs_created, est_new_residents, est_delivery_window,
                    zip5, geom, retrieved_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s::date, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s,
                    CASE WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
                         THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326) ELSE NULL END,
                    now()
                )
                ON CONFLICT (project_uid) DO UPDATE SET
                    project_status = EXCLUDED.project_status,
                    units_or_lots = COALESCE(EXCLUDED.units_or_lots, enrichment.planned_projects.units_or_lots),
                    growth_pillar = EXCLUDED.growth_pillar,
                    wealth_tier = EXCLUDED.wealth_tier,
                    est_jobs_created = EXCLUDED.est_jobs_created,
                    est_new_residents = EXCLUDED.est_new_residents,
                    est_delivery_window = EXCLUDED.est_delivery_window,
                    zip5 = COALESCE(EXCLUDED.zip5, enrichment.planned_projects.zip5),
                    retrieved_at = now()
                """,
                rows_to_upsert,
            )

        # Match newly-ingested geocoded projects onto NC parcels (populates canonical_id, county_fips, zip5)
        matched = conn.execute(
            """
            UPDATE enrichment.planned_projects AS pr
            SET canonical_id = COALESCE(pr.canonical_id, m.canonical_id),
                county_fips = COALESCE(pr.county_fips, m.county_fips),
                zip5 = COALESCE(pr.zip5, m.situs_zip5)
            FROM (
                SELECT DISTINCT ON (pr2.project_uid)
                    pr2.project_uid, p.canonical_id, p.county_fips, p.situs_zip5
                FROM enrichment.planned_projects AS pr2
                JOIN core.parcels_37 AS p
                  ON p.geom && pr2.geom AND ST_Contains(p.geom, pr2.geom)
                WHERE pr2.state_fips = '37'
                  AND pr2.geom IS NOT NULL
                  AND (pr2.canonical_id IS NULL OR pr2.zip5 IS NULL)
                ORDER BY pr2.project_uid, p.assessed_total DESC NULLS LAST
            ) AS m
            WHERE pr.project_uid = m.project_uid
            """
        ).rowcount

        # Backfill zip5 on projects that ALREADY had canonical_id (existing Charlotte/Durham/Permit projects!)
        conn.execute(
            """
            UPDATE enrichment.planned_projects AS pr
            SET zip5 = p.situs_zip5,
                county_fips = COALESCE(pr.county_fips, p.county_fips)
            FROM core.parcels_37 AS p
            WHERE pr.state_fips = '37' AND pr.canonical_id = p.canonical_id
              AND pr.zip5 IS NULL AND p.situs_zip5 IS NOT NULL
            """
        )

        # Classify growth_pillar / wealth_tier / est_jobs / est_residents / delivery_window on ALL existing NC projects that lack it
        existing = conn.execute(
            """
            SELECT project_uid, project_name, description, applicant_or_developer,
                   project_category, units_or_lots, valuation::float8 AS valuation, project_status
            FROM enrichment.planned_projects
            WHERE state_fips = '37' AND growth_pillar IS NULL
            """
        ).fetchall()
        upd_batch = []
        for r in existing:
            pred = classify_project_predictive(
                r["project_name"], r["description"], r["applicant_or_developer"],
                r["project_category"], r["units_or_lots"], r["valuation"], r["project_status"],
            )
            upd_batch.append((
                pred["growth_pillar"], pred["wealth_tier"], pred["est_jobs_created"],
                pred["est_new_residents"], pred["est_delivery_window"], r["project_uid"],
            ))
        if upd_batch:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE enrichment.planned_projects
                    SET growth_pillar = %s, wealth_tier = %s, est_jobs_created = %s,
                        est_new_residents = %s, est_delivery_window = %s
                    WHERE project_uid = %s
                    """,
                    upd_batch,
                )
        conn.commit()

    return {
        "new_projects_ingested": len(rows_to_upsert),
        "by_source": counts,
        "matched_to_parcels": matched,
        "existing_projects_classified": len(upd_batch),
        "elapsed_sec": round(time.time() - t0, 1),
    }


def compute_zip_growth_forecast_2_3yr(db: Database) -> dict[str, Any]:
    """Computes the 2–3 Year Predictive Growth, Wealth Shift, Net Jobs & Retail Gravity scorecard for every NC ZIP."""
    t0 = time.time()
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("SET LOCAL work_mem = '512MB'")
        conn.execute("TRUNCATE enrichment.zip_growth_forecast_2_3yr")

        conn.execute(
            """
            WITH zip_base AS (
                SELECT
                    p.situs_zip5 AS zip5,
                    MODE() WITHIN GROUP (ORDER BY p.county_fips) AS county_fips,
                    MODE() WITHIN GROUP (ORDER BY p.situs_city) AS city,
                    ROUND(AVG(c.median_household_income)::numeric, 0) AS med_inc,
                    ROUND(AVG(c.median_home_value)::numeric, 0) AS med_home,
                    ST_SetSRID(ST_MakePoint(AVG(p.longitude), AVG(p.latitude)), 4326) AS centroid
                FROM core.parcels_37 AS p
                LEFT JOIN enrichment.census_acs_tract AS c ON c.tract_geoid = p.census_tract_geoid
                WHERE p.situs_zip5 IS NOT NULL AND length(btrim(p.situs_zip5)) = 5
                  AND p.longitude IS NOT NULL AND p.latitude IS NOT NULL
                GROUP BY p.situs_zip5
                HAVING count(*) >= 25
            ),
            proj_agg AS (
                SELECT
                    zip5,
                    COUNT(*) FILTER (WHERE growth_pillar IN ('residential_neighborhood', 'mixed_use'))::int AS res_proj,
                    COALESCE(SUM(COALESCE(units_or_lots, CASE WHEN growth_pillar = 'residential_neighborhood' THEN 22 ELSE 0 END)) FILTER (WHERE growth_pillar IN ('residential_neighborhood', 'mixed_use')), 0)::int AS res_units,
                    COALESCE(SUM(COALESCE(est_new_residents, 0)), 0)::int AS est_res,
                    COUNT(*) FILTER (WHERE growth_pillar IN ('residential_neighborhood', 'mixed_use') AND wealth_tier = 'luxury_move_up')::int AS lux_cnt,
                    COUNT(*) FILTER (WHERE growth_pillar IN ('residential_neighborhood', 'mixed_use') AND wealth_tier = 'upper_middle')::int AS moveup_cnt,
                    COUNT(*) FILTER (WHERE growth_pillar IN ('commercial_jobs', 'industrial_jobs', 'mixed_use'))::int AS job_proj,
                    COALESCE(SUM(COALESCE(valuation, 0)) FILTER (WHERE growth_pillar IN ('commercial_jobs', 'industrial_jobs', 'mixed_use')), 0)::numeric(16,0) AS job_val,
                    COALESCE(SUM(COALESCE(est_jobs_created, 0)), 0)::int AS est_jobs,
                    COUNT(*) FILTER (WHERE growth_pillar = 'retail_gravity')::int AS ret_proj,
                    COALESCE(SUM(COALESCE(valuation, 0)) FILTER (WHERE growth_pillar = 'retail_gravity'), 0)::numeric(16,0) AS ret_val
                FROM enrichment.planned_projects
                WHERE state_fips = '37' AND zip5 IS NOT NULL
                  AND COALESCE(submitted_date, status_date, CURRENT_DATE) >= '2023-01-01'
                GROUP BY zip5
            ),
            builder_agg AS (
                SELECT
                    p.situs_zip5 AS zip5,
                    COUNT(*) FILTER (WHERE cpl.category = 'homebuilder_landbank')::int AS builder_lots,
                    COUNT(*) FILTER (WHERE cpl.category = 'retail_qsr_expansion' AND cpl.last_sale_date >= CURRENT_DATE - INTERVAL '365 days')::int AS retail_buys_12m
                FROM identity.corporate_parcel_links AS cpl
                JOIN core.parcels_37 AS p ON p.canonical_id = cpl.canonical_id
                WHERE cpl.state_fips = '37' AND p.situs_zip5 IS NOT NULL
                GROUP BY p.situs_zip5
            ),
            sfr_perm AS (
                SELECT
                    p.situs_zip5 AS zip5,
                    COUNT(*)::int AS new_sfr_24m,
                    ROUND(AVG(pm.valuation) FILTER (WHERE pm.valuation BETWEEN 120000 AND 3000000)::numeric, 0) AS avg_sfr_val
                FROM core.permits AS pm
                JOIN core.parcels_37 AS p ON p.canonical_id = pm.canonical_id
                WHERE pm.state_fips = '37'
                  AND pm.issued_date >= CURRENT_DATE - INTERVAL '730 days'
                  AND COALESCE(pm.work_class, pm.permit_type, '') ~* '(NEW|SINGLE|RESID)'
                  AND COALESCE(pm.valuation, 0) >= 120000
                  AND p.situs_zip5 IS NOT NULL
                GROUP BY p.situs_zip5
            ),
            warn_agg AS (
                SELECT
                    p.situs_zip5 AS zip5,
                    COALESCE(SUM(COALESCE(w.workers_affected, 0)), 0)::int AS warn_lost
                FROM enrichment.nc_warn_notices AS w
                JOIN core.parcels_37 AS p ON p.canonical_id = w.canonical_id
                WHERE p.situs_zip5 IS NOT NULL
                GROUP BY p.situs_zip5
            ),
            stip_agg AS (
                SELECT
                    zb.zip5,
                    COUNT(s.stip_uid)::int AS stip_cnt
                FROM zip_base AS zb
                LEFT JOIN enrichment.ncdot_stip_projects AS s
                  ON s.state_fips = '37' AND s.geom IS NOT NULL
                 AND ST_DWithin(zb.centroid::geography, s.geom::geography, 6437)
                GROUP BY zb.zip5
            )
            INSERT INTO enrichment.zip_growth_forecast_2_3yr (
                zip5, state_fips, county_fips, city, baseline_med_income, baseline_med_home_val,
                incoming_res_projects, incoming_res_units, builder_landbank_lots,
                new_sfr_permits_24m, avg_new_sfr_permit_val, est_new_residents_2_3yr,
                incoming_wealth_tier, wealth_shift_label,
                incoming_job_projects, incoming_job_val_usd, est_new_jobs_2_3yr,
                warn_jobs_lost_2026, net_jobs_2_3yr,
                incoming_retail_projects, incoming_retail_val_usd, retail_expander_buys_12m,
                stip_highway_projects, growth_forecast_score, forecast_tier, centroid
            )
            SELECT
                zb.zip5, '37', zb.county_fips, zb.city, zb.med_inc, zb.med_home,
                COALESCE(pa.res_proj, 0),
                COALESCE(pa.res_units, 0),
                COALESCE(ba.builder_lots, 0),
                COALESCE(sp.new_sfr_24m, 0),
                sp.avg_sfr_val,
                (COALESCE(pa.est_res, 0) + COALESCE(ba.builder_lots, 0) * 2)::int AS est_new_res,
                CASE
                    WHEN COALESCE(sp.avg_sfr_val, 0) >= GREATEST(500000, COALESCE(zb.med_home, 300000) * 1.35) OR COALESCE(pa.lux_cnt, 0) >= 2 THEN 'affluent_inflow'
                    WHEN COALESCE(sp.avg_sfr_val, 0) >= GREATEST(350000, COALESCE(zb.med_home, 260000) * 1.12) OR COALESCE(pa.moveup_cnt, 0) >= 3 THEN 'move_up_inflow'
                    WHEN (COALESCE(pa.res_units, 0) + COALESCE(ba.builder_lots, 0)) >= 120 THEN 'volume_growth'
                    ELSE 'stable'
                END AS wealth_tier,
                CASE
                    WHEN COALESCE(sp.avg_sfr_val, 0) >= GREATEST(500000, COALESCE(zb.med_home, 300000) * 1.35) OR COALESCE(pa.lux_cnt, 0) >= 2 THEN 'Affluent / Luxury Inflow (Upward Wealth Shift)'
                    WHEN COALESCE(sp.avg_sfr_val, 0) >= GREATEST(350000, COALESCE(zb.med_home, 260000) * 1.12) OR COALESCE(pa.moveup_cnt, 0) >= 3 THEN 'Move-Up Suburban Inflow (Rising Income)'
                    WHEN (COALESCE(pa.res_units, 0) + COALESCE(ba.builder_lots, 0)) >= 120 THEN 'High-Volume Roof Surge (Traffic & Service Demand)'
                    ELSE 'Steady Baseline Demographics'
                END AS wealth_lbl,
                COALESCE(pa.job_proj, 0),
                COALESCE(pa.job_val, 0),
                COALESCE(pa.est_jobs, 0),
                COALESCE(wa.warn_lost, 0),
                (COALESCE(pa.est_jobs, 0) - COALESCE(wa.warn_lost, 0))::int AS net_jobs,
                COALESCE(pa.ret_proj, 0),
                COALESCE(pa.ret_val, 0),
                COALESCE(ba.retail_buys_12m, 0),
                COALESCE(st.stip_cnt, 0),
                LEAST(100, GREATEST(0, (
                    LEAST(35, (COALESCE(pa.res_proj, 0) * 2) + (COALESCE(ba.builder_lots, 0) / 15) + (COALESCE(sp.new_sfr_24m, 0) / 8)) +
                    LEAST(30, GREATEST(-10, (COALESCE(pa.est_jobs, 0) - COALESCE(wa.warn_lost, 0)) / 35)) +
                    LEAST(20, (COALESCE(pa.ret_proj, 0) * 2) + (COALESCE(ba.retail_buys_12m, 0) * 3)) +
                    LEAST(15, COALESCE(st.stip_cnt, 0) * 2)
                )))::smallint AS score,
                CASE
                    WHEN COALESCE(wa.warn_lost, 0) >= 150 AND COALESCE(pa.est_jobs, 0) < COALESCE(wa.warn_lost, 0) THEN 'HEADWIND_WARN'
                    WHEN (COALESCE(pa.res_units, 0) + COALESCE(ba.builder_lots, 0)) >= 150 AND (COALESCE(sp.avg_sfr_val, 0) >= 450000 OR COALESCE(pa.lux_cnt, 0) >= 2) THEN 'BOOM_AFFLUENT'
                    WHEN (COALESCE(pa.res_units, 0) + COALESCE(ba.builder_lots, 0)) >= 200 THEN 'BOOM_VOLUME'
                    WHEN (COALESCE(pa.est_jobs, 0) - COALESCE(wa.warn_lost, 0)) >= 400 THEN 'JOB_CATALYST'
                    WHEN COALESCE(pa.ret_proj, 0) >= 8 OR COALESCE(ba.retail_buys_12m, 0) >= 3 THEN 'RETAIL_SURGE'
                    WHEN (COALESCE(pa.res_proj, 0) + COALESCE(pa.job_proj, 0) + COALESCE(pa.ret_proj, 0)) >= 6 THEN 'STEADY_GROWTH'
                    ELSE 'STABLE'
                END AS f_tier,
                zb.centroid
            FROM zip_base AS zb
            LEFT JOIN proj_agg AS pa ON pa.zip5 = zb.zip5
            LEFT JOIN builder_agg AS ba ON ba.zip5 = zb.zip5
            LEFT JOIN sfr_perm AS sp ON sp.zip5 = zb.zip5
            LEFT JOIN warn_agg AS wa ON wa.zip5 = zb.zip5
            LEFT JOIN stip_agg AS st ON st.zip5 = zb.zip5
            """
        )

        # Attach top 5 named upcoming catalysts per ZIP
        conn.execute(
            """
            UPDATE enrichment.zip_growth_forecast_2_3yr AS zf
            SET top_catalysts_json = c.cats
            FROM (
                SELECT
                    zip5,
                    jsonb_agg(
                        jsonb_build_object(
                            'name', project_name,
                            'pillar', growth_pillar,
                            'wealth_tier', wealth_tier,
                            'units', units_or_lots,
                            'est_jobs', est_jobs_created,
                            'valuation', valuation,
                            'window', est_delivery_window,
                            'source', project_source
                        )
                    ) AS cats
                FROM (
                    SELECT
                        zip5, project_name, growth_pillar, wealth_tier, units_or_lots,
                        est_jobs_created, valuation::float8 AS valuation, est_delivery_window, project_source,
                        ROW_NUMBER() OVER (
                            PARTITION BY zip5
                            ORDER BY COALESCE(valuation, 0) DESC, COALESCE(units_or_lots, 0) DESC, submitted_date DESC NULLS LAST
                        ) AS rn
                    FROM enrichment.planned_projects
                    WHERE state_fips = '37' AND zip5 IS NOT NULL
                      AND COALESCE(submitted_date, status_date, CURRENT_DATE) >= '2023-01-01'
                ) ranked
                WHERE rn <= 5
                GROUP BY zip5
            ) AS c
            WHERE zf.zip5 = c.zip5
            """
        )
        conn.commit()

        top_zips = [
            dict(r)
            for r in conn.execute(
                """
                SELECT zip5, city, county_fips, forecast_tier, growth_forecast_score,
                       incoming_res_projects, incoming_res_units, builder_landbank_lots,
                       est_new_residents_2_3yr, incoming_wealth_tier,
                       incoming_job_projects, net_jobs_2_3yr,
                       incoming_retail_projects, stip_highway_projects
                FROM enrichment.zip_growth_forecast_2_3yr
                ORDER BY growth_forecast_score DESC, est_new_residents_2_3yr DESC
                LIMIT 12
                """
            ).fetchall()
        ]
        total_zips = conn.execute("SELECT count(*) AS c FROM enrichment.zip_growth_forecast_2_3yr").fetchone()["c"]

    return {
        "nc_zips_forecasted": int(total_zips),
        "top_zips": top_zips,
        "elapsed_sec": round(time.time() - t0, 1),
    }


def run_wave5_growth_forecast(db: Database) -> dict[str, Any]:
    return {
        "pipeline_ingest": ingest_nc_future_development_feeds(db),
        "zip_forecast_2_3yr": compute_zip_growth_forecast_2_3yr(db),
    }
