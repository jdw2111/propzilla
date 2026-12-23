"""North Carolina parcel field normalizers (NC OneMap + 4 Metro GIS overrides).

Explicitly encodes hard-won Mecklenburg & NC lessons (Propzilla Lessons L2, L3, L7):
  - Mecklenburg `totalac` with `txt_landunittype == 'LOT'` is a lot count, NOT acres -> withhold!
  - Mecklenburg `zipcode` is owner billing ZIP, NOT situs ZIP -> read situs ZIP only!
  - Mecklenburg `ZoneDes` is actual zoning district, NOT `ZoneClass`.
  - Unknown fields stay NULL; withheld fields preserve raw value + basis in `withheld_fields`.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from pzil.identity import (
    canonical_parcel_id,
    classify_owner_type,
    coords_in_state_bbox,
    normalize_address,
    normalize_owner_name,
    normalize_zip5,
)
from pzil.provenance import WithholdTracker

SQFT_PER_ACRE = Decimal("43560")


def _first(attrs: dict[str, Any], *keys: str) -> Any:
    lower = {k.lower(): v for k, v in attrs.items()}
    for k in keys:
        v = lower.get(k.lower())
        if v is not None and str(v).strip() != "":
            return v
    return None


def _to_dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val).strip().replace(",", "").replace("$", ""))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _to_int(val: Any) -> int | None:
    d = _to_dec(val)
    return int(d) if d is not None else None


def _to_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if isinstance(val, (int, float)) and val > 10_000_000_000:
        # ArcGIS epoch milliseconds
        try:
            return datetime.fromtimestamp(val / 1000.0, tz=timezone.utc).date()
        except (ValueError, OSError):
            return None
    s = str(val).strip()
    if not s or s in ("0", "00000000"):
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _ring_centroid(geom: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """Computes simple bounding-box midpoint from ArcGIS JSON geometry (`rings` or `x`/`y`)."""
    if not geom:
        return (None, None)
    if "x" in geom and "y" in geom and geom["x"] is not None and geom["y"] is not None:
        return (float(geom["x"]), float(geom["y"]))
    rings = geom.get("rings") or []
    xs: list[float] = []
    ys: list[float] = []
    for ring in rings:
        for pt in ring:
            if len(pt) >= 2:
                xs.append(float(pt[0]))
                ys.append(float(pt[1]))
    if not xs:
        return (None, None)
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def map_nc_parcel_feature(
    feature: dict[str, Any],
    *,
    county_fips: str,
    source_id: str,
    retrieved_at: datetime,
    build_id: str,
    is_mecklenburg_direct: bool = False,
) -> dict[str, Any] | None:
    """Maps one NC OneMap or direct-county ArcGIS parcel feature into the narrow `core.parcels` contract."""
    attrs = feature.get("attributes") or {}
    geom = feature.get("geometry")
    tracker = WithholdTracker()

    co = county_fips.strip()
    if len(co) == 5 and co.startswith("37"):
        co = co[2:]
    co = co.zfill(3)

    pid = _first(attrs, "parno", "pid", "pin", "parcel_id", "parcelid", "altparno", "reid")
    if pid is None:
        return None
    parcel_id = str(pid).strip()
    if not parcel_id:
        return None

    alt_pid = _first(attrs, "altparno", "nparno", "pin_num", "reid")
    lon, lat = _ring_centroid(geom)
    if lon is not None and lat is not None and not coords_in_state_bbox("37", lon, lat):
        tracker.withhold("coordinates", {"lon": lon, "lat": lat}, "out_of_state_bbox")
        lon, lat = None, None

    # Situs address — explicit protection against Mecklenburg mailing ZIP contamination (Lesson L3)
    situs_addr = _first(attrs, "siteadd", "situs_addr", "full_address", "site_address", "address", "phyaddr1")
    situs_city = _first(attrs, "scity", "situs_city", "mcity", "city", "phycity")
    if is_mecklenburg_direct:
        situs_zip = normalize_zip5(_first(attrs, "situs_zip", "sitezip", "szip", "phyzip"))
        # Explicitly ignore bare `zipcode` on Mecklenburg direct layers (owner billing ZIP)
    else:
        situs_zip = normalize_zip5(_first(attrs, "szip", "situs_zip", "sitezip", "phyzip"))

    owner_name = _first(attrs, "ownname", "owner_name", "owner", "ownname2")
    mail_addr = _first(attrs, "mailadd", "mail_addr", "maddr1", "owner_address")
    mail_city = _first(attrs, "mcity", "mail_city", "owner_city")
    mail_state = _first(attrs, "mstate", "mail_state", "owner_state")
    mail_zip = normalize_zip5(_first(attrs, "mzip", "mail_zip", "owner_zip", "zipcode" if is_mecklenburg_direct else "mzip"))

    norm_situs = normalize_address(str(situs_addr)) if situs_addr else None
    norm_mail = normalize_address(str(mail_addr)) if mail_addr else None
    is_absentee: bool | None = None
    if norm_situs and norm_mail:
        is_absentee = norm_situs != norm_mail

    # Lot area — explicit guard against Mecklenburg `txt_landunittype == 'LOT'` (Lesson L2)
    land_unit = str(_first(attrs, "txt_landunittype", "land_unit_type") or "").strip().upper()
    raw_acres = _to_dec(_first(attrs, "gisacres", "recareano", "totalac", "num_totalac", "acres", "deed_acres"))
    lot_acres: Decimal | None = None
    lot_sqft: Decimal | None = None
    if raw_acres is not None and raw_acres > 0:
        if land_unit == "LOT":
            tracker.withhold("lot_acres", str(raw_acres), "land_unit_is_lot_count_not_acres")
        elif raw_acres > Decimal("50000"):
            tracker.withhold("lot_acres", str(raw_acres), "implausible_acres_gt_50000")
        else:
            lot_acres = raw_acres.quantize(Decimal("0.0001"))
            lot_sqft = (lot_acres * SQFT_PER_ACRE).quantize(Decimal("0.01"))

    # Assessment & building
    land_val = _to_dec(_first(attrs, "landval", "land_value", "lndval"))
    impr_val = _to_dec(_first(attrs, "improvval", "improvement_value", "bldgval", "impval"))
    total_val = _to_dec(_first(attrs, "parval", "total_value", "assessed_total", "totval"))
    year_built = _to_int(_first(attrs, "structyear", "year_built", "yrblt", "yearbuilt"))
    if year_built is not None and not (1700 <= year_built <= 2030):
        tracker.withhold("year_built", year_built, "implausible_year_built")
        year_built = None

    # Zoning code: prefer ZoneDes over ZoneClass on Mecklenburg (Lesson L3)
    if is_mecklenburg_direct:
        zoning_code = _first(attrs, "ZoneDes", "zoning", "zoning_code")
    else:
        zoning_code = _first(attrs, "zoning", "zoning_code", "zoning_des", "zonedes")

    # Effective / sale date
    effective_date = _to_date(_first(attrs, "revdatetx", "reviseddate", "edit_date", "as_of_date"))
    last_sale_date = _to_date(_first(attrs, "saledate", "sale_date", "dateofsale"))
    raw_sale_price = _to_dec(_first(attrs, "saleprice", "sale_price", "price"))
    if raw_sale_price is not None and raw_sale_price <= 0:
        tracker.withhold("last_sale_price", str(raw_sale_price), "non_positive_sale_price")
        raw_sale_price = None

    return {
        "state_fips": "37",
        "county_fips": co,
        "parcel_id": parcel_id,
        "canonical_id": str(canonical_parcel_id("37", co, parcel_id)),
        "alt_parcel_id": str(alt_pid).strip() if alt_pid else None,
        "latitude": lat,
        "longitude": lon,
        "situs_address": str(situs_addr).strip() if situs_addr else None,
        "situs_city": str(situs_city).strip() if situs_city else None,
        "situs_state": "NC",
        "situs_zip5": situs_zip,
        "normalized_address": norm_situs,
        "owner_name": str(owner_name).strip() if owner_name else None,
        "owner_name_norm": normalize_owner_name(str(owner_name)) if owner_name else None,
        "owner_type": classify_owner_type(str(owner_name) if owner_name else None),
        "mail_address": str(mail_addr).strip() if mail_addr else None,
        "mail_city": str(mail_city).strip() if mail_city else None,
        "mail_state": str(mail_state).strip()[:2].upper() if mail_state else None,
        "mail_zip5": mail_zip,
        "is_absentee": is_absentee,
        "land_value": land_val,
        "improvement_value": impr_val,
        "assessed_total": total_val,
        "tax_year": _to_int(_first(attrs, "taxyear", "tax_year")),
        "lot_sqft": lot_sqft,
        "lot_acres": lot_acres,
        "building_sqft": _to_dec(_first(attrs, "sqft", "heatedarea", "bldg_sqft", "total_area")),
        "year_built": year_built,
        "bedrooms": _to_int(_first(attrs, "bedrooms", "beds")),
        "bathrooms": _to_dec(_first(attrs, "bathrooms", "baths", "fullbaths")),
        "stories": _to_dec(_first(attrs, "stories", "numstories")),
        "property_class": str(_first(attrs, "parusedesc", "prop_class", "landuse", "use_desc") or "").strip() or None,
        "land_use_code": str(_first(attrs, "parusecode", "land_use_code", "usecode") or "").strip() or None,
        "land_use_desc": str(_first(attrs, "parusedesc", "land_use_desc", "desc_") or "").strip() or None,
        "subdivision": str(_first(attrs, "subdivisio", "subdivision", "subdiv") or "").strip() or None,
        "legal_description": str(_first(attrs, "legdecfull", "legal_desc", "legal") or "").strip() or None,
        "last_sale_date": last_sale_date,
        "last_sale_price": raw_sale_price,
        "last_sale_price_basis": "assessor_field" if raw_sale_price is not None else "missing",
        "zoning_code": str(zoning_code).strip() if zoning_code else None,
        "split_zoned": None,  # Unknown until explicitly checked against zoning polygon layer
        "permit_count": None,  # Unknown until county permit coverage confirmed
        "source_id": source_id,
        "effective_date": effective_date,
        "retrieved_at": retrieved_at,
        "built_at": datetime.now(timezone.utc),
        "build_id": build_id,
        "withheld_fields": tracker.to_dict(),
        "raw_attributes": attrs,
        "_arcgis_geometry": geom,
    }
