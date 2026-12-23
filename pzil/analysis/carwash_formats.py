"""Deterministic 6-Format NC Car Wash Classifier (Tunnel vs Touch-Free vs Self-Serve vs Gas Station).

Uses cross-source public evidence already in `pzil` (zero LLM cost, 100% reproducible):
  1. Same-parcel NC DEQ Active UST Facilities (`identity.nc_licenses`) + Overture
     `gas_station` / `convenience_store` POIs + fuel chain brands -> `gas_station_wash`
  2. Verified NC & national express/conveyor tunnel chains + tunnel permit descriptions +
     large modern standalone wash footprints -> `express_tunnel`
  3. Touch-free / touchless / brushless / LaserWash / PDQ / Ryko / WashWorld -> `touch_free_iba`
     (also sets `is_touch_free = TRUE` on gas station washes advertising touch-free!)
  4. Self-serve / coin-op / wand bays + small/older non-fuel bay footprints -> `self_serve`
  5. Mobile detailing vs brick-and-mortar hand wash -> `mobile_detail` / `full_service_hand`
"""

from __future__ import annotations

import os

import base64
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx

from pzil.ai.llm_router import parse_json_object
from pzil.config import Settings
from pzil.db import Database

_TUNNEL_CHAINS_RE = re.compile(
    r"\b("
    r"autobell|zips\s*car|sam'?s\s*x?press|tidal\s*wave|mod\s*wash|the\s*wave\s*car|"
    r"whistle\s*express|coastal\s*carolina\s*car|american\s*pride\s*(x?press|car)|"
    r"rip\s*tide|car\s*wash\s*usa|caliber\s*car|tommy'?s\s*express|take\s*5\s*car|"
    r"blue\s*beacon|mister\s*car\s*wash|club\s*car\s*wash|quick\s*quack|go\s*car\s*wash|"
    r"super\s*suds|rocket\s*(express|wash\s*express)|bonnie\s*mist|wave\s*wash|splash\s*car|splash-n-dash|"
    r"whitewater\s*express|el\s*car\s*wash|crew\s*carwash|hurricane\s*express|mako\s*express|obxpress|"
    r"ride\s*with\s*pride|liberty\s*auto\s*spa|express\s*car\s*wash|express\s*auto\s*wash|"
    r"(car\s*)?wash\s*x?press|carwash\s*x?press|xpress\s*car\s*wash|xpress\s*wash|express\s*wash|"
    r"tunnel\s*wash|conveyor\s*wash|soft\s*cloth"
    r")\b",
    re.I,
)

_GAS_BRANDS_RE = re.compile(
    r"\b("
    r"sheetz|circle\s*k|speedway|shell|exxon(?:\s*mobil)?|mobil\s+(?:gas|mart|fuel|station|oil|on\s+the\s+run)|bp|7-?eleven|marathon|sunoco|"
    r"citgo|valero|chevron|texaco|murphy|refuel|quality\s*mart|kangaroo|pantry|"
    r"quiktrip|qt|wawa|costco|sam'?s\s*club|harris\s*teeter\s*fuel|pilot|love'?s|"
    r"flying\s*j|han-?dee\s*hugo|cruizers|wilco|scotchman|food\s*mart|quick\s*stop|"
    r"fuel|gas\s*station|petro|petroleum|oil\s*co|amoco|sinclair|phillips\s*66|conoco|"
    r"gulf|enmarket|ingels\s*gas|ingles\s*gas|spinx|racetrac"
    r")\b",
    re.I,
)

_TOUCH_FREE_RE = re.compile(
    r"\b("
    r"touch[\s-]*free|touchless|brushless|laser\s*wash|laserwash|laser\s*(clean|car\s*wash)|"
    r"no[\s-]*touch|touch[\s-]*less|pdq|ryko|washworld|in[\s-]*bay\s*auto|automatic\s*bay"
    r")\b",
    re.I,
)

_SELF_SERVE_RE = re.compile(
    r"\b("
    r"self[\s-]*serv(?:e|ice)?|coin[\s-]*op|coin\s*wash|u[\s-]*wash|you[\s-]*wash|diy\s*wash|"
    r"wand\s*wash|spray\s*wash|manual\s*wash|24[\s-]*hour\s*car\s*wash|24\s*hr\s*car\s*wash|"
    r"24\s*seven\s*car\s*wash|bays?\s*car\s*wash|do\s*it\s*yourself|wash\s*bays?|boat\s*wash"
    r")\b",
    re.I,
)

_MOBILE_RE = re.compile(
    r"\b(mobil[e]?\s*(car\s*wash|auto|detail(?:ing)?|wash)|pressure\s*wash|power\s*wash|soft\s*wash|on[\s-]*site\s*detail)\b",
    re.I,
)

# Non-car-wash false-positive businesses / facilities that must NOT sit in `enrichment.car_washes`
_NON_CARWASH_NAME_RE = re.compile(
    r"\b("
    r"pressure\s*wash|soft\s*wash|power\s*wash|house\s*wash|roof\s*wash|window\s*wash|"
    r"car\s*wash\s*investing|carwash\s*investing|capital\s*partners|automotive\s*consulting|"
    r"graphics|pdi\s+building|reroof\b|shingles|"
    r"apartments?(?:\s+carwash)?|university\s+suites"
    r")\b",
    re.I,
)

_NON_CARWASH_OWNER_RE = re.compile(
    r"\b("
    r"wells\s+fargo|bank\s+of\s+america|truist|duke\s+energy|north\s+hills\s+tower|carillon|"
    r"automotive\s+group|motors\b|honda\b|toyota\b|ford\b|chevrolet\b|dealership|"
    r"apartments?\b|multifamily|smithfield\s+fresh\s+meats|university\s+suites"
    r")\b",
    re.I,
)

_NON_CARWASH_LANDUSE_RE = re.compile(
    r"\b(air\s*rights?|multi[- ]?family|apart(?:ment)?s?|apt\b|office\s*tower|high\s*rise|hospital|university|school)\b",
    re.I,
)


def is_false_positive_carwash(row: dict[str, Any]) -> str | None:
    """Returns a rejection reason if a car_washes record is NOT a standalone commercial car wash facility."""
    name = str(row.get("name") or "").strip()
    brand = str(row.get("brand_name") or "").strip()
    owner = str(row.get("owner_name") or "").strip()
    land_use = str(row.get("land_use_desc") or "").strip()
    use_cat = str(row.get("use_category") or "").strip().lower()
    gov_level = str(row.get("gov_level") or "").strip()
    assessed = float(row.get("assessed_total") or 0)
    occ_cnt = int(row.get("occ_cnt") or 0)

    name_blob = f"{brand} {name}".strip()
    is_verified_chain = bool(_TUNNEL_CHAINS_RE.search(name_blob) or _TOUCH_FREE_RE.search(name_blob))

    # 1. Government / municipal / convention-center / school parcels are never commercial car washes
    if gov_level:
        return f"government_parcel:{gov_level}"

    # 2. Explicit non-car-wash business names (pressure washing, investing offices, graphics, apartment wash bays, reroof/PDI permits)
    if _NON_CARWASH_NAME_RE.search(name_blob) and not is_verified_chain:
        return "non_carwash_business_or_amenity"

    # 3. Auto dealer internal prep/PDI bays, corporate HQ skyscrapers, apartment complexes
    if _NON_CARWASH_OWNER_RE.search(owner) and not is_verified_chain:
        return "corporate_hq_dealer_or_apartment_owner"

    # 4. Air-rights towers, apartment complexes, multifamily/residential parcels (resident wash bays or home-based detailers)
    if (_NON_CARWASH_LANDUSE_RE.search(land_use) or use_cat in ("multifamily", "residential", "government", "school_civic")) and not is_verified_chain:
        return f"non_commercial_land_use:{land_use or use_cat}"

    # 5. High-value multi-tenant towers / malls ($15M+ with >=10 occupants, e.g. valet/parking-deck detailing kiosks)
    if assessed >= 15_000_000 and occ_cnt >= 10 and not is_verified_chain:
        return f"high_value_multi_tenant_tower:${int(assessed):,}/{occ_cnt}occ"

    return None

_HAND_DETAIL_RE = re.compile(
    r"\b("
    r"hand\s*car\s*wash|hand\s*wash|hand\s*scrub|handscrub|detailing|auto\s*detail|"
    r"detail\s*(shop|center|studio|garage)|car\s*wash\s*detail|carwash\s*detail|"
    r"ceramic\s*coat|window\s*tint|tint\s*&|valet\s*wash|full[\s-]*service\s*detail"
    r")\b",
    re.I,
)


def classify_single_carwash(row: dict[str, Any]) -> tuple[str, bool, bool, float, str]:
    """Returns (wash_format, is_touch_free, has_fuel_ust, confidence, evidence)."""
    text = " ".join(
        str(row.get(k) or "")
        for k in ("name", "brand_name", "owner_name", "status_evidence", "permit_desc")
    ).strip()
    has_ust = bool(row.get("has_ust"))
    has_gas_poi = bool(row.get("has_gas_poi"))
    is_touch_free = bool(_TOUCH_FREE_RE.search(text))
    is_tunnel_chain = bool(_TUNNEL_CHAINS_RE.search(text))
    is_gas_brand = bool(_GAS_BRANDS_RE.search(text))
    is_mobile = bool(_MOBILE_RE.search(text))
    is_hand = bool(_HAND_DETAIL_RE.search(text))
    is_self_kw = bool(_SELF_SERVE_RE.search(text))

    sqft = float(row.get("building_sqft") or 0)
    acres = float(row.get("lot_acres") or 0)
    yr = int(row.get("year_built") or 0)
    assessed = float(row.get("assessed_total") or 0)
    occ_cnt = int(row.get("occ_cnt") or 0)
    lifecycle = str(row.get("lifecycle_status") or "")
    permit_val = float(row.get("permit_valuation") or 0)

    # Backup generator USTs on high-value towers / hospitals / campuses are NOT retail fuel stations
    if has_ust and (assessed >= 12_000_000 or occ_cnt >= 10):
        has_ust = False
    if has_gas_poi and (assessed >= 15_000_000 and occ_cnt >= 10):
        has_gas_poi = False

    # 1. Explicit mobile wash / detailing (NOT a fixed tunnel/bay competitor!)
    if is_mobile and not is_tunnel_chain and not has_ust:
        return ("mobile_detail", False, False, 0.94, "Name/description indicates mobile wash or detailing service")

    # 2. Known Express/Conveyor Tunnel chains take priority (even if near fuel, e.g. Sam's Xpress != Sam's Club Fuel!)
    if is_tunnel_chain:
        ev = f"Verified express/tunnel chain or tunnel keyword ({row.get('brand_name') or row.get('name')})"
        return ("express_tunnel", is_touch_free, has_ust, 0.96, ev)

    # 3. Gas Station / C-Store Co-Located Wash (proven via NC DEQ Active UST OR Gas POI OR Fuel Brand!)
    if has_ust or has_gas_poi or is_gas_brand:
        ev_parts = []
        if has_ust:
            ev_parts.append("NC DEQ Active UST on parcel")
        if has_gas_poi:
            ev_parts.append("gas station/c-store POI on parcel")
        if is_gas_brand:
            ev_parts.append("fuel brand name")
        if is_touch_free:
            ev_parts.append("touch-free advertised")
        return ("gas_station_wash", is_touch_free, has_ust or is_gas_brand, 0.94, "; ".join(ev_parts))

    # 4. Explicit Touch-Free / Touchless / LaserWash IBA
    if is_touch_free:
        return ("touch_free_iba", True, False, 0.93, "Explicit touch-free / touchless / brushless / LaserWash signal")

    # 5. Explicit Self-Serve / Coin-Op / Wand Bays
    if is_self_kw:
        return ("self_serve", False, False, 0.91, "Explicit self-serve / coin-op / wand-bay signal")

    # 6. Full-service hand wash / detail shop (non-tunnel)
    if is_hand:
        return ("full_service_hand", False, False, 0.90, "Hand car wash / detailing / ceramic shop signal")

    # 7. Planned new-construction car wash permits (modern commercial permits >= $750k or >= 3,000 sf are almost always express tunnels)
    if lifecycle == "future_planned" and (permit_val >= 750_000 or sqft >= 3000 or "new construction" in text.lower() or "commercial carwash" in text.lower()):
        return ("express_tunnel", False, False, 0.84, "New commercial car wash construction permit (modern express tunnel profile)")

    # 8. Parcel Physical Footprint / Age Heuristics (strictly bounded to standalone car wash parcel scale!)
    is_standalone_scale = (occ_cnt <= 5) and (assessed < 12_000_000) and (acres == 0 or acres <= 4.5)
    if is_standalone_scale and sqft >= 3200 and sqft <= 20000 and (yr >= 2005 or assessed >= 1_500_000):
        return (
            "express_tunnel",
            False,
            False,
            0.78,
            f"Physical footprint heuristic: {int(sqft):,} sf standalone wash (built {yr or '?'}, assessed ${int(assessed):,})",
        )
    if is_standalone_scale and (
        (0 < sqft <= 2800 and (acres == 0 or acres <= 0.95) and (yr == 0 or yr <= 2012))
        or (0 < acres <= 0.75 and 0 < assessed < 800_000 and sqft < 2800)
    ):
        return (
            "self_serve",
            False,
            False,
            0.74,
            f"Physical footprint heuristic: compact standalone wash ({int(sqft) if sqft else '?'} sf, {acres:.2f} ac, built {yr or '?'}, assessed ${int(assessed):,})",
        )
    if is_standalone_scale and 0.95 <= acres <= 4.5 and 1_400_000 <= assessed <= 12_000_000:
        return (
            "express_tunnel",
            False,
            False,
            0.72,
            f"Site scale heuristic: {acres:.2f} ac standalone wash assessed ${int(assessed):,}",
        )

    return ("unknown", False, False, 0.40, "Insufficient brand, UST, or building-size evidence to assign format")


def classify_nc_carwash_formats(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Classifies all car washes in `enrichment.car_washes` by format and persists results."""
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
                cw.is_touch_free,
                cw.has_fuel_ust,
                cw.format_evidence,
                cw.name,
                cw.brand_name,
                cw.status_evidence,
                cw.permit_valuation::float8 AS permit_valuation,
                p.owner_name,
                p.land_use_desc,
                p.use_category,
                p.gov_level,
                p.building_sqft::float8 AS building_sqft,
                p.lot_acres::float8 AS lot_acres,
                p.year_built,
                p.assessed_total::float8 AS assessed_total,
                (
                    SELECT COUNT(*)::int FROM enrichment.parcel_occupants AS oc
                    WHERE oc.canonical_id = cw.canonical_id
                      AND COALESCE(oc.operating_status, 'open') <> 'permanently_closed'
                ) AS occ_cnt,
                EXISTS (
                    SELECT 1 FROM identity.nc_licenses AS l
                    WHERE l.source_id = 'ncdeq_ust_active'
                      AND l.matched_canonical_id = cw.canonical_id
                ) AS has_ust,
                EXISTS (
                    SELECT 1 FROM enrichment.parcel_occupants AS o
                    WHERE o.canonical_id = cw.canonical_id
                      AND o.primary_category IN ('gas_station', 'fuel')
                      AND COALESCE(o.operating_status, 'open') <> 'permanently_closed'
                ) AS has_gas_poi,
                (
                    SELECT string_agg(pm.description, ' | ')
                    FROM core.permits AS pm
                    WHERE pm.canonical_id = cw.canonical_id
                      AND pm.description ~* '(car\\s*wash|carwash|tunnel|self|touch|laser|bay)'
                ) AS permit_desc
            FROM enrichment.car_washes AS cw
            LEFT JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id AND p.state_fips = %s
            WHERE cw.state_fips = %s
            """,
            (st, st),
        ).fetchall()

        updates: list[tuple[Any, ...]] = []
        purge_uids: list[str] = []
        purge_cids: list[str] = []
        purge_reasons: dict[str, int] = {}
        counts: dict[str, int] = {}
        touch_free_total = 0
        fuel_ust_total = 0
        for r in rows:
            rd = dict(r)
            reject_reason = is_false_positive_carwash(rd)
            if reject_reason:
                purge_uids.append(r["carwash_uid"])
                if r.get("canonical_id"):
                    purge_cids.append(r["canonical_id"])
                rk = reject_reason.split(":")[0]
                purge_reasons[rk] = purge_reasons.get(rk, 0) + 1
                continue

            fmt, tf, ust, conf, ev = classify_single_carwash(rd)
            # Preserve prior aerial vision classification if deterministic rules return unknown
            prev_fmt = str(r.get("wash_format") or "unknown")
            prev_ev = str(r.get("format_evidence") or "")
            if fmt == "unknown" and prev_fmt != "unknown" and prev_ev.startswith("Aerial vision:"):
                counts[prev_fmt] = counts.get(prev_fmt, 0) + 1
                if r.get("is_touch_free"):
                    touch_free_total += 1
                if r.get("has_fuel_ust"):
                    fuel_ust_total += 1
                continue
            counts[fmt] = counts.get(fmt, 0) + 1
            if tf:
                touch_free_total += 1
            if ust:
                fuel_ust_total += 1
            updates.append((fmt, tf, ust, conf, ev[:240], r["carwash_uid"]))

        with conn.cursor() as cur:
            if purge_uids:
                cur.execute(
                    "DELETE FROM enrichment.car_washes WHERE carwash_uid = ANY(%s)",
                    (purge_uids,),
                )
            if purge_cids:
                cur.execute(
                    """
                    UPDATE enrichment.parcel_intel AS pi
                    SET carwash_status = NULL
                    WHERE pi.state_fips = %s
                      AND pi.canonical_id::text = ANY(%s)
                      AND NOT EXISTS (
                          SELECT 1 FROM enrichment.car_washes cw
                          WHERE cw.canonical_id = pi.canonical_id
                      )
                    """,
                    (st, purge_cids),
                )
            cur.executemany(
                """
                UPDATE enrichment.car_washes
                SET
                    wash_format = %s,
                    is_touch_free = %s,
                    has_fuel_ust = %s,
                    format_confidence = %s,
                    format_evidence = %s,
                    updated_at = now()
                WHERE carwash_uid = %s
                """,
                updates,
            )
        conn.commit()

    return {
        "state_fips": st,
        "total_classified": len(rows) - len(purge_uids),
        "purged_false_positives": len(purge_uids),
        "purge_reasons": purge_reasons,
        "updated_rows": len(updates),
        "by_format": dict(sorted(counts.items(), key=lambda kv: -kv[1])),
        "touch_free_flagged": touch_free_total,
        "fuel_ust_flagged": fuel_ust_total,
    }


VALID_WASH_FORMATS = frozenset(
    {
        "express_tunnel",
        "touch_free_iba",
        "self_serve",
        "gas_station_wash",
        "full_service_hand",
        "mobile_detail",
        "unknown",
    }
)

_AERIAL_SYSTEM_PROMPT = """You are a commercial real estate & car wash site analyst inspecting a 400ft x 400ft (120m x 120m) top-down aerial satellite photo centered on a North Carolina car wash coordinate.

Classify the property at the EXACT CENTER of the image into ONE `wash_format`:
- "express_tunnel": Long rectangular conveyor tunnel building (typically 90-160 ft long) with curved pay/stacking lanes entering one end and a bank of 8-30 angled or canopied vacuum stalls beside/behind it.
- "self_serve": Rectangular wash-bay block with 3-8 parallel drive-through bays (cars pull straight across the short axis of the building) plus small vacuum islands, NO gas station fuel canopy.
- "touch_free_iba": Compact standalone 1-2 lane in-bay automatic wash (short ~40-65 ft single/double drive-thru bay with a tight entry queue loop, NO long tunnel + massive vacuum canopy, NO gas pump canopy).
- "gas_station_wash": Gas station / convenience store with a prominent rectangular fuel pump canopy on the parcel (often with a compact 1-bay attached or adjacent car wash).
- "full_service_hand": Auto detailing shop, dealership/service garage, or hand-wash commercial building/lot with parked vehicles and NO conveyor tunnel, NO multi-bay self-serve block, and NO fuel canopy.
- "mobile_detail": Residential house, apartment complex, subdivision lot, or plain office suite with NO physical car wash facility at all (home-based / mobile wash business registered at a residential or office address).
- "unknown": ONLY if heavy tree cover, cloud/blur, or bare dirt makes the site genuinely impossible to identify.

Respond with ONLY a valid JSON object (no markdown):
{
  "wash_format": "<one of the 7 codes above>",
  "is_touch_free": <true only if compact IBA/touchless or name indicates touch-free, else false>,
  "has_fuel_canopy": <true if a gas station fuel canopy is visible on the site, else false>,
  "confidence": <float 0.0 to 0.95>,
  "visual_evidence": "<concise <=140 char description of the exact roof/bay/canopy/vacuum layout seen>"
}""".strip()


def esri_square_bbox(lon: float, lat: float, half_meters: float = 65.0) -> tuple[float, float, float, float]:
    """Computes a true 1:1 ground-scale square bounding box (min_lon, min_lat, max_lon, max_lat)."""
    d_lat = half_meters / 111_320.0
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    d_lon = half_meters / (111_320.0 * cos_lat)
    return (lon - d_lon, lat - d_lat, lon + d_lon, lat + d_lat)


def fetch_esri_aerial_jpeg(
    client: httpx.Client,
    lon: float,
    lat: float,
    *,
    half_meters: float = 65.0,
    size: int = 512,
) -> bytes:
    """Fetches a keyless 512x512 top-down ESRI World Imagery JPEG centered on (lon, lat)."""
    x1, y1, x2, y2 = esri_square_bbox(lon, lat, half_meters=half_meters)
    url = (
        "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export"
        f"?bbox={x1:.6f},{y1:.6f},{x2:.6f},{y2:.6f}&bboxSR=4326&imageSR=4326"
        f"&size={size},{size}&format=jpg&f=image"
    )
    resp = client.get(url, timeout=20.0)
    resp.raise_for_status()
    if not resp.content or len(resp.content) < 1500:
        raise ValueError(f"Unexpected small aerial image ({len(resp.content)} bytes)")
    return resp.content


def classify_one_aerial(
    row: dict[str, Any],
    *,
    api_key: str,
    model: str = "openai/gpt-4o-mini",
) -> dict[str, Any]:
    """Fetches ESRI aerial imagery for one car wash and classifies its physical format via vision."""
    lon = float(row["lon"])
    lat = float(row["lat"])
    with httpx.Client(timeout=35.0) as client:
        jpg = fetch_esri_aerial_jpeg(client, lon, lat, half_meters=68.0, size=512)
        b64 = base64.b64encode(jpg).decode("ascii")
        meta_parts = [
            f"Name: {row.get('name') or 'Unknown'}",
            f"Address: {row.get('address') or 'n/a'}, {row.get('city') or 'NC'}",
            f"Status: {row.get('lifecycle_status') or 'active'}",
        ]
        if row.get("owner_name"):
            meta_parts.append(f"Owner: {row['owner_name']}")
        if row.get("building_sqft"):
            meta_parts.append(f"Building: {int(float(row['building_sqft'])):,} sf")
        if row.get("lot_acres"):
            meta_parts.append(f"Lot: {float(row['lot_acres']):.2f} ac")
        if row.get("year_built"):
            meta_parts.append(f"Built: {row['year_built']}")

        payload = {
            "model": model,
            "temperature": 0.0,
            "max_tokens": 180,
            "messages": [
                {"role": "system", "content": _AERIAL_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Site context: " + " | ".join(meta_parts)},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/jpeg;base64,{b64}", "detail": "high"},
                        },
                    ],
                },
            ],
        }
        r = client.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": os.environ.get("PZIL_PUBLIC_BASE_URL", "https://github.com/jdw2111/propzilla"),
                "X-Title": "pzil-aerial-carwash-classifier",
            },
            json=payload,
        )
        r.raise_for_status()
        data = r.json()
        raw_text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        parsed = parse_json_object(raw_text) or {}
        fmt = str(parsed.get("wash_format") or "unknown").strip().lower()
        if fmt not in VALID_WASH_FORMATS:
            fmt = "unknown"
        conf = float(parsed.get("confidence") or 0.0)
        conf = max(0.0, min(0.95, conf))
        if conf < 0.62:
            fmt = "unknown"
        is_tf = bool(parsed.get("is_touch_free")) or (fmt == "touch_free_iba")
        has_fuel = bool(parsed.get("has_fuel_canopy")) or (fmt == "gas_station_wash")
        ev = str(parsed.get("visual_evidence") or "").strip()
        evidence = f"Aerial vision: {ev}" if ev else "Aerial vision classification (ESRI World Imagery)"
        return {
            "carwash_uid": row["carwash_uid"],
            "wash_format": fmt,
            "is_touch_free": is_tf,
            "has_fuel_ust": has_fuel,
            "format_confidence": round(conf, 3),
            "format_evidence": evidence[:240],
        }


def classify_unknown_carwashes_aerial(
    db: Database,
    settings: Settings,
    *,
    state_fips: str = "37",
    limit: int = 500,
    workers: int = 8,
    model: str = "openai/gpt-4o-mini",
) -> dict[str, Any]:
    """Runs parallel ESRI World Imagery + Vision classification across unclassified car washes."""
    api_key = settings.openrouter_api_key
    if not api_key:
        raise RuntimeError("PZIL_OPENROUTER_API_KEY is required for aerial vision classification")

    st = state_fips.zfill(2)
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT
                cw.carwash_uid,
                cw.name,
                cw.brand_name,
                cw.address,
                cw.city,
                cw.lifecycle_status,
                p.owner_name,
                p.building_sqft::float8 AS building_sqft,
                p.lot_acres::float8 AS lot_acres,
                p.year_built,
                ST_X(cw.geom) AS lon,
                ST_Y(cw.geom) AS lat
            FROM enrichment.car_washes AS cw
            LEFT JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id AND p.state_fips = %s
            WHERE cw.state_fips = %s
              AND cw.wash_format = 'unknown'
              AND cw.geom IS NOT NULL
            ORDER BY CASE cw.lifecycle_status WHEN 'non_operating' THEN 1 WHEN 'future_planned' THEN 2 ELSE 3 END,
                     cw.carwash_uid
            LIMIT %s
            """,
            (st, st, max(1, int(limit))),
        ).fetchall()

    results: list[dict[str, Any]] = []
    errors = 0
    by_format: dict[str, int] = {}

    def _run_row(r: dict[str, Any]) -> dict[str, Any]:
        return classify_one_aerial(r, api_key=api_key, model=model)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 12))) as pool:
        futs = [pool.submit(_run_row, dict(r)) for r in rows]
        for fut in as_completed(futs):
            try:
                res = fut.result()
                results.append(res)
                by_format[res["wash_format"]] = by_format.get(res["wash_format"], 0) + 1
            except Exception:
                errors += 1

    updates = [
        (
            r["wash_format"],
            r["is_touch_free"],
            r["has_fuel_ust"],
            r["format_confidence"],
            r["format_evidence"],
            r["carwash_uid"],
        )
        for r in results
        if r["wash_format"] != "unknown"
    ]
    if updates:
        with db.connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    UPDATE enrichment.car_washes
                    SET
                        wash_format = %s,
                        is_touch_free = (is_touch_free OR %s),
                        has_fuel_ust = (has_fuel_ust OR %s),
                        format_confidence = %s,
                        format_evidence = %s,
                        updated_at = now()
                    WHERE carwash_uid = %s
                    """,
                    updates,
                )
            conn.commit()

    return {
        "state_fips": st,
        "model": model,
        "attempted": len(rows),
        "succeeded": len(results),
        "updated_non_unknown": len(updates),
        "errors": errors,
        "by_format": dict(sorted(by_format.items(), key=lambda kv: -kv[1])),
    }
