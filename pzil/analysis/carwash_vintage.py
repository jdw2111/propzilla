"""Car Wash Opening-Date Triangulation, ESRI Wayback Time-Machine & Market-Share Dynamics.

Two-stage $0-data opening-date pipeline:
  Stage A (`estimate_nc_carwash_openings`):
    Triangulates exact Postgres records:
      1. Future planned permits -> `planned`
      2. New-construction car wash permits (`completed_date` or `issued_date + 6m`)
      3. Assessor `core.parcels.year_built` (for standalone & commercial washes)
      4. Earliest car-wash-operator deed (`core.parcel_transfers`) & SBA 504/7(a) loan date
  Stage B (`backfill_carwash_openings_wayback`):
    Uses keyless ESRI World Imagery Wayback historical tiles (2014, 2016, 2018, 2020,
    2022, 2024, 2026) in ONE multi-image vision call per site to pinpoint when each
    missing-date brick-and-mortar car wash was constructed (or confirm `pre-2014`).

Market Dynamics Engine (`analyze_carwash_market_dynamics`):
    Computes format-separated brand market share, HHI concentration index, opening
    entry waves (2022+ vs 2017-2021 vs legacy), median rival age, and trade-area
    people-per-tunnel saturation for any parcel radius or NC county.
"""

from __future__ import annotations

import os

import base64
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from typing import Any

import httpx

from pzil.ai.llm_router import parse_json_object
from pzil.config import Settings
from pzil.db import Database

WAYBACK_CONFIG_URL = "https://s3-us-west-2.amazonaws.com/config.maptiles.arcgis.com/waybackconfig.json"
WAYBACK_TARGET_YEARS = ("2014", "2016", "2018", "2020", "2022", "2024", "2025")


def compute_vintage_cohort(
    opened_year: int | None,
    *,
    is_pre_2014: bool = False,
    lifecycle_status: str = "active",
) -> str:
    """Maps opening year + lifecycle status to a clean competitive-dynamics cohort."""
    if lifecycle_status == "future_planned":
        return "planned"
    if is_pre_2014:
        return "established_pre_2014"
    if opened_year is None:
        return "unknown"
    if opened_year >= 2022:
        return "new_wave_2022_plus"
    if opened_year >= 2017:
        return "boom_2017_2021"
    if opened_year >= 2010:
        return "modern_2010_2016"
    return "legacy_pre_2010"


def _parse_iso_date(val: Any) -> date | None:
    if isinstance(val, date):
        return val
    if not val:
        return None
    s = str(val).strip()[:10]
    try:
        return date.fromisoformat(s)
    except Exception:
        return None


def resolve_sql_opening(row: dict[str, Any]) -> tuple[int | None, date | None, bool, str | None, float | None, str | None]:
    """Deterministic opening-date triangulation from Postgres records.

    Returns: (opened_year, opened_date, is_pre_2014, source, confidence, evidence)
    """
    lifecycle = str(row.get("lifecycle_status") or "active")
    fmt = str(row.get("wash_format") or "unknown")
    yr_built = row.get("year_built")
    if yr_built is not None:
        try:
            yr_built = int(yr_built)
            if not (1920 <= yr_built <= 2026):
                yr_built = None
        except Exception:
            yr_built = None

    cw_permit_dt = _parse_iso_date(row.get("permit_date"))
    new_const_dt = _parse_iso_date(row.get("new_const_permit_date"))
    new_const_num = row.get("new_const_permit_num")
    cw_deed_dt = _parse_iso_date(row.get("earliest_cw_deed"))
    sba_dt = _parse_iso_date(row.get("earliest_sba_date"))

    # 1. Future planned washes -> permitted/projected opening
    if lifecycle == "future_planned":
        ref_dt = cw_permit_dt or new_const_dt
        yr = (ref_dt.year + 1) if ref_dt else None
        if yr and yr > 2028:
            yr = 2028
        ev = f"Planned car wash permit ({ref_dt.isoformat()})" if ref_dt else "Planned car wash in municipal pipeline"
        return (yr, ref_dt, False, "planned_permit", 0.85, ev)

    # 2. Modern new-construction car wash permit (supersedes old year_built if site was scraped & rebuilt!)
    if new_const_dt is not None:
        # If completed_date was used or issued_date, estimate opening ~180 days after permit issuance unless already completed
        is_completed = bool(row.get("new_const_completed"))
        est_dt = new_const_dt if is_completed else (new_const_dt + timedelta(days=180))
        est_yr = min(2026, est_dt.year)
        if yr_built is None or est_yr >= yr_built + 3:
            ev = f"New-construction car wash permit {new_const_num or ''} ({'completed' if is_completed else 'issued'} {new_const_dt.isoformat()})".strip()
            return (est_yr, est_dt, False, "permit_completion", 0.94 if is_completed else 0.90, ev)

    # 3. Tax assessor year_built (strongest direct source for standalone washes!)
    if yr_built is not None:
        standalone = fmt in ("express_tunnel", "self_serve", "touch_free_iba")
        conf = 0.88 if standalone else 0.78
        ev = f"County tax assessor year_built {yr_built} ({fmt.replace('_', ' ')})"
        return (yr_built, date(yr_built, 7, 1), False, "assessor_year_built", conf, ev)

    # 4. Car wash registry permit date (active/dark wash with recorded permit)
    if cw_permit_dt is not None:
        est_dt = cw_permit_dt + timedelta(days=180)
        est_yr = min(2026, est_dt.year)
        ev = f"Recorded car wash building permit ({cw_permit_dt.isoformat()})"
        return (est_yr, est_dt, False, "permit_completion", 0.86, ev)

    # 5. SBA 504/7(a) loan approval date matched to parcel
    if sba_dt is not None:
        ev = f"SBA 504/7(a) commercial loan approved {sba_dt.isoformat()}"
        return (sba_dt.year, sba_dt, False, "sba_loan", 0.80, ev)

    # 6. Earliest deed transfer to a car-wash-named operator/chain
    if cw_deed_dt is not None:
        ev = f"Earliest recorded deed to car wash operator ({cw_deed_dt.isoformat()})"
        return (cw_deed_dt.year, cw_deed_dt, False, "carwash_deed", 0.76, ev)

    return (None, None, False, None, None, None)


def estimate_nc_carwash_openings(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Stage A: Instant SQL opening-date triangulation for all car washes in a state."""
    st = state_fips.zfill(2)
    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        rows = conn.execute(
            """
            SELECT
                cw.carwash_uid,
                cw.canonical_id::text AS canonical_id,
                cw.lifecycle_status,
                cw.wash_format,
                cw.permit_date,
                cw.opened_year AS prev_opened_year,
                cw.opened_source AS prev_opened_source,
                cw.opened_is_pre_2014 AS prev_is_pre_2014,
                cw.vintage_cohort AS prev_cohort,
                p.year_built,
                (
                    SELECT COALESCE(pm.completed_date, pm.issued_date, pm.applied_date)
                    FROM core.permits AS pm
                    WHERE pm.canonical_id = cw.canonical_id
                      AND (
                          pm.description ~* '(new\\s*(car\\s*wash|carwash|commercial|building|const)|car\\s*wash\\s*tunnel|express\\s*car\\s*wash)'
                          OR (pm.work_class ~* 'new' AND COALESCE(pm.valuation, 0) >= 200000)
                      )
                    ORDER BY COALESCE(pm.completed_date, pm.issued_date, pm.applied_date) DESC NULLS LAST
                    LIMIT 1
                ) AS new_const_permit_date,
                (
                    SELECT pm.completed_date IS NOT NULL
                    FROM core.permits AS pm
                    WHERE pm.canonical_id = cw.canonical_id
                      AND (
                          pm.description ~* '(new\\s*(car\\s*wash|carwash|commercial|building|const)|car\\s*wash\\s*tunnel|express\\s*car\\s*wash)'
                          OR (pm.work_class ~* 'new' AND COALESCE(pm.valuation, 0) >= 200000)
                      )
                    ORDER BY COALESCE(pm.completed_date, pm.issued_date, pm.applied_date) DESC NULLS LAST
                    LIMIT 1
                ) AS new_const_completed,
                (
                    SELECT pm.permit_number
                    FROM core.permits AS pm
                    WHERE pm.canonical_id = cw.canonical_id
                      AND (
                          pm.description ~* '(new\\s*(car\\s*wash|carwash|commercial|building|const)|car\\s*wash\\s*tunnel|express\\s*car\\s*wash)'
                          OR (pm.work_class ~* 'new' AND COALESCE(pm.valuation, 0) >= 200000)
                      )
                    ORDER BY COALESCE(pm.completed_date, pm.issued_date, pm.applied_date) DESC NULLS LAST
                    LIMIT 1
                ) AS new_const_permit_num,
                (
                    SELECT MIN(COALESCE(t.sale_date, t.recording_date))
                    FROM core.parcel_transfer_members AS m
                    JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
                    WHERE m.canonical_id = cw.canonical_id
                      AND t.grantee_name ~* '(wash|autobell|zips|tidal|whistle|caliber|modwash|suds|splash|laser|sheetz|circle k|speedway)'
                ) AS earliest_cw_deed,
                (
                    SELECT MIN(s.approval_date)
                    FROM identity.sba_loans AS s
                    WHERE s.matched_canonical_id = cw.canonical_id
                ) AS earliest_sba_date
            FROM enrichment.car_washes AS cw
            LEFT JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id AND p.state_fips = %s
            WHERE cw.state_fips = %s
            """,
            (st, st),
        ).fetchall()

        updates: list[tuple[Any, ...]] = []
        by_source: dict[str, int] = {}
        by_cohort: dict[str, int] = {}
        for r in rows:
            d = dict(r)
            yr, dt, pre14, src, conf, ev = resolve_sql_opening(d)
            # Preserve existing ESRI Wayback result if SQL has no direct date
            if yr is None and d.get("prev_opened_source") == "wayback_satellite":
                by_source["wayback_satellite"] = by_source.get("wayback_satellite", 0) + 1
                c_prev = str(d.get("prev_cohort") or "unknown")
                by_cohort[c_prev] = by_cohort.get(c_prev, 0) + 1
                continue
            cohort = compute_vintage_cohort(yr, is_pre_2014=pre14, lifecycle_status=str(d.get("lifecycle_status") or "active"))
            by_source[src or "none"] = by_source.get(src or "none", 0) + 1
            by_cohort[cohort] = by_cohort.get(cohort, 0) + 1
            updates.append((yr, dt, pre14, src, conf, ev[:240] if ev else None, cohort, d["carwash_uid"]))

        if updates:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE enrichment.car_washes
                    SET
                        opened_year = %s,
                        opened_date = %s,
                        opened_is_pre_2014 = %s,
                        opened_source = %s,
                        opened_confidence = %s,
                        opened_evidence = %s,
                        vintage_cohort = %s,
                        updated_at = now()
                    WHERE carwash_uid = %s
                    """,
                    updates,
                )
            conn.commit()

    return {
        "state_fips": st,
        "total_rows": len(rows),
        "updated_rows": len(updates),
        "by_source": dict(sorted(by_source.items(), key=lambda kv: -kv[1])),
        "by_cohort": dict(sorted(by_cohort.items(), key=lambda kv: -kv[1])),
    }


def load_wayback_releases(years: tuple[str, ...] = WAYBACK_TARGET_YEARS) -> list[tuple[str, str, str]]:
    """Fetches ESRI Wayback config and selects one mid-year release per target year: [(year, date, url_template)]."""
    r = httpx.get(WAYBACK_CONFIG_URL, timeout=20.0)
    r.raise_for_status()
    cfg = r.json()
    by_yr: dict[str, list[tuple[str, str]]] = {}
    for _, meta in cfg.items():
        title = str(meta.get("itemTitle") or "")
        tmpl = str(meta.get("itemURL") or "").replace("http://", "https://")
        m = re.search(r"(20\d{2}-\d{2}-\d{2})", title)
        if m and tmpl:
            dt = m.group(1)
            by_yr.setdefault(dt[:4], []).append((dt, tmpl))
    out: list[tuple[str, str, str]] = []
    for yr in years:
        items = sorted(by_yr.get(yr) or [])
        if items:
            dt, tmpl = items[len(items) // 2]
            out.append((yr, dt, tmpl))
    return out


def lonlat_to_tile_px(lon: float, lat: float, zoom: int = 17) -> tuple[int, int, int, int]:
    """Converts (lon, lat) to Slippy tile (tx, ty) and exact pixel (px, py) within the 256x256 tile."""
    n = 2 ** zoom
    x_float = (lon + 180.0) / 360.0 * n
    y_float = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    tx = int(x_float)
    ty = int(y_float)
    px = int((x_float - tx) * 256)
    py = int((y_float - ty) * 256)
    return tx, ty, px, py


def _quadrant_hint(px: int, py: int) -> str:
    h = "left" if px < 85 else ("right" if px > 170 else "center")
    v = "top" if py < 85 else ("bottom" if py > 170 else "middle")
    return f"pixel ({px}, {py}) of 256x256 ({v}-{h})"


def _ask_wayback_pair(
    client: httpx.Client,
    *,
    api_key: str,
    model: str,
    b_early: bytes,
    b_late: bytes,
    dt_early: str,
    dt_late: str,
    px: int,
    py: int,
    name: str,
) -> tuple[bool, float, str]:
    """Asks vision model ONE binary question: was the commercial building in late image already standing in early image?"""
    prompt = (
        f"Compare these two 256x256 aerial satellite tiles of the EXACT SAME parcel ({name}) near pixel ({px},{py}). "
        f"Image 1 is from {dt_early}. Image 2 is from {dt_late}. "
        "Slight color, shadow, or season differences are normal across years. "
        f"Is the SAME main commercial building footprint shown at pixel ({px},{py}) in Image 2 ALREADY STANDING in Image 1 ({dt_early}), "
        f"or was Image 1 clearly bare dirt / trees / vacant land / a completely different structure with NO matching building there? "
        'Reply ONLY with valid JSON: {"already_built": true/false, "confidence": 0.0-0.95, "reason": "short <=90 chars"}'
    )
    resp = client.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": os.environ.get("PZIL_PUBLIC_BASE_URL", "https://github.com/jdw2111/propzilla"),
            "X-Title": "pzil-wayback-binary-search",
        },
        json={
            "model": model,
            "temperature": 0.0,
            "max_tokens": 90,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "text", "text": f"Image 1 ({dt_early}):"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b_early).decode("ascii"), "detail": "high"},
                        },
                        {"type": "text", "text": f"Image 2 ({dt_late}):"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b_late).decode("ascii"), "detail": "high"},
                        },
                    ],
                }
            ],
        },
    )
    resp.raise_for_status()
    raw_text = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content") or ""
    parsed = parse_json_object(raw_text) or {}
    already = bool(parsed.get("already_built"))
    conf = max(0.0, min(0.95, float(parsed.get("confidence") or 0.80)))
    reason = str(parsed.get("reason") or "").strip()
    return already, conf, reason


def classify_one_wayback(
    row: dict[str, Any],
    releases: list[tuple[str, str, str]],
    *,
    api_key: str,
    model: str = "openai/gpt-4o",
) -> dict[str, Any]:
    """Calibrated z=18 pairwise binary-search over ESRI Wayback (2014-2025) to find true construction/opening year."""
    lon = float(row["lon"])
    lat = float(row["lat"])
    name = str(row.get("name") or "Car Wash")
    rel_map = {yr: (dt, tmpl) for yr, dt, tmpl in releases}

    zoom = 18
    tx, ty, px, py = lonlat_to_tile_px(lon, lat, zoom)
    if px < 20 or px > 236 or py < 20 or py > 236:
        zoom = 17
        tx, ty, px, py = lonlat_to_tile_px(lon, lat, zoom)

    tile_cache: dict[str, tuple[str, bytes]] = {}

    def _get_tile(client: httpx.Client, yr: str) -> tuple[str, bytes]:
        if yr in tile_cache:
            return tile_cache[yr]
        dt, tmpl = rel_map[yr]
        u = tmpl.replace("{level}", str(zoom)).replace("{row}", str(ty)).replace("{col}", str(tx))
        r = client.get(u)
        r.raise_for_status()
        if len(r.content) < 1200:
            raise RuntimeError(f"Empty Wayback tile for {yr}")
        tile_cache[yr] = (dt, r.content)
        return tile_cache[yr]

    with httpx.Client(follow_redirects=True, timeout=35.0) as client:
        dt_late, b_late = _get_tile(client, "2025")
        dt_14, b_14 = _get_tile(client, "2014")

        # Fast-path: identical tile bytes between 2014 and 2025 -> definitely pre-2014
        if b_14 == b_late:
            return {
                "carwash_uid": row["carwash_uid"],
                "opened_year": 2014,
                "opened_date": None,
                "opened_is_pre_2014": True,
                "opened_source": "wayback_satellite",
                "opened_confidence": 0.90,
                "opened_evidence": f"ESRI Wayback (pre-2014): identical z={zoom} imagery from {dt_14} through {dt_late}",
                "vintage_cohort": "established_pre_2014",
            }

        # Step 1: 2014 vs 2025 pairwise check (eliminates ~70%+ legacy sites in 1 call with zero anchoring bias!)
        built_14, conf_14, reason_14 = _ask_wayback_pair(
            client, api_key=api_key, model=model, b_early=b_14, b_late=b_late,
            dt_early=dt_14, dt_late=dt_late, px=px, py=py, name=name,
        )
        if built_14:
            cohort = compute_vintage_cohort(
                2014, is_pre_2014=True, lifecycle_status=str(row.get("lifecycle_status") or "active")
            )
            return {
                "carwash_uid": row["carwash_uid"],
                "opened_year": 2014,
                "opened_date": None,
                "opened_is_pre_2014": True,
                "opened_source": "wayback_satellite",
                "opened_confidence": round(conf_14, 3),
                "opened_evidence": f"ESRI Wayback (pre-2014): {reason_14}"[:240],
                "vintage_cohort": cohort,
            }

        # Step 2: True post-2014 build! Binary search across [2016, 2018, 2020, 2022, 2024]
        # Probe 2020 first
        dt_20, b_20 = _get_tile(client, "2020")
        built_20, conf_20, reason_20 = _ask_wayback_pair(
            client, api_key=api_key, model=model, b_early=b_20, b_late=b_late,
            dt_early=dt_20, dt_late=dt_late, px=px, py=py, name=name,
        )
        if built_20:
            # Built between 2014 and 2020 -> probe 2018
            dt_18, b_18 = _get_tile(client, "2018")
            built_18, conf_18, reason_18 = _ask_wayback_pair(
                client, api_key=api_key, model=model, b_early=b_18, b_late=b_late,
                dt_early=dt_18, dt_late=dt_late, px=px, py=py, name=name,
            )
            if built_18:
                # Probe 2016
                dt_16, b_16 = _get_tile(client, "2016")
                built_16, conf_16, reason_16 = _ask_wayback_pair(
                    client, api_key=api_key, model=model, b_early=b_16, b_late=b_late,
                    dt_early=dt_16, dt_late=dt_late, px=px, py=py, name=name,
                )
                est_yr = 2015 if built_16 else 2017
                ev = f"ESRI Wayback (~{est_yr}): absent in {dt_14 if built_16 else dt_16}, standing by {dt_16 if built_16 else dt_18}"
                conf = min(conf_14, conf_16)
            else:
                est_yr = 2019
                ev = f"ESRI Wayback (~2019): absent in {dt_18}, standing by {dt_20}"
                conf = min(conf_18, conf_20)
        else:
            # Built after 2020 -> probe 2022
            dt_22, b_22 = _get_tile(client, "2022")
            built_22, conf_22, reason_22 = _ask_wayback_pair(
                client, api_key=api_key, model=model, b_early=b_22, b_late=b_late,
                dt_early=dt_22, dt_late=dt_late, px=px, py=py, name=name,
            )
            if built_22:
                est_yr = 2021
                ev = f"ESRI Wayback (~2021): absent in {dt_20}, standing by {dt_22}"
                conf = min(conf_20, conf_22)
            else:
                # Probe 2024
                dt_24, b_24 = _get_tile(client, "2024")
                built_24, conf_24, reason_24 = _ask_wayback_pair(
                    client, api_key=api_key, model=model, b_early=b_24, b_late=b_late,
                    dt_early=dt_24, dt_late=dt_late, px=px, py=py, name=name,
                )
                est_yr = 2023 if built_24 else 2025
                ev = f"ESRI Wayback (~{est_yr}): absent in {dt_22 if built_24 else dt_24}, standing by {dt_24 if built_24 else dt_late}"
                conf = min(conf_22, conf_24)

    cohort = compute_vintage_cohort(
        est_yr,
        is_pre_2014=False,
        lifecycle_status=str(row.get("lifecycle_status") or "active"),
    )
    return {
        "carwash_uid": row["carwash_uid"],
        "opened_year": est_yr,
        "opened_date": date(est_yr, 7, 1),
        "opened_is_pre_2014": False,
        "opened_source": "wayback_satellite",
        "opened_confidence": round(conf, 3),
        "opened_evidence": ev[:240],
        "vintage_cohort": cohort,
    }


def backfill_carwash_openings_wayback(
    db: Database,
    settings: Settings,
    *,
    state_fips: str = "37",
    limit: int = 900,
    workers: int = 10,
    model: str = "openai/gpt-4o",
    recheck_existing: bool = False,
) -> dict[str, Any]:
    """Stage B: Runs calibrated z=18 pairwise binary-search ESRI Wayback pass on undated brick-and-mortar washes."""
    api_key = settings.openrouter_api_key
    if not api_key:
        raise RuntimeError("PZIL_OPENROUTER_API_KEY is required for Wayback opening-date classification")

    releases = load_wayback_releases()
    st = state_fips.zfill(2)
    where_target = (
        "(cw.opened_year IS NULL OR cw.opened_source = 'wayback_satellite')"
        if recheck_existing
        else "cw.opened_year IS NULL"
    )
    with db.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT
                cw.carwash_uid,
                cw.name,
                cw.brand_name,
                cw.address,
                cw.city,
                cw.wash_format,
                cw.lifecycle_status,
                ST_X(cw.geom) AS lon,
                ST_Y(cw.geom) AS lat
            FROM enrichment.car_washes AS cw
            WHERE cw.state_fips = %s
              AND {where_target}
              AND cw.lifecycle_status <> 'future_planned'
              AND cw.wash_format <> 'mobile_detail'
              AND cw.geom IS NOT NULL
            ORDER BY CASE cw.wash_format
                WHEN 'express_tunnel' THEN 1
                WHEN 'self_serve' THEN 2
                WHEN 'touch_free_iba' THEN 3
                WHEN 'gas_station_wash' THEN 4
                ELSE 5
            END, cw.carwash_uid
            LIMIT %s
            """,
            (st, max(1, int(limit))),
        ).fetchall()

    results: list[dict[str, Any]] = []
    errors = 0
    by_cohort: dict[str, int] = {}

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 12))) as pool:
        futs = [
            pool.submit(classify_one_wayback, dict(r), releases, api_key=api_key, model=model)
            for r in rows
        ]
        for fut in as_completed(futs):
            try:
                res = fut.result()
                results.append(res)
                c = str(res.get("vintage_cohort") or "unknown")
                by_cohort[c] = by_cohort.get(c, 0) + 1
            except Exception:
                errors += 1

    updates = [
        (
            r["opened_year"],
            r["opened_date"],
            r["opened_is_pre_2014"],
            r["opened_source"],
            r["opened_confidence"],
            r["opened_evidence"],
            r["vintage_cohort"],
            r["carwash_uid"],
        )
        for r in results
        if r.get("opened_year") is not None
    ]
    if updates:
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE enrichment.car_washes
                    SET
                        opened_year = %s,
                        opened_date = %s,
                        opened_is_pre_2014 = %s,
                        opened_source = %s,
                        opened_confidence = %s,
                        opened_evidence = %s,
                        vintage_cohort = %s,
                        updated_at = now()
                    WHERE carwash_uid = %s
                    """,
                    updates,
                )
            conn.commit()

    return {
        "state_fips": st,
        "model": model,
        "wayback_snapshots": [dt for _, dt, _ in releases],
        "attempted": len(rows),
        "succeeded": len(results),
        "updated_dated": len(updates),
        "errors": errors,
        "by_cohort": dict(sorted(by_cohort.items(), key=lambda kv: -kv[1])),
    }


# Canonical chain brand normalization for clean local market-share aggregation
_BRAND_NORMALIZERS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bautobell\b", re.I), "Autobell"),
    (re.compile(r"\bzips\b", re.I), "Zips Car Wash"),
    (re.compile(r"\bsam'?s\s*x?press\b", re.I), "Sam's Xpress"),
    (re.compile(r"\btidal\s*wave\b", re.I), "Tidal Wave Auto Spa"),
    (re.compile(r"\bmod\s*wash\b", re.I), "ModWash"),
    (re.compile(r"\bwhistle\s*express\b", re.I), "Whistle Express"),
    (re.compile(r"\bcaliber\b", re.I), "Caliber Car Wash"),
    (re.compile(r"\btake\s*5\b", re.I), "Take 5 Car Wash"),
    (re.compile(r"\btommy'?s\s*express\b", re.I), "Tommy's Express"),
    (re.compile(r"\bthe\s*wave\b", re.I), "The Wave Car Wash"),
    (re.compile(r"\bcoastal\s*carolina\b", re.I), "Coastal Carolina Car Wash"),
    (re.compile(r"\bamerican\s*pride\b", re.I), "American Pride Xpress"),
    (re.compile(r"\brip\s*tide\b", re.I), "The RipTide Car Wash"),
    (re.compile(r"\bcar\s*wash\s*usa\b", re.I), "Car Wash USA Express"),
    (re.compile(r"\bbonnie\s*mist\b", re.I), "Bonnie Mist"),
    (re.compile(r"\bmister\s*car\s*wash\b", re.I), "Mister Car Wash"),
    (re.compile(r"\bclub\s*car\s*wash\b", re.I), "Club Car Wash"),
    (re.compile(r"\bsheetz\b", re.I), "Sheetz"),
    (re.compile(r"\bcircle\s*k\b", re.I), "Circle K"),
    (re.compile(r"\bspeedway\b", re.I), "Speedway"),
    (re.compile(r"\brefuel\b", re.I), "Refuel"),
    (re.compile(r"\bshell\b", re.I), "Shell"),
    (re.compile(r"\bexxon\b", re.I), "Exxon"),
    (re.compile(r"\bquiktrip|\bqt\b", re.I), "QuikTrip"),
    (re.compile(r"\bpirates\s*cove\b", re.I), "Pirates Cove Carwash"),
    (re.compile(r"\brocket\s*(wash\s*)?express\b", re.I), "Rocket Wash Express"),
]


def canonical_wash_brand(brand_name: str | None, name: str | None) -> str:
    txt = f"{brand_name or ''} {name or ''}".strip()
    for pat, canon in _BRAND_NORMALIZERS:
        if pat.search(txt):
            return canon
    return "Independent / Local"


def analyze_carwash_market_dynamics(
    db: Database,
    *,
    state_fips: str = "37",
    canonical_id: str | None = None,
    county_fips: str | None = None,
    radius_miles: float = 5.0,
) -> dict[str, Any]:
    """Computes format-separated brand market share, HHI, entry waves, and saturation for a trade area or county."""
    st = state_fips.zfill(2)
    meters = max(1609.0, min(float(radius_miles), 25.0) * 1609.344)
    scope_label = f"State {st}"
    trade_pop: int | None = None

    with db.connection() as conn:
        if canonical_id:
            subj = conn.execute(
                """
                SELECT situs_address, situs_city, county_fips,
                       ST_X(centroid) AS lon, ST_Y(centroid) AS lat
                FROM core.parcels
                WHERE canonical_id = %s::uuid
                """,
                (canonical_id,),
            ).fetchone()
            if not subj or subj["lon"] is None or subj["lat"] is None:
                return {"error": "Parcel not found or missing coordinates"}
            lon, lat = float(subj["lon"]), float(subj["lat"])
            scope_label = f"{radius_miles:.1f}mi around {subj['situs_address'] or canonical_id}"
            rows = conn.execute(
                """
                SELECT
                    cw.carwash_uid, cw.canonical_id::text AS canonical_id,
                    cw.name, cw.brand_name, cw.lifecycle_status, cw.wash_format,
                    cw.is_touch_free, cw.opened_year, cw.opened_is_pre_2014,
                    cw.opened_source, cw.vintage_cohort, cw.city, cw.county_fips,
                    pi.direct_vpd,
                    ROUND((ST_Distance(cw.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2) AS dist_mi
                FROM enrichment.car_washes AS cw
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
                WHERE cw.state_fips = %s
                  AND cw.geom IS NOT NULL
                  AND ST_DWithin(cw.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)
                ORDER BY dist_mi ASC
                """,
                (lon, lat, st, lon, lat, meters),
            ).fetchall()
            # Estimate trade-area population by summing intersecting Census tracts
            pop_row = conn.execute(
                """
                SELECT COALESCE(SUM(total_population), 0)::bigint AS pop
                FROM enrichment.census_acs_tract
                WHERE state_fips = %s
                  AND geom IS NOT NULL
                  AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, %s)
                """,
                (st, lon, lat, meters),
            ).fetchone()
            trade_pop = int(pop_row["pop"]) if pop_row and pop_row["pop"] else None
        else:
            clauses = ["cw.state_fips = %s"]
            params: list[Any] = [st]
            if county_fips:
                cf = county_fips.strip().zfill(3)
                clauses.append("cw.county_fips = %s")
                params.append(cf)
                scope_label = f"County {st}-{cf}"
                pop_row = conn.execute(
                    "SELECT COALESCE(SUM(total_population), 0)::bigint AS pop FROM enrichment.census_acs_tract WHERE state_fips = %s AND county_fips = %s",
                    (st, cf),
                ).fetchone()
                trade_pop = int(pop_row["pop"]) if pop_row and pop_row["pop"] else None
            else:
                scope_label = "North Carolina Statewide" if st == "37" else f"State {st}"
                pop_row = conn.execute(
                    "SELECT COALESCE(SUM(total_population), 0)::bigint AS pop FROM enrichment.census_acs_tract WHERE state_fips = %s",
                    (st,),
                ).fetchone()
                trade_pop = int(pop_row["pop"]) if pop_row and pop_row["pop"] else None
            rows = conn.execute(
                f"""
                SELECT
                    cw.carwash_uid, cw.canonical_id::text AS canonical_id,
                    cw.name, cw.brand_name, cw.lifecycle_status, cw.wash_format,
                    cw.is_touch_free, cw.opened_year, cw.opened_is_pre_2014,
                    cw.opened_source, cw.vintage_cohort, cw.city, cw.county_fips,
                    pi.direct_vpd, NULL::numeric AS dist_mi
                FROM enrichment.car_washes AS cw
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
                WHERE {' AND '.join(clauses)}
                """,
                params,
            ).fetchall()

    # Aggregate format mix, entry waves, tunnel brand shares, HHI, and saturation
    fixed_active = [r for r in rows if r["lifecycle_status"] == "active" and r["wash_format"] != "mobile_detail"]
    tunnels_active = [r for r in fixed_active if r["wash_format"] == "express_tunnel"]
    self_serve_active = [r for r in fixed_active if r["wash_format"] == "self_serve"]
    gas_active = [r for r in fixed_active if r["wash_format"] == "gas_station_wash"]
    touch_free_active = [r for r in fixed_active if r["wash_format"] == "touch_free_iba" or r["is_touch_free"]]
    dark_washes = [r for r in rows if r["lifecycle_status"] == "non_operating"]
    planned_washes = [r for r in rows if r["lifecycle_status"] == "future_planned"]
    planned_tunnels = [r for r in planned_washes if r["wash_format"] == "express_tunnel"]

    # Brand share within Express Tunnels (and overall fixed active)
    tunnel_brand_counts: dict[str, int] = {}
    for r in tunnels_active:
        b = canonical_wash_brand(r["brand_name"], r["name"])
        tunnel_brand_counts[b] = tunnel_brand_counts.get(b, 0) + 1

    tunnel_total = len(tunnels_active)
    tunnel_shares = []
    hhi = 0.0
    for brand, cnt in sorted(tunnel_brand_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        pct = round(100.0 * cnt / tunnel_total, 1) if tunnel_total else 0.0
        tunnel_shares.append({"brand": brand, "sites": cnt, "share_pct": pct})
        if brand == "Independent / Local":
            # Independents are fragmented single-site operators (~1 site each), so treat each as 1-site share in HHI
            hhi += cnt * ((100.0 / tunnel_total) ** 2) if tunnel_total else 0.0
        else:
            hhi += pct ** 2

    hhi_int = round(hhi)
    indep_pct = next((x["share_pct"] for x in tunnel_shares if x["brand"] == "Independent / Local"), 0.0)
    if tunnel_total == 0:
        mkt_struct = "no_express_tunnels"
    elif hhi_int >= 2500 or indep_pct < 35.0:
        mkt_struct = "chain_dominated"
    elif hhi_int >= 1400 or indep_pct < 60.0:
        mkt_struct = "moderately_concentrated"
    else:
        mkt_struct = "fragmented_independent"

    # Entry waves & opening timeline (tunnels vs all fixed washes)
    def _cohort_counts(subset: list[dict[str, Any]]) -> dict[str, int]:
        out = {
            "new_wave_2022_plus": 0,
            "boom_2017_2021": 0,
            "modern_2010_2016": 0,
            "established_pre_2014": 0,
            "legacy_pre_2010": 0,
            "unknown": 0,
        }
        for r in subset:
            c = str(r.get("vintage_cohort") or "unknown")
            if c in out:
                out[c] += 1
            else:
                out["unknown"] += 1
        return out

    tunnel_cohorts = _cohort_counts(tunnels_active)
    all_cohorts = _cohort_counts(fixed_active)

    tunnel_exact_years = sorted(
        int(r["opened_year"])
        for r in tunnels_active
        if r.get("opened_year") and not r.get("opened_is_pre_2014")
    )
    ss_exact_years = sorted(
        int(r["opened_year"])
        for r in self_serve_active
        if r.get("opened_year") and not r.get("opened_is_pre_2014")
    )

    openings_by_year: dict[str, dict[str, int]] = {}
    for r in fixed_active:
        yr = r.get("opened_year")
        if yr and not r.get("opened_is_pre_2014") and int(yr) >= 2015:
            yk = str(int(yr))
            b = openings_by_year.setdefault(yk, {"tunnels": 0, "self_serve": 0, "gas": 0, "other": 0, "total": 0})
            b["total"] += 1
            wf = r["wash_format"]
            if wf == "express_tunnel":
                b["tunnels"] += 1
            elif wf == "self_serve":
                b["self_serve"] += 1
            elif wf == "gas_station_wash":
                b["gas"] += 1
            else:
                b["other"] += 1

    # Recent entrants list (newest active washes since 2020)
    recent_entrants = [
        {
            "canonical_id": r["canonical_id"],
            "name": r["brand_name"] or r["name"],
            "wash_format": r["wash_format"],
            "opened_year": int(r["opened_year"]),
            "opened_source": r["opened_source"],
            "city": r["city"],
            "dist_mi": float(r["dist_mi"]) if r.get("dist_mi") is not None else None,
            "vpd": r["direct_vpd"],
        }
        for r in sorted(
            [x for x in fixed_active if x.get("opened_year") and not x.get("opened_is_pre_2014") and int(x["opened_year"]) >= 2020],
            key=lambda x: (-int(x["opened_year"]), float(x["dist_mi"] or 99)),
        )[:12]
    ]

    people_per_tunnel = round(trade_pop / tunnel_total) if (trade_pop and tunnel_total) else None
    people_per_fixed = round(trade_pop / len(fixed_active)) if (trade_pop and fixed_active) else None
    if people_per_tunnel is None:
        sat_tier = "underserved_zero_tunnels" if (trade_pop and trade_pop >= 15000) else "unknown"
    elif people_per_tunnel < 15000:
        sat_tier = "saturated"
    elif people_per_tunnel < 25000:
        sat_tier = "competitive"
    elif people_per_tunnel < 40000:
        sat_tier = "balanced"
    else:
        sat_tier = "underserved"

    vpds = [int(r["direct_vpd"]) for r in fixed_active if r.get("direct_vpd")]
    avg_vpd = round(sum(vpds) / len(vpds)) if vpds else None

    return {
        "scope": scope_label,
        "radius_miles": radius_miles if canonical_id else None,
        "population_estimate": trade_pop,
        "counts": {
            "fixed_active": len(fixed_active),
            "express_tunnels": tunnel_total,
            "self_serve": len(self_serve_active),
            "gas_station_wash": len(gas_active),
            "touch_free": len(touch_free_active),
            "dark_closed": len(dark_washes),
            "planned_total": len(planned_washes),
            "planned_tunnels": len(planned_tunnels),
        },
        "demand_saturation": {
            "people_per_tunnel": people_per_tunnel,
            "people_per_fixed_wash": people_per_fixed,
            "avg_corridor_vpd": avg_vpd,
            "saturation_tier": sat_tier,
        },
        "tunnel_market_share": {
            "hhi": hhi_int,
            "market_structure": mkt_struct,
            "independent_share_pct": indep_pct,
            "top_brands": tunnel_shares[:10],
        },
        "competitive_dynamics": {
            "tunnel_vintage_cohorts": tunnel_cohorts,
            "all_fixed_vintage_cohorts": all_cohorts,
            "newest_tunnel_year": tunnel_exact_years[-1] if tunnel_exact_years else None,
            "median_tunnel_year": tunnel_exact_years[len(tunnel_exact_years) // 2] if tunnel_exact_years else None,
            "median_self_serve_year": ss_exact_years[len(ss_exact_years) // 2] if ss_exact_years else None,
            "tunnels_opened_2022_plus": tunnel_cohorts["new_wave_2022_plus"],
            "tunnels_opened_2017_2021": tunnel_cohorts["boom_2017_2021"],
            "openings_by_year_2015_plus": dict(sorted(openings_by_year.items())),
            "recent_entrants": recent_entrants,
        },
    }
