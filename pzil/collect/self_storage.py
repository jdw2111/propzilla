"""NC Self-Storage Facility Registry & Trade-Area NRSF/Capita Analytics ($0).

Builds `enrichment.self_storage_facilities` from live Postgres sources:
  1. `enrichment.parcel_occupants` (Overture Places + OSM self-storage / mini-storage POIs)
  2. `enrichment.planned_projects` + `core.permits` (future planned self-storage developments)
  3. Spatial deduplication (75m clustering) + parcel join (`building_sqft`, `lot_acres`, `year_built`)
  4. Deterministic format classification (`climate_controlled_multistory`, `drive_up_single_story`,
     `rv_boat_outdoor`, `mixed_facility`) + Net Rentable Sq Ft (`est_nrsf`) estimation
  5. Trade-Area Supply/Demand Analyzer (`analyze_self_storage_market`):
     - `nrsf_per_capita` within 3mi / 5mi or County (industry benchmark: <6 underserved, >9.5 oversupplied)
     - Planned pipeline NRSF, Brand HHI (`Public Storage`, `Extra Space`, `CubeSmart`, `U-Haul`, `Independent`)
     - Vintage cohorts (`new_wave_2022_plus`, `boom_2017_2021`, `legacy_pre_2010`)
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from pzil.analysis.carwash_vintage import compute_vintage_cohort
from pzil.db import Database

_STORAGE_BRAND_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(public\s*storage|shurgard|national\s*storage\s*affiliates|nsa\s*storage|iStorage|securcare|move\s*it\s*self\s*storage|metro\s*self\s*storage)\b", re.I), "Public Storage (PSA)"),
    (re.compile(r"\b(extra\s*space|life\s*storage|uncle\s*bob'?s|storage\s*express)\b", re.I), "Extra Space (EXR)"),
    (re.compile(r"\b(cubesmart|cube\s*smart|u-?store-?it)\b", re.I), "CubeSmart (CUBE)"),
    (re.compile(r"\b(u-?haul|amerco)\b", re.I), "U-Haul (UHAL)"),
    (re.compile(r"\b(storagemart|storage\s*mart)\b", re.I), "StorageMart"),
    (re.compile(r"\b(morningstar\s*storage)\b", re.I), "Morningstar Storage"),
    (re.compile(r"\b(amguard|smartstop|smart\s*stop)\b", re.I), "SmartStop"),
    (re.compile(r"\b(prime\s*storage)\b", re.I), "Prime Storage"),
    (re.compile(r"\b(storage\s*king)\b", re.I), "Storage King USA"),
    (re.compile(r"\b(compass\s*self\s*storage)\b", re.I), "Compass Self Storage"),
    (re.compile(r"\b(space\s*shop)\b", re.I), "Space Shop"),
    (re.compile(r"\b(devon\s*self\s*storage)\b", re.I), "Devon Self Storage"),
    (re.compile(r"\b(10\s*federal)\b", re.I), "10 Federal Storage"),
]

_RV_BOAT_RE = re.compile(r"\b(rv|boat|camper|trailer|outdoor\s*storage|parking\s*storage|marine\s*storage)\b", re.I)
_CLIMATE_RE = re.compile(r"\b(climate|indoor|air[\s-]*cond|temperature|multi[\s-]*story|3[\s-]*story|4[\s-]*story)\b", re.I)
_DRIVEUP_RE = re.compile(r"\b(mini[\s-]*storage|mini[\s-]*warehouse|drive[\s-]*up|u[\s-]*lock|lock[\s-]*it)\b", re.I)
_EXCLUDE_NOISE_RE = re.compile(
    r"\b(pods|moving\s*truck|pack\s*rat|cold\s*storage|data\s*storage|cloud\s*storage|"
    r"wine\s*storage|document\s*storage|record\s*storage|self\s*defense|"
    r"all\s*my\s*sons|two\s*men\s*and\s*a\s*truck|mayflower|united\s*van|bekins|allied\s*van|"
    r"moving\s*(and|&)\s*hauling|moving\s*company|asphalt|paving|towing|trucking|"
    r"auto\s*body|junk\s*yard|scrap|lumber|hardware|furniture|appliance|neighborhood\s*dealer)\b",
    re.I,
)


def canonical_storage_brand(brand_name: str | None, name: str | None) -> str:
    txt = f"{brand_name or ''} {name or ''}".strip()
    for pat, canon in _STORAGE_BRAND_RULES:
        if pat.search(txt):
            return canon
    return "Independent / Local"


def classify_storage_format_and_nrsf(
    name: str,
    *,
    building_sqft: float | None,
    lot_acres: float | None,
    year_built: int | None,
    canonical_brand: str,
) -> tuple[str, float]:
    """Deterministically classifies storage format and estimates Net Rentable Sq Ft (NRSF)."""
    b = float(building_sqft or 0)
    ac = float(lot_acres or 0)
    yr = int(year_built or 0)

    if _RV_BOAT_RE.search(name):
        fmt = "rv_boat_outdoor"
        nrsf = b * 0.85 if b >= 5000 else max(18000.0, ac * 14000.0) if ac > 0 else 25000.0
        return fmt, round(min(nrsf, 220000.0), 1)

    if _CLIMATE_RE.search(name) or (b >= 65000) or (yr >= 2016 and b >= 45000) or (
        canonical_brand in ("Public Storage (PSA)", "Extra Space (EXR)", "CubeSmart (CUBE)") and yr >= 2014
    ):
        fmt = "climate_controlled_multistory"
        nrsf = b * 0.74 if b >= 15000 else (72000.0 if canonical_brand != "Independent / Local" else 58000.0)
        return fmt, round(min(nrsf, 220000.0), 1)

    if _DRIVEUP_RE.search(name) or (0 < b < 45000 and (yr == 0 or yr < 2016)):
        fmt = "drive_up_single_story"
        if b >= 6000:
            nrsf = b * 0.84
        elif ac > 0:
            # Typical single-story drive-up coverage ~32% of lot area * 0.85 efficiency
            nrsf = max(12000.0, min(95000.0, ac * 43560.0 * 0.30))
        else:
            nrsf = 32000.0
        return fmt, round(nrsf, 1)

    if b >= 10000:
        return "mixed_facility", round(min(b * 0.78, 220000.0), 1)
    if ac >= 1.5:
        return "mixed_facility", round(min(ac * 43560.0 * 0.30, 120000.0), 1)
    default_nrsf = 62000.0 if canonical_brand != "Independent / Local" else 36000.0
    return "unknown", default_nrsf


def build_nc_self_storage_registry(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Builds `enrichment.self_storage_facilities` from POIs, planned projects & permits."""
    st = state_fips.strip().zfill(2)
    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        poi_rows = conn.execute(
            f"""
            SELECT
                o.occupant_uid, o.county_fips, o.canonical_id::text AS canonical_id,
                o.name, o.brand_name, o.operating_status, o.address, o.city, o.zip5,
                o.phone, o.website, o.source_id,
                ST_X(o.geom) AS lon, ST_Y(o.geom) AS lat,
                p.building_sqft::float8 AS building_sqft,
                p.lot_acres::float8 AS lot_acres,
                p.year_built
            FROM enrichment.parcel_occupants AS o
            LEFT JOIN core.parcels_{st} AS p ON p.canonical_id = o.canonical_id
            WHERE o.state_fips = %s
              AND o.geom IS NOT NULL
              AND (
                  o.primary_category IN ('self_storage_facility', 'storage_facility')
                  OR o.name ~* '(self[\\s-]*storage|mini[\\s-]*storage|public\\s*storage|extra\\s*space|cubesmart|storagemart|life\\s*storage|morningstar\\s*storage|storage\\s*units|u-?haul.*storage|mini[\\s-]*warehouse)'
              )
            ORDER BY (o.operating_status = 'open') DESC, (o.canonical_id IS NOT NULL) DESC, o.confidence DESC NULLS LAST
            """,
            (st,),
        ).fetchall()

        planned_rows = conn.execute(
            f"""
            SELECT
                pp.project_uid, pp.county_fips, pp.canonical_id::text AS canonical_id,
                pp.project_name AS name, pp.address, pp.project_number,
                COALESCE(pp.submitted_date, pp.status_date) AS permit_date,
                pp.valuation::float8 AS valuation, pp.project_source,
                ST_X(pp.geom) AS lon, ST_Y(pp.geom) AS lat,
                p.building_sqft::float8 AS building_sqft,
                p.lot_acres::float8 AS lot_acres,
                p.situs_city AS city
            FROM enrichment.planned_projects AS pp
            LEFT JOIN core.parcels_{st} AS p ON p.canonical_id = pp.canonical_id
            WHERE pp.state_fips = %s
              AND pp.geom IS NOT NULL
              AND (
                  pp.project_name ~* '(self[\\s-]*storage|mini[\\s-]*storage|storage\\s*facility|extra\\s*space|cubesmart|public\\s*storage)'
                  OR COALESCE(pp.description, '') ~* '(self[\\s-]*storage|mini[\\s-]*storage)'
              )
            """,
            (st,),
        ).fetchall()

    # Deduplicate by canonical_id OR ~75m spatial cell (round lon/lat to ~0.0007 deg)
    dedup: dict[str, dict[str, Any]] = {}
    for r in poi_rows:
        nm = str(r["name"] or "").strip()
        if not nm or _EXCLUDE_NOISE_RE.search(nm):
            continue
        lon, lat = float(r["lon"]), float(r["lat"])
        key = r["canonical_id"] or f"pt:{round(lon / 0.0007)}_{round(lat / 0.0007)}"
        if key in dedup:
            dedup[key]["sources"].add(str(r["source_id"]))
            continue
        op = str(r["operating_status"] or "open").lower()
        status = "non_operating" if "closed" in op else "active"
        brand = canonical_storage_brand(r["brand_name"], nm)
        yr = r["year_built"] if (r["year_built"] and 1940 <= int(r["year_built"]) <= 2026) else None
        fmt, nrsf = classify_storage_format_and_nrsf(
            nm,
            building_sqft=r["building_sqft"],
            lot_acres=r["lot_acres"],
            year_built=yr,
            canonical_brand=brand,
        )
        cohort = compute_vintage_cohort(yr, lifecycle_status=status)
        uid = "ss_" + hashlib.sha1(f"{st}|{key}".encode()).hexdigest()[:16]
        dedup[key] = {
            "storage_uid": uid,
            "state_fips": st,
            "county_fips": r["county_fips"],
            "canonical_id": r["canonical_id"],
            "lifecycle_status": status,
            "storage_format": fmt,
            "name": nm[:200],
            "brand_name": r["brand_name"],
            "canonical_brand": brand,
            "address": r["address"],
            "city": r["city"],
            "zip5": r["zip5"],
            "phone": r["phone"],
            "website": r["website"],
            "building_sqft": r["building_sqft"],
            "est_nrsf": nrsf,
            "lot_acres": r["lot_acres"],
            "opened_year": yr,
            "vintage_cohort": cohort,
            "permit_number": None,
            "permit_date": None,
            "permit_valuation": None,
            "sources": {str(r["source_id"])},
            "lon": lon,
            "lat": lat,
        }

    for r in planned_rows:
        nm = str(r["name"] or "Planned Self-Storage").strip()
        if _EXCLUDE_NOISE_RE.search(nm):
            continue
        lon, lat = float(r["lon"]), float(r["lat"])
        key = f"plan:{r['canonical_id'] or r['project_uid']}"
        if r["canonical_id"] and r["canonical_id"] in dedup:
            # Already an active site (likely expansion permit)
            dedup[r["canonical_id"]]["permit_number"] = r["project_number"]
            dedup[r["canonical_id"]]["permit_date"] = r["permit_date"]
            dedup[r["canonical_id"]]["permit_valuation"] = r["valuation"]
            dedup[r["canonical_id"]]["sources"].add(str(r["project_source"]))
            continue
        brand = canonical_storage_brand(None, nm)
        fmt, nrsf = classify_storage_format_and_nrsf(
            nm,
            building_sqft=r["building_sqft"],
            lot_acres=r["lot_acres"],
            year_built=2026,
            canonical_brand=brand,
        )
        # Modern planned NC facilities default to climate-controlled ~78k NRSF
        if fmt == "unknown":
            fmt = "climate_controlled_multistory"
            nrsf = 78000.0
        uid = "ss_" + hashlib.sha1(f"{st}|{key}".encode()).hexdigest()[:16]
        dedup[key] = {
            "storage_uid": uid,
            "state_fips": st,
            "county_fips": r["county_fips"],
            "canonical_id": r["canonical_id"],
            "lifecycle_status": "future_planned",
            "storage_format": fmt,
            "name": nm[:200],
            "brand_name": None,
            "canonical_brand": brand,
            "address": r["address"],
            "city": r["city"],
            "zip5": None,
            "phone": None,
            "website": None,
            "building_sqft": r["building_sqft"],
            "est_nrsf": nrsf,
            "lot_acres": r["lot_acres"],
            "opened_year": (r["permit_date"].year + 1) if r.get("permit_date") else 2026,
            "vintage_cohort": "planned",
            "permit_number": r["project_number"],
            "permit_date": r["permit_date"],
            "permit_valuation": r["valuation"],
            "sources": {str(r["project_source"])},
            "lon": lon,
            "lat": lat,
        }

    records = list(dedup.values())
    with db.connection() as conn:
        conn.execute("DELETE FROM enrichment.self_storage_facilities WHERE state_fips = %s", (st,))
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.self_storage_facilities (
                    storage_uid, state_fips, county_fips, canonical_id, lifecycle_status,
                    storage_format, name, brand_name, canonical_brand, address, city, zip5,
                    phone, website, building_sqft, est_nrsf, lot_acres, opened_year,
                    vintage_cohort, permit_number, permit_date, permit_valuation, sources, geom
                )
                VALUES (
                    %s, %s, %s, %s::uuid, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)
                )
                """,
                [
                    (
                        x["storage_uid"], x["state_fips"], x["county_fips"], x["canonical_id"],
                        x["lifecycle_status"], x["storage_format"], x["name"], x["brand_name"],
                        x["canonical_brand"], x["address"], x["city"], x["zip5"], x["phone"],
                        x["website"], x["building_sqft"], x["est_nrsf"], x["lot_acres"],
                        x["opened_year"], x["vintage_cohort"], x["permit_number"], x["permit_date"],
                        x["permit_valuation"], sorted(x["sources"]), x["lon"], x["lat"],
                    )
                    for x in records
                ],
            )
        conn.commit()

    by_status: dict[str, int] = {}
    by_format: dict[str, int] = {}
    by_brand: dict[str, int] = {}
    total_nrsf = 0.0
    for x in records:
        by_status[x["lifecycle_status"]] = by_status.get(x["lifecycle_status"], 0) + 1
        by_format[x["storage_format"]] = by_format.get(x["storage_format"], 0) + 1
        if x["lifecycle_status"] == "active":
            by_brand[x["canonical_brand"]] = by_brand.get(x["canonical_brand"], 0) + 1
            total_nrsf += float(x["est_nrsf"] or 0)

    return {
        "state_fips": st,
        "total_facilities": len(records),
        "total_active_est_nrsf_m": round(total_nrsf / 1e6, 2),
        "by_status": by_status,
        "by_format": dict(sorted(by_format.items(), key=lambda kv: -kv[1])),
        "top_brands": dict(sorted(by_brand.items(), key=lambda kv: -kv[1])[:10]),
    }


def analyze_self_storage_market(
    db: Database,
    *,
    state_fips: str = "37",
    canonical_id: str | None = None,
    county_fips: str | None = None,
    radius_miles: float = 3.0,
) -> dict[str, Any]:
    """Computes self-storage NRSF per capita, brand share/HHI, planned pipeline & REIT benchmark overlay."""
    st = state_fips.strip().zfill(2)
    meters = max(1609.0, min(float(radius_miles), 25.0) * 1609.344)
    scope_label = f"State {st}"
    trade_pop: int | None = None

    with db.connection() as conn:
        if canonical_id:
            subj = conn.execute(
                "SELECT situs_address, ST_X(centroid) AS lon, ST_Y(centroid) AS lat FROM core.parcels WHERE canonical_id = %s::uuid",
                (canonical_id,),
            ).fetchone()
            if not subj or subj["lon"] is None:
                return {"error": "Parcel not found or missing coordinates"}
            lon, lat = float(subj["lon"]), float(subj["lat"])
            scope_label = f"{radius_miles:.1f}mi around {subj['situs_address'] or canonical_id}"
            rows = conn.execute(
                """
                SELECT storage_uid, canonical_id::text AS canonical_id, name, canonical_brand,
                       lifecycle_status, storage_format, est_nrsf::float8 AS est_nrsf,
                       opened_year, vintage_cohort, city,
                       ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2) AS dist_mi
                FROM enrichment.self_storage_facilities
                WHERE state_fips = %s AND geom IS NOT NULL
                  AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)
                ORDER BY dist_mi ASC
                """,
                (lon, lat, st, lon, lat, meters),
            ).fetchall()
            pop_row = conn.execute(
                """
                SELECT COALESCE(SUM(total_population), 0)::bigint AS pop
                FROM enrichment.census_acs_tract
                WHERE state_fips = %s AND geom IS NOT NULL
                  AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)
                """,
                (st, lon, lat, meters),
            ).fetchone()
            trade_pop = int(pop_row["pop"]) if pop_row and pop_row["pop"] else None
        else:
            clauses = ["state_fips = %s"]
            params: list[Any] = [st]
            if county_fips:
                cf = county_fips.strip().zfill(3)
                clauses.append("county_fips = %s")
                params.append(cf)
                scope_label = f"County {st}-{cf}"
                pop_row = conn.execute(
                    "SELECT COALESCE(SUM(total_population), 0)::bigint AS pop FROM enrichment.census_acs_tract WHERE state_fips = %s AND county_fips = %s",
                    (st, cf),
                ).fetchone()
            else:
                scope_label = "North Carolina Statewide" if st == "37" else f"State {st}"
                pop_row = conn.execute(
                    "SELECT COALESCE(SUM(total_population), 0)::bigint AS pop FROM enrichment.census_acs_tract WHERE state_fips = %s",
                    (st,),
                ).fetchone()
            trade_pop = int(pop_row["pop"]) if pop_row and pop_row["pop"] else None
            rows = conn.execute(
                f"""
                SELECT storage_uid, canonical_id::text AS canonical_id, name, canonical_brand,
                       lifecycle_status, storage_format, est_nrsf::float8 AS est_nrsf,
                       opened_year, vintage_cohort, city, NULL::numeric AS dist_mi
                FROM enrichment.self_storage_facilities
                WHERE {' AND '.join(clauses)}
                """,
                params,
            ).fetchall()

        # Pull latest distilled PSA / EXR / CUBE public benchmarks if synced
        reit_bench = [
            dict(x)
            for x in conn.execute(
                """
                SELECT ticker, company_name, latest_transcript_date::text AS latest_date,
                       latest_tone_score::float8 AS tone_score, guidance_raised_flag,
                       sector_metrics_json
                FROM enrichment.public_sector_intel
                WHERE re_sector = 'self_storage_reit'
                ORDER BY ticker
                """
            ).fetchall()
        ]

    active = [r for r in rows if r["lifecycle_status"] == "active"]
    planned = [r for r in rows if r["lifecycle_status"] == "future_planned"]
    active_nrsf = sum(float(r["est_nrsf"] or 0) for r in active)
    planned_nrsf = sum(float(r["est_nrsf"] or 0) for r in planned)
    nrsf_per_cap = round(active_nrsf / trade_pop, 2) if (trade_pop and trade_pop > 0) else None
    proforma_nrsf_per_cap = round((active_nrsf + planned_nrsf) / trade_pop, 2) if (trade_pop and trade_pop > 0) else None

    if nrsf_per_cap is None:
        sat_tier = "unknown"
    elif nrsf_per_cap < 6.0:
        sat_tier = "underserved"
    elif nrsf_per_cap <= 8.5:
        sat_tier = "balanced"
    elif nrsf_per_cap <= 10.5:
        sat_tier = "competitive"
    else:
        sat_tier = "oversupplied"

    brand_nrsf: dict[str, float] = {}
    brand_cnt: dict[str, int] = {}
    for r in active:
        b = str(r["canonical_brand"] or "Independent / Local")
        brand_nrsf[b] = brand_nrsf.get(b, 0.0) + float(r["est_nrsf"] or 0)
        brand_cnt[b] = brand_cnt.get(b, 0) + 1

    top_brands = []
    hhi = 0.0
    for b, sf in sorted(brand_nrsf.items(), key=lambda kv: -kv[1]):
        sh = round(100.0 * sf / active_nrsf, 1) if active_nrsf > 0 else 0.0
        top_brands.append({"brand": b, "facilities": brand_cnt[b], "est_nrsf": round(sf), "share_pct": sh})
        if b == "Independent / Local" and brand_cnt[b] > 0:
            per_site_sh = sh / brand_cnt[b]
            hhi += brand_cnt[b] * (per_site_sh ** 2)
        else:
            hhi += sh ** 2

    return {
        "scope": scope_label,
        "radius_miles": radius_miles if canonical_id else None,
        "population_estimate": trade_pop,
        "counts": {
            "active_facilities": len(active),
            "planned_facilities": len(planned),
            "climate_controlled": sum(1 for r in active if r["storage_format"] == "climate_controlled_multistory"),
            "drive_up": sum(1 for r in active if r["storage_format"] == "drive_up_single_story"),
            "rv_boat": sum(1 for r in active if r["storage_format"] == "rv_boat_outdoor"),
        },
        "supply_demand": {
            "active_est_nrsf": round(active_nrsf),
            "planned_est_nrsf": round(planned_nrsf),
            "nrsf_per_capita": nrsf_per_cap,
            "proforma_nrsf_per_capita": proforma_nrsf_per_cap,
            "saturation_tier": sat_tier,
        },
        "market_share": {
            "hhi": round(hhi),
            "top_brands": top_brands[:8],
        },
        "public_reit_benchmarks": reit_bench,
    }
