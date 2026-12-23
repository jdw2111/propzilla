"""Live federal enrichment collectors: Census ACS 5-Year Tracts & FEMA NFHL Flood Zones."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from pzil.collect.arcgis import pull_arcgis_to_raw_landing
from pzil.collect.http import PoliteHttpClient
from pzil.db import Database

# Census ACS 5-Year variables (tract grain)
ACS_VARS = {
    "B01003_001E": "total_population",
    "B19013_001E": "median_household_income",
    "B25077_001E": "median_home_value",
    "B25064_001E": "median_gross_rent",
    "B25001_001E": "total_housing_units",
    "B25003_002E": "owner_occupied_units",
    "B25003_003E": "renter_occupied_units",
    "B25002_003E": "vacant_units",
    "B01002_001E": "median_age",
}


def _clean_census_num(val: Any) -> Decimal | None:
    if val is None:
        return None
    try:
        d = Decimal(str(val))
        # Census uses -666666666 / -999999999 as missing sentinels
        if d <= Decimal("-1000000"):
            return None
        return d
    except Exception:
        return None


def fetch_census_acs5_tracts(
    client: PoliteHttpClient,
    *,
    state_fips: str = "37",
    year: int = 2023,
    api_key: str = "",
) -> list[dict[str, Any]]:
    """Fetches live Census ACS 5-Year tract-level demographics for a state."""
    url = f"https://api.census.gov/data/{year}/acs/acs5"
    params: dict[str, Any] = {
        "get": ",".join(ACS_VARS.keys()),
        "for": "tract:*",
        "in": f"state:{state_fips.zfill(2)} county:*",
    }
    if api_key:
        params["key"] = api_key

    resp = client.get(url, params=params)
    if "missing_key" in str(resp.url) or "application/json" not in (resp.headers.get("content-type") or "").lower():
        raise RuntimeError(
            "Census API requires a free CENSUS_API_KEY (register at https://api.census.gov/data/key_signup.html and set CENSUS_API_KEY in .env)"
        )
    rows = resp.json()
    if not rows or len(rows) < 2:
        return []
    header = rows[0]
    vintage = f"acs5-{year}"
    now = datetime.now(timezone.utc)
    parsed: list[dict[str, Any]] = []
    for raw in rows[1:]:
        rec = dict(zip(header, raw))
        st = str(rec["state"]).zfill(2)
        co = str(rec["county"]).zfill(3)
        tr = str(rec["tract"]).zfill(6)
        out: dict[str, Any] = {
            "tract_geoid": f"{st}{co}{tr}",
            "state_fips": st,
            "county_fips": co,
            "tract_code": tr,
            "acs_vintage": vintage,
            "retrieved_at": now,
        }
        for code, col in ACS_VARS.items():
            out[col] = _clean_census_num(rec.get(code))
        parsed.append(out)
    return parsed


def upsert_census_acs5(db: Database, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    with db.connection() as conn:
        for r in rows:
            conn.execute(
                """
                INSERT INTO enrichment.census_acs_tract (
                    tract_geoid, state_fips, county_fips, tract_code, acs_vintage,
                    total_population, median_household_income, median_home_value,
                    median_gross_rent, total_housing_units, owner_occupied_units,
                    renter_occupied_units, vacant_units, median_age, retrieved_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tract_geoid) DO UPDATE SET
                    acs_vintage = EXCLUDED.acs_vintage,
                    total_population = EXCLUDED.total_population,
                    median_household_income = EXCLUDED.median_household_income,
                    median_home_value = EXCLUDED.median_home_value,
                    median_gross_rent = EXCLUDED.median_gross_rent,
                    total_housing_units = EXCLUDED.total_housing_units,
                    owner_occupied_units = EXCLUDED.owner_occupied_units,
                    renter_occupied_units = EXCLUDED.renter_occupied_units,
                    vacant_units = EXCLUDED.vacant_units,
                    median_age = EXCLUDED.median_age,
                    retrieved_at = EXCLUDED.retrieved_at
                """,
                (
                    r["tract_geoid"],
                    r["state_fips"],
                    r["county_fips"],
                    r["tract_code"],
                    r["acs_vintage"],
                    int(r["total_population"]) if r["total_population"] is not None else None,
                    r["median_household_income"],
                    r["median_home_value"],
                    r["median_gross_rent"],
                    int(r["total_housing_units"]) if r["total_housing_units"] is not None else None,
                    int(r["owner_occupied_units"]) if r["owner_occupied_units"] is not None else None,
                    int(r["renter_occupied_units"]) if r["renter_occupied_units"] is not None else None,
                    int(r["vacant_units"]) if r["vacant_units"] is not None else None,
                    r["median_age"],
                    r["retrieved_at"],
                ),
            )
        conn.commit()
    return len(rows)


def pull_fema_nfhl_county(
    client: PoliteHttpClient,
    *,
    state_fips: str,
    county_fips: str,
    raw_dir: Path,
    max_records: int | None = None,
) -> dict[str, Any]:
    """Pulls FEMA NFHL Flood Hazard Areas (layer 28: S_FLD_HAZ_AR) for one county DFIRM."""
    dfirm_prefix = f"{state_fips.zfill(2)}{county_fips.zfill(3)}C"
    receipt = pull_arcgis_to_raw_landing(
        client,
        source_id=f"fema_nfhl_{state_fips.zfill(2)}{county_fips.zfill(3)}",
        endpoint="https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28",
        raw_dir=raw_dir,
        where=f"DFIRM_ID LIKE '{dfirm_prefix}%'",
        return_geometry=True,
        max_records=max_records,
    )
    return {
        "source_id": receipt.source_id,
        "local_path": str(receipt.local_path),
        "row_count": receipt.row_count,
        "sha256": receipt.sha256,
    }
