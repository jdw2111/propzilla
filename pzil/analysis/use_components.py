"""Multi-use parcel component & parcel lineage engine (Schema 30).

Separates a legal land polygon (`core.parcels`) from its existing and planned
physical use slices (`core.parcel_use_components`) and tracks parcel
assemblies, vertical condo splits, and redevelopment transitions
(`core.parcel_lineage`).

Zero-cost NC sources:
  1. `enrichment.planned_projects` (32k+ NC rezonings, site plans, stormwater, permits)
  2. `enrichment.parcel_occupants` (Overture + OSM active tenants)
  3. `core.permits` (multi-permit redevelopment clusters on the same parcel)
  4. `core.parcels_37` (vertical condo stacks & developer assemblies)
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Any

from pzil.db import Database

log = logging.getLogger(__name__)


@dataclass(slots=True)
class UseComponent:
    component_use: str
    sub_use: str | None = None
    units_or_spaces: int | None = None
    unit_label: str | None = None
    area_sqft: float | None = None
    area_acres: float | None = None
    floor_range: str | None = None
    access_type: str | None = None
    affordability_notes: str | None = None
    confidence: float = 0.85
    evidence_text: str | None = None


# ---------------------------------------------------------------------------
# Regex extractors for real NC rezoning / site-plan / permit descriptions
# ---------------------------------------------------------------------------
_RE_DENIED = re.compile(r"\b(rezoning\s+was\s+denied|denied|withdrawn|void|cancelled|canceled)\b", re.I)

_RE_MF_UNITS = re.compile(
    r"(?:up\s+to\s+)?(\d{1,4}(?:,\d{3})?)\s*(?:-\s*unit\s+)?(?:multi[- ]?family|multifamily|apartment|apt|condo(?:minium)?|residential|dwelling|mixed[- ]?income|senior\s+living|active\s+adult|student\s+housing)\s*(?:units?|residences?|dwellings?|homes?)",
    re.I,
)
_RE_MF_UNITS_ALT = re.compile(
    r"(?:multi[- ]?family|multifamily|apartments?|condos?)\s*(?:building|tower|development|complex|project)?\s*(?:with|of|containing|:)?\s*(?:up\s+to\s+)?(\d{1,4}(?:,\d{3})?)\s*units?",
    re.I,
)
_RE_TOWNHOME_UNITS = re.compile(
    r"(?:up\s+to\s+)?(\d{1,4}(?:,\d{3})?)\s*(?:town\s*homes?|townhouses?|single[- ]?family(?:\s+attached|\s+detached)?\s*(?:homes?|lots?|units?|dwellings?)|sfr\s+lots?|residential\s+lots?)",
    re.I,
)

_RE_RETAIL_SF = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?\s*[kK]?)\s*(?:sq\.?\s*ft\.?|square\s*feet|sf|gsf)\s*(?:of\s+)?(?:ground[- ]?floor\s+)?(?:retail|restaurant|commercial|shop(?:ping)?|food\s+and\s+beverage|f&b|qsr|commercial\s+area)",
    re.I,
)
_RE_RETAIL_SF_POST = re.compile(
    r"(?:ground[- ]?floor\s+)?(?:retail|restaurant|commercial\s+space)\s*(?:of|:|\(|with)?\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?\s*[kK]?)\s*(?:sq\.?\s*ft\.?|square\s*feet|sf|gsf)",
    re.I,
)

_RE_MEDICAL_SF = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?\s*[kK]?)\s*(?:sq\.?\s*ft\.?|square\s*feet|sf|gsf)\s*(?:of\s+)?(?:medical\s+office|mob|clinic|healthcare|hospital|urgent\s+care|dental|veterinary)",
    re.I,
)
_RE_OFFICE_SF = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?\s*[kK]?)\s*(?:sq\.?\s*ft\.?|square\s*feet|sf|gsf)\s*(?:of\s+)?(?:class\s+[a-c]\s+)?(?:office|life\s+science|lab(?:oratory)?|biotech|corporate\s+hq)",
    re.I,
)
_RE_INDUSTRIAL_SF = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?\s*[kK]?)\s*(?:sq\.?\s*ft\.?|square\s*feet|sf|gsf)\s*(?:of\s+)?(?:industrial|warehouse|distribution|logistics|flex|manufacturing|cold\s+storage|data\s+center)",
    re.I,
)
_RE_STORAGE_SF = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?\s*[kK]?)\s*(?:sq\.?\s*ft\.?|square\s*feet|sf|gsf)\s*(?:of\s+)?(?:self[- ]?storage|mini[- ]?storage|climate[- ]?controlled\s+storage)",
    re.I,
)

_RE_HOTEL_KEYS = re.compile(
    r"(\d{2,4})\s*(?:-\s*)?(?:room|key|suite)s?\s*(?:hotel|boutique\s+hotel|lodging|inn|hospitality|extended\s+stay)",
    re.I,
)
_RE_HOTEL_KEYS_POST = re.compile(
    r"(?:hotel|boutique\s+hotel|lodging)\s*(?:with|of|:)?\s*(\d{2,4})\s*(?:rooms?|keys?|suites?)",
    re.I,
)

_RE_PARKING_SPACES = re.compile(
    r"(\d{2,4}(?:,\d{3})?)\s*(?:-\s*)?(?:space|stall|car|vehicle)s?\s*(?:structured\s+)?(?:parking|parking\s+deck|parking\s+garage|podium\s+parking|surface\s+parking)",
    re.I,
)
_RE_PARKING_SPACES_POST = re.compile(
    r"(?:parking\s+(?:deck|garage|structure|podium|lot)|structured\s+parking|underground\s+parking)\s*(?:with|of|containing|:|\()?\s*(\d{2,4}(?:,\d{3})?)\s*(?:spaces?|stalls?|cars?)?",
    re.I,
)
_RE_PARKING_KW = re.compile(
    r"\b(parking\s+(?:deck|garage|structure|podium)|structured\s+parking|underground\s+parking|podium\s+parking|shared\s+parking)\b",
    re.I,
)

_RE_PUBLIC_SF = re.compile(
    r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?\s*[kK]?)\s*(?:sq\.?\s*ft\.?|square\s*feet|sf)\s*(?:of\s+)?(?:public\s+(?:plaza|space|open\s+space|park|courtyard|promenade)|civic\s+(?:plaza|space)|open\s+space|pocket\s+park|greenway)",
    re.I,
)
_RE_PUBLIC_ACRES = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:acres?|ac\.?)\s*(?:of\s+)?(?:public\s+(?:park|plaza|open\s+space|space)|open\s+space|parkland|greenway|civic\s+space|conservation)",
    re.I,
)
# Careful: do NOT match shopping center names like "Tarheel Plaza" or "Oak Stump Plaza"!
_RE_PUBLIC_KW = re.compile(
    r"\b(public\s+(?:plaza|spaces?|open\s+space|park|courtyard|promenade|access\s+easement|amphitheater)|civic\s+(?:plaza|space|green)|pocket\s+park|privately\s+owned\s+public|open\s+space\s+(?:plaza|park|corridor)|greenway\s+(?:trail|easement|connection)|publicly\s+accessible\s+(?:plaza|park|space))\b",
    re.I,
)

_RE_AFFORDABLE = re.compile(
    r"\b(affordable\s+housing|lihtc|workforce\s+housing|income[- ]?restricted|mixed[- ]?income|ami\b|section\s+8)\b",
    re.I,
)
_RE_GROUND_FLOOR = re.compile(r"\b(ground[- ]?floor|first[- ]?floor|street[- ]?level|podium)\b", re.I)
_RE_STORIES = re.compile(r"\b(\d{1,2})\s*(?:-|\s)?(?:story|stories|floor|floors)\b", re.I)

_RE_KW_MF = re.compile(r"\b(multi[- ]?family|multifamily|apartments?|condominiums?|mixed[- ]?income\s+housing|senior\s+apartments?)\b", re.I)
_RE_KW_RES = re.compile(r"\b(town\s*homes?|townhouses?|single[- ]?family|subdivision|residential\s+lots?)\b", re.I)
_RE_KW_RETAIL = re.compile(r"\b(retail|restaurant|qsr|fast\s+food|coffee\s+shop|grocery|shopping\s+center|commercial\s+outparcel|commercial\s+area|drive[- ]?thru|pharmacy|convenience\s+store|bar\s+and\s+grill)\b", re.I)
_RE_KW_MEDICAL = re.compile(r"\b(medical\s+office|clinic|hospital|urgent\s+care|healthcare|dental|veterinary|ambulatory)\b", re.I)
_RE_KW_OFFICE = re.compile(r"\b(office\s+(?:building|tower|space|park|uses?)|corporate\s+(?:hq|campus)|life\s+science|biotech|lab\s+space|co-?working)\b", re.I)
_RE_KW_INDUSTRIAL = re.compile(r"\b(warehouse|industrial|distribution\s+center|logistics|manufacturing|flex\s+(?:building|space|development)|data\s+center|cold\s+storage)\b", re.I)
_RE_KW_HOTEL = re.compile(r"\b(hotel|boutique\s+hotel|motel|lodging|extended\s+stay|resort)\b", re.I)
_RE_KW_CARWASH = re.compile(r"\b(car\s*wash|express\s+wash|auto\s+wash)\b", re.I)
_RE_KW_STORAGE = re.compile(r"\b(self[- ]?storage|mini[- ]?storage|climate[- ]?controlled\s+storage)\b", re.I)
_RE_KW_CIVIC = re.compile(r"\b(school|day\s*care|child\s*care|church|worship|library|fire\s+station|police|municipal|community\s+center|university|college)\b", re.I)
_RE_KW_MIXED = re.compile(r"\b(mixed[- ]?use|town\s+center|live[- ]?work[- ]?play|nmx|rmx|mud|mudd|transit[- ]?oriented|tod)\b", re.I)


def _parse_num(raw: str | None) -> float | None:
    if not raw:
        return None
    s = raw.strip().lower().replace(",", "")
    mult = 1.0
    if s.endswith("k"):
        mult = 1000.0
        s = s[:-1].strip()
    try:
        val = float(s) * mult
        return val if val > 0 else None
    except ValueError:
        return None


def _is_denied_project(status: str | None, description: str | None) -> bool:
    blob = f"{status or ''} {description or ''}"
    return bool(_RE_DENIED.search(blob))


def parse_project_components(
    project_name: str | None,
    description: str | None,
    project_category: str | None = None,
    growth_pillar: str | None = None,
    units_or_lots: int | None = None,
    project_status: str | None = None,
) -> list[UseComponent]:
    """Extracts 1..N structured physical use components from a planned project.

    For example, a description like:
      "200 multi-family units, 18,000 sf ground floor retail, 260-space
       structured parking deck, and 12,000 sf public plaza"
    returns 4 distinct UseComponent rows: multifamily, retail, parking, public_space.
    """
    if _is_denied_project(project_status, description):
        return []

    name = (project_name or "").strip()
    desc = (description or "").strip()
    blob = f"{name}. {desc}".strip()
    if not blob or blob == ".":
        return []

    components: dict[str, UseComponent] = {}
    afford_m = _RE_AFFORDABLE.search(blob)
    afford_note = afford_m.group(1).strip() if afford_m else None
    has_ground_floor = bool(_RE_GROUND_FLOOR.search(blob))
    stories_m = _RE_STORIES.search(blob)
    stories_num = int(stories_m.group(1)) if stories_m and stories_m.group(1).isdigit() else None

    # 1. Multifamily
    mf_units = None
    for pat in (_RE_MF_UNITS, _RE_MF_UNITS_ALT):
        m = pat.search(blob)
        if m:
            v = _parse_num(m.group(1))
            if v and 2 <= v <= 10000:
                mf_units = int(round(v))
                break
    if mf_units is not None or _RE_KW_MF.search(blob) or project_category == "multifamily":
        u = mf_units or (units_or_lots if (units_or_lots and units_or_lots >= 5 and (project_category == "multifamily" or _RE_KW_MF.search(blob))) else None)
        floor_rng = f"2–{stories_num}" if (stories_num and stories_num >= 3 and has_ground_floor) else (f"1–{stories_num}" if stories_num and stories_num >= 2 else None)
        components["multifamily"] = UseComponent(
            component_use="multifamily",
            sub_use="midrise_apartments" if (stories_num and stories_num >= 4) or (u and u >= 100) else "multifamily_residential",
            units_or_spaces=u,
            unit_label="units" if u else None,
            floor_range=floor_rng,
            access_type="private",
            affordability_notes=afford_note,
            confidence=0.92 if u else 0.80,
            evidence_text=blob[:200],
        )

    # 2. Single-family / townhome residential (can coexist with MF in master-planned mixed-use!)
    th_m = _RE_TOWNHOME_UNITS.search(blob)
    th_units = int(round(_parse_num(th_m.group(1)))) if th_m and _parse_num(th_m.group(1)) else None
    if th_units is not None or (_RE_KW_RES.search(blob) and "multifamily" not in components) or (project_category == "subdivision" and "multifamily" not in components):
        u = th_units or (units_or_lots if (units_or_lots and units_or_lots > 0 and "multifamily" not in components) else None)
        is_th = bool(re.search(r"town\s*home|townhouse", blob, re.I))
        components["residential"] = UseComponent(
            component_use="residential",
            sub_use="townhomes" if is_th else "single_family_subdivision",
            units_or_spaces=u,
            unit_label="units" if is_th and u else ("lots" if u else None),
            access_type="private",
            affordability_notes=afford_note if "multifamily" not in components else None,
            confidence=0.90 if u else 0.78,
            evidence_text=blob[:200],
        )

    # 3. Retail / Restaurant / Ground-Floor Commercial
    ret_sf = None
    for pat in (_RE_RETAIL_SF, _RE_RETAIL_SF_POST):
        m = pat.search(blob)
        if m:
            v = _parse_num(m.group(1))
            if v and 200 <= v <= 5_000_000:
                ret_sf = round(v, 1)
                break
    if ret_sf is not None or _RE_KW_RETAIL.search(blob) or project_category == "qsr_retail" or growth_pillar == "retail_gravity":
        sub = "ground_floor_retail" if (has_ground_floor or "multifamily" in components) else "retail_commercial"
        components["retail"] = UseComponent(
            component_use="retail",
            sub_use=sub,
            area_sqft=ret_sf,
            floor_range="1" if (has_ground_floor or ("multifamily" in components and stories_num and stories_num >= 2)) else None,
            access_type="public",
            confidence=0.92 if ret_sf else 0.80,
            evidence_text=blob[:200],
        )

    # 4. Medical Office / Healthcare
    med_sf = None
    m = _RE_MEDICAL_SF.search(blob)
    if m:
        v = _parse_num(m.group(1))
        if v and 500 <= v <= 5_000_000:
            med_sf = round(v, 1)
    if med_sf is not None or _RE_KW_MEDICAL.search(blob):
        components["medical"] = UseComponent(
            component_use="medical",
            sub_use="medical_office",
            area_sqft=med_sf,
            access_type="public",
            confidence=0.92 if med_sf else 0.82,
            evidence_text=blob[:200],
        )

    # 5. Office (skip if only "medical office" was matched without a separate office mention)
    off_sf = None
    m = _RE_OFFICE_SF.search(blob)
    if m:
        v = _parse_num(m.group(1))
        if v and 500 <= v <= 5_000_000:
            # Make sure it's not the exact same "medical office" match
            if not (med_sf and abs(v - med_sf) < 1.0):
                off_sf = round(v, 1)
    has_non_med_office = bool(_RE_KW_OFFICE.search(re.sub(r"medical\s+office", "", blob, flags=re.I)))
    if off_sf is not None or has_non_med_office:
        components["office"] = UseComponent(
            component_use="office",
            sub_use="commercial_office",
            area_sqft=off_sf,
            access_type="private",
            confidence=0.90 if off_sf else 0.80,
            evidence_text=blob[:200],
        )

    # 6. Industrial / Logistics / Flex
    ind_sf = None
    m = _RE_INDUSTRIAL_SF.search(blob)
    if m:
        v = _parse_num(m.group(1))
        if v and 1000 <= v <= 10_000_000:
            ind_sf = round(v, 1)
    if ind_sf is not None or _RE_KW_INDUSTRIAL.search(blob) or project_category == "industrial_logistics" or growth_pillar == "industrial_jobs":
        components["industrial"] = UseComponent(
            component_use="industrial",
            sub_use="industrial_flex_logistics",
            area_sqft=ind_sf,
            access_type="private",
            confidence=0.90 if ind_sf else 0.80,
            evidence_text=blob[:200],
        )

    # 7. Hospitality / Hotel
    hotel_keys = None
    for pat in (_RE_HOTEL_KEYS, _RE_HOTEL_KEYS_POST):
        m = pat.search(blob)
        if m:
            v = _parse_num(m.group(1))
            if v and 10 <= v <= 3000:
                hotel_keys = int(round(v))
                break
    if hotel_keys is not None or _RE_KW_HOTEL.search(blob):
        components["hospitality"] = UseComponent(
            component_use="hospitality",
            sub_use="hotel_lodging",
            units_or_spaces=hotel_keys,
            unit_label="keys" if hotel_keys else None,
            access_type="public",
            confidence=0.92 if hotel_keys else 0.82,
            evidence_text=blob[:200],
        )

    # 8. Parking (Structured deck / garage / podium / shared spaces)
    park_spaces = None
    for pat in (_RE_PARKING_SPACES, _RE_PARKING_SPACES_POST):
        m = pat.search(blob)
        if m and m.group(1):
            v = _parse_num(m.group(1))
            if v and 10 <= v <= 20000:
                park_spaces = int(round(v))
                break
    if park_spaces is not None or _RE_PARKING_KW.search(blob):
        is_shared = bool(re.search(r"\b(public\s+parking|shared\s+parking|municipal\s+parking)\b", blob, re.I))
        is_struct = bool(re.search(r"\b(deck|garage|podium|structured|underground)\b", blob, re.I))
        components["parking"] = UseComponent(
            component_use="parking",
            sub_use="structured_podium" if is_struct else "surface_parking",
            units_or_spaces=park_spaces,
            unit_label="spaces" if park_spaces else None,
            floor_range="B1–2" if is_struct and "multifamily" in components else None,
            access_type="shared_public_private" if is_shared else "private",
            confidence=0.92 if park_spaces else 0.82,
            evidence_text=blob[:200],
        )

    # 9. Public Space / Privately Owned Public Plaza / Open Space / Greenway
    pub_sf = None
    pub_ac = None
    m_sf = _RE_PUBLIC_SF.search(blob)
    if m_sf:
        v = _parse_num(m_sf.group(1))
        if v and 250 <= v <= 5_000_000:
            pub_sf = round(v, 1)
    m_ac = _RE_PUBLIC_ACRES.search(blob)
    if m_ac:
        v = _parse_num(m_ac.group(1))
        if v and 0.05 <= v <= 5000:
            pub_ac = round(v, 3)
    if pub_sf is not None or pub_ac is not None or _RE_PUBLIC_KW.search(blob):
        sub = "privately_owned_plaza" if re.search(r"plaza|courtyard|promenade", blob, re.I) else "public_open_space"
        components["public_space"] = UseComponent(
            component_use="public_space",
            sub_use=sub,
            area_sqft=pub_sf,
            area_acres=pub_ac,
            floor_range="1" if sub == "privately_owned_plaza" else None,
            access_type="easement" if re.search(r"easement", blob, re.I) else "public",
            confidence=0.90 if (pub_sf or pub_ac) else 0.80,
            evidence_text=blob[:200],
        )

    # 10. Car Wash / Self Storage / Civic
    if _RE_KW_CARWASH.search(blob) or project_category == "car_wash":
        components["car_wash"] = UseComponent(
            component_use="car_wash",
            sub_use="car_wash_facility",
            access_type="public",
            confidence=0.88,
            evidence_text=blob[:200],
        )
    st_m = _RE_STORAGE_SF.search(blob)
    st_sf = round(_parse_num(st_m.group(1)), 1) if st_m and _parse_num(st_m.group(1)) else None
    if st_sf is not None or _RE_KW_STORAGE.search(blob):
        components["self_storage"] = UseComponent(
            component_use="self_storage",
            sub_use="self_storage_facility",
            area_sqft=st_sf,
            access_type="private",
            confidence=0.90 if st_sf else 0.82,
            evidence_text=blob[:200],
        )
    if _RE_KW_CIVIC.search(blob):
        components["civic_institutional"] = UseComponent(
            component_use="civic_institutional",
            sub_use="school_civic_daycare",
            access_type="public",
            confidence=0.82,
            evidence_text=blob[:200],
        )

    # 11. Explicit "mixed-use" phrase with < 2 components parsed -> infer MF + Retail pair
    if (_RE_KW_MIXED.search(blob) or growth_pillar == "mixed_use") and len(components) < 2:
        if "multifamily" not in components and "residential" not in components:
            components["multifamily"] = UseComponent(
                component_use="multifamily",
                sub_use="mixed_use_residential",
                units_or_spaces=units_or_lots if (units_or_lots and units_or_lots > 0) else None,
                unit_label="units" if (units_or_lots and units_or_lots > 0) else None,
                access_type="private",
                confidence=0.72,
                evidence_text=blob[:200],
            )
        if "retail" not in components and "office" not in components and "medical" not in components:
            components["retail"] = UseComponent(
                component_use="retail",
                sub_use="ground_floor_retail",
                floor_range="1",
                access_type="public",
                confidence=0.72,
                evidence_text=blob[:200],
            )

    return list(components.values())


_USE_SHORT_LABELS = {
    "multifamily": "MF",
    "residential": "Res",
    "retail": "Retail",
    "office": "Office",
    "medical": "Medical",
    "industrial": "Ind",
    "hospitality": "Hotel",
    "parking": "Parking",
    "public_space": "Public Space",
    "civic_institutional": "Civic",
    "car_wash": "Car Wash",
    "self_storage": "Storage",
    "land_vacant": "Vacant",
    "other": "Other",
}

_USE_ORDER = {
    "multifamily": 1,
    "residential": 2,
    "retail": 3,
    "office": 4,
    "medical": 5,
    "hospitality": 6,
    "industrial": 7,
    "parking": 8,
    "public_space": 9,
    "civic_institutional": 10,
    "car_wash": 11,
    "self_storage": 12,
    "land_vacant": 13,
    "other": 14,
}


def _fmt_k(val: float) -> str:
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    if val >= 1000:
        k = val / 1000.0
        return f"{int(round(k))}k" if k >= 10 else f"{k:.1f}k"
    return f"{int(round(val))}"


def format_use_mix_summary(components: list[dict[str, Any] | UseComponent]) -> str | None:
    """Formats a compact one-line badge such as:
       'MF 200u · Retail 18k sf · Parking 260sp · Public Space 12k sf'
    """
    if not components:
        return None
    parts: list[tuple[int, str]] = []
    seen_uses: set[str] = set()
    for c in components:
        use = c.component_use if isinstance(c, UseComponent) else c.get("component_use")
        if not use or use in seen_uses:
            continue
        seen_uses.add(use)
        units = c.units_or_spaces if isinstance(c, UseComponent) else c.get("units_or_spaces")
        ulabel = c.unit_label if isinstance(c, UseComponent) else c.get("unit_label")
        sqft = c.area_sqft if isinstance(c, UseComponent) else c.get("area_sqft")
        acres = c.area_acres if isinstance(c, UseComponent) else c.get("area_acres")

        lbl = _USE_SHORT_LABELS.get(use, use.title())
        detail = ""
        if units and int(units) > 0:
            u = int(units)
            if ulabel == "spaces":
                detail = f" {u:,}sp"
            elif ulabel == "keys":
                detail = f" {u:,}k"
            elif ulabel == "tenants":
                detail = f" ({u})"
            elif ulabel == "lots":
                detail = f" {u:,} lots"
            else:
                detail = f" {u:,}u"
        elif sqft and float(sqft) > 0:
            detail = f" {_fmt_k(float(sqft))} sf"
        elif acres and float(acres) > 0:
            detail = f" {float(acres):.1f} ac"
        parts.append((_USE_ORDER.get(use, 99), f"{lbl}{detail}"))
    parts.sort(key=lambda x: x[0])
    return " · ".join(p[1] for p in parts[:5]) if parts else None


def _comp_id(*parts: str) -> str:
    raw = "|".join(parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _stage_planned_project_components(db: Database, state_fips: str) -> dict[str, int]:
    """Parses NC planned_projects into structured `core.parcel_use_components` rows."""
    rows_to_upsert: list[tuple[Any, ...]] = []
    projects_scanned = 0
    multi_use_projects = 0

    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    project_uid, county_fips, canonical_id::text AS canonical_id,
                    project_source, project_name, project_category, growth_pillar,
                    project_status, submitted_date, status_date, description,
                    units_or_lots, est_delivery_window
                FROM enrichment.planned_projects
                WHERE state_fips = %s
                  AND (
                      COALESCE(submitted_date, status_date, CURRENT_DATE) >= '2022-01-01'
                      OR growth_pillar = 'mixed_use'
                  )
                """,
                (state_fips,),
            )
            for r in cur.fetchall():
                projects_scanned += 1
                comps = parse_project_components(
                    project_name=r["project_name"],
                    description=r["description"],
                    project_category=r["project_category"],
                    growth_pillar=r["growth_pillar"],
                    units_or_lots=r["units_or_lots"],
                    project_status=r["project_status"],
                )
                if not comps:
                    continue
                if len(comps) >= 2:
                    multi_use_projects += 1
                st_raw = (r["project_status"] or "").lower()
                if "construct" in st_raw or "issued" in st_raw or "active" in st_raw:
                    lstage = "under_construction"
                elif "approv" in st_raw or "entitl" in st_raw:
                    lstage = "entitled"
                else:
                    lstage = "proposed"

                eff_from = r["submitted_date"] or r["status_date"]
                for c in comps:
                    cid_key = _comp_id("pp", r["project_uid"], c.component_use)
                    rows_to_upsert.append(
                        (
                            cid_key,
                            state_fips,
                            r["county_fips"],
                            r["canonical_id"],
                            r["project_uid"],
                            "planned",
                            lstage,
                            c.component_use,
                            c.sub_use,
                            c.units_or_spaces,
                            c.unit_label,
                            c.area_sqft,
                            c.area_acres,
                            c.floor_range,
                            c.access_type,
                            c.affordability_notes,
                            r["est_delivery_window"],
                            eff_from,
                            "planned_project",
                            r["project_source"],
                            (c.evidence_text or r["project_name"] or "")[:240],
                            c.confidence,
                        )
                    )

        # Replace planned_project rows cleanly in batches
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            cur.execute(
                "DELETE FROM core.parcel_use_components WHERE state_fips = %s AND source_kind = 'planned_project'",
                (state_fips,),
            )
            if rows_to_upsert:
                sql = """
                    INSERT INTO core.parcel_use_components (
                        component_id, state_fips, county_fips, canonical_id, project_uid,
                        horizon, lifecycle_stage, component_use, sub_use,
                        units_or_spaces, unit_label, area_sqft, area_acres,
                        floor_range, access_type, affordability_notes, delivery_window,
                        effective_from, source_kind, source_ref, evidence_text, confidence
                    ) VALUES (
                        %s, %s, %s, %s::uuid, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (component_id) DO UPDATE SET
                        canonical_id = EXCLUDED.canonical_id,
                        lifecycle_stage = EXCLUDED.lifecycle_stage,
                        sub_use = EXCLUDED.sub_use,
                        units_or_spaces = EXCLUDED.units_or_spaces,
                        unit_label = EXCLUDED.unit_label,
                        area_sqft = EXCLUDED.area_sqft,
                        area_acres = EXCLUDED.area_acres,
                        floor_range = EXCLUDED.floor_range,
                        access_type = EXCLUDED.access_type,
                        affordability_notes = EXCLUDED.affordability_notes,
                        delivery_window = EXCLUDED.delivery_window,
                        evidence_text = EXCLUDED.evidence_text,
                        confidence = EXCLUDED.confidence,
                        updated_at = now()
                """
                for i in range(0, len(rows_to_upsert), 2000):
                    cur.executemany(sql, rows_to_upsert[i : i + 2000])
        conn.commit()

    return {
        "projects_scanned": projects_scanned,
        "multi_use_projects": multi_use_projects,
        "planned_component_rows": len(rows_to_upsert),
    }


def _stage_existing_occupant_and_permit_components(db: Database, state_fips: str) -> dict[str, int]:
    """Populates existing multi-use components from active occupants + multi-permit clusters."""
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            cur.execute(
                """
                DELETE FROM core.parcel_use_components
                WHERE state_fips = %s AND source_kind IN ('occupant_rollup', 'assessor_base', 'permit_cluster')
                """,
                (state_fips,),
            )

            # 1. Occupant rollups by parcel x component_use (for parcels with >=2 distinct uses
            #    OR multifamily/residential parcels that ALSO host commercial/retail/office/medical tenants!)
            cur.execute(
                """
                WITH occ_mapped AS (
                    SELECT
                        o.canonical_id,
                        p.county_fips,
                        p.use_category AS parcel_use_cat,
                        p.building_sqft,
                        p.assessed_total,
                        CASE
                            WHEN o.primary_category ~* '(car_wash|car wash)'
                              AND COALESCE(p.assessed_total, 0) < 15000000
                              AND COALESCE(p.land_use_desc, '') !~* 'air\\s*right'
                              THEN 'car_wash'
                            WHEN o.primary_category ~* '(self_storage|storage_facility)' THEN 'self_storage'
                            WHEN o.primary_category ~* '(hotel|motel|lodging|resort|bed_and_breakfast|inn)' THEN 'hospitality'
                            WHEN o.primary_category ~* '(hospital|clinic|doctor|dentist|medical|urgent_care|pharmacy|optometrist|chiropractor|physical_therapy|veterinar|health)' THEN 'medical'
                            WHEN o.primary_category ~* '(school|college|university|church|religious|place_of_worship|library|government|courthouse|fire_station|police|post_office|museum|community_center)' THEN 'civic_institutional'
                            WHEN o.primary_category ~* '(parking)' THEN 'parking'
                            WHEN o.primary_category ~* '(park$|public_plaza|botanical|playground|trail|greenway|recreation_area)' THEN 'public_space'
                            WHEN o.primary_category ~* '(warehouse|factory|manufacturing|industrial|logistics|distribution|auto_repair|body_shop|machine_shop|construction|contractor|lumber|wholesale)' THEN 'industrial'
                            WHEN o.primary_category ~* '(office|law_firm|attorney|lawyer|accountant|real_estate_agent|insurance_agency|consulting|software|financial_advisor|architect|engineering|marketing|corporate)' THEN 'office'
                            WHEN o.primary_category ~* '(restaurant|fast_food|cafe|coffee|bakery|bar|brewery|grocery|supermarket|retail|store|shop|boutique|salon|barber|bank|credit_union|gas_station|convenience|gym|fitness|theater|cinema|mall|department_store|hardware)' THEN 'retail'
                            ELSE NULL
                        END AS comp_use,
                        o.name
                    FROM enrichment.parcel_occupants o
                    JOIN core.parcels_37 p ON p.canonical_id = o.canonical_id
                    WHERE o.state_fips = %s
                      AND o.canonical_id IS NOT NULL
                      AND COALESCE(o.operating_status, 'open') <> 'permanently_closed'
                      AND COALESCE(p.gov_level, '') = ''
                ),
                grouped AS (
                    SELECT
                        canonical_id,
                        MAX(county_fips) AS county_fips,
                        MAX(parcel_use_cat) AS parcel_use_cat,
                        comp_use,
                        COUNT(*)::int AS tenant_cnt,
                        STRING_AGG(DISTINCT name, ', ' ORDER BY name) AS sample_names
                    FROM occ_mapped
                    WHERE comp_use IS NOT NULL
                    GROUP BY canonical_id, comp_use
                ),
                parcel_stats AS (
                    SELECT
                        canonical_id,
                        COUNT(DISTINCT comp_use) AS occ_use_types,
                        MAX(parcel_use_cat) AS parcel_use_cat
                    FROM grouped
                    GROUP BY canonical_id
                ),
                qualifying AS (
                    SELECT g.*
                    FROM grouped g
                    JOIN parcel_stats ps ON ps.canonical_id = g.canonical_id
                    WHERE ps.occ_use_types >= 2
                       OR (ps.parcel_use_cat IN ('multifamily', 'residential') AND g.comp_use IN ('retail', 'office', 'medical', 'hospitality', 'parking'))
                )
                INSERT INTO core.parcel_use_components (
                    component_id, state_fips, county_fips, canonical_id,
                    horizon, lifecycle_stage, component_use, sub_use,
                    units_or_spaces, unit_label, access_type,
                    source_kind, source_ref, evidence_text, confidence
                )
                SELECT
                    LEFT(md5('occ|' || canonical_id::text || '|' || comp_use), 24),
                    %s,
                    county_fips,
                    canonical_id,
                    'existing',
                    'active_tenant',
                    comp_use,
                    CASE
                        WHEN parcel_use_cat IN ('multifamily', 'residential') AND comp_use = 'retail' THEN 'ground_floor_retail'
                        ELSE comp_use || '_tenants'
                    END,
                    tenant_cnt,
                    'tenants',
                    CASE WHEN comp_use IN ('retail', 'medical', 'hospitality', 'civic_institutional', 'public_space') THEN 'public' ELSE 'private' END,
                    'occupant_rollup',
                    'parcel_occupants',
                    LEFT(sample_names, 220),
                    0.88
                FROM qualifying
                ON CONFLICT (component_id) DO NOTHING
                """,
                (state_fips, state_fips),
            )
            occ_rows = cur.rowcount

            # 2. Emit `assessor_base` existing residential/multifamily component for every
            #    multifamily/residential parcel that now has active commercial/retail/office/medical tenants
            cur.execute(
                """
                WITH mf_with_comm AS (
                    SELECT DISTINCT
                        p.canonical_id,
                        p.county_fips,
                        p.use_category,
                        p.building_sqft,
                        p.land_use_desc
                    FROM core.parcels_37 p
                    JOIN core.parcel_use_components c
                      ON c.canonical_id = p.canonical_id
                     AND c.horizon = 'existing'
                     AND c.source_kind = 'occupant_rollup'
                     AND c.component_use IN ('retail', 'office', 'medical', 'hospitality', 'parking')
                    WHERE p.use_category IN ('multifamily', 'residential')
                      AND COALESCE(p.gov_level, '') = ''
                )
                INSERT INTO core.parcel_use_components (
                    component_id, state_fips, county_fips, canonical_id,
                    horizon, lifecycle_stage, component_use, sub_use,
                    area_sqft, access_type,
                    source_kind, source_ref, evidence_text, confidence
                )
                SELECT
                    LEFT(md5('base|' || canonical_id::text || '|' || use_category), 24),
                    %s,
                    county_fips,
                    canonical_id,
                    'existing',
                    'stabilized',
                    CASE WHEN use_category = 'multifamily' THEN 'multifamily' ELSE 'residential' END,
                    CASE WHEN use_category = 'multifamily' THEN 'multifamily_upper_floors' ELSE 'residential_live_work' END,
                    NULLIF(building_sqft, 0),
                    'private',
                    'assessor_base',
                    'core.parcels',
                    COALESCE(land_use_desc, use_category),
                    0.85
                FROM mf_with_comm
                ON CONFLICT (component_id) DO NOTHING
                """,
                (state_fips,),
            )
            base_rows = cur.rowcount

            # 3. Multi-permit redevelopment clustering (`core.permits`, 2022+)
            #    Same parcel pulling permits across >= 2 distinct uses (e.g. MF shell + retail upfit + parking deck)
            cur.execute(
                """
                WITH pm_mapped AS (
                    SELECT
                        pm.canonical_id,
                        pm.county_fips,
                        CASE
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(parking\\s*(deck|garage|structure|podium))' THEN 'parking'
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(multi[- ]?family|apartment|condo)' THEN 'multifamily'
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(retail|restaurant|tenant\\s+upfit|upfit|shell\\s+retail|grocery|cafe|coffee|qsr|bakery|bar|salon)' THEN 'retail'
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(medical|clinic|hospital|dental|urgent\\s+care)' THEN 'medical'
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(office|life\\s+science|lab)' THEN 'office'
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(hotel|motel|lodging)' THEN 'hospitality'
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(warehouse|industrial|distribution|manufacturing|flex)' THEN 'industrial'
                            WHEN COALESCE(pm.description,'') || ' ' || COALESCE(pm.permit_type,'') ~* '(public\\s+plaza|open\\s+space|park\\s+shelter|greenway)' THEN 'public_space'
                            ELSE NULL
                        END AS comp_use,
                        pm.completed_date,
                        COALESCE(pm.issued_date, pm.applied_date) AS eff_date,
                        pm.permit_number,
                        pm.description
                    FROM core.permits pm
                    WHERE pm.state_fips = %s
                      AND pm.canonical_id IS NOT NULL
                      AND COALESCE(pm.issued_date, pm.applied_date) >= '2022-01-01'
                ),
                grouped AS (
                    SELECT
                        canonical_id,
                        MAX(county_fips) AS county_fips,
                        comp_use,
                        COUNT(*)::int AS permit_cnt,
                        BOOL_AND(completed_date IS NOT NULL) AS all_completed,
                        MAX(eff_date) AS latest_date,
                        LEFT(STRING_AGG(DISTINCT COALESCE(permit_number, '') || ': ' || COALESCE(LEFT(description, 60), ''), ' | '), 220) AS evidence
                    FROM pm_mapped
                    WHERE comp_use IS NOT NULL
                    GROUP BY canonical_id, comp_use
                ),
                multi AS (
                    SELECT canonical_id
                    FROM grouped
                    GROUP BY canonical_id
                    HAVING COUNT(DISTINCT comp_use) >= 2
                )
                INSERT INTO core.parcel_use_components (
                    component_id, state_fips, county_fips, canonical_id,
                    horizon, lifecycle_stage, component_use, sub_use,
                    units_or_spaces, unit_label, effective_from,
                    source_kind, source_ref, evidence_text, confidence
                )
                SELECT
                    LEFT(md5('pm|' || g.canonical_id::text || '|' || g.comp_use), 24),
                    %s,
                    g.county_fips,
                    g.canonical_id,
                    CASE WHEN g.all_completed THEN 'existing' ELSE 'planned' END,
                    CASE WHEN g.all_completed THEN 'stabilized' ELSE 'under_construction' END,
                    g.comp_use,
                    'permit_cluster_' || g.comp_use,
                    g.permit_cnt,
                    'buildings',
                    g.latest_date,
                    'permit_cluster',
                    'core.permits',
                    g.evidence,
                    0.86
                FROM grouped g
                JOIN multi m ON m.canonical_id = g.canonical_id
                ON CONFLICT (component_id) DO NOTHING
                """,
                (state_fips, state_fips),
            )
            pm_rows = cur.rowcount

        conn.commit()
    return {
        "occupant_component_rows": occ_rows,
        "assessor_base_rows": base_rows,
        "permit_cluster_rows": pm_rows,
    }


def _stage_parcel_lineage(db: Database, state_fips: str) -> dict[str, int]:
    """Detects redevelopment transitions, vertical condo stacks, and multi-parcel assemblies."""
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            cur.execute("DELETE FROM core.parcel_lineage WHERE state_fips = %s", (state_fips,))

            # 1. Redevelopment Transitions: parcel with existing use_category now has a
            #    planned mixed-use project (>=2 planned uses) OR major density jump
            #    (e.g. vacant/commercial/industrial/residential -> multifamily >= 20 units)
            cur.execute(
                """
                WITH planned_agg AS (
                    SELECT
                        canonical_id,
                        MAX(county_fips) AS county_fips,
                        MAX(project_uid) AS project_uid,
                        MAX(effective_from) AS eff_date,
                        COUNT(DISTINCT component_use) AS planned_use_cnt,
                        STRING_AGG(DISTINCT component_use, ' + ' ORDER BY component_use) AS to_uses,
                        MAX(CASE WHEN component_use = 'multifamily' THEN units_or_spaces ELSE 0 END) AS mf_units,
                        MAX(source_ref) AS src_ref
                    FROM core.parcel_use_components
                    WHERE state_fips = %s
                      AND horizon = 'planned'
                      AND canonical_id IS NOT NULL
                    GROUP BY canonical_id
                )
                INSERT INTO core.parcel_lineage (
                    lineage_id, state_fips, county_fips, parent_canonical_id,
                    project_uid, event_type, event_date, group_key,
                    from_use, to_use, summary, source_ref, confidence
                )
                SELECT
                    LEFT(md5('redev|' || pa.canonical_id::text || '|' || COALESCE(pa.project_uid, 'pm')), 24),
                    %s,
                    pa.county_fips,
                    pa.canonical_id,
                    pa.project_uid,
                    'redevelopment_transition',
                    pa.eff_date,
                    'redev:' || pa.canonical_id::text,
                    COALESCE(p.use_category, 'unknown'),
                    CASE WHEN pa.planned_use_cnt >= 2 THEN 'mixed_use (' || pa.to_uses || ')' ELSE pa.to_uses END,
                    'Redeveloping from ' || COALESCE(p.use_category, 'existing use')
                        || ' -> ' || CASE WHEN pa.planned_use_cnt >= 2 THEN 'mixed_use (' || pa.to_uses || ')' ELSE pa.to_uses END
                        || CASE WHEN pa.mf_units >= 20 THEN ' [' || pa.mf_units::text || ' MF units]' ELSE '' END,
                    pa.src_ref,
                    0.88
                FROM planned_agg pa
                JOIN core.parcels_37 p ON p.canonical_id = pa.canonical_id
                WHERE pa.planned_use_cnt >= 2
                   OR (pa.mf_units >= 20 AND COALESCE(p.use_category, '') IN ('vacant', 'commercial', 'industrial', 'residential', 'agricultural'))
                ON CONFLICT (lineage_id) DO NOTHING
                """,
                (state_fips, state_fips),
            )
            redev_rows = cur.rowcount

            # 2. Vertical Condo / Air-Rights Stacks:
            #    >= 3 distinct NC parcels sharing nearly identical centroid (~10m grid)
            #    where either mixed uses coexist vertically OR condo/unit parcels stack on one footprint.
            cur.execute(
                """
                WITH stacked AS (
                    SELECT
                        county_fips,
                        ROUND(latitude::numeric, 4) AS lat4,
                        ROUND(longitude::numeric, 4) AS lon4,
                        COUNT(*) AS stack_cnt,
                        COUNT(DISTINCT use_category) AS distinct_uses,
                        (ARRAY_AGG(canonical_id ORDER BY COALESCE(assessed_total, 0) DESC, parcel_id ASC))[1] AS master_cid,
                        STRING_AGG(DISTINCT COALESCE(use_category, 'other'), ' + ') AS use_stack
                    FROM core.parcels_37
                    WHERE latitude IS NOT NULL AND longitude IS NOT NULL
                      AND COALESCE(gov_level, '') = ''
                    GROUP BY county_fips, ROUND(latitude::numeric, 4), ROUND(longitude::numeric, 4)
                    HAVING COUNT(*) >= 3 AND COUNT(*) <= 400
                ),
                members AS (
                    SELECT
                        s.county_fips,
                        s.master_cid,
                        p.canonical_id AS child_cid,
                        s.stack_cnt,
                        s.distinct_uses,
                        s.use_stack,
                        'condo:' || s.county_fips || ':' || s.lat4::text || ':' || s.lon4::text AS grp_key,
                        p.use_category AS child_use
                    FROM stacked s
                    JOIN core.parcels_37 p
                      ON p.county_fips = s.county_fips
                     AND ROUND(p.latitude::numeric, 4) = s.lat4
                     AND ROUND(p.longitude::numeric, 4) = s.lon4
                     AND p.canonical_id <> s.master_cid
                    WHERE s.distinct_uses >= 2
                       OR COALESCE(p.land_use_desc, '') ~* '(condo|townhome|air\\s*right|mixed)'
                       OR COALESCE(p.situs_address, '') ~* '(\\bunit\\b|\\bste\\b|\\bsuite\\b|#\\s*[a-z0-9]+)'
                )
                INSERT INTO core.parcel_lineage (
                    lineage_id, state_fips, county_fips, parent_canonical_id,
                    child_canonical_id, event_type, group_key,
                    from_use, to_use, summary, source_ref, confidence
                )
                SELECT
                    LEFT(md5('condo|' || master_cid::text || '|' || child_cid::text), 24),
                    %s,
                    county_fips,
                    master_cid,
                    child_cid,
                    'vertical_condo_split',
                    grp_key,
                    'master_footprint',
                    COALESCE(child_use, 'condo_unit'),
                    stack_cnt::text || '-parcel vertical condo/stack (' || LEFT(use_stack, 80) || ')',
                    'core.parcels_37',
                    CASE WHEN distinct_uses >= 2 THEN 0.90 ELSE 0.80 END
                FROM members
                ON CONFLICT (lineage_id) DO NOTHING
                """,
                (state_fips,),
            )
            condo_rows = cur.rowcount

            # 3. Multi-Parcel Developer Assemblies:
            #    Same corporate/LLC owner holds >= 2 parcels within 250m of a matched planned project
            #    (excluding government & HOAs).
            cur.execute(
                """
                WITH proj_anchors AS (
                    SELECT DISTINCT ON (pp.canonical_id)
                        pp.project_uid,
                        pp.project_name,
                        pp.county_fips,
                        pp.canonical_id AS anchor_cid,
                        p.owner_name_norm,
                        p.centroid,
                        COALESCE(pp.submitted_date, pp.status_date) AS eff_date,
                        pp.project_source
                    FROM enrichment.planned_projects pp
                    JOIN core.parcels_37 p ON p.canonical_id = pp.canonical_id
                    WHERE pp.state_fips = %s
                      AND pp.canonical_id IS NOT NULL
                      AND p.owner_name_norm IS NOT NULL
                      AND p.owner_type IN ('llc', 'corp', 'trust', 'reit', 'partnership')
                      AND COALESCE(p.gov_level, '') = ''
                      AND p.owner_name_norm !~* '(homeowner|hoa|property\\s+owner|condo\\s+assoc|poa\\b)'
                      AND COALESCE(pp.submitted_date, pp.status_date, CURRENT_DATE) >= '2022-01-01'
                    ORDER BY pp.canonical_id, COALESCE(pp.valuation, 0) DESC, COALESCE(pp.units_or_lots, 0) DESC
                ),
                siblings AS (
                    SELECT
                        a.project_uid,
                        a.project_name,
                        a.county_fips,
                        a.anchor_cid,
                        p2.canonical_id AS sib_cid,
                        a.owner_name_norm,
                        a.eff_date,
                        a.project_source,
                        p2.use_category AS sib_use
                    FROM proj_anchors a
                    JOIN core.parcels_37 p2
                      ON p2.county_fips = a.county_fips
                     AND p2.owner_name_norm = a.owner_name_norm
                     AND p2.canonical_id <> a.anchor_cid
                     AND p2.centroid IS NOT NULL
                     AND a.centroid IS NOT NULL
                     AND ST_DWithin(p2.centroid::geography, a.centroid::geography, 250)
                )
                INSERT INTO core.parcel_lineage (
                    lineage_id, state_fips, county_fips, parent_canonical_id,
                    child_canonical_id, project_uid, event_type, event_date, group_key,
                    from_use, to_use, summary, source_ref, confidence
                )
                SELECT
                    LEFT(md5('asm|' || project_uid || '|' || sib_cid::text), 24),
                    %s,
                    county_fips,
                    anchor_cid,
                    sib_cid,
                    project_uid,
                    'assembly',
                    eff_date,
                    'asm:' || project_uid,
                    COALESCE(sib_use, 'parcel'),
                    'assembled_development',
                    'Multi-parcel assembly by ' || LEFT(owner_name_norm, 60) || ' (' || LEFT(COALESCE(project_name, project_uid), 70) || ')',
                    project_source,
                    0.85
                FROM siblings
                ON CONFLICT (lineage_id) DO NOTHING
                """,
                (state_fips, state_fips),
            )
            assembly_rows = cur.rowcount

        conn.commit()
    return {
        "redevelopment_transitions": redev_rows,
        "vertical_condo_splits": condo_rows,
        "developer_assemblies": assembly_rows,
    }


def _stage_rollup_parcels(db: Database, state_fips: str) -> dict[str, int]:
    """Rolls up `core.parcel_use_components` onto `core.parcels_37` for instant map shading & tooltips."""
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            # Fetch all parcel-linked components and compute compact summaries in Python
            cur.execute(
                """
                SELECT
                    canonical_id::text AS canonical_id,
                    horizon,
                    component_use,
                    units_or_spaces,
                    unit_label,
                    area_sqft::float8 AS area_sqft,
                    area_acres::float8 AS area_acres
                FROM core.parcel_use_components
                WHERE state_fips = %s
                  AND canonical_id IS NOT NULL
                  AND horizon IN ('existing', 'planned')
                """,
                (state_fips,),
            )
            by_parcel: dict[str, dict[str, list[dict[str, Any]]]] = {}
            for r in cur.fetchall():
                cid = r["canonical_id"]
                by_parcel.setdefault(cid, {"existing": [], "planned": []})[r["horizon"]].append(r)

            updates: list[tuple[Any, ...]] = []
            mixed_existing_count = 0
            mixed_planned_count = 0

            res_uses = {"multifamily", "residential"}
            comm_uses = {"retail", "office", "medical", "hospitality", "industrial", "car_wash", "self_storage"}

            for cid, buckets in by_parcel.items():
                ex = buckets["existing"]
                pl = buckets["planned"]
                ex_uses = {c["component_use"] for c in ex}
                pl_uses = {c["component_use"] for c in pl}

                is_ex_mixed = (
                    (bool(ex_uses & res_uses) and bool(ex_uses & comm_uses))
                    or len(ex_uses - {"land_vacant", "other"}) >= 3
                )
                is_pl_mixed = (
                    (bool(pl_uses & res_uses) and bool(pl_uses & comm_uses))
                    or len(pl_uses - {"land_vacant", "other"}) >= 2
                )
                if is_ex_mixed:
                    mixed_existing_count += 1
                if is_pl_mixed:
                    mixed_planned_count += 1

                ex_summary = format_use_mix_summary(ex) if len(ex_uses) >= 2 else None
                pl_summary = format_use_mix_summary(pl) if len(pl_uses) >= 1 else None
                comp_cnt = min(32767, len(ex_uses) + len(pl_uses))
                updates.append((is_ex_mixed, is_ex_mixed or is_pl_mixed, ex_summary, pl_summary, comp_cnt, cid))

            # Reset prior rollup flags on NC parcels cleanly
            cur.execute(
                """
                UPDATE core.parcels_37
                SET is_mixed_use = FALSE,
                    use_mix_summary = NULL,
                    planned_use_mix_summary = NULL,
                    component_count = 0
                WHERE is_mixed_use = TRUE
                   OR use_mix_summary IS NOT NULL
                   OR planned_use_mix_summary IS NOT NULL
                   OR component_count > 0
                """
            )

            # Bulk-apply via temp table for lightning-fast single join update
            cur.execute(
                """
                CREATE TEMP TABLE _puc_rollup (
                    promote_cat BOOLEAN,
                    is_mixed_use BOOLEAN,
                    use_mix_summary TEXT,
                    planned_use_mix_summary TEXT,
                    component_count SMALLINT,
                    canonical_id UUID PRIMARY KEY
                ) ON COMMIT DROP
                """
            )
            if updates:
                for i in range(0, len(updates), 5000):
                    cur.executemany(
                        "INSERT INTO _puc_rollup VALUES (%s, %s, %s, %s, %s, %s::uuid) ON CONFLICT DO NOTHING",
                        updates[i : i + 5000],
                    )

            cur.execute(
                """
                UPDATE core.parcels_37 p
                SET is_mixed_use = r.is_mixed_use,
                    use_mix_summary = r.use_mix_summary,
                    planned_use_mix_summary = r.planned_use_mix_summary,
                    component_count = r.component_count,
                    use_category = CASE
                        WHEN r.promote_cat AND COALESCE(p.gov_level, '') = '' AND COALESCE(p.use_category, '') NOT IN ('government', 'school_civic')
                        THEN 'mixed_use'
                        ELSE p.use_category
                    END
                FROM _puc_rollup r
                WHERE p.canonical_id = r.canonical_id
                """
            )
            parcels_updated = cur.rowcount

            # Also flag existing parcels whose assessor description explicitly says MIXED USE
            # (non-government, non-vacant) so NC mixed-use buildings without Overture POIs still shade accurately
            cur.execute(
                """
                UPDATE core.parcels_37
                SET use_category = 'mixed_use',
                    is_mixed_use = TRUE,
                    use_mix_summary = COALESCE(use_mix_summary, 'Mixed-Use (Assessor)')
                WHERE COALESCE(gov_level, '') = ''
                  AND COALESCE(use_category, '') NOT IN ('government', 'school_civic', 'vacant', 'mixed_use')
                  AND (
                      COALESCE(land_use_desc, '') ~* '(mixed[- ]?use|comm/res|res/comm|apt/comm|commercial\\s*&\\s*res)'
                      OR COALESCE(property_class, '') ~* '(mixed[- ]?use)'
                  )
                """
            )
            assessor_mixed = cur.rowcount

        conn.commit()
    return {
        "parcels_with_components": parcels_updated,
        "existing_mixed_use_parcels": mixed_existing_count,
        "planned_mixed_use_parcels": mixed_planned_count,
        "assessor_mixed_use_promoted": assessor_mixed,
    }


def build_nc_use_components(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Runs the full NC Multi-Use Parcel Components & Parcel Lineage pipeline."""
    log.info("Stage A: Extracting planned project components (state=%s)...", state_fips)
    planned = _stage_planned_project_components(db, state_fips)
    log.info("Stage A complete: %s", planned)

    log.info("Stage B: Extracting existing occupant & multi-permit cluster components...")
    existing = _stage_existing_occupant_and_permit_components(db, state_fips)
    log.info("Stage B complete: %s", existing)

    log.info("Stage C: Detecting parcel lineage (redevelopments, condo stacks, assemblies)...")
    lineage = _stage_parcel_lineage(db, state_fips)
    log.info("Stage C complete: %s", lineage)

    log.info("Stage D: Rolling up mixed-use summaries & shading onto core.parcels...")
    rollup = _stage_rollup_parcels(db, state_fips)
    log.info("Stage D complete: %s", rollup)

    return {
        "state_fips": state_fips,
        "planned": planned,
        "existing": existing,
        "lineage": lineage,
        "rollup": rollup,
    }
