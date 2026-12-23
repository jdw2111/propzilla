"""NC-First Wave 1 Live Enrichment Engine (Propzilla 583-Field Parity, $0 Public Sources).

Populates the normalized multi-grain enrichment tables (`db/09_schema_enrichment_583.sql`):
  1. `tiger_tracts`   — Census TIGERweb 2024 Tracts -> `enrichment.tract_intel` + `core.parcels.census_tract_geoid`
  2. `fema_nri`       — FEMA National Risk Index (Census Tracts) -> `enrichment.tract_intel`
  3. `oz_qct`         — IRS Opportunity Zones + HUD QCT 2026 -> `enrichment.tract_intel`
  4. `openfema`       — OpenFEMA Disaster Declarations v2 -> `enrichment.county_intel`
  5. `crime_chr`      — County Health Rankings (FBI UCR Violent Crime + 2025 Homicide/Socioeconomic) -> `enrichment.county_intel`
  6. `hud_fmr`        — HUD FY2027 Small Area FMR (ZIP) + County FMR -> `enrichment.zip_intel`, `enrichment.county_intel`
  7. `usgs_seismic`   — USGS ASCE 7-22 Seismic Design Maps (county centroids) -> `enrichment.county_intel`
  8. `nps_historic`   — NPS National Register of Historic Places (Polygons + Points) -> `enrichment.historic_places`
  9. `dot_aadt`       — NCDOT AADT Traffic Stations (48.9k stations) -> `enrichment.traffic_stations`
 10. `parcel_rollups` — County-by-county PostGIS spatial joins (AADT KNN, NPS Historic) + derived financial/hold/flip/permit/rent/climate rollups -> `enrichment.parcel_intel`

Hard invariants (Propzilla Operations Manual Ch. 11 & §12.6):
  - Strictly live/repeatable $0 primary sources (zero Snowflake queries, zero frozen monolithic welds).
  - NULL means unknown/uncovered — never substitute 0 or false for missing fields.
  - Multi-parcel transfer bundle prices are NEVER used for single-parcel flip/price_per_sqft calculations.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import math
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from pzil.collect.http import PoliteHttpClient
from pzil.db import Database

log = logging.getLogger(__name__)

# Official $0 public endpoints (verified HTTP 200)
TIGERWEB_TRACTS_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Tracts_Blocks/MapServer/0/query"
FEMA_NRI_TRACTS_URL = "https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/National_Risk_Index_Census_Tracts/FeatureServer/0/query"
HUD_OZ_URL = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/Opportunity_Zones/FeatureServer/13/query"
HUD_QCT_2026_URL = "https://services.arcgis.com/VTyQ9soqVukalItT/arcgis/rest/services/Qualified_Census_Tracts_2026/FeatureServer/0/query"
OPENFEMA_DISASTERS_URL = "https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries"
CHR_2025_CSV_URL = "https://www.countyhealthrankings.org/sites/default/files/media/document/analytic_data2025.csv"
CHR_2022_CSV_URL = "https://www.countyhealthrankings.org/sites/default/files/media/document/analytic_data2022.csv"
USGS_ASCE7_22_URL = "https://earthquake.usgs.gov/ws/designmaps/asce7-22.json"
NPS_NRHP_POINTS_URL = "https://mapservices.nps.gov/arcgis/rest/services/cultural_resources/nrhp_locations/MapServer/0/query"
NPS_NRHP_POLYGONS_URL = "https://mapservices.nps.gov/arcgis/rest/services/cultural_resources/nrhp_locations/MapServer/1/query"
NCDOT_AADT_STATIONS_URL = "https://services.arcgis.com/NuWFvHYDMVmmxMeM/arcgis/rest/services/NCDOT_AADT_Stations/FeatureServer/0/query"
GDOT_AADT_STATIONS_URL = "https://services5.arcgis.com/buITjRsK0rZsAXbQ/arcgis/rest/services/GDOT_AADT_and_TruckPct_2008to2017/FeatureServer/0/query"
SCDOT_AADT_STATIONS_URL = "https://services1.arcgis.com/VaY7cY9pvUYUP1Lf/arcgis/rest/services/2025_Statewide_Traffic_Points/FeatureServer/0/query"
TDOT_AADT_LINES_URL = "https://services2.arcgis.com/nf3p7v7Zy4fTOh6M/arcgis/rest/services/Traffic_Lines/FeatureServer/0/query"
VDOT_AADT_LINES_URL = "https://services.arcgis.com/p5v98VHDX9Atv3l7/arcgis/rest/services/VDOT_Bidirectional_Traffic_Volume_2025/FeatureServer/0/query"

STATE_BBOX: dict[str, tuple[float, float, float, float]] = {
    "37": (-85.0, 33.5, -75.0, 37.0),
    "13": (-86.0, 30.2, -80.5, 35.2),
    "45": (-83.6, 31.9, -78.4, 35.4),
    "47": (-90.5, 34.8, -81.5, 36.8),
    "51": (-83.8, 36.4, -75.0, 39.6),
}

STATE_FIPS_TO_NAME: dict[str, str] = {
    "37": "NORTH CAROLINA",
    "13": "GEORGIA",
    "45": "SOUTH CAROLINA",
    "47": "TENNESSEE",
    "51": "VIRGINIA",
}

STATE_FIPS_TO_ABBR: dict[str, str] = {
    "37": "NC",
    "13": "GA",
    "45": "SC",
    "47": "TN",
    "51": "VA",
}

SQM_PER_SQMI = 2_589_988.110336


def _to_float(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        if math.isnan(v) or math.isinf(v):
            return None
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s or s.lower() in ("null", "none", "na", "n/a", "nan", "-"):
        return None
    try:
        val = float(s)
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    except ValueError:
        return None


def _to_int(v: Any) -> int | None:
    f = _to_float(v)
    if f is None:
        return None
    return int(round(f))


def _clean_str(v: Any, max_len: int = 240) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s or s.lower() in ("null", "none", "not applicable", "insufficient data"):
        return None
    return s[:max_len]


def _paginate_arcgis_geojson(
    client: PoliteHttpClient,
    url: str,
    *,
    where: str,
    out_fields: str = "*",
    return_geometry: bool = True,
    page_size: int = 1000,
    max_pages: int = 200,
    order_by: str | None = None,
) -> list[dict[str, Any]]:
    """Paginates an ArcGIS MapServer/FeatureServer query endpoint cleanly using resultOffset."""
    features: list[dict[str, Any]] = []
    offset = 0
    effective_page_size: int | None = None
    for _ in range(max_pages):
        params: dict[str, Any] = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "true" if return_geometry else "false",
            "resultOffset": offset,
            "resultRecordCount": page_size,
            "f": "geojson" if return_geometry else "json",
        }
        if return_geometry:
            params["outSR"] = "4326"
        if order_by:
            params["orderByFields"] = order_by
        data: dict[str, Any] = {}
        for attempt in range(4):
            resp = client.get(url, params=params)
            data = resp.json()
            if isinstance(data, dict) and data.get("error"):
                err = data["error"]
                code = err.get("code") if isinstance(err, dict) else None
                if code in (429, 500, 502, 503, 504) and attempt < 3:
                    wait_s = 65 if code == 429 else (5 * (attempt + 1))
                    log.warning("ArcGIS transient error %s at %s — sleeping %ss", code, url, wait_s)
                    time.sleep(wait_s)
                    continue
                raise RuntimeError(f"ArcGIS error at {url}: {err}")
            break
        batch = data.get("features") or []
        if not batch:
            break
        features.extend(batch)
        if effective_page_size is None:
            # ArcGIS Online caps responses at server maxRecordCount (often 1000) without always setting exceededTransferLimit in GeoJSON
            effective_page_size = min(page_size, len(batch))
        offset += len(batch)
        if len(batch) < effective_page_size and not data.get("exceededTransferLimit"):
            break
    return features


def parse_ncdot_aadt_history(attrs: dict[str, Any]) -> dict[str, Any]:
    """Extracts latest/prior AADT and 5-year growth % from NCDOT `AADT_YYYY` fields."""
    yearly: dict[int, int] = {}
    for k, v in attrs.items():
        if not k.upper().startswith("AADT_"):
            continue
        yr_str = k.split("_", 1)[1]
        if not yr_str.isdigit():
            continue
        val = _to_int(v)
        if val is not None and val > 0:
            yearly[int(yr_str)] = val
    if not yearly:
        return {
            "latest_aadt": None,
            "latest_aadt_year": None,
            "prior_aadt": None,
            "prior_aadt_year": None,
            "aadt_5y_growth_pct": None,
            "aadt_history": {},
        }
    years = sorted(yearly.keys())
    latest_yr = years[-1]
    latest_val = yearly[latest_yr]
    # Pick closest prior observation 3–7 years before latest_yr
    prior_candidates = [y for y in years if 3 <= (latest_yr - y) <= 7]
    prior_yr = min(prior_candidates, key=lambda y: abs((latest_yr - y) - 5)) if prior_candidates else (years[-2] if len(years) >= 2 else None)
    prior_val = yearly[prior_yr] if prior_yr is not None else None
    growth_pct = None
    if prior_val and prior_val > 0:
        growth_pct = round(((latest_val - prior_val) / prior_val) * 100.0, 2)
    return {
        "latest_aadt": latest_val,
        "latest_aadt_year": latest_yr,
        "prior_aadt": prior_val,
        "prior_aadt_year": prior_yr,
        "aadt_5y_growth_pct": growth_pct,
        "aadt_history": {str(y): yearly[y] for y in years},
    }


def compute_crime_score(
    violent_rate: float | None,
    *,
    vc_min: float,
    vc_max: float,
) -> tuple[float | None, str | None]:
    """Propzilla V_COUNTY_CRIME_SCORES normalized 0-100 score (higher = safer)."""
    if violent_rate is None or violent_rate < 0 or vc_max <= vc_min:
        return None, None
    pct = max(0.0, min(100.0, ((violent_rate - vc_min) / (vc_max - vc_min)) * 100.0))
    score = round(100.0 - pct, 1)
    if score >= 75.0:
        tier = "Low"
    elif score >= 50.0:
        tier = "Moderate"
    elif score >= 25.0:
        tier = "Elevated"
    else:
        tier = "High"
    return score, tier


# ---------------------------------------------------------------------------
# Stage 1: Census TIGERweb 2024 Tracts -> tract_intel + parcel spatial join
# ---------------------------------------------------------------------------
def stage_tiger_tracts(
    db: Database,
    client: PoliteHttpClient,
    *,
    state_fips: str = "37",
    join_parcels: bool = True,
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    log.info("Wave 1 [tiger_tracts]: fetching Census TIGERweb tracts for state=%s", st)
    feats = _paginate_arcgis_geojson(
        client,
        TIGERWEB_TRACTS_URL,
        where=f"STATE='{st}'",
        out_fields="GEOID,STATE,COUNTY,TRACT,NAME,AREALAND,AREAWATER",
        return_geometry=True,
        page_size=200,
        max_pages=60,
    )
    upserted = 0
    now = datetime.now(timezone.utc)
    prov = json.dumps({"tiger_tracts": {"source": "census_tigerweb", "retrieved_at": now.isoformat()}})
    with db.connection() as conn:
        for f in feats:
            props = f.get("properties") or {}
            geom = f.get("geometry")
            geoid = _clean_str(props.get("GEOID"), 11)
            if not geoid or len(geoid) != 11 or not geom:
                continue
            land = _to_float(props.get("AREALAND"))
            water = _to_float(props.get("AREAWATER"))
            geom_json = json.dumps(geom)
            conn.execute(
                """
                INSERT INTO enrichment.tract_intel (
                    tract_geoid, state_fips, county_fips, tract_code, tract_name,
                    tract_land_sqmi, tract_water_sqmi, geom, provenance, updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    ST_Multi(ST_CollectionExtract(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)), 3)),
                    %s::jsonb, now()
                )
                ON CONFLICT (tract_geoid) DO UPDATE SET
                    tract_name = COALESCE(EXCLUDED.tract_name, enrichment.tract_intel.tract_name),
                    tract_land_sqmi = EXCLUDED.tract_land_sqmi,
                    tract_water_sqmi = EXCLUDED.tract_water_sqmi,
                    geom = EXCLUDED.geom,
                    provenance = enrichment.tract_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (
                    geoid,
                    geoid[:2],
                    geoid[2:5],
                    geoid[5:11],
                    _clean_str(props.get("NAME"), 120),
                    round(land / SQM_PER_SQMI, 4) if land is not None else None,
                    round(water / SQM_PER_SQMI, 4) if water is not None else None,
                    geom_json,
                    prov,
                ),
            )
            upserted += 1
        # Sync geom onto enrichment.census_acs_tract as well
        conn.execute(
            """
            UPDATE enrichment.census_acs_tract AS acs
            SET geom = ti.geom
            FROM enrichment.tract_intel AS ti
            WHERE acs.tract_geoid = ti.tract_geoid
              AND ti.state_fips = %s
              AND ti.geom IS NOT NULL
            """,
            (st,),
        )
        conn.commit()

    joined_parcels = 0
    if join_parcels:
        with db.connection() as conn:
            counties = [
                r["county_fips"]
                for r in conn.execute(
                    "SELECT DISTINCT county_fips FROM core.parcels WHERE state_fips = %s ORDER BY county_fips",
                    (st,),
                ).fetchall()
            ]
        for cf in counties:
            with db.connection() as conn:
                conn.execute("SET LOCAL statement_timeout = 0")
                cur = conn.execute(
                    """
                    UPDATE core.parcels AS p
                    SET census_tract_geoid = ti.tract_geoid
                    FROM enrichment.tract_intel AS ti
                    WHERE p.state_fips = %s
                      AND p.county_fips = %s
                      AND ti.state_fips = %s
                      AND ti.county_fips = %s
                      AND ti.geom IS NOT NULL
                      AND p.centroid IS NOT NULL
                      AND ST_Intersects(ti.geom, p.centroid)
                      AND p.census_tract_geoid IS DISTINCT FROM ti.tract_geoid
                    """,
                    (st, cf, st, cf),
                )
                joined_parcels += max(cur.rowcount, 0)
                # Edge fallback: parcel centroid falls slightly across county tract border
                cur2 = conn.execute(
                    """
                    UPDATE core.parcels AS p
                    SET census_tract_geoid = ti.tract_geoid
                    FROM enrichment.tract_intel AS ti
                    WHERE p.state_fips = %s
                      AND p.county_fips = %s
                      AND p.census_tract_geoid IS NULL
                      AND ti.state_fips = %s
                      AND ti.geom IS NOT NULL
                      AND p.centroid IS NOT NULL
                      AND ST_Intersects(ti.geom, p.centroid)
                    """,
                    (st, cf, st),
                )
                joined_parcels += max(cur2.rowcount, 0)
                conn.commit()
    return {"stage": "tiger_tracts", "state_fips": st, "tracts_loaded": upserted, "parcels_joined": joined_parcels}


# ---------------------------------------------------------------------------
# Stage 2: FEMA National Risk Index (Census Tracts)
# ---------------------------------------------------------------------------
def stage_fema_nri(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    out_fields = ",".join(
        [
            "TRACTFIPS",
            "RISK_SCORE",
            "RISK_RATNG",
            "EAL_VALT",
            "SOVI_SCORE",
            "SOVI_RATNG",
            "RESL_SCORE",
            "RESL_RATNG",
            "HRCN_RISKR",
            "HRCN_RISKS",
            "TRND_RISKR",
            "TRND_RISKS",
            "WFIR_RISKR",
            "WFIR_RISKS",
            "ERQK_RISKR",
            "ERQK_RISKS",
            "IFLD_RISKR",
            "IFLD_RISKS",
            "CFLD_RISKR",
            "CFLD_RISKS",
            "SWND_RISKR",
            "SWND_RISKS",
            "HAIL_RISKR",
            "HAIL_RISKS",
            "POPULATION",
            "BUILDVALUE",
        ]
    )
    feats = _paginate_arcgis_geojson(
        client,
        FEMA_NRI_TRACTS_URL,
        where=f"STATEFIPS='{st}'",
        out_fields=out_fields,
        return_geometry=False,
        page_size=1000,
    )
    now = datetime.now(timezone.utc)
    prov = json.dumps({"fema_nri": {"source": "fema_nri_tracts", "retrieved_at": now.isoformat()}})
    upserted = 0
    with db.connection() as conn:
        for f in feats:
            a = f.get("attributes") or {}
            geoid = _clean_str(a.get("TRACTFIPS"), 11)
            if not geoid or len(geoid) != 11:
                continue
            conn.execute(
                """
                INSERT INTO enrichment.tract_intel (
                    tract_geoid, state_fips, county_fips, tract_code,
                    nri_risk_score, nri_risk_rating, nri_eal_total,
                    nri_sovi_score, nri_sovi_rating, nri_resl_score, nri_resl_rating,
                    nri_hurricane_rating, nri_hurricane_score,
                    nri_tornado_rating, nri_tornado_score,
                    nri_wildfire_rating, nri_wildfire_score,
                    nri_earthquake_rating, nri_earthquake_score,
                    nri_riverine_flood_rating, nri_riverine_flood_score,
                    nri_coastal_flood_rating, nri_coastal_flood_score,
                    nri_strong_wind_rating, nri_strong_wind_score,
                    nri_hail_rating, nri_hail_score,
                    nri_population, nri_building_value,
                    provenance, updated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s::jsonb, now()
                )
                ON CONFLICT (tract_geoid) DO UPDATE SET
                    nri_risk_score = EXCLUDED.nri_risk_score,
                    nri_risk_rating = EXCLUDED.nri_risk_rating,
                    nri_eal_total = EXCLUDED.nri_eal_total,
                    nri_sovi_score = EXCLUDED.nri_sovi_score,
                    nri_sovi_rating = EXCLUDED.nri_sovi_rating,
                    nri_resl_score = EXCLUDED.nri_resl_score,
                    nri_resl_rating = EXCLUDED.nri_resl_rating,
                    nri_hurricane_rating = EXCLUDED.nri_hurricane_rating,
                    nri_hurricane_score = EXCLUDED.nri_hurricane_score,
                    nri_tornado_rating = EXCLUDED.nri_tornado_rating,
                    nri_tornado_score = EXCLUDED.nri_tornado_score,
                    nri_wildfire_rating = EXCLUDED.nri_wildfire_rating,
                    nri_wildfire_score = EXCLUDED.nri_wildfire_score,
                    nri_earthquake_rating = EXCLUDED.nri_earthquake_rating,
                    nri_earthquake_score = EXCLUDED.nri_earthquake_score,
                    nri_riverine_flood_rating = EXCLUDED.nri_riverine_flood_rating,
                    nri_riverine_flood_score = EXCLUDED.nri_riverine_flood_score,
                    nri_coastal_flood_rating = EXCLUDED.nri_coastal_flood_rating,
                    nri_coastal_flood_score = EXCLUDED.nri_coastal_flood_score,
                    nri_strong_wind_rating = EXCLUDED.nri_strong_wind_rating,
                    nri_strong_wind_score = EXCLUDED.nri_strong_wind_score,
                    nri_hail_rating = EXCLUDED.nri_hail_rating,
                    nri_hail_score = EXCLUDED.nri_hail_score,
                    nri_population = EXCLUDED.nri_population,
                    nri_building_value = EXCLUDED.nri_building_value,
                    provenance = enrichment.tract_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (
                    geoid,
                    geoid[:2],
                    geoid[2:5],
                    geoid[5:11],
                    _to_float(a.get("RISK_SCORE")),
                    _clean_str(a.get("RISK_RATNG"), 40),
                    _to_float(a.get("EAL_VALT")),
                    _to_float(a.get("SOVI_SCORE")),
                    _clean_str(a.get("SOVI_RATNG"), 40),
                    _to_float(a.get("RESL_SCORE")),
                    _clean_str(a.get("RESL_RATNG"), 40),
                    _clean_str(a.get("HRCN_RISKR"), 40),
                    _to_float(a.get("HRCN_RISKS")),
                    _clean_str(a.get("TRND_RISKR"), 40),
                    _to_float(a.get("TRND_RISKS")),
                    _clean_str(a.get("WFIR_RISKR"), 40),
                    _to_float(a.get("WFIR_RISKS")),
                    _clean_str(a.get("ERQK_RISKR"), 40),
                    _to_float(a.get("ERQK_RISKS")),
                    _clean_str(a.get("IFLD_RISKR"), 40),
                    _to_float(a.get("IFLD_RISKS")),
                    _clean_str(a.get("CFLD_RISKR"), 40),
                    _to_float(a.get("CFLD_RISKS")),
                    _clean_str(a.get("SWND_RISKR"), 40),
                    _to_float(a.get("SWND_RISKS")),
                    _clean_str(a.get("HAIL_RISKR"), 40),
                    _to_float(a.get("HAIL_RISKS")),
                    _to_int(a.get("POPULATION")),
                    _to_float(a.get("BUILDVALUE")),
                    prov,
                ),
            )
            upserted += 1
        conn.commit()
    return {"stage": "fema_nri", "state_fips": st, "tracts_updated": upserted}


# ---------------------------------------------------------------------------
# Stage 3: IRS Opportunity Zones & HUD QCT 2026
# ---------------------------------------------------------------------------
def stage_oz_qct(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    oz_feats = _paginate_arcgis_geojson(
        client, HUD_OZ_URL, where=f"STATE='{st}'", out_fields="GEOID10,Rural", return_geometry=False
    )
    qct_feats = _paginate_arcgis_geojson(
        client, HUD_QCT_2026_URL, where=f"STATE='{st}'", out_fields="GEOID", return_geometry=False
    )
    oz_map: dict[str, bool] = {}
    for f in oz_feats:
        a = f.get("attributes") or {}
        g = _clean_str(a.get("GEOID10"), 11)
        if g and len(g) == 11:
            oz_map[g] = str(a.get("Rural") or "").upper() == "Y"
    qct_set = {
        g
        for f in qct_feats
        if (g := _clean_str((f.get("attributes") or {}).get("GEOID"), 11)) and len(g) == 11
    }

    now = datetime.now(timezone.utc)
    prov = json.dumps({"oz_qct": {"source": "hud_arcgis_oz_qct_2026", "retrieved_at": now.isoformat()}})
    with db.connection() as conn:
        # Mark all state tracts with authoritative FALSE baseline first (complete statewide catalog)
        conn.execute(
            """
            UPDATE enrichment.tract_intel
            SET is_opportunity_zone = FALSE,
                oz_rural = FALSE,
                is_lihtc_qct = FALSE,
                qct_vintage = '2026',
                provenance = provenance || %s::jsonb,
                updated_at = now()
            WHERE state_fips = %s
            """,
            (prov, st),
        )
        for geoid, is_rural in oz_map.items():
            conn.execute(
                """
                INSERT INTO enrichment.tract_intel (
                    tract_geoid, state_fips, county_fips, tract_code,
                    is_opportunity_zone, oz_rural, provenance, updated_at
                )
                VALUES (%s, %s, %s, %s, TRUE, %s, %s::jsonb, now())
                ON CONFLICT (tract_geoid) DO UPDATE SET
                    is_opportunity_zone = TRUE,
                    oz_rural = EXCLUDED.oz_rural,
                    provenance = enrichment.tract_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (geoid, geoid[:2], geoid[2:5], geoid[5:11], is_rural, prov),
            )
        for geoid in qct_set:
            conn.execute(
                """
                INSERT INTO enrichment.tract_intel (
                    tract_geoid, state_fips, county_fips, tract_code,
                    is_lihtc_qct, qct_vintage, provenance, updated_at
                )
                VALUES (%s, %s, %s, %s, TRUE, '2026', %s::jsonb, now())
                ON CONFLICT (tract_geoid) DO UPDATE SET
                    is_lihtc_qct = TRUE,
                    qct_vintage = '2026',
                    provenance = enrichment.tract_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (geoid, geoid[:2], geoid[2:5], geoid[5:11], prov),
            )
        conn.commit()
    return {"stage": "oz_qct", "state_fips": st, "oz_tracts": len(oz_map), "qct_tracts": len(qct_set)}


# ---------------------------------------------------------------------------
# Stage 4: OpenFEMA Disaster Declarations v2 (County-Grain)
# ---------------------------------------------------------------------------
def stage_openfema_disasters(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    rows: list[dict[str, Any]] = []
    skip = 0
    while True:
        resp = client.get(
            OPENFEMA_DISASTERS_URL,
            params={
                "$filter": f"fipsStateCode eq '{st}'",
                "$top": 1000,
                "$skip": skip,
            },
        )
        batch = resp.json().get("DisasterDeclarationsSummaries") or []
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < 1000:
            break
        skip += len(batch)

    cutoff_10y = date.today().year - 10
    by_county: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        cf = str(r.get("fipsCountyCode") or "").strip().zfill(3)
        if not cf or cf == "000" or len(cf) != 3:
            continue
        by_county[f"{st}{cf}"].append(r)

    now = datetime.now(timezone.utc)
    prov = json.dumps({"openfema_disasters": {"source": "openfema_v2", "retrieved_at": now.isoformat()}})
    upserted = 0
    with db.connection() as conn:
        for county_geoid, items in by_county.items():
            # Deduplicate by disasterNumber per county
            by_num: dict[int, dict[str, Any]] = {}
            for it in items:
                dnum = _to_int(it.get("disasterNumber"))
                if dnum is not None:
                    by_num[dnum] = it
            uniq = list(by_num.values())
            inc_counter: Counter[str] = Counter()
            latest_dt: date | None = None
            c10 = ia = pa = fire = flood = hurr = torn = eq = sev = bio = 0
            county_name = None
            for it in uniq:
                if not county_name and it.get("designatedArea"):
                    county_name = str(it["designatedArea"]).replace(" (County)", "").strip()
                inc = str(it.get("incidentType") or "Other").strip()
                inc_counter[inc] += 1
                il = inc.lower()
                if "fire" in il:
                    fire += 1
                if "flood" in il:
                    flood += 1
                if "hurricane" in il or "tropical" in il or "coastal" in il:
                    hurr += 1
                if "tornado" in il:
                    torn += 1
                if "earthquake" in il:
                    eq += 1
                if "severe storm" in il or "ice" in il or "snow" in il or "winter" in il:
                    sev += 1
                if "biological" in il:
                    bio += 1
                if it.get("iaProgramDeclared") or it.get("ihProgramDeclared"):
                    ia += 1
                if it.get("paProgramDeclared"):
                    pa += 1
                dstr = str(it.get("declarationDate") or "")[:10]
                try:
                    dd = date.fromisoformat(dstr)
                    if dd.year >= cutoff_10y:
                        c10 += 1
                    if latest_dt is None or dd > latest_dt:
                        latest_dt = dd
                except ValueError:
                    pass
            top_inc = inc_counter.most_common(1)[0][0] if inc_counter else None
            conn.execute(
                """
                INSERT INTO enrichment.county_intel (
                    county_geoid, state_fips, county_fips, county_name,
                    fema_disaster_count, fema_disaster_count_10y,
                    fema_ia_declarations, fema_pa_declarations,
                    fema_top_incident_type, fema_latest_declaration_date,
                    fema_fire_disasters, fema_flood_disasters, fema_hurricane_disasters,
                    fema_tornado_disasters, fema_earthquake_disasters,
                    fema_sev_storm_disasters, fema_biological_disasters,
                    provenance, updated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s::jsonb, now()
                )
                ON CONFLICT (county_geoid) DO UPDATE SET
                    county_name = COALESCE(enrichment.county_intel.county_name, EXCLUDED.county_name),
                    fema_disaster_count = EXCLUDED.fema_disaster_count,
                    fema_disaster_count_10y = EXCLUDED.fema_disaster_count_10y,
                    fema_ia_declarations = EXCLUDED.fema_ia_declarations,
                    fema_pa_declarations = EXCLUDED.fema_pa_declarations,
                    fema_top_incident_type = EXCLUDED.fema_top_incident_type,
                    fema_latest_declaration_date = EXCLUDED.fema_latest_declaration_date,
                    fema_fire_disasters = EXCLUDED.fema_fire_disasters,
                    fema_flood_disasters = EXCLUDED.fema_flood_disasters,
                    fema_hurricane_disasters = EXCLUDED.fema_hurricane_disasters,
                    fema_tornado_disasters = EXCLUDED.fema_tornado_disasters,
                    fema_earthquake_disasters = EXCLUDED.fema_earthquake_disasters,
                    fema_sev_storm_disasters = EXCLUDED.fema_sev_storm_disasters,
                    fema_biological_disasters = EXCLUDED.fema_biological_disasters,
                    provenance = enrichment.county_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (
                    county_geoid,
                    county_geoid[:2],
                    county_geoid[2:5],
                    county_name,
                    len(uniq),
                    c10,
                    ia,
                    pa,
                    top_inc,
                    latest_dt,
                    fire,
                    flood,
                    hurr,
                    torn,
                    eq,
                    sev,
                    bio,
                    prov,
                ),
            )
            upserted += 1
        conn.commit()
    return {"stage": "openfema", "state_fips": st, "declarations_raw": len(rows), "counties_updated": upserted}


# ---------------------------------------------------------------------------
# Stage 5: County Health Rankings (FBI UCR Violent Crime + 2025 Socioeconomic)
# ---------------------------------------------------------------------------
def _parse_chr_csv(text: str) -> list[dict[str, str]]:
    """CHR CSVs have 2 header rows: row 0 = human labels, row 1 = machine column codes."""
    reader = csv.reader(io.StringIO(text))
    _human = next(reader, None)
    codes = next(reader, None)
    if not codes:
        return []
    out: list[dict[str, str]] = []
    for row in reader:
        if len(row) < 5:
            continue
        out.append(dict(zip(codes, row)))
    return out


def stage_county_crime_chr(
    db: Database,
    client: PoliteHttpClient,
    *,
    state_fips: str = "37",
) -> dict[str, Any]:
    st = state_fips.zfill(2)
    r22 = client.get(CHR_2022_CSV_URL)
    rows22 = _parse_chr_csv(r22.text)

    # National min/max of violent crime rate (excluding extreme outliers >10000) per Propzilla DDL
    vc_by_fips: dict[str, float] = {}
    vc_all: list[float] = []
    for row in rows22:
        fips = str(row.get("fipscode") or "").strip().zfill(5)
        if len(fips) != 5 or fips.endswith("000"):
            continue
        vc = _to_float(row.get("v043_rawvalue"))
        if vc is not None and 0 < vc < 10000:
            vc_by_fips[fips] = vc
            vc_all.append(vc)
    vc_min = min(vc_all) if vc_all else 0.0
    vc_max = max(vc_all) if vc_all else 1500.0

    r25 = client.get(CHR_2025_CSV_URL)
    rows25 = _parse_chr_csv(r25.text)

    now = datetime.now(timezone.utc)
    prov = json.dumps({"crime_chr": {"source": "chr_2022_ucr_and_2025", "retrieved_at": now.isoformat()}})
    upserted = 0
    with db.connection() as conn:
        for row in rows25:
            fips = str(row.get("fipscode") or "").strip().zfill(5)
            if len(fips) != 5 or fips.endswith("000") or not fips.startswith(st):
                continue
            vc = vc_by_fips.get(fips)
            score, tier = compute_crime_score(vc, vc_min=vc_min, vc_max=vc_max)
            homicide = _to_float(row.get("v015_rawvalue"))
            unemp = _to_float(row.get("v023_rawvalue"))
            sev_h = _to_float(row.get("v136_rawvalue"))
            ineq = _to_float(row.get("v044_rawvalue"))
            ch_pov = _to_float(row.get("v024_rawvalue"))
            hs = _to_float(row.get("v168_rawvalue"))
            scol = _to_float(row.get("v069_rawvalue"))
            unins = _to_float(row.get("v085_rawvalue"))
            # CHR ratios are 0-1 proportions; convert to percentages cleanly
            def _pct(x: float | None) -> float | None:
                return round(x * 100.0, 2) if x is not None and x <= 1.0 else (round(x, 2) if x is not None else None)

            conn.execute(
                """
                INSERT INTO enrichment.county_intel (
                    county_geoid, state_fips, county_fips, county_name,
                    county_violent_crime_rate, county_homicide_rate,
                    crime_score, crime_tier, crime_vintage, crime_source,
                    chr_unemployment_pct, chr_severe_housing_problems_pct,
                    chr_income_inequality_ratio, chr_children_poverty_pct,
                    chr_high_school_pct, chr_some_college_pct, chr_uninsured_pct,
                    provenance, updated_at
                )
                VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, 'CHR-2022-UCR / CHR-2025', 'countyhealthrankings.org',
                    %s, %s, %s, %s, %s, %s, %s,
                    %s::jsonb, now()
                )
                ON CONFLICT (county_geoid) DO UPDATE SET
                    county_name = COALESCE(EXCLUDED.county_name, enrichment.county_intel.county_name),
                    county_violent_crime_rate = EXCLUDED.county_violent_crime_rate,
                    county_homicide_rate = EXCLUDED.county_homicide_rate,
                    crime_score = EXCLUDED.crime_score,
                    crime_tier = EXCLUDED.crime_tier,
                    crime_vintage = EXCLUDED.crime_vintage,
                    crime_source = EXCLUDED.crime_source,
                    chr_unemployment_pct = EXCLUDED.chr_unemployment_pct,
                    chr_severe_housing_problems_pct = EXCLUDED.chr_severe_housing_problems_pct,
                    chr_income_inequality_ratio = EXCLUDED.chr_income_inequality_ratio,
                    chr_children_poverty_pct = EXCLUDED.chr_children_poverty_pct,
                    chr_high_school_pct = EXCLUDED.chr_high_school_pct,
                    chr_some_college_pct = EXCLUDED.chr_some_college_pct,
                    chr_uninsured_pct = EXCLUDED.chr_uninsured_pct,
                    provenance = enrichment.county_intel.provenance || EXCLUDED.provenance,
                    updated_at = now()
                """,
                (
                    fips,
                    fips[:2],
                    fips[2:5],
                    _clean_str(row.get("county"), 100),
                    round(vc, 2) if vc is not None else None,
                    round(homicide, 2) if homicide is not None else None,
                    score,
                    tier,
                    _pct(unemp),
                    _pct(sev_h),
                    round(ineq, 2) if ineq is not None else None,
                    _pct(ch_pov),
                    _pct(hs),
                    _pct(scol),
                    _pct(unins),
                    prov,
                ),
            )
            upserted += 1
        conn.commit()
    return {"stage": "crime_chr", "state_fips": st, "counties_updated": upserted}


# ---------------------------------------------------------------------------
# Stage 6: HUD FY2027 Fair Market Rents (ZIP SAFMR + County FMR)
# ---------------------------------------------------------------------------
def stage_hud_fmr(
    db: Database,
    *,
    zip_ndjson_path: Path,
    county_ndjson_path: Path,
    state_fips: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    prov = json.dumps({"hud_fmr": {"source": "huduser_fy2027", "retrieved_at": now.isoformat()}})
    counties_loaded = 0
    zips_loaded = 0

    if county_ndjson_path.exists():
        with db.connection() as conn:
            with county_ndjson_path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    r = json.loads(line)
                    cfips = str(r.get("COUNTY_FIPS") or "").strip().zfill(5)
                    if len(cfips) != 5:
                        continue
                    if state_fips and not cfips.startswith(state_fips.zfill(2)):
                        continue
                    eff = _clean_str(r.get("EFFECTIVE_DATE"), 10)
                    conn.execute(
                        """
                        INSERT INTO enrichment.county_intel (
                            county_geoid, state_fips, county_fips, county_name,
                            hud_area_code, hud_area_name, hud_is_metro,
                            hud_fmr_fy, hud_fmr_effective_date,
                            hud_fmr_0br, hud_fmr_1br, hud_fmr_2br, hud_fmr_3br, hud_fmr_4br,
                            provenance, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
                        ON CONFLICT (county_geoid) DO UPDATE SET
                            county_name = COALESCE(enrichment.county_intel.county_name, EXCLUDED.county_name),
                            hud_area_code = EXCLUDED.hud_area_code,
                            hud_area_name = EXCLUDED.hud_area_name,
                            hud_is_metro = EXCLUDED.hud_is_metro,
                            hud_fmr_fy = EXCLUDED.hud_fmr_fy,
                            hud_fmr_effective_date = EXCLUDED.hud_fmr_effective_date,
                            hud_fmr_0br = EXCLUDED.hud_fmr_0br,
                            hud_fmr_1br = EXCLUDED.hud_fmr_1br,
                            hud_fmr_2br = EXCLUDED.hud_fmr_2br,
                            hud_fmr_3br = EXCLUDED.hud_fmr_3br,
                            hud_fmr_4br = EXCLUDED.hud_fmr_4br,
                            provenance = enrichment.county_intel.provenance || EXCLUDED.provenance,
                            updated_at = now()
                        """,
                        (
                            cfips,
                            cfips[:2],
                            cfips[2:5],
                            _clean_str(r.get("COUNTY_NAME"), 100),
                            _clean_str(r.get("HUD_AREA_CODE"), 60),
                            _clean_str(r.get("HUD_AREA_NAME"), 160),
                            bool(r.get("IS_METRO")) if r.get("IS_METRO") is not None else None,
                            _to_int(r.get("FISCAL_YEAR")) or 2027,
                            eff,
                            _to_int(r.get("FMR_0BR")),
                            _to_int(r.get("FMR_1BR")),
                            _to_int(r.get("FMR_2BR")),
                            _to_int(r.get("FMR_3BR")),
                            _to_int(r.get("FMR_4BR")),
                            prov,
                        ),
                    )
                    counties_loaded += 1
            conn.commit()

    if zip_ndjson_path.exists():
        # Deduplicate ZIPs in case a ZIP spans two HUD areas (keep highest 2BR / metro)
        by_zip: dict[str, dict[str, Any]] = {}
        with zip_ndjson_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                r = json.loads(line)
                z = str(r.get("ZIP_CODE") or "").strip().zfill(5)[:5]
                if not z.isdigit() or len(z) != 5:
                    continue
                prev = by_zip.get(z)
                if prev is None or (_to_int(r.get("FMR_2BR")) or 0) > (_to_int(prev.get("FMR_2BR")) or 0):
                    by_zip[z] = r

        batch_rows = [
            (
                z,
                _clean_str(r.get("HUD_AREA_CODE"), 60),
                _clean_str(r.get("HUD_AREA_NAME"), 160),
                _to_int(r.get("FISCAL_YEAR")) or 2027,
                _clean_str(r.get("EFFECTIVE_DATE"), 10),
                _to_int(r.get("FMR_0BR")),
                _to_int(r.get("FMR_1BR")),
                _to_int(r.get("FMR_2BR")),
                _to_int(r.get("FMR_3BR")),
                _to_int(r.get("FMR_4BR")),
                _to_int(r.get("PS90_1BR")),
                _to_int(r.get("PS110_1BR")),
                _to_int(r.get("PS90_2BR")),
                _to_int(r.get("PS110_2BR")),
                _to_int(r.get("PS90_3BR")),
                _to_int(r.get("PS110_3BR")),
                prov,
            )
            for z, r in by_zip.items()
        ]
        sql = """
            INSERT INTO enrichment.zip_intel (
                zip5, hud_area_code, hud_area_name, hud_fmr_fy, hud_fmr_effective_date,
                hud_fmr_0br, hud_fmr_1br, hud_fmr_2br, hud_fmr_3br, hud_fmr_4br,
                hud_ps90_1br, hud_ps110_1br, hud_ps90_2br, hud_ps110_2br, hud_ps90_3br, hud_ps110_3br,
                provenance, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
            ON CONFLICT (zip5) DO UPDATE SET
                hud_area_code = EXCLUDED.hud_area_code,
                hud_area_name = EXCLUDED.hud_area_name,
                hud_fmr_fy = EXCLUDED.hud_fmr_fy,
                hud_fmr_effective_date = EXCLUDED.hud_fmr_effective_date,
                hud_fmr_0br = EXCLUDED.hud_fmr_0br,
                hud_fmr_1br = EXCLUDED.hud_fmr_1br,
                hud_fmr_2br = EXCLUDED.hud_fmr_2br,
                hud_fmr_3br = EXCLUDED.hud_fmr_3br,
                hud_fmr_4br = EXCLUDED.hud_fmr_4br,
                hud_ps90_1br = EXCLUDED.hud_ps90_1br,
                hud_ps110_1br = EXCLUDED.hud_ps110_1br,
                hud_ps90_2br = EXCLUDED.hud_ps90_2br,
                hud_ps110_2br = EXCLUDED.hud_ps110_2br,
                hud_ps90_3br = EXCLUDED.hud_ps90_3br,
                hud_ps110_3br = EXCLUDED.hud_ps110_3br,
                provenance = enrichment.zip_intel.provenance || EXCLUDED.provenance,
                updated_at = now()
        """
        with db.connection() as conn:
            with conn.cursor() as cur:
                for i in range(0, len(batch_rows), 2000):
                    cur.executemany(sql, batch_rows[i : i + 2000])
            conn.commit()
        zips_loaded = len(batch_rows)

    return {"stage": "hud_fmr", "counties_loaded": counties_loaded, "zips_loaded": zips_loaded}


# ---------------------------------------------------------------------------
# Stage 7: USGS ASCE 7-22 Seismic Design Maps (County Centroids)
# ---------------------------------------------------------------------------
def stage_usgs_seismic(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    with db.connection() as conn:
        centroids = conn.execute(
            """
            SELECT
                (state_fips || county_fips) AS county_geoid,
                state_fips,
                county_fips,
                ST_Y(ST_Centroid(ST_Union(geom))) AS lat,
                ST_X(ST_Centroid(ST_Union(geom))) AS lon
            FROM enrichment.tract_intel
            WHERE state_fips = %s AND geom IS NOT NULL
            GROUP BY state_fips, county_fips
            ORDER BY county_fips
            """,
            (st,),
        ).fetchall()

    now = datetime.now(timezone.utc)
    prov = json.dumps({"usgs_seismic": {"source": "usgs_asce7_22", "site_class": "D", "risk_cat": "II", "retrieved_at": now.isoformat()}})
    updated = 0
    failed = 0
    with db.connection() as conn:
        for c in centroids:
            try:
                resp = client.get(
                    USGS_ASCE7_22_URL,
                    params={
                        "latitude": round(float(c["lat"]), 5),
                        "longitude": round(float(c["lon"]), 5),
                        "riskCategory": "II",
                        "siteClass": "D",
                        "title": f"pzil_{c['county_geoid']}",
                    },
                )
                d = (resp.json().get("response") or {}).get("data") or {}
                if not d.get("sdc"):
                    failed += 1
                    continue
                conn.execute(
                    """
                    INSERT INTO enrichment.county_intel (
                        county_geoid, state_fips, county_fips,
                        seismic_sdc, seismic_ss, seismic_s1, seismic_sds, seismic_sd1, seismic_pgam,
                        seismic_source, provenance, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'usgs_asce7_22_catII_siteD', %s::jsonb, now())
                    ON CONFLICT (county_geoid) DO UPDATE SET
                        seismic_sdc = EXCLUDED.seismic_sdc,
                        seismic_ss = EXCLUDED.seismic_ss,
                        seismic_s1 = EXCLUDED.seismic_s1,
                        seismic_sds = EXCLUDED.seismic_sds,
                        seismic_sd1 = EXCLUDED.seismic_sd1,
                        seismic_pgam = EXCLUDED.seismic_pgam,
                        seismic_source = EXCLUDED.seismic_source,
                        provenance = enrichment.county_intel.provenance || EXCLUDED.provenance,
                        updated_at = now()
                    """,
                    (
                        c["county_geoid"],
                        c["state_fips"],
                        c["county_fips"],
                        _clean_str(d.get("sdc"), 4),
                        _to_float(d.get("ss")),
                        _to_float(d.get("s1")),
                        _to_float(d.get("sds")),
                        _to_float(d.get("sd1")),
                        _to_float(d.get("pgam")),
                        prov,
                    ),
                )
                updated += 1
            except Exception as exc:
                log.warning("USGS seismic failed for %s: %s", c["county_geoid"], exc)
                failed += 1
            time.sleep(0.05)
        conn.commit()
    return {"stage": "usgs_seismic", "state_fips": st, "counties_updated": updated, "failed": failed}


# ---------------------------------------------------------------------------
# Stage 8: NPS National Register of Historic Places (Polygons + Points)
# ---------------------------------------------------------------------------
def stage_nps_historic(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    st = state_fips.zfill(2)
    st_name = STATE_FIPS_TO_NAME.get(st, "NORTH CAROLINA")
    where = f"STATE='{st_name}'"
    out_fields = "NRIS_Refnum,RESNAME,ResType,Is_NHL,Address,City,County,CertDate,STATUS,NARA_URL"

    counts = {"polygon": 0, "point": 0}
    for kind, url in (("polygon", NPS_NRHP_POLYGONS_URL), ("point", NPS_NRHP_POINTS_URL)):
        feats = _paginate_arcgis_geojson(
            client, url, where=where, out_fields=out_fields, return_geometry=True, page_size=500, max_pages=30
        )
        with db.connection() as conn:
            for idx, f in enumerate(feats):
                p = f.get("properties") or {}
                g = f.get("geometry")
                if not g:
                    continue
                ref = _clean_str(p.get("NRIS_Refnum"), 40) or f"idx_{idx}"
                uid = f"{st}:{kind}:{ref}"
                nhl_raw = str(p.get("Is_NHL") or "").strip().lower()
                is_nhl = True if nhl_raw in ("true", "yes", "1", "y") else (False if nhl_raw in ("false", "no", "0", "n") else None)
                conn.execute(
                    """
                    INSERT INTO enrichment.historic_places (
                        place_uid, state_fips, nris_refnum, geom_kind,
                        res_name, res_type, is_nhl, address, city, county_name,
                        cert_date, status, nara_url, source_id, retrieved_at, geom
                    )
                    VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        'nps_nrhp', now(),
                        ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))
                    )
                    ON CONFLICT (place_uid) DO UPDATE SET
                        res_name = EXCLUDED.res_name,
                        res_type = EXCLUDED.res_type,
                        is_nhl = EXCLUDED.is_nhl,
                        address = EXCLUDED.address,
                        city = EXCLUDED.city,
                        county_name = EXCLUDED.county_name,
                        status = EXCLUDED.status,
                        nara_url = EXCLUDED.nara_url,
                        retrieved_at = now(),
                        geom = EXCLUDED.geom
                    """,
                    (
                        uid,
                        st,
                        ref,
                        kind,
                        _clean_str(p.get("RESNAME"), 200),
                        _clean_str(p.get("ResType"), 60),
                        is_nhl,
                        _clean_str(p.get("Address"), 200),
                        _clean_str(p.get("City"), 100),
                        _clean_str(p.get("County"), 100),
                        _clean_str(p.get("CertDate"), 30),
                        _clean_str(p.get("STATUS"), 40),
                        _clean_str(p.get("NARA_URL"), 240),
                        json.dumps(g),
                    ),
                )
                counts[kind] += 1
            conn.commit()
    return {"stage": "nps_historic", "state_fips": st, **counts}


# ---------------------------------------------------------------------------
# Stage 9: NCDOT AADT Traffic Stations (48.9k Statewide NC Stations)
# ---------------------------------------------------------------------------
def _extract_point_from_geojson_geom(g: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """Extracts (lon, lat) from Point, LineString (midpoint), or MultiLineString GeoJSON geometry."""
    if not g:
        return None, None
    gtype = g.get("type")
    coords = g.get("coordinates")
    if not coords:
        return None, None
    if gtype == "Point" and len(coords) >= 2:
        return _to_float(coords[0]), _to_float(coords[1])
    if gtype == "LineString" and len(coords) >= 1:
        mid = coords[len(coords) // 2]
        if isinstance(mid, (list, tuple)) and len(mid) >= 2:
            return _to_float(mid[0]), _to_float(mid[1])
    if gtype == "MultiLineString" and len(coords) >= 1 and coords[0]:
        line = coords[len(coords) // 2]
        if line:
            mid = line[len(line) // 2]
            if isinstance(mid, (list, tuple)) and len(mid) >= 2:
                return _to_float(mid[0]), _to_float(mid[1])
    return None, None


def stage_ncdot_aadt(db: Database, client: PoliteHttpClient, *, state_fips: str = "37") -> dict[str, Any]:
    """Loads statewide DOT AADT traffic stations for NC (37), GA (13), SC (45), TN (47), or VA (51)."""
    st = state_fips.zfill(2)
    bbox = STATE_BBOX.get(st)
    if not bbox:
        return {"stage": "dot_aadt", "state_fips": st, "skipped": f"Unsupported state_fips={st}"}
    min_lon, min_lat, max_lon, max_lat = bbox

    if st == "37":
        url, order_by, max_pages, source_id = NCDOT_AADT_STATIONS_URL, "FID ASC", 80, "ncdot_aadt_stations"
        out_fields = "*"
    elif st == "13":
        url, order_by, max_pages, source_id = GDOT_AADT_STATIONS_URL, "OBJECTID ASC", 40, "gdot_aadt_stations"
        out_fields = "*"
    elif st == "45":
        url, order_by, max_pages, source_id = SCDOT_AADT_STATIONS_URL, "OBJECTID ASC", 25, "scdot_aadt_2025"
        out_fields = "OBJECTID,CountyName,RouteTypeN,RouteNumbe,StationNum,Termini,FactoredAA,FactoredA1"
    elif st == "47":
        url, order_by, max_pages, source_id = TDOT_AADT_LINES_URL, "OBJECTID ASC", 220, "tdot_aadt_lines"
        out_fields = "OBJECTID,ROUTE_ID,COUNTY_NUMBER,FUNCTIONAL_CLASS,TN_TIMES_ID,AADT"
    elif st == "51":
        url, order_by, max_pages, source_id = VDOT_AADT_LINES_URL, "OBJECTID ASC", 150, "vdot_aadt_2025"
        out_fields = "OBJECTID,EVENT_SOURCE_ID,ROUTE_COMMON_NAME,ROUTE_NAME,START_LABEL,END_LABEL,ADT"
    else:
        return {"stage": "dot_aadt", "state_fips": st, "skipped": "unsupported"}

    feats = _paginate_arcgis_geojson(
        client,
        url,
        where="1=1",
        out_fields=out_fields,
        return_geometry=True,
        page_size=1000,
        max_pages=max_pages,
        order_by=order_by,
    )
    rows_to_load: list[tuple[Any, ...]] = []
    seen: set[str] = set()
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        lon, lat = _extract_point_from_geojson_geom(f.get("geometry"))
        if lon is None or lat is None or not (min_lon <= lon <= max_lon and min_lat <= lat <= max_lat):
            continue

        if st == "37":
            loc_id = _clean_str(p.get("LocationID"), 60) or f"fid_{p.get('FID', idx)}"
            county_name = _clean_str(p.get("COUNTY"), 80)
            route_name = _clean_str(p.get("ROUTE"), 100)
            route_class = _clean_str(p.get("RTE_CLS"), 30)
            loc_desc = _clean_str(p.get("LOCATION"), 200)
            hist = parse_ncdot_aadt_history(p)
        elif st == "13":
            loc_id = _clean_str(p.get("Station_ID"), 60) or f"oid_{p.get('OBJECTID', idx)}"
            county_name = None
            route_name = _clean_str(p.get("Station_ID"), 100)
            route_class = _clean_str(p.get("Functional_Class"), 60)
            loc_desc = _clean_str(p.get("Functional_Class"), 200)
            hist = parse_ncdot_aadt_history(p)
        elif st == "45":
            loc_id = f"{p.get('CountyName', '')}_{p.get('StationNum', p.get('OBJECTID', idx))}"[:60]
            county_name = _clean_str(p.get("CountyName"), 80)
            rt_num = _clean_str(p.get("RouteNumbe"), 40)
            rt_type = _clean_str(p.get("RouteTypeN"), 40)
            route_name = f"{rt_type or 'Route'} {rt_num}".strip()[:100] if rt_num else rt_type
            route_class = rt_type
            loc_desc = _clean_str(p.get("Termini"), 200)
            aadt_val = _to_int(p.get("FactoredAA"))
            aadt_yr = _to_int(p.get("FactoredA1")) or 2025
            hist = {
                "latest_aadt": aadt_val if (aadt_val and aadt_val > 0) else None,
                "latest_aadt_year": aadt_yr,
                "prior_aadt": None,
                "prior_aadt_year": None,
                "aadt_5y_growth_pct": None,
                "aadt_history": {str(aadt_yr): aadt_val} if (aadt_val and aadt_val > 0) else {},
            }
        elif st == "47":
            loc_id = _clean_str(p.get("TN_TIMES_ID"), 60) or f"oid_{p.get('OBJECTID', idx)}"
            county_name = _clean_str(p.get("COUNTY_NUMBER"), 80)
            route_name = _clean_str(p.get("ROUTE_ID"), 100)
            route_class = _clean_str(p.get("FUNCTIONAL_CLASS"), 30)
            loc_desc = None
            aadt_val = _to_int(p.get("AADT"))
            hist = {
                "latest_aadt": aadt_val if (aadt_val and aadt_val > 0) else None,
                "latest_aadt_year": 2024,
                "prior_aadt": None,
                "prior_aadt_year": None,
                "aadt_5y_growth_pct": None,
                "aadt_history": {"2024": aadt_val} if (aadt_val and aadt_val > 0) else {},
            }
        else:  # 51 VA
            loc_id = _clean_str(p.get("EVENT_SOURCE_ID"), 60) or f"oid_{p.get('OBJECTID', idx)}"
            county_name = None
            route_name = _clean_str(p.get("ROUTE_COMMON_NAME") or p.get("ROUTE_NAME"), 100)
            route_class = None
            loc_desc = _clean_str(f"{p.get('START_LABEL') or ''} to {p.get('END_LABEL') or ''}".strip(" to"), 200)
            aadt_val = _to_int(p.get("ADT"))
            hist = {
                "latest_aadt": aadt_val if (aadt_val and aadt_val > 0) else None,
                "latest_aadt_year": 2025,
                "prior_aadt": None,
                "prior_aadt_year": None,
                "aadt_5y_growth_pct": None,
                "aadt_history": {"2025": aadt_val} if (aadt_val and aadt_val > 0) else {},
            }

        uid = f"{st}:{loc_id}"
        if uid in seen or hist["latest_aadt"] is None:
            continue
        seen.add(uid)
        rows_to_load.append(
            (
                uid,
                st,
                county_name,
                loc_id,
                route_name,
                route_class,
                loc_desc,
                hist["latest_aadt"],
                hist["latest_aadt_year"],
                hist["prior_aadt"],
                hist["prior_aadt_year"],
                hist["aadt_5y_growth_pct"],
                json.dumps(hist["aadt_history"]),
                source_id,
                lon,
                lat,
            )
        )

    sql = """
        INSERT INTO enrichment.traffic_stations (
            station_uid, state_fips, county_name, location_id, route_name,
            route_class, location_desc, latest_aadt, latest_aadt_year,
            prior_aadt, prior_aadt_year, aadt_5y_growth_pct, aadt_history,
            source_id, retrieved_at, geom
        )
        VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
            %s, now(), ST_SetSRID(ST_MakePoint(%s, %s), 4326)
        )
        ON CONFLICT (station_uid) DO UPDATE SET
            route_name = EXCLUDED.route_name,
            route_class = EXCLUDED.route_class,
            location_desc = EXCLUDED.location_desc,
            latest_aadt = EXCLUDED.latest_aadt,
            latest_aadt_year = EXCLUDED.latest_aadt_year,
            prior_aadt = EXCLUDED.prior_aadt,
            prior_aadt_year = EXCLUDED.prior_aadt_year,
            aadt_5y_growth_pct = EXCLUDED.aadt_5y_growth_pct,
            aadt_history = EXCLUDED.aadt_history,
            retrieved_at = now(),
            geom = EXCLUDED.geom
    """
    with db.connection() as conn:
        with conn.cursor() as cur:
            for i in range(0, len(rows_to_load), 2000):
                cur.executemany(sql, rows_to_load[i : i + 2000])
        conn.commit()
    return {"stage": "dot_aadt", "state_fips": st, "raw_features": len(feats), "stations_loaded": len(rows_to_load)}


# ---------------------------------------------------------------------------
# Stage 10: County-by-County PostGIS Spatial Joins + Derived Parcel Rollups
# ---------------------------------------------------------------------------
def stage_parcel_spatial_and_rollups(
    db: Database,
    *,
    state_fips: str = "37",
    county_fips: str | None = None,
) -> dict[str, Any]:
    """Populates `enrichment.parcel_intel` county-by-county using indexed PostGIS KNN & SQL rollups."""
    st = state_fips.zfill(2)
    with db.connection() as conn:
        if county_fips:
            counties = [county_fips.zfill(3)]
        else:
            counties = [
                r["county_fips"]
                for r in conn.execute(
                    "SELECT DISTINCT county_fips FROM core.parcels WHERE state_fips = %s ORDER BY county_fips",
                    (st,),
                ).fetchall()
            ]

    total_upserted = 0
    for cf in counties:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            # 1) Derived financial, hold/flip, permit velocity, rent yield & climate rollups
            cur = conn.execute(
                """
                WITH single_sales AS (
                    SELECT
                        m.canonical_id,
                        t.sale_date,
                        t.recording_date,
                        COALESCE(t.sale_date, t.recording_date) AS eff_date,
                        t.total_consideration AS price,
                        ROW_NUMBER() OVER (
                            PARTITION BY m.canonical_id
                            ORDER BY COALESCE(t.sale_date, t.recording_date) DESC NULLS LAST, t.transfer_id DESC
                        ) AS rn,
                        COUNT(*) OVER (PARTITION BY m.canonical_id) AS deed_cnt
                    FROM core.parcel_transfer_members AS m
                    JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
                    WHERE m.state_fips = %s
                      AND m.county_fips = %s
                      AND t.parcel_count = 1
                      AND t.total_consideration IS NOT NULL
                      AND t.total_consideration >= 1000
                ),
                sales_agg AS (
                    SELECT
                        canonical_id,
                        MAX(deed_cnt)::int AS deed_count,
                        MAX(eff_date) FILTER (WHERE rn = 1) AS s1_date,
                        MAX(price)    FILTER (WHERE rn = 1) AS s1_price,
                        MAX(eff_date) FILTER (WHERE rn = 2) AS s2_date,
                        MAX(price)    FILTER (WHERE rn = 2) AS s2_price
                    FROM single_sales
                    WHERE rn <= 2
                    GROUP BY canonical_id
                ),
                perm_agg AS (
                    SELECT
                        canonical_id,
                        COUNT(*) FILTER (WHERE issued_date >= CURRENT_DATE - INTERVAL '12 months')::int AS p12,
                        COUNT(*) FILTER (WHERE issued_date >= CURRENT_DATE - INTERVAL '24 months')::int AS p24,
                        COUNT(*) FILTER (WHERE issued_date >= CURRENT_DATE - INTERVAL '36 months')::int AS p36,
                        SUM(valuation) FILTER (WHERE issued_date >= CURRENT_DATE - INTERVAL '12 months' AND valuation > 0) AS v12,
                        SUM(valuation) FILTER (WHERE issued_date >= CURRENT_DATE - INTERVAL '24 months' AND valuation > 0) AS v24,
                        SUM(valuation) FILTER (WHERE issued_date >= CURRENT_DATE - INTERVAL '36 months' AND valuation > 0) AS v36,
                        BOOL_OR(
                            COALESCE(work_class, '') ILIKE '%%new%%'
                            OR COALESCE(permit_type, '') ILIKE '%%new%%'
                            OR COALESCE(description, '') ILIKE '%%new construction%%'
                        ) AS has_new,
                        BOOL_OR(
                            COALESCE(work_class, '') ILIKE '%%alt%%'
                            OR COALESCE(work_class, '') ILIKE '%%renovat%%'
                            OR COALESCE(work_class, '') ILIKE '%%remodel%%'
                            OR COALESCE(work_class, '') ILIKE '%%addit%%'
                        ) AS has_reno
                    FROM core.permits
                    WHERE state_fips = %s
                      AND county_fips = %s
                      AND canonical_id IS NOT NULL
                    GROUP BY canonical_id
                ),
                base AS (
                    SELECT
                        p.canonical_id,
                        p.state_fips,
                        p.county_fips,
                        CASE WHEN p.year_built IS NOT NULL AND p.year_built BETWEEN 1700 AND EXTRACT(YEAR FROM CURRENT_DATE)::int
                             THEN (EXTRACT(YEAR FROM CURRENT_DATE)::int - p.year_built)
                             ELSE NULL END AS property_age,
                        CASE WHEN p.assessed_total > 0 AND p.land_value IS NOT NULL
                             THEN LEAST(999.99, GREATEST(0.0, ROUND((p.land_value / p.assessed_total * 100.0)::numeric, 2))) END AS land_value_pct,
                        CASE WHEN p.assessed_total > 0 AND p.improvement_value IS NOT NULL
                             THEN LEAST(999.99, GREATEST(0.0, ROUND((p.improvement_value / p.assessed_total * 100.0)::numeric, 2))) END AS improvement_value_pct,
                        CASE WHEN p.building_sqft > 0 AND p.lot_sqft > 0
                             THEN LEAST(9999999.99, ROUND((p.lot_sqft / p.building_sqft)::numeric, 2)) END AS land_to_building_ratio,
                        CASE WHEN p.improvement_value > 0 AND p.land_value IS NOT NULL
                             THEN LEAST(9999999.99, GREATEST(0.0, ROUND((p.land_value / p.improvement_value)::numeric, 2))) END AS land_improvement_ratio,
                        CASE WHEN p.assessed_total > 0 AND p.land_value IS NOT NULL THEN (
                            (p.land_value / p.assessed_total) >= 0.70
                            OR (p.year_built IS NOT NULL AND p.year_built <= 1975 AND p.improvement_value > 0 AND (p.land_value / p.improvement_value) >= 1.50)
                        ) ELSE NULL END AS is_redevelopment_candidate,
                        CASE WHEN p.building_sqft > 0 AND p.last_sale_price > 0 AND COALESCE(p.last_transfer_parcel_count, 1) = 1
                             THEN LEAST(9999999.99, ROUND((p.last_sale_price / p.building_sqft)::numeric, 2)) END AS price_per_sqft,
                        CASE WHEN p.last_sale_date IS NOT NULL
                             THEN (CURRENT_DATE - p.last_sale_date) END AS days_since_sale,
                        CASE WHEN p.last_sale_date IS NOT NULL
                             THEN LEAST(999.99, GREATEST(-99.99, ROUND(((CURRENT_DATE - p.last_sale_date) / 365.25)::numeric, 2))) END AS hold_years,
                        CASE WHEN p.last_sale_date IS NOT NULL
                             THEN ((CURRENT_DATE - p.last_sale_date) >= 3652) END AS is_long_hold,
                        sa.deed_count,
                        sa.s2_date AS prior_sale_date,
                        sa.s2_price AS prior_sale_price,
                        CASE WHEN sa.s1_date IS NOT NULL AND sa.s2_date IS NOT NULL
                              AND (sa.s1_date - sa.s2_date) BETWEEN 1 AND 730
                              AND sa.s1_price > 0 AND sa.s2_price > 0
                             THEN TRUE
                             WHEN sa.s1_date IS NOT NULL AND sa.s2_date IS NOT NULL THEN FALSE
                             ELSE NULL END AS is_flip,
                        CASE WHEN sa.s1_date IS NOT NULL AND sa.s2_date IS NOT NULL
                              AND (sa.s1_date - sa.s2_date) BETWEEN 1 AND 730
                              AND sa.s1_price > 0 AND sa.s2_price > 0
                             THEN (sa.s1_price - sa.s2_price) ELSE NULL END AS flip_profit,
                        CASE WHEN sa.s1_date IS NOT NULL AND sa.s2_date IS NOT NULL
                              AND (sa.s1_date - sa.s2_date) BETWEEN 1 AND 730
                             THEN (sa.s1_date - sa.s2_date) ELSE NULL END AS flip_hold_days,
                        pa.p12 AS permit_count_12m,
                        pa.p24 AS permit_count_24m,
                        pa.p36 AS permit_count_36m,
                        pa.v12 AS permit_value_12m,
                        pa.v24 AS permit_value_24m,
                        pa.v36 AS permit_value_36m,
                        CASE WHEN pa.p36 IS NOT NULL
                             THEN LEAST(100.0, ROUND((COALESCE(pa.p12,0)*25.0 + COALESCE(pa.p24,0)*10.0 + COALESCE(pa.p36,0)*5.0)::numeric, 1))
                             ELSE NULL END AS permit_velocity_score,
                        pa.has_new AS permit_new_construction,
                        pa.has_reno AS permit_renovation,
                        -- Estimated monthly rent from HUD SAFMR (ZIP) or County FMR matched to bedrooms
                        CASE
                            WHEN COALESCE(zi.hud_fmr_2br, ci.hud_fmr_2br) IS NULL THEN NULL
                            WHEN p.bedrooms = 0 THEN COALESCE(zi.hud_fmr_0br, ci.hud_fmr_0br)
                            WHEN p.bedrooms = 1 THEN COALESCE(zi.hud_fmr_1br, ci.hud_fmr_1br)
                            WHEN p.bedrooms = 2 THEN COALESCE(zi.hud_fmr_2br, ci.hud_fmr_2br)
                            WHEN p.bedrooms = 3 THEN COALESCE(zi.hud_fmr_3br, ci.hud_fmr_3br)
                            WHEN p.bedrooms >= 4 THEN COALESCE(zi.hud_fmr_4br, ci.hud_fmr_4br)
                            ELSE COALESCE(zi.hud_fmr_3br, ci.hud_fmr_3br, zi.hud_fmr_2br, ci.hud_fmr_2br)
                        END::numeric(10,2) AS est_rent,
                        CASE
                            WHEN zi.zip5 IS NOT NULL THEN 'hud_safmr_zip_fy27'
                            WHEN ci.hud_fmr_2br IS NOT NULL THEN 'hud_fmr_county_fy27'
                            ELSE NULL
                        END AS rent_basis,
                        COALESCE(NULLIF(p.assessed_total, 0), NULLIF(p.last_sale_price, 0)) AS ref_value,
                        acs.median_household_income AS tract_inc,
                        -- Climate & hazard component scores from FEMA NRI + SFHA
                        GREATEST(
                            COALESCE(ti.nri_riverine_flood_score, 0),
                            COALESCE(ti.nri_coastal_flood_score, 0),
                            CASE WHEN p.is_sfha IS TRUE THEN 85.0 ELSE 0.0 END
                        ) AS raw_flood_score,
                        ti.nri_wildfire_score AS wildfire_score,
                        GREATEST(
                            COALESCE(ti.nri_hurricane_score, 0),
                            COALESCE(ti.nri_tornado_score, 0),
                            COALESCE(ti.nri_strong_wind_score, 0)
                        ) AS raw_storm_score,
                        ti.nri_risk_score
                    FROM core.parcels AS p
                    LEFT JOIN sales_agg AS sa ON sa.canonical_id = p.canonical_id
                    LEFT JOIN perm_agg  AS pa ON pa.canonical_id = p.canonical_id
                    LEFT JOIN enrichment.tract_intel AS ti ON ti.tract_geoid = p.census_tract_geoid
                    LEFT JOIN enrichment.census_acs_tract AS acs ON acs.tract_geoid = p.census_tract_geoid
                    LEFT JOIN enrichment.zip_intel AS zi ON zi.zip5 = p.situs_zip5
                    LEFT JOIN enrichment.county_intel AS ci ON ci.county_geoid = (p.state_fips || p.county_fips)
                    WHERE p.state_fips = %s AND p.county_fips = %s
                )
                INSERT INTO enrichment.parcel_intel (
                    canonical_id, state_fips, county_fips,
                    property_age, land_value_pct, improvement_value_pct,
                    land_to_building_ratio, land_improvement_ratio, is_redevelopment_candidate,
                    price_per_sqft, days_since_sale, hold_years, is_long_hold,
                    deed_count, prior_sale_date, prior_sale_price, is_flip, flip_profit, flip_hold_days,
                    permit_count_12m, permit_count_24m, permit_count_36m,
                    permit_value_12m, permit_value_24m, permit_value_36m,
                    permit_velocity_score, permit_new_construction, permit_renovation,
                    estimated_monthly_rent, rent_basis, rent_yield_pct, gross_rent_multiplier, rent_to_income_ratio,
                    flood_score, wildfire_score, storm_score, climate_composite_score, climate_risk_tier,
                    updated_at
                )
                SELECT
                    canonical_id, state_fips, county_fips,
                    property_age, land_value_pct, improvement_value_pct,
                    land_to_building_ratio, land_improvement_ratio, is_redevelopment_candidate,
                    price_per_sqft, days_since_sale, hold_years, is_long_hold,
                    deed_count, prior_sale_date, prior_sale_price, is_flip, flip_profit, flip_hold_days,
                    permit_count_12m, permit_count_24m, permit_count_36m,
                    permit_value_12m, permit_value_24m, permit_value_36m,
                    permit_velocity_score, permit_new_construction, permit_renovation,
                    est_rent,
                    rent_basis,
                    CASE WHEN est_rent > 0 AND ref_value >= 10000
                         THEN LEAST(99.99, ROUND(((est_rent * 12.0) / ref_value * 100.0)::numeric, 2)) END,
                    CASE WHEN est_rent > 0 AND ref_value >= 10000
                         THEN LEAST(999.99, ROUND((ref_value / (est_rent * 12.0))::numeric, 2)) END,
                    CASE WHEN est_rent > 0 AND tract_inc > 0
                         THEN LEAST(999.99, ROUND(((est_rent * 12.0) / tract_inc * 100.0)::numeric, 2)) END,
                    CASE WHEN nri_risk_score IS NOT NULL OR raw_flood_score > 0 THEN ROUND(raw_flood_score::numeric, 1) END,
                    CASE WHEN wildfire_score IS NOT NULL THEN ROUND(wildfire_score::numeric, 1) END,
                    CASE WHEN nri_risk_score IS NOT NULL THEN ROUND(raw_storm_score::numeric, 1) END,
                    CASE WHEN nri_risk_score IS NOT NULL
                         THEN ROUND((0.45 * nri_risk_score + 0.30 * raw_flood_score + 0.25 * raw_storm_score)::numeric, 1) END,
                    CASE
                        WHEN nri_risk_score IS NULL THEN NULL
                        WHEN (0.45 * nri_risk_score + 0.30 * raw_flood_score + 0.25 * raw_storm_score) >= 75 THEN 'Very High'
                        WHEN (0.45 * nri_risk_score + 0.30 * raw_flood_score + 0.25 * raw_storm_score) >= 55 THEN 'Relatively High'
                        WHEN (0.45 * nri_risk_score + 0.30 * raw_flood_score + 0.25 * raw_storm_score) >= 35 THEN 'Moderate'
                        ELSE 'Low'
                    END,
                    now()
                FROM base
                ON CONFLICT (canonical_id) DO UPDATE SET
                    property_age = EXCLUDED.property_age,
                    land_value_pct = EXCLUDED.land_value_pct,
                    improvement_value_pct = EXCLUDED.improvement_value_pct,
                    land_to_building_ratio = EXCLUDED.land_to_building_ratio,
                    land_improvement_ratio = EXCLUDED.land_improvement_ratio,
                    is_redevelopment_candidate = EXCLUDED.is_redevelopment_candidate,
                    price_per_sqft = EXCLUDED.price_per_sqft,
                    days_since_sale = EXCLUDED.days_since_sale,
                    hold_years = EXCLUDED.hold_years,
                    is_long_hold = EXCLUDED.is_long_hold,
                    deed_count = EXCLUDED.deed_count,
                    prior_sale_date = EXCLUDED.prior_sale_date,
                    prior_sale_price = EXCLUDED.prior_sale_price,
                    is_flip = EXCLUDED.is_flip,
                    flip_profit = EXCLUDED.flip_profit,
                    flip_hold_days = EXCLUDED.flip_hold_days,
                    permit_count_12m = EXCLUDED.permit_count_12m,
                    permit_count_24m = EXCLUDED.permit_count_24m,
                    permit_count_36m = EXCLUDED.permit_count_36m,
                    permit_value_12m = EXCLUDED.permit_value_12m,
                    permit_value_24m = EXCLUDED.permit_value_24m,
                    permit_value_36m = EXCLUDED.permit_value_36m,
                    permit_velocity_score = EXCLUDED.permit_velocity_score,
                    permit_new_construction = EXCLUDED.permit_new_construction,
                    permit_renovation = EXCLUDED.permit_renovation,
                    estimated_monthly_rent = EXCLUDED.estimated_monthly_rent,
                    rent_basis = EXCLUDED.rent_basis,
                    rent_yield_pct = EXCLUDED.rent_yield_pct,
                    gross_rent_multiplier = EXCLUDED.gross_rent_multiplier,
                    rent_to_income_ratio = EXCLUDED.rent_to_income_ratio,
                    flood_score = EXCLUDED.flood_score,
                    wildfire_score = EXCLUDED.wildfire_score,
                    storm_score = EXCLUDED.storm_score,
                    climate_composite_score = EXCLUDED.climate_composite_score,
                    climate_risk_tier = EXCLUDED.climate_risk_tier,
                    updated_at = now()
                """,
                (st, cf, st, cf, st, cf),
            )
            total_upserted += max(cur.rowcount, 0)

            # 2) NPS Historic Places spatial join (only if historic_places loaded for this state)
            has_hist = conn.execute(
                "SELECT EXISTS(SELECT 1 FROM enrichment.historic_places WHERE state_fips = %s) AS ok", (st,)
            ).fetchone()["ok"]
            if has_hist:
                conn.execute(
                    """
                    UPDATE enrichment.parcel_intel
                    SET is_historic_district = FALSE,
                        is_historic_landmark = FALSE,
                        historic_site_name = NULL,
                        historic_nris_refnum = NULL
                    WHERE state_fips = %s AND county_fips = %s
                    """,
                    (st, cf),
                )
                # Polygon districts (exact ST_Intersects)
                conn.execute(
                    """
                    UPDATE enrichment.parcel_intel AS pi
                    SET is_historic_district = TRUE,
                        historic_site_name = sub.res_name,
                        historic_nris_refnum = sub.nris_refnum
                    FROM (
                        SELECT DISTINCT ON (p.canonical_id)
                            p.canonical_id, hp.res_name, hp.nris_refnum
                        FROM core.parcels AS p
                        JOIN enrichment.historic_places AS hp
                          ON hp.state_fips = %s
                         AND hp.geom_kind = 'polygon'
                         AND p.centroid IS NOT NULL
                         AND ST_Intersects(hp.geom, p.centroid)
                        WHERE p.state_fips = %s AND p.county_fips = %s
                        ORDER BY p.canonical_id, hp.is_nhl DESC NULLS LAST, hp.res_name
                    ) AS sub
                    WHERE pi.canonical_id = sub.canonical_id
                    """,
                    (st, st, cf),
                )
                # Point landmarks (within 35 meters of centroid)
                conn.execute(
                    """
                    UPDATE enrichment.parcel_intel AS pi
                    SET is_historic_landmark = TRUE,
                        historic_site_name = COALESCE(pi.historic_site_name, sub.res_name),
                        historic_nris_refnum = COALESCE(pi.historic_nris_refnum, sub.nris_refnum)
                    FROM (
                        SELECT DISTINCT ON (p.canonical_id)
                            p.canonical_id, hp.res_name, hp.nris_refnum
                        FROM core.parcels AS p
                        JOIN enrichment.historic_places AS hp
                          ON hp.state_fips = %s
                         AND hp.geom_kind = 'point'
                         AND p.centroid IS NOT NULL
                         AND ST_DWithin(hp.geom, p.centroid, 0.00035)
                        WHERE p.state_fips = %s AND p.county_fips = %s
                        ORDER BY p.canonical_id, ST_Distance(hp.geom, p.centroid)
                    ) AS sub
                    WHERE pi.canonical_id = sub.canonical_id
                    """,
                    (st, st, cf),
                )

            # 3) NCDOT AADT Traffic KNN Join (fast GiST <-> lateral lookup!)
            has_aadt = conn.execute(
                "SELECT EXISTS(SELECT 1 FROM enrichment.traffic_stations WHERE state_fips = %s) AS ok", (st,)
            ).fetchone()["ok"]
            if has_aadt:
                conn.execute(
                    """
                    UPDATE enrichment.parcel_intel AS pi
                    SET direct_vpd = sub.direct_vpd,
                        direct_vpd_year = sub.direct_vpd_year,
                        direct_vpd_road = sub.direct_vpd_road,
                        direct_vpd_route_class = sub.direct_vpd_route_class,
                        direct_vpd_distance_ft = sub.direct_vpd_distance_ft,
                        direct_vpd_5y_growth_pct = sub.direct_vpd_5y_growth_pct,
                        nearby_vpd = sub.nearby_vpd,
                        nearby_vpd_road = sub.nearby_vpd_road,
                        nearby_vpd_distance_ft = sub.nearby_vpd_distance_ft,
                        vpd_visibility_score = sub.vpd_visibility_score
                    FROM (
                        SELECT
                            p.canonical_id,
                            d.latest_aadt AS direct_vpd,
                            d.latest_aadt_year AS direct_vpd_year,
                            d.route_name AS direct_vpd_road,
                            d.route_class AS direct_vpd_route_class,
                            ROUND((ST_Distance(p.centroid::geography, d.geom::geography) * 3.28084)::numeric, 1) AS direct_vpd_distance_ft,
                            d.aadt_5y_growth_pct AS direct_vpd_5y_growth_pct,
                            n.latest_aadt AS nearby_vpd,
                            n.route_name AS nearby_vpd_road,
                            ROUND((ST_Distance(p.centroid::geography, n.geom::geography) * 3.28084)::numeric, 1) AS nearby_vpd_distance_ft,
                            CASE WHEN d.latest_aadt > 0 THEN
                                LEAST(100.0, GREATEST(0.0, ROUND((
                                    (LN(d.latest_aadt + 1.0) / LN(120000.0)) * 100.0
                                    * GREATEST(0.25, 1.0 - LEAST(5280.0, ST_Distance(p.centroid::geography, d.geom::geography) * 3.28084) / 7000.0)
                                )::numeric, 1)))
                            ELSE NULL END AS vpd_visibility_score
                        FROM core.parcels AS p
                        LEFT JOIN LATERAL (
                            SELECT ts.latest_aadt, ts.latest_aadt_year, ts.route_name, ts.route_class, ts.aadt_5y_growth_pct, ts.geom
                            FROM enrichment.traffic_stations AS ts
                            WHERE ts.state_fips = %s
                            ORDER BY ts.geom <-> p.centroid
                            LIMIT 1
                        ) AS d ON p.centroid IS NOT NULL
                        LEFT JOIN LATERAL (
                            SELECT ts.latest_aadt, ts.route_name, ts.geom
                            FROM enrichment.traffic_stations AS ts
                            WHERE ts.state_fips = %s
                              AND ST_DWithin(ts.geom, p.centroid, 0.016)
                            ORDER BY ts.latest_aadt DESC
                            LIMIT 1
                        ) AS n ON p.centroid IS NOT NULL
                        WHERE p.state_fips = %s AND p.county_fips = %s AND p.centroid IS NOT NULL
                    ) AS sub
                    WHERE pi.canonical_id = sub.canonical_id
                    """,
                    (st, st, st, cf),
                )

            # 4) Compute enrichment_completeness across the 8 Wave 1 intelligence groups
            conn.execute(
                """
                UPDATE enrichment.parcel_intel AS pi
                SET enrichment_completeness = ROUND((
                    (
                        (CASE WHEN p.census_tract_geoid IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN pi.direct_vpd IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN pi.is_historic_district IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN pi.estimated_monthly_rent IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN pi.climate_composite_score IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN p.zoning_code IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN p.assessed_total IS NOT NULL THEN 1 ELSE 0 END) +
                        (CASE WHEN ci.crime_score IS NOT NULL AND ci.seismic_sdc IS NOT NULL THEN 1 ELSE 0 END)
                    ) / 8.0 * 100.0
                )::numeric, 2)
                FROM core.parcels AS p
                LEFT JOIN enrichment.county_intel AS ci ON ci.county_geoid = (p.state_fips || p.county_fips)
                WHERE pi.canonical_id = p.canonical_id
                  AND pi.state_fips = %s
                  AND pi.county_fips = %s
                """,
                (st, cf),
            )
            conn.commit()
            print(f"  [parcel_rollups] {st}-{cf}: {max(cur.rowcount, 0)} parcels enriched", flush=True)
    return {
        "stage": "parcel_rollups",
        "state_fips": st,
        "counties_processed": len(counties),
        "parcels_enriched": total_upserted,
    }


def run_wave1_pipeline(
    db: Database,
    *,
    state_fips: str = "37",
    stages: list[str] | None = None,
    county_fips: str | None = None,
    fmr_dir: Path | None = None,
    user_agent: str = "propzilla/0.1 (+https://github.com/jdw2111/propzilla)",
) -> dict[str, Any]:
    """Runs all or selected Wave 1 enrichment stages cleanly."""
    all_stages = [
        "tiger_tracts",
        "fema_nri",
        "oz_qct",
        "openfema",
        "crime_chr",
        "hud_fmr",
        "usgs_seismic",
        "nps_historic",
        "dot_aadt",
        "parcel_rollups",
    ]
    selected = stages if stages else all_stages
    results: dict[str, Any] = {"state_fips": state_fips.zfill(2), "stages": {}}
    fmr_base = fmr_dir or Path("/data/seeds/hud_fmr")

    with PoliteHttpClient(user_agent=user_agent, timeout_sec=60.0, min_interval_sec=0.15) as client:
        for stg in selected:
            t0 = time.monotonic()
            if stg == "tiger_tracts":
                res = stage_tiger_tracts(db, client, state_fips=state_fips)
            elif stg == "fema_nri":
                res = stage_fema_nri(db, client, state_fips=state_fips)
            elif stg == "oz_qct":
                res = stage_oz_qct(db, client, state_fips=state_fips)
            elif stg == "openfema":
                res = stage_openfema_disasters(db, client, state_fips=state_fips)
            elif stg == "crime_chr":
                res = stage_county_crime_chr(db, client, state_fips=state_fips)
            elif stg == "hud_fmr":
                res = stage_hud_fmr(
                    db,
                    zip_ndjson_path=fmr_base / "hud_fmr_zip.ndjson",
                    county_ndjson_path=fmr_base / "hud_fmr_county.ndjson",
                    state_fips=None,
                )
            elif stg == "usgs_seismic":
                res = stage_usgs_seismic(db, client, state_fips=state_fips)
            elif stg == "nps_historic":
                res = stage_nps_historic(db, client, state_fips=state_fips)
            elif stg == "dot_aadt":
                res = stage_ncdot_aadt(db, client, state_fips=state_fips)
            elif stg == "parcel_rollups":
                res = stage_parcel_spatial_and_rollups(db, state_fips=state_fips, county_fips=county_fips)
            else:
                res = {"stage": stg, "error": f"Unknown stage: {stg}"}
            res["elapsed_s"] = round(time.monotonic() - t0, 2)
            results["stages"][stg] = res
            print(json.dumps({stg: res}, default=str), flush=True)
            log.info("Wave 1 stage %s complete in %.1fs: %s", stg, res["elapsed_s"], res)
    return results
