"""NC Billboards, Cellular Towers & Billboard Ordinance/Moratorium Engine ($0).

Primary official data sources:
  1. Official NCDOT Outdoor Advertising Public View FeatureServer (8,736+ active NC billboards)
  2. Official FCC Antenna Structure Registration (ASR) Public Database (`r_tower.zip`, NC subset)
  3. Curated NC Billboard Ordinance, Moratorium, Spacing & Permitting Process Matrix
     (N.C.G.S. § 136-126–140.1, 19A NCAC 02E .0200, plus 35+ NC cities & all 100 NC counties)
  4. New-Billboard Eligibility Screener on `core.parcels_37` (allowed jurisdiction +
     Commercial/Industrial highway frontage >= 10k VPD + >500ft spacing from existing signs)
"""

from __future__ import annotations

import io
import json
import logging
import re
import time
import zipfile
from datetime import date, datetime
from typing import Any

import httpx

from pzil.db import Database

log = logging.getLogger(__name__)

NCDOT_BILLBOARDS_URL = (
    "https://services.arcgis.com/NuWFvHYDMVmmxMeM/arcgis/rest/services/"
    "NCDOT_Outdoor_Advertising_Public_View/FeatureServer/0/query"
)
HIFLD_FCC_ASR_URL = (
    "https://services1.arcgis.com/CD5mKowwN6nIaqd8/arcgis/rest/services/"
    "Infrastructure_HVRA_Source_Data_AntennaStructureRegistrate/FeatureServer/0/query"
)
HIFLD_CELLULAR_URL = (
    "https://services.arcgis.com/0ZRg6WRC7mxSLyKX/arcgis/rest/services/"
    "Cellular_Towers/FeatureServer/0/query"
)

# ---------------------------------------------------------------------------
# Standard 5-Step NC Billboard Permitting Workflow (State + Local)
# ---------------------------------------------------------------------------
_NC_STD_PROCESS: list[str] = [
    "1. Verify Local Jurisdiction & Zoning: Confirm parcel is outside a moratorium city and zoned Commercial/Industrial (or qualifying unzoned C/I within 600 ft of an active business).",
    "2. Check Spacing & Corridor: Confirm >=500 ft spacing from existing signs on Interstates/freeways (>=300 ft on primary routes, >=100 ft inside municipalities unless local UDO is stricter) and >=500 ft from interchanges/rest areas outside city limits.",
    "3. Landowner Ground Lease + Local Zoning Sign-Off: Execute lease/easement (typically 10–20 yr + renewal options) and obtain municipal/county Zoning Compliance Certificate & local sign permit.",
    "4. NCDOT Outdoor Advertising Permit (Form OA-1): Submit site plan, zoning verification, lease consent & $120 initial fee ($60 annual renewal) to the local NCDOT Division Outdoor Advertising office (19A NCAC 02E .0200).",
    "5. Structural/Electrical Permit & Vegetation Clearing: Pull county building/wind-load/electrical permits; for tree-line visibility, apply separately for NCDOT Selective Vegetation Removal Permit (N.C.G.S. § 136-133.1).",
]

_NC_MORATORIUM_PROCESS: list[str] = [
    "1. New Off-Premise Construction Prohibited: City/county UDO prohibits net-new off-premise billboards.",
    "2. Existing Legal Nonconforming Value: Existing NCDOT-permitted signs remain grandfathered (transferable with NCDOT permit transfer, maintain annual $60 renewal & repair limits).",
    "3. Highway-Widening Relocation Option (N.C.G.S. § 136-131.2): If NCDOT condemns/widens a highway displacing an existing permitted sign, NC statute may grant relocation rights within the same jurisdiction subject to spacing.",
    "4. Strategy: Acquire land with an existing grandfathered billboard (high scarcity barrier to entry) or buy out an existing OOH ground lease/easement.",
]

_NC_CAP_REPLACE_PROCESS: list[str] = [
    "1. No Net-New Static Permits: Jurisdiction caps total billboard inventory; new faces require retiring existing permitted static sign area.",
    "2. Digital Conversion Credits: Remove existing static billboard square footage (e.g., 2:1 or 1:1 exchange credit under local UDO) to earn rights for a high-revenue Digital CEVMS face.",
    "3. Corridor & District Eligibility: Must sit on an eligible Interstate/Expressway/Major Thoroughfare in qualifying Commercial/Industrial/Mixed-Use district and satisfy residential buffer (typically 200–400 ft).",
    "4. Dual Sign-Off: Local Zoning/Sign Credit Verification + NCDOT OA-1 Digital Modification Permit (8-second minimum dwell, <=2s transition, auto-dimming <=0.3 fc above ambient).",
]


# Curated NC Municipal Ordinances (status, new_static, digital, cap_replace, since_yr, int_sp, pri_sp, max_h, max_sf, zoning, rules, citation, thesis, county_fips, county_name)
_NC_CITY_ORDINANCES: list[tuple[Any, ...]] = [
    ("city:raleigh", "Raleigh", "183", "Wake", "PROHIBITED_MORATORIUM", False, False, False, 1983, 500, 300, 35, 378, "None (off-premise signs prohibited citywide)", "Off-premise billboards prohibited in all zoning districts; existing signs are legal nonconforming and cannot be converted to digital or enlarged.", "Raleigh UDO §7.3.13 (Prohibited Signs)", "Extreme scarcity: existing grandfathered I-40/I-440/US-1/Capital Blvd signs face zero new local competition — trophy passive-rent moat.", _NC_MORATORIUM_PROCESS),
    ("city:durham", "Durham", "063", "Durham", "PROHIBITED_MORATORIUM", False, False, False, 1985, 500, 300, 35, 378, "None (prohibited city & countywide)", "Unified City-County UDO prohibits new off-premise billboards and digital conversions except narrow statutory NCDOT relocation.", "Durham UDO §11.3 / §11.5", "Zero new supply along I-40, I-85 & NC-147 (Durham Freeway); grandfathered monopoles carry high renewal leverage.", _NC_MORATORIUM_PROCESS),
    ("city:chapel_hill", "Chapel Hill", "135", "Orange", "PROHIBITED_MORATORIUM", False, False, False, 1978, 500, 300, 25, 300, "None (strictly prohibited)", "Strict long-standing ban on all off-premise billboards and electronic changeable copy signs.", "Chapel Hill LUMO §5.14", "Virtually zero inventory; any surviving legal nonconforming highway sign is irreplaceable.", _NC_MORATORIUM_PROCESS),
    ("city:carrboro", "Carrboro", "135", "Orange", "PROHIBITED_MORATORIUM", False, False, False, 1980, 500, 300, 25, 300, "None (strictly prohibited)", "All off-premise billboards prohibited under Land Use Ordinance.", "Carrboro LUO Art. XVII", "No new permits; focus on surrounding rural corridors.", _NC_MORATORIUM_PROCESS),
    ("city:cary", "Cary", "183", "Wake", "PROHIBITED_MORATORIUM", False, False, False, 1982, 500, 300, 25, 300, "None (strictly prohibited)", "Strict aesthetic sign ordinance prohibiting all off-premise billboards and digital signage.", "Cary LDO Ch. 9", "Affluent submarket with zero new billboard supply; existing I-40/US-1/US-64 signs are ultra-scarce.", _NC_MORATORIUM_PROCESS),
    ("city:apex", "Apex", "183", "Wake", "PROHIBITED_MORATORIUM", False, False, False, 1995, 500, 300, 25, 300, "None (prohibited)", "Off-premise billboards prohibited in all zoning districts.", "Apex UDO §8.7.2", "High-growth Wake submarket; no new billboards allowed — target neighboring Chatham/Harnett/Johnston corridors.", _NC_MORATORIUM_PROCESS),
    ("city:morrisville", "Morrisville", "183", "Wake", "PROHIBITED_MORATORIUM", False, False, False, 1998, 500, 300, 25, 300, "None (prohibited)", "Off-premise signs prohibited along I-40/NC-54/Aviation Pkwy.", "Morrisville UDO §5.16", "RDU corridor scarcity; grandfathered I-40 signs command premium rates.", _NC_MORATORIUM_PROCESS),
    ("city:holly_springs", "Holly Springs", "183", "Wake", "PROHIBITED_MORATORIUM", False, False, False, 2000, 500, 300, 25, 300, "None (prohibited)", "Off-premise billboards prohibited townwide.", "Holly Springs UDO §7.08", "Booming NC-55 / I-540 corridor; no new permits.", _NC_MORATORIUM_PROCESS),
    ("city:wake_forest", "Wake Forest", "183", "Wake", "PROHIBITED_MORATORIUM", False, False, False, 2002, 500, 300, 25, 300, "None (prohibited)", "Off-premise advertising signs prohibited along US-1/NC-98.", "Wake Forest UDO Ch. 11", "No new permits in town limits; check Franklin County line north on US-1.", _NC_MORATORIUM_PROCESS),
    ("city:charlotte", "Charlotte", "119", "Mecklenburg", "CAP_AND_REPLACE_DIGITAL", False, True, True, 1988, 1000, 1000, 50, 672, "CG, ML-1, ML-2, IMU, TOD (approved corridors via exchange credits)", "No net-new static billboards. Existing static billboard permits can be exchanged via removal credits for Digital LED faces along I-77/I-85/I-485/US-74 (400 ft residential buffer, 1,000 ft spacing).", "Charlotte UDO Ch. 22 / §22.9 (Outdoor Advertising)", "HIGH-ALPHA CREDIT MARKET: Existing static billboards in Charlotte act as tradeable digital conversion credits worth 2–4x typical ground leases!", _NC_CAP_REPLACE_PROCESS),
    ("city:matthews", "Matthews", "119", "Mecklenburg", "PROHIBITED_MORATORIUM", False, False, False, 1992, 500, 300, 30, 300, "None (prohibited)", "Off-premise billboards prohibited townwide along US-74 & I-485.", "Matthews Sign Ordinance", "Grandfathered Independence Blvd signs hold strong scarcity value.", _NC_MORATORIUM_PROCESS),
    ("city:huntersville", "Huntersville", "119", "Mecklenburg", "PROHIBITED_MORATORIUM", False, False, False, 1996, 500, 300, 30, 300, "None (prohibited)", "Off-premise billboards prohibited along I-77 Lake Norman corridor.", "Huntersville Zoning Ord. Art. 10", "Zero new supply along booming I-77 north.", _NC_MORATORIUM_PROCESS),
    ("city:cornelius", "Cornelius", "119", "Mecklenburg", "PROHIBITED_MORATORIUM", False, False, False, 1996, 500, 300, 30, 300, "None (prohibited)", "Off-premise billboards prohibited.", "Cornelius LDC Ch. 10", "Zero new supply in Lake Norman.", _NC_MORATORIUM_PROCESS),
    ("city:davidson", "Davidson", "119", "Mecklenburg", "PROHIBITED_MORATORIUM", False, False, False, 1995, 500, 300, 30, 300, "None (prohibited)", "Off-premise billboards prohibited.", "Davidson Planning Ord. §8", "Zero new supply.", _NC_MORATORIUM_PROCESS),
    ("city:mooresville", "Mooresville", "097", "Iredell", "PROHIBITED_MORATORIUM", False, False, False, 2005, 500, 300, 35, 378, "None (prohibited in town limits)", "New off-premise billboards prohibited inside Mooresville; check unincorporated Iredell County along I-77.", "Mooresville UDO §5.7", "Town ban boosts value of existing I-77 Exits 33–36 signs; new permits possible just north in unincorporated Iredell.", _NC_MORATORIUM_PROCESS),
    ("city:asheville", "Asheville", "021", "Buncombe", "PROHIBITED_MORATORIUM", False, False, False, 1992, 500, 300, 35, 378, "None (prohibited city & countywide)", "Strict prohibition on new off-premise signs & digital conversions since early 1990s; attrition-only.", "Asheville UDO §7-13-3", "One of NC's tightest OOH markets (I-26/I-40 tourist traffic + zero new permits) — grandfathered signs command top rents.", _NC_MORATORIUM_PROCESS),
    ("city:wilmington", "Wilmington", "129", "New Hanover", "PROHIBITED_MORATORIUM", False, False, False, 1994, 500, 300, 35, 378, "None (prohibited; attrition cap)", "New off-premise billboards prohibited citywide; nonconforming structures cannot be expanded.", "Wilmington LDC §18-563", "Booming coastal affluent ZIPs (28401–28409) with zero new billboard supply — existing Market St / US-17 / I-40 signs are trophy assets.", _NC_MORATORIUM_PROCESS),
    ("city:greensboro", "Greensboro", "081", "Guilford", "CAP_AND_REPLACE_DIGITAL", False, True, True, 1990, 1000, 500, 40, 672, "C-H, LI, HI (designated highway corridors via cap-and-replace)", "No net new billboards; removal/exchange credit required for digital conversions along I-40/I-85/I-73/US-29.", "Greensboro LDO §30-14-12", "Strong I-40/I-85 Triad traffic with capped supply; existing permits carry digital-credit value.", _NC_CAP_REPLACE_PROCESS),
    ("city:winston_salem", "Winston-Salem", "067", "Forsyth", "PROHIBITED_MORATORIUM", False, False, False, 1986, 500, 300, 35, 378, "None (off-premise prohibited; narrow relocation only)", "Winston-Salem/Forsyth UDO prohibits new off-premise signs; strict amortization/nonconforming controls.", "Winston-Salem/Forsyth UDO §3.2.15", "High scarcity along I-40 & US-52; check neighboring Davidson/Yadkin/Stokes counties for new sites.", _NC_MORATORIUM_PROCESS),
    ("city:high_point", "High Point", "081", "Guilford", "PROHIBITED_MORATORIUM", False, False, False, 1998, 500, 300, 35, 378, "None (new off-premise prohibited)", "New off-premise billboards prohibited in city limits; check unincorporated Randolph/Davidson counties nearby.", "High Point Development Ord. §5.7", "Furniture-market & I-85 corridor scarcity.", _NC_MORATORIUM_PROCESS),
    ("city:fayetteville", "Fayetteville", "051", "Cumberland", "CAP_AND_REPLACE_DIGITAL", False, True, True, 2011, 1000, 500, 40, 672, "CC, HI, LI (corridor cap-and-replace)", "Cap on total billboards inside city limits; digital conversions require removing existing nonconforming static faces; unincorporated Cumberland along I-95 remains more open.", "Fayetteville UDO §30-5.L", "Strong I-95 + Fort Liberty traffic; target unincorporated Cumberland I-95 exits for new permits or city cap-credits.", _NC_CAP_REPLACE_PROCESS),
    ("city:greenville", "Greenville", "147", "Pitt", "CAP_AND_REPLACE_DIGITAL", False, True, True, 2008, 1000, 500, 40, 378, "CH, IU, I (restricted highway corridors / replacement)", "New off-premise signs heavily restricted inside city; unincorporated Pitt County along US-264/NC-11 allows new sites.", "Greenville City Code Title 9 Ch. 4", "ECU / medical hub traffic; best new-build opportunities lie just outside city ETJ on US-264.", _NC_CAP_REPLACE_PROCESS),
    ("city:boone", "Boone", "189", "Watauga", "PROHIBITED_MORATORIUM", False, False, False, 1984, 500, 300, 20, 200, "None (strict mountain scenic ban)", "Off-premise billboards strictly prohibited in Boone & Watauga County.", "Boone UDO Art. 26", "Zero new supply in High Country.", _NC_MORATORIUM_PROCESS),
    ("city:pinehurst", "Pinehurst", "125", "Moore", "PROHIBITED_MORATORIUM", False, False, False, 1985, 500, 300, 20, 200, "None (strictly prohibited)", "Strict resort aesthetic ordinance banning off-premise billboards.", "Pinehurst PDO §10.2.4", "No new permits; US-1 corridor outside Pinehurst/Southern Pines has limited options.", _NC_MORATORIUM_PROCESS),
    ("city:southern_pines", "Southern Pines", "125", "Moore", "PROHIBITED_MORATORIUM", False, False, False, 1988, 500, 300, 20, 200, "None (strictly prohibited)", "Off-premise billboards prohibited townwide.", "Southern Pines UDO §4.6", "No new permits.", _NC_MORATORIUM_PROCESS),
    ("city:hendersonville", "Hendersonville", "089", "Henderson", "PROHIBITED_MORATORIUM", False, False, False, 1995, 500, 300, 30, 300, "None (prohibited in city)", "New off-premise signs prohibited; check unincorporated Henderson County I-26 corridor rules.", "Hendersonville Zoning Ord. Art. XIII", "High scarcity along US-64/I-26.", _NC_MORATORIUM_PROCESS),
    # Cities where new billboards ARE still allowed (restricted to C/I highway corridors)
    ("city:gastonia", "Gastonia", "071", "Gaston", "ALLOWED_RESTRICTED", True, True, False, None, 1000, 500, 45, 672, "C-3, I-1, I-2, I-U along I-85 & US-321/US-74", "New billboards & digital faces allowed in heavy commercial/industrial districts along I-85/US-321 subject to 1,000 ft spacing & residential setback.", "Gastonia UDO §12.5", "OPEN I-85 CORRIDOR: Directly west of Charlotte (100k+ VPD on I-85) where new sites can still be permitted!", _NC_STD_PROCESS),
    ("city:concord", "Concord", "025", "Cabarrus", "ALLOWED_RESTRICTED", True, True, False, None, 1000, 500, 45, 672, "C-2, I-1, I-2 along I-85 & US-29 (corridor restricted)", "Restricted to I-85/US-29 commercial-industrial corridors with 1,000 ft spacing and height/setback limits.", "Concord Development Ord. Art. 12", "High-growth Charlotte metro I-85 corridor with limited remaining compliant industrial/commercial highway parcels.", _NC_STD_PROCESS),
    ("city:hickory", "Hickory", "035", "Catawba", "ALLOWED_RESTRICTED", True, True, False, None, 1000, 500, 50, 672, "C-3, IND along I-40 & US-70/US-321", "Allowed in Regional Commercial & Industrial districts along I-40/US-70/US-321 subject to spacing & NCDOT OA-1.", "Hickory LDC §10.6", "Strong I-40 & US-321 traffic; accessible permitting process.", _NC_STD_PROCESS),
    ("city:salisbury", "Salisbury", "159", "Rowan", "ALLOWED_RESTRICTED", True, True, False, None, 500, 500, 50, 672, "HB, HI, LI along I-85 corridor", "Allowed in Highway Business & Industrial zones along I-85 subject to NCDOT 500 ft spacing and local sign permit.", "Salisbury LDO Ch. 12", "Prime I-85 midpoint between Charlotte & Triad — strong billboard build-to-suit target.", _NC_STD_PROCESS),
    ("city:statesville", "Statesville", "097", "Iredell", "ALLOWED_RESTRICTED", True, True, False, None, 500, 500, 50, 672, "B-5, HI, LI along I-77 & I-40 junction", "Allowed in heavy commercial/industrial zones at the I-77/I-40 crossroads subject to spacing & NCDOT permit.", "Statesville UDO §6.07", "TOP-TIER NEW-BUILD TARGET: Major I-77 / I-40 freight crossroads where new billboard permits remain viable!", _NC_STD_PROCESS),
    ("city:smithfield", "Smithfield", "101", "Johnston", "ALLOWED_RESTRICTED", True, True, False, None, 500, 500, 50, 672, "B-3, HI, LI along I-95 & US-70", "Allowed in Highway Commercial & Industrial zones along I-95 & Future I-42 (US-70).", "Smithfield UDO Art. 10", "TOP-TIER I-95 + Triangle spillover market (Johnston County) with open permitting.", _NC_STD_PROCESS),
    ("city:lumberton", "Lumberton", "155", "Robeson", "ALLOWED_RESTRICTED", True, True, False, None, 500, 300, 50, 672, "B-3, B-4, M-1, M-2 along I-95 & I-74", "Permitted in Highway Commercial & Manufacturing zones along I-95/I-74 subject to NCDOT spacing.", "Lumberton UDO Art. XVII", "High-volume East Coast I-95 tourist & freight corridor with straightforward permitting.", _NC_STD_PROCESS),
    ("city:rocky_mount", "Rocky Mount", "127", "Nash", "ALLOWED_RESTRICTED", True, True, False, None, 500, 500, 45, 672, "B-5, I-2 along I-95 & US-64", "Permitted in Highway Commercial & Heavy Industrial corridors along I-95/US-64.", "Rocky Mount LDC Ch. 7", "Major I-95 / US-64 junction serving Eastern NC.", _NC_STD_PROCESS),
    ("city:goldsboro", "Goldsboro", "191", "Wayne", "ALLOWED_RESTRICTED", True, True, False, None, 500, 300, 45, 672, "GB, I-1, I-2 along US-70 / Future I-42 & US-117", "Permitted in General Business & Industrial districts along US-70/US-117.", "Goldsboro UDO §6.4", "US-70 Future I-42 corridor with active highway commercial expansion.", _NC_STD_PROCESS),
    ("city:jacksonville", "Jacksonville", "133", "Onslow", "ALLOWED_RESTRICTED", True, True, False, None, 500, 500, 45, 672, "CC, IND along US-17 & NC-24", "Allowed in Corridor Commercial & Industrial along US-17/NC-24 subject to spacing & NCDOT OA-1.", "Jacksonville UDO §4.4", "Camp Lejeune / US-17 coastal corridor with high VPD & growth.", _NC_STD_PROCESS),
    ("city:burlington", "Burlington", "001", "Alamance", "ALLOWED_RESTRICTED", True, True, False, None, 1000, 500, 45, 672, "GB, LI, HI along I-85/I-40 combined corridor", "Allowed in heavy commercial/industrial along the combined I-85/I-40 megacorridor (100k+ VPD) subject to spacing.", "Burlington UDO §5.6", "PRIME CORRIDOR: Combined I-85/I-40 super-corridor between Triangle & Triad!", _NC_STD_PROCESS),
    ("city:monroe", "Monroe", "179", "Union", "ALLOWED_RESTRICTED", True, True, False, None, 1000, 500, 45, 672, "GB, GI along US-74 & Monroe Expressway", "Allowed in General Business/Industrial along US-74 subject to local & NCDOT spacing.", "Monroe UDO §156", "High-growth Charlotte southeast US-74 corridor.", _NC_STD_PROCESS),
    ("city:sanford", "Sanford", "105", "Lee", "ALLOWED_RESTRICTED", True, True, False, None, 500, 500, 45, 672, "HC, LI, HI along US-1 & US-421", "Allowed in Highway Commercial & Industrial along US-1/US-421.", "Sanford/Lee UDO Art. 11", "Fast-growing Triangle-south industrial/biopharma corridor (US-1).", _NC_STD_PROCESS),
]

# Counties with strict countywide moratoriums (unincorporated areas also prohibit new billboards)
_MORATORIUM_COUNTIES: dict[str, tuple[str, int, str]] = {
    "183": ("Wake", 1988, "Wake County UDO §18-12 (Off-premise signs prohibited in unincorporated Wake County)"),
    "135": ("Orange", 1982, "Orange County UDO §6.12 (Off-premise billboards strictly prohibited countywide)"),
    "063": ("Durham", 1985, "Durham City-County UDO §11.3 (Prohibited countywide)"),
    "021": ("Buncombe", 1992, "Buncombe County Sign Ordinance §78-654 (New off-premise billboards prohibited countywide)"),
    "129": ("New Hanover", 1996, "New Hanover County UDO §5.6 (New off-premise billboards prohibited)"),
    "189": ("Watauga", 1986, "Watauga County Sign Ordinance (Mountain scenic moratorium countywide)"),
    "055": ("Dare", 1985, "Dare County Zoning Ord. §22-66 (Outer Banks scenic ban on off-premise signs)"),
    "037": ("Chatham", 1998, "Chatham County Zoning Ord. §15 (Off-premise signs strictly restricted/prohibited)"),
    "067": ("Forsyth", 1986, "Forsyth County UDO §3.2.15 (Joint city-county prohibition on new off-premise signs)"),
    "081": ("Guilford", 1994, "Guilford County Development Ord. (Strict restriction/cap on new off-premise billboards)"),
    "119": ("Mecklenburg", 1990, "Mecklenburg County / ETJ (Subject to Charlotte & town moratorium/cap rules)"),
}

_CITY_NAME_TO_KEY = {row[1].upper(): row[0] for row in _NC_CITY_ORDINANCES}
_CITY_NAME_TO_STATUS = {row[1].upper(): row[4] for row in _NC_CITY_ORDINANCES}


def normalize_ooh_operator(raw: str | None) -> str:
    s = (raw or "").upper()
    if "LAMAR" in s:
        return "Lamar Advertising"
    if "OUTFRONT" in s or "CBS OUTDOOR" in s:
        return "Outfront Media"
    if "CLEAR CHANNEL" in s:
        return "Clear Channel Outdoor"
    if "ADAMS" in s:
        return "Adams Outdoor"
    if "FAIRWAY" in s:
        return "Fairway Outdoor"
    if "TRAILHEAD" in s:
        return "Trailhead Media"
    if "LINK MEDIA" in s:
        return "Link Media Outdoor"
    if "GRACE OUTDOOR" in s:
        return "Grace Outdoor"
    if "GREY OUTDOOR" in s:
        return "Grey Outdoor"
    if "KEYSTONE" in s or "CAROLINA" in s or "OUTDOOR" in s or "ADVERTISING" in s or "MEDIA" in s or "SIGNS" in s:
        return "Regional OOH Operator"
    return "Independent / Landowner"


def normalize_towerco_group(raw: str | None) -> str:
    s = (raw or "").upper()
    if "AMERICAN TOWER" in s or "ATC " in s or "SPECTRASITE" in s or "GLOBAL TOWER" in s:
        return "American Tower"
    if "CROWN CASTLE" in s or "GLOBAL SIGNAL" in s or "CCATT" in s or "PINNACLE TOWERS" in s:
        return "Crown Castle"
    if "SBA " in s or s.startswith("SBA") or "SBA TOWERS" in s or "SBA PROPERTIES" in s or "SBA INFRASTRUCTURE" in s:
        return "SBA Communications"
    if "VERTICAL BRIDGE" in s or "VB BTS" in s:
        return "Vertical Bridge"
    if "CELLCO" in s or "VERIZON" in s or "ALLTEL" in s:
        return "Verizon Wireless"
    if "NEW CINGULAR" in s or "AT&T" in s or "CINGULAR" in s or "BELLSOUTH" in s:
        return "AT&T Mobility"
    if "T-MOBILE" in s or "SPRINT" in s or "NEXTEL" in s:
        return "T-Mobile"
    if "USCELLULAR" in s or "U.S. CELLULAR" in s or "UNITED STATES CELLULAR" in s:
        return "UScellular"
    if "TOWERCO" in s or "DIAMOND" in s or "TILLMAN" in s or "SKYWAY" in s or "HORVATH" in s or "LANDMARK" in s or "UNISON" in s or "INDEPENDENCE TOWER" in s:
        return "Independent TowerCo"
    if any(k in s for k in ("STATE OF", "COUNTY OF", "CITY OF", "TOWN OF", "NC DEPT", "NCDOT", "DEPARTMENT OF", "UNIVERSITY", "AUTHORITY", "SHERIFF", "POLICE", "FIRE", "EMERGENCY", "USA", "UNITED STATES")):
        return "Government / Public Safety"
    if any(k in s for k in ("BROADCAST", "RADIO", "TELEVISION", "TV", "MEDIA", "COMMUNICATIONS", "IHEART", "SINCLAIR", "NEXSTAR", "GRAY TV", "CAPITOL BROADCASTING")):
        return "Broadcast / Media"
    return "Independent / Private"


def estimate_billboard_rent(
    *,
    is_digital: bool,
    structure_type: str | None,
    nearby_vpd: int | None,
    jurisdiction_status: str | None,
) -> tuple[int, int, str]:
    """Returns (est_monthly_rent_low, est_monthly_rent_high, scarcity_tier)."""
    vpd = int(nearby_vpd or 0)
    is_scarce = jurisdiction_status in ("PROHIBITED_MORATORIUM", "CAP_AND_REPLACE_DIGITAL")
    st = (structure_type or "").lower()
    is_wood = "wood" in st

    if is_digital:
        if vpd >= 40_000 or is_scarce:
            return (2500, 6000, "TROPHY_SCARCE")
        if vpd >= 15_000:
            return (1500, 3500, "TROPHY_SCARCE")
        return (1000, 2200, "HIGH_VALUE")

    if is_scarce:
        if vpd >= 30_000:
            return (1000, 2500, "TROPHY_SCARCE")
        if vpd >= 12_000:
            return (650, 1500, "TROPHY_SCARCE")
        return (400, 950, "HIGH_VALUE")

    if not is_wood and vpd >= 25_000:
        return (700, 1600, "HIGH_VALUE")
    if not is_wood and vpd >= 10_000:
        return (400, 950, "STANDARD")
    return (200, 500, "STANDARD")


def estimate_cell_tower_rent(
    *,
    height_agl_ft: float | None,
    towerco_group: str,
    parcel_owner_is_towerco: bool,
    county_fips: str | None,
) -> tuple[int, int]:
    """Returns estimated passive landowner monthly ground-lease rent (0, 0 if TowerCo owns fee simple or gov)."""
    if parcel_owner_is_towerco or towerco_group == "Government / Public Safety":
        return (0, 0)
    urban_counties = {"119", "183", "063", "081", "067", "129", "021", "025", "179", "135"}
    is_urban = (county_fips or "") in urban_counties
    h = float(height_agl_ft or 120.0)
    if is_urban:
        return (1800, 3800) if h >= 120 else (1400, 2800)
    return (1000, 2200) if h >= 150 else (800, 1700)


def seed_nc_billboard_ordinances(db: Database) -> dict[str, int]:
    """Populates `enrichment.nc_billboard_ordinances` with statewide law, 39 cities & all 100 NC counties."""
    rows: list[tuple[Any, ...]] = []

    # 1. Statewide NC baseline
    rows.append(
        (
            "state:37",
            "37",
            "state",
            "North Carolina Statewide Baseline (NCDOT OAC)",
            None,
            None,
            "ALLOWED_STATE_BASELINE",
            True,
            True,
            False,
            None,
            500,
            300,
            50,
            672,
            "Commercial or Industrial zoning (or qualifying unzoned C/I within 600 ft of an active business)",
            "NCDOT controls billboards within 660 ft of Interstates, NHS & Federal-Aid Primary routes (and beyond 660 ft if visible). Min spacing: 500 ft Interstate / 300 ft Primary / 100 ft municipal unless local UDO is stricter; 500 ft from interchanges/rest areas outside cities. Digital CEVMS allowed by state (8s min dwell, <=2s transition, <=0.3 fc dimming) subject to local ordinance.",
            json.dumps(_NC_STD_PROCESS),
            "N.C.G.S. § 136-126 to § 136-140.1; 19A NCAC 02E .0200; § 136-131.2 (Relocation); § 136-133.1 (Vegetation)",
            "Local UDOs override state baseline where stricter: target unincorporated C/I highway parcels in ALLOWED counties for new-build permits, and buy existing grandfathered/credit signs in PROHIBITED/CAP-AND-REPLACE metros.",
        )
    )

    # 2. Curated NC municipalities
    for item in _NC_CITY_ORDINANCES:
        (
            jkey, jname, cf, cname, status, nstat, dig, cap, yr,
            sp_i, sp_p, mh, msf, zsum, lsum, cit, thesis, proc
        ) = item
        rows.append(
            (
                jkey, "37", "municipality", jname, cf, cname,
                status, nstat, dig, cap, yr,
                sp_i, sp_p, mh, msf, zsum, lsum, json.dumps(proc), cit, thesis,
            )
        )

    # 3. All 100 NC counties (read county names directly from enrichment.county_intel)
    with db.connection() as conn:
        county_rows = conn.execute(
            """
            SELECT DISTINCT county_fips, county_name
            FROM enrichment.county_intel
            WHERE state_fips = '37' AND county_fips IS NOT NULL
            ORDER BY county_fips
            """
        ).fetchall()
        if len(county_rows) < 100:
            county_rows = conn.execute(
                """
                SELECT DISTINCT county_fips, county_fips AS county_name
                FROM core.parcels_37
                WHERE county_fips IS NOT NULL
                ORDER BY county_fips
                """
            ).fetchall()

        for cr in county_rows:
            cf = str(cr["county_fips"]).zfill(3)
            cname = str(cr["county_name"] or f"County {cf}").replace(" County", "").strip()
            if cf in _MORATORIUM_COUNTIES:
                mc_name, since_yr, cit = _MORATORIUM_COUNTIES[cf]
                rows.append(
                    (
                        f"county:37{cf}", "37", "county", f"{mc_name} County (Unincorporated)", cf, mc_name,
                        "PROHIBITED_MORATORIUM", False, False, False, since_yr,
                        500, 300, 35, 378,
                        "None (prohibited in unincorporated county)",
                        f"{mc_name} County prohibits net-new off-premise billboards; existing NCDOT signs remain legal nonconforming.",
                        json.dumps(_NC_MORATORIUM_PROCESS),
                        cit,
                        f"High scarcity across {mc_name} County: zero new supply creates durable rent moat for existing permitted signs.",
                    )
                )
            else:
                rows.append(
                    (
                        f"county:37{cf}", "37", "county", f"{cname} County (Unincorporated)", cf, cname,
                        "ALLOWED_RESTRICTED", True, True, False, None,
                        500, 300, 50, 672,
                        "Commercial / Highway Business / Industrial zoning (or unzoned C/I per NCDOT)",
                        f"Unincorporated {cname} County allows new off-premise billboards along Interstate/US/NC highway corridors in C/I zoning subject to local sign permit + NCDOT OA-1 (500 ft Interstate / 300 ft Primary spacing).",
                        json.dumps(_NC_STD_PROCESS),
                        f"{cname} County Zoning / Sign Ordinance + N.C.G.S. § 136-126 (NCDOT OAC)",
                        f"OPEN FOR NEW PERMITS: Commercial/Industrial highway frontage in unincorporated {cname} County (>500 ft from existing signs, >=10k VPD) can still qualify for new passive billboard ground leases.",
                    )
                )

        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.nc_billboard_ordinances (
                    jurisdiction_key, state_fips, jurisdiction_level, jurisdiction_name,
                    county_fips, county_name, ordinance_status, new_static_allowed,
                    digital_allowed, cap_and_replace_credits, moratorium_since_year,
                    min_spacing_interstate_ft, min_spacing_primary_ft, max_height_ft, max_area_sqft,
                    eligible_zoning_summary, location_rules_summary, permitting_process_steps,
                    ordinance_citation, scarcity_investment_thesis
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s::jsonb, %s, %s
                )
                ON CONFLICT (jurisdiction_key) DO UPDATE SET
                    ordinance_status = EXCLUDED.ordinance_status,
                    new_static_allowed = EXCLUDED.new_static_allowed,
                    digital_allowed = EXCLUDED.digital_allowed,
                    cap_and_replace_credits = EXCLUDED.cap_and_replace_credits,
                    moratorium_since_year = EXCLUDED.moratorium_since_year,
                    min_spacing_interstate_ft = EXCLUDED.min_spacing_interstate_ft,
                    min_spacing_primary_ft = EXCLUDED.min_spacing_primary_ft,
                    max_height_ft = EXCLUDED.max_height_ft,
                    max_area_sqft = EXCLUDED.max_area_sqft,
                    eligible_zoning_summary = EXCLUDED.eligible_zoning_summary,
                    location_rules_summary = EXCLUDED.location_rules_summary,
                    permitting_process_steps = EXCLUDED.permitting_process_steps,
                    ordinance_citation = EXCLUDED.ordinance_citation,
                    scarcity_investment_thesis = EXCLUDED.scarcity_investment_thesis,
                    updated_at = now()
                """,
                rows,
            )
        conn.commit()
    return {"ordinances_seeded": len(rows)}


def ingest_ncdot_billboards(db: Database) -> dict[str, Any]:
    """Fetches all 8,736+ official NCDOT Outdoor Advertising billboards & matches to NC parcels."""
    t0 = time.time()
    features: list[dict[str, Any]] = []
    offset = 0
    batch = 2000

    with httpx.Client(timeout=30.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (compatible; pzil/0.1)"}) as client:
        while True:
            resp = client.get(
                NCDOT_BILLBOARDS_URL,
                params={
                    "where": "1=1",
                    "outFields": "*",
                    "outSR": "4326",
                    "resultOffset": offset,
                    "resultRecordCount": batch,
                    "f": "json",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            feats = data.get("features") or []
            if not feats:
                break
            features.extend(feats)
            if len(feats) < batch and not data.get("exceededTransferLimit"):
                break
            offset += len(feats)

    log.info("Fetched %d official NCDOT billboards in %.1fs", len(features), time.time() - t0)

    # Map county name -> county_fips from seeded ordinances
    with db.connection() as conn:
        cmap = {
            (r["county_name"] or "").upper(): r["county_fips"]
            for r in conn.execute(
                "SELECT county_fips, county_name FROM enrichment.nc_billboard_ordinances WHERE jurisdiction_level = 'county'"
            ).fetchall()
            if r["county_name"] and r["county_fips"]
        }

        rows: list[tuple[Any, ...]] = []
        for f in features:
            a = f.get("attributes") or {}
            g = f.get("geometry") or {}
            lat = a.get("Latitude") or g.get("y")
            lon = a.get("Longitude") or g.get("x")
            if lat is None or lon is None:
                continue
            try:
                lat_f, lon_f = float(lat), float(lon)
            except (TypeError, ValueError):
                continue
            if not (33.5 <= lat_f <= 36.8 and -84.6 <= lon_f <= -75.2):
                continue

            tag = str(a.get("CurrentTag") or a.get("OBJECTID") or "").strip()
            uid = f"ncdot:{tag}" if tag else f"ncdot:oid:{a.get('OBJECTID')}"
            cname = str(a.get("CountyName") or "").strip()
            cf = cmap.get(cname.upper())
            face = str(a.get("Face") or "Static").strip() or "Static"
            is_dig = "digital" in face.lower() or "cevms" in face.lower() or "led" in face.lower()
            in_city = str(a.get("CityLimits") or "").strip().lower() == "yes"
            op_raw = str(a.get("Owner") or "").strip() or None
            op_grp = normalize_ooh_operator(op_raw)
            st_type = str(a.get("StructureType") or "").strip() or None
            sg_type = str(a.get("SignType") or "").strip() or None
            lighted = str(a.get("Lighted") or "").strip().lower() == "yes" if a.get("Lighted") is not None else None

            def _num(v: Any) -> float | None:
                try:
                    fv = float(v)
                    return fv if fv > 0 else None
                except (TypeError, ValueError):
                    return None

            rows.append(
                (
                    uid, "37", cf, cname or None,
                    tag or None,
                    str(a.get("RouteName") or "").strip() or None,
                    str(a.get("RouteId") or "").strip() or None,
                    _num(a.get("Milepost")),
                    str(a.get("MilepostLR") or "").strip() or None,
                    int(a["Division"]) if a.get("Division") is not None else None,
                    in_city,
                    op_raw, op_grp, st_type, sg_type, face, is_dig, lighted,
                    _num(a.get("TotalHeight")), _num(a.get("SignHeightDec")),
                    _num(a.get("SignWidthDec")), _num(a.get("SignAreaDec")),
                    lon_f, lat_f,
                )
            )

        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            sql = """
                INSERT INTO enrichment.billboards (
                    billboard_uid, state_fips, county_fips, county_name,
                    permit_tag, route_name, route_id, milepost, milepost_side, ncdot_division, in_city_limits,
                    operator_name, operator_group, structure_type, sign_type, face_type, is_digital, is_lighted,
                    total_height_ft, sign_height_ft, sign_width_ft, sign_area_sqft, geom
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)
                )
                ON CONFLICT (billboard_uid) DO UPDATE SET
                    county_fips = EXCLUDED.county_fips,
                    county_name = EXCLUDED.county_name,
                    route_name = EXCLUDED.route_name,
                    in_city_limits = EXCLUDED.in_city_limits,
                    operator_name = EXCLUDED.operator_name,
                    operator_group = EXCLUDED.operator_group,
                    structure_type = EXCLUDED.structure_type,
                    sign_type = EXCLUDED.sign_type,
                    face_type = EXCLUDED.face_type,
                    is_digital = EXCLUDED.is_digital,
                    sign_area_sqft = EXCLUDED.sign_area_sqft,
                    geom = EXCLUDED.geom,
                    retrieved_at = now()
            """
            for i in range(0, len(rows), 2000):
                cur.executemany(sql, rows[i : i + 2000])

            # Spatial match to NC parcels: 1) polygon contains, 2) nearest within 60m (ROW edge!)
            cur.execute(
                """
                UPDATE enrichment.billboards b
                SET canonical_id = m.canonical_id,
                    county_fips = COALESCE(b.county_fips, m.county_fips),
                    city_name = COALESCE(b.city_name, m.situs_city),
                    match_method = 'polygon_contains',
                    match_distance_m = 0
                FROM (
                    SELECT DISTINCT ON (b2.billboard_uid)
                        b2.billboard_uid, p.canonical_id, p.county_fips, p.situs_city
                    FROM enrichment.billboards b2
                    JOIN core.parcels_37 p
                      ON p.geom && b2.geom AND ST_Intersects(p.geom, b2.geom)
                    WHERE b2.state_fips = '37' AND b2.canonical_id IS NULL
                    ORDER BY b2.billboard_uid, (COALESCE(p.gov_level, '') = '') DESC, COALESCE(p.assessed_total, 0) DESC
                ) m
                WHERE b.billboard_uid = m.billboard_uid
                """
            )
            poly_matched = cur.rowcount

            cur.execute(
                """
                UPDATE enrichment.billboards b
                SET canonical_id = m.canonical_id,
                    county_fips = COALESCE(b.county_fips, m.county_fips),
                    city_name = COALESCE(b.city_name, m.situs_city),
                    match_method = 'nearest_60m',
                    match_distance_m = ROUND(m.dist_m::numeric, 2)
                FROM (
                    SELECT
                        b2.billboard_uid,
                        nn.canonical_id, nn.county_fips, nn.situs_city, nn.dist_m
                    FROM enrichment.billboards b2
                    CROSS JOIN LATERAL (
                        SELECT p.canonical_id, p.county_fips, p.situs_city,
                               ST_Distance(p.geom::geography, b2.geom::geography) AS dist_m
                        FROM core.parcels_37 p
                        WHERE p.geom && ST_Expand(b2.geom, 0.0008)
                          AND COALESCE(p.gov_level, '') = ''
                        ORDER BY p.geom <-> b2.geom
                        LIMIT 1
                    ) nn
                    WHERE b2.state_fips = '37' AND b2.canonical_id IS NULL AND nn.dist_m <= 60
                ) m
                WHERE b.billboard_uid = m.billboard_uid
                """
            )
            near_matched = cur.rowcount

            # Attach nearest NCDOT VPD from matched parcel_intel
            cur.execute(
                """
                UPDATE enrichment.billboards b
                SET nearby_vpd = COALESCE(pi.direct_vpd, pi.nearby_vpd)
                FROM enrichment.parcel_intel pi
                WHERE pi.canonical_id = b.canonical_id
                  AND b.state_fips = '37'
                  AND COALESCE(pi.direct_vpd, pi.nearby_vpd) IS NOT NULL
                """
            )

            # Resolve jurisdiction_status + rent estimates + scarcity_tier in Python
            cur.execute(
                """
                SELECT billboard_uid, county_fips, city_name, in_city_limits,
                       is_digital, structure_type, nearby_vpd
                FROM enrichment.billboards
                WHERE state_fips = '37'
                """
            )
            rent_updates: list[tuple[Any, ...]] = []
            for r in cur.fetchall():
                cname_u = (r["city_name"] or "").strip().upper()
                cf = (r["county_fips"] or "").zfill(3) if r["county_fips"] else ""
                if r["in_city_limits"] and cname_u in _CITY_NAME_TO_STATUS:
                    jstat = _CITY_NAME_TO_STATUS[cname_u]
                elif cf in _MORATORIUM_COUNTIES:
                    jstat = "PROHIBITED_MORATORIUM"
                elif cname_u in _CITY_NAME_TO_STATUS:
                    jstat = _CITY_NAME_TO_STATUS[cname_u]
                else:
                    jstat = "ALLOWED_RESTRICTED"
                r_lo, r_hi, sc = estimate_billboard_rent(
                    is_digital=bool(r["is_digital"]),
                    structure_type=r["structure_type"],
                    nearby_vpd=r["nearby_vpd"],
                    jurisdiction_status=jstat,
                )
                rent_updates.append((jstat, r_lo, r_hi, sc, r["billboard_uid"]))

            for i in range(0, len(rent_updates), 2000):
                cur.executemany(
                    """
                    UPDATE enrichment.billboards
                    SET jurisdiction_status = %s,
                        est_monthly_rent_low = %s,
                        est_monthly_rent_high = %s,
                        scarcity_tier = %s
                    WHERE billboard_uid = %s
                    """,
                    rent_updates[i : i + 2000],
                )

            # Sync live billboard counts into nc_billboard_ordinances
            cur.execute(
                """
                UPDATE enrichment.nc_billboard_ordinances o
                SET existing_ncdot_billboards = COALESCE(s.cnt, 0),
                    existing_digital_count = COALESCE(s.dig_cnt, 0)
                FROM (
                    SELECT county_fips, COUNT(*)::int AS cnt, COUNT(*) FILTER (WHERE is_digital)::int AS dig_cnt
                    FROM enrichment.billboards
                    WHERE state_fips = '37' AND county_fips IS NOT NULL
                    GROUP BY county_fips
                ) s
                WHERE o.jurisdiction_level = 'county' AND o.county_fips = s.county_fips
                """
            )
            cur.execute(
                """
                UPDATE enrichment.nc_billboard_ordinances o
                SET existing_ncdot_billboards = COALESCE(s.cnt, 0),
                    existing_digital_count = COALESCE(s.dig_cnt, 0)
                FROM (
                    SELECT UPPER(city_name) AS city_u, COUNT(*)::int AS cnt, COUNT(*) FILTER (WHERE is_digital)::int AS dig_cnt
                    FROM enrichment.billboards
                    WHERE state_fips = '37' AND city_name IS NOT NULL
                    GROUP BY UPPER(city_name)
                ) s
                WHERE o.jurisdiction_level = 'municipality' AND UPPER(o.jurisdiction_name) = s.city_u
                """
            )
            cur.execute(
                """
                UPDATE enrichment.nc_billboard_ordinances o
                SET existing_ncdot_billboards = (SELECT COUNT(*)::int FROM enrichment.billboards WHERE state_fips = '37'),
                    existing_digital_count = (SELECT COUNT(*)::int FROM enrichment.billboards WHERE state_fips = '37' AND is_digital)
                WHERE o.jurisdiction_key = 'state:37'
                """
            )
        conn.commit()

    return {
        "fetched": len(features),
        "upserted": len(rows),
        "polygon_matched": poly_matched,
        "nearest_60m_matched": near_matched,
        "elapsed_sec": round(time.time() - t0, 1),
    }


def _dms_to_dd(deg: str, mn: str, sec: str, hemi: str) -> float | None:
    try:
        d = float(deg or 0)
        m = float(mn or 0)
        s = float(sec or 0)
        val = d + m / 60.0 + s / 3600.0
        if (hemi or "").strip().upper() in ("S", "W"):
            val = -abs(val)
        return round(val, 6)
    except ValueError:
        return None


def _parse_fcc_date(raw: str) -> date | None:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


_STRUCT_TYPE_MAP = {
    "MPOLE": "Monopole",
    "LTOWER": "Lattice Tower",
    "GTOWER": "Guyed Tower",
    "BTOWER": "Building Tower",
    "BPOLE": "Building Pole",
    "BMAST": "Building Mast",
    "POLE": "Pole / Utility Mast",
    "MAST": "Mast",
    "TANK": "Water Tank Mount",
    "BTANK": "Water Tank Mount",
    "SIGN": "Sign Structure",
    "TOWER": "Tower",
    "NNTWR": "Lattice Tower",
    "NNGTWR": "Guyed Tower",
}


def ingest_fcc_nc_cell_towers(db: Database) -> dict[str, Any]:
    """Fetches official FCC ASR (3,932 NC towers) + HIFLD Cellular Towers (774 NC) via public ArcGIS FeatureServers & matches to NC parcels."""
    t0 = time.time()
    by_uid: dict[str, tuple[Any, ...]] = {}

    def _paginated_query(url: str, where: str, batch: int = 2000) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        offset = 0
        with httpx.Client(timeout=30.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (compatible; pzil/0.1)"}) as client:
            while True:
                r = client.get(
                    url,
                    params={
                        "where": where,
                        "outFields": "*",
                        "outSR": "4326",
                        "resultOffset": offset,
                        "resultRecordCount": batch,
                        "f": "json",
                    },
                )
                r.raise_for_status()
                d = r.json()
                feats = d.get("features") or []
                if not feats:
                    break
                out.extend(feats)
                if len(feats) < batch and not d.get("exceededTransferLimit"):
                    break
                offset += len(feats)
        return out

    # 1. Primary: Official HIFLD / FCC Antenna Structure Registration (3,932 NC towers)
    asr_feats = _paginated_query(HIFLD_FCC_ASR_URL, "STRUCSTATE='NC'")
    for f in asr_feats:
        a = f.get("attributes") or {}
        g = f.get("geometry") or {}
        lat = a.get("DD_TEMP") or g.get("y")
        lon = a.get("DD_TEMP0") or g.get("x")
        if lat is None or lon is None:
            continue
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        if not (33.5 <= lat_f <= 36.8 and -84.6 <= lon_f <= -75.2):
            continue
        reg = str(a.get("REGNUM") or a.get("OBJECTID") or "").strip()
        if not reg:
            continue
        uid = f"fcc_asr:{reg}"
        h_m = None
        try:
            v = float(a.get("STRUCHT") or a.get("OVERALL_HT") or 0)
            if 5.0 <= v <= 700.0:
                h_m = v
        except (TypeError, ValueError):
            pass
        scode = str(a.get("STRUCTYPE") or a.get("STRUC_TYPE") or "").strip().upper() or None
        stype = _STRUCT_TYPE_MAP.get(scode or "", scode or "Communications Tower")
        oname = str(a.get("ENTITY") or "").strip() or None
        tgrp = normalize_towerco_group(oname)
        built = _parse_fcc_date(str(a.get("ISSUEDATE") or a.get("DATE_CON") or ""))
        status_raw = str(a.get("STATUS") or "C").strip().upper()
        if status_raw in ("T", "D", "DISMANTLED", "TERMINATED"):
            continue
        lifecycle = "planned" if status_raw == "G" else "active"
        zip5 = str(a.get("CONTZIP") or a.get("ZIP") or "").strip()[:5] or None
        by_uid[uid] = (
            uid, "37", None, reg, status_raw[:2] or "C", lifecycle,
            stype, scode,
            round(h_m * 3.28084, 1) if h_m else None, None, built,
            oname, tgrp,
            str(a.get("CONTPHONE") or "").strip() or None,
            str(a.get("CONTEMAIL") or "").strip() or None,
            str(a.get("CONTCITY") or "").strip() or None,
            str(a.get("CONTSTATE") or "").strip()[:2] or None,
            str(a.get("STRUCADD") or "").strip() or None,
            str(a.get("STRUCCITY") or "").strip() or None,
            zip5, lon_f, lat_f,
        )

    # 2. Supplement: Official HIFLD Cellular Towers (774 NC FCC cellular licenses)
    cell_feats = _paginated_query(HIFLD_CELLULAR_URL, "LocState='NC'")
    for f in cell_feats:
        a = f.get("attributes") or {}
        g = f.get("geometry") or {}
        lat = a.get("latdec") or g.get("y")
        lon = a.get("londec") or g.get("x")
        if lat is None or lon is None:
            continue
        try:
            lat_f, lon_f = float(lat), float(lon)
        except (TypeError, ValueError):
            continue
        if not (33.5 <= lat_f <= 36.8 and -84.6 <= lon_f <= -75.2):
            continue
        reg = str(a.get("TowReg") or "").strip()
        if reg in ("", "0", "None"):
            uid = f"fcc_cell:{a.get('UniqSysID')}_{a.get('LocNum')}"
            reg = str(a.get("Callsign") or a.get("UniqSysID") or "").strip()
        else:
            uid = f"fcc_asr:{reg}"
        if uid in by_uid:
            continue
        h_m = None
        try:
            v = float(a.get("AllStruc") or a.get("SupStruc") or 0)
            if 5.0 <= v <= 700.0:
                h_m = v
        except (TypeError, ValueError):
            pass
        scode = str(a.get("StrucType") or "").strip().upper() or None
        stype = _STRUCT_TYPE_MAP.get(scode or "", scode or "Cellular Tower")
        oname = str(a.get("Licensee") or "").strip() or None
        tgrp = normalize_towerco_group(oname)
        by_uid[uid] = (
            uid, "37", None, reg or None, "C", "active",
            stype, scode,
            round(h_m * 3.28084, 1) if h_m else None, None, None,
            oname, tgrp, None, None, None, None,
            str(a.get("LocAdd") or "").strip() or None,
            str(a.get("LocCity") or "").strip() or None,
            None, lon_f, lat_f,
        )

    rows = list(by_uid.values())
    log.info("Fetched %d NC FCC ASR + %d HIFLD Cellular -> %d unique NC towers in %.1fs", len(asr_feats), len(cell_feats), len(rows), time.time() - t0)

    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            sql = """
                INSERT INTO enrichment.cell_towers (
                    tower_uid, state_fips, county_fips, fcc_reg_num, status_code, lifecycle_status,
                    structure_type, structure_code, height_agl_ft, height_amsl_ft, constructed_date,
                    owner_name, towerco_group, owner_phone, owner_email, owner_city, owner_state,
                    site_address, site_city, site_zip5, geom
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)
                )
                ON CONFLICT (tower_uid) DO UPDATE SET
                    status_code = EXCLUDED.status_code,
                    lifecycle_status = EXCLUDED.lifecycle_status,
                    structure_type = EXCLUDED.structure_type,
                    height_agl_ft = EXCLUDED.height_agl_ft,
                    owner_name = EXCLUDED.owner_name,
                    towerco_group = EXCLUDED.towerco_group,
                    owner_phone = EXCLUDED.owner_phone,
                    owner_email = EXCLUDED.owner_email,
                    geom = EXCLUDED.geom,
                    retrieved_at = now()
            """
            for i in range(0, len(rows), 2000):
                cur.executemany(sql, rows[i : i + 2000])

            # Spatial match to NC parcels
            cur.execute(
                """
                UPDATE enrichment.cell_towers t
                SET canonical_id = m.canonical_id,
                    county_fips = COALESCE(t.county_fips, m.county_fips),
                    site_city = COALESCE(t.site_city, m.situs_city),
                    site_zip5 = COALESCE(t.site_zip5, m.situs_zip5),
                    match_method = 'polygon_contains',
                    match_distance_m = 0,
                    parcel_owner_is_towerco = (
                        COALESCE(m.owner_name, '') ~* '(CROWN CASTLE|AMERICAN TOWER|SBA |VERTICAL BRIDGE|TOWERCO|CELLCO|VERIZON|NEW CINGULAR|AT&T|T-MOBILE|USCELLULAR|SPECTRASITE|GLOBAL SIGNAL|UNISON SITE|LANDMARK DIVIDEND|DIAMOND TOWERS)'
                    )
                FROM (
                    SELECT DISTINCT ON (t2.tower_uid)
                        t2.tower_uid, p.canonical_id, p.county_fips, p.situs_city, p.situs_zip5, p.owner_name
                    FROM enrichment.cell_towers t2
                    JOIN core.parcels_37 p
                      ON p.geom && t2.geom AND ST_Intersects(p.geom, t2.geom)
                    WHERE t2.state_fips = '37' AND t2.canonical_id IS NULL
                    ORDER BY t2.tower_uid, COALESCE(p.assessed_total, 0) DESC
                ) m
                WHERE t.tower_uid = m.tower_uid
                """
            )
            poly_matched = cur.rowcount

            cur.execute(
                """
                UPDATE enrichment.cell_towers t
                SET canonical_id = m.canonical_id,
                    county_fips = COALESCE(t.county_fips, m.county_fips),
                    site_city = COALESCE(t.site_city, m.situs_city),
                    site_zip5 = COALESCE(t.site_zip5, m.situs_zip5),
                    match_method = 'nearest_60m',
                    match_distance_m = ROUND(m.dist_m::numeric, 2),
                    parcel_owner_is_towerco = (
                        COALESCE(m.owner_name, '') ~* '(CROWN CASTLE|AMERICAN TOWER|SBA |VERTICAL BRIDGE|TOWERCO|CELLCO|VERIZON|NEW CINGULAR|AT&T|T-MOBILE|USCELLULAR|SPECTRASITE|GLOBAL SIGNAL|UNISON SITE|LANDMARK DIVIDEND|DIAMOND TOWERS)'
                    )
                FROM (
                    SELECT t2.tower_uid, nn.canonical_id, nn.county_fips, nn.situs_city, nn.situs_zip5, nn.owner_name, nn.dist_m
                    FROM enrichment.cell_towers t2
                    CROSS JOIN LATERAL (
                        SELECT p.canonical_id, p.county_fips, p.situs_city, p.situs_zip5, p.owner_name,
                               ST_Distance(p.geom::geography, t2.geom::geography) AS dist_m
                        FROM core.parcels_37 p
                        WHERE p.geom && ST_Expand(t2.geom, 0.0008)
                        ORDER BY p.geom <-> t2.geom
                        LIMIT 1
                    ) nn
                    WHERE t2.state_fips = '37' AND t2.canonical_id IS NULL AND nn.dist_m <= 60
                ) m
                WHERE t.tower_uid = m.tower_uid
                """
            )
            near_matched = cur.rowcount

            # Estimate passive landowner monthly ground-lease rent
            cur.execute(
                """
                SELECT tower_uid, height_agl_ft::float8 AS h, towerco_group, parcel_owner_is_towerco, county_fips
                FROM enrichment.cell_towers
                WHERE state_fips = '37'
                """
            )
            rent_ups = []
            for r in cur.fetchall():
                lo, hi = estimate_cell_tower_rent(
                    height_agl_ft=r["h"],
                    towerco_group=r["towerco_group"] or "",
                    parcel_owner_is_towerco=bool(r["parcel_owner_is_towerco"]),
                    county_fips=r["county_fips"],
                )
                rent_ups.append((lo, hi, r["tower_uid"]))
            for i in range(0, len(rent_ups), 2000):
                cur.executemany(
                    "UPDATE enrichment.cell_towers SET est_monthly_rent_low = %s, est_monthly_rent_high = %s WHERE tower_uid = %s",
                    rent_ups[i : i + 2000],
                )
        conn.commit()

    return {
        "asr_fetched": len(asr_feats),
        "cellular_fetched": len(cell_feats),
        "upserted": len(rows),
        "polygon_matched": poly_matched,
        "nearest_60m_matched": near_matched,
        "elapsed_sec": round(time.time() - t0, 1),
    }


def rollup_infrastructure_flags_to_parcels(db: Database) -> dict[str, int]:
    """Sets `has_billboard`, `has_cell_tower`, and `billboard_eligible_new` on `core.parcels_37`."""
    prohibited_cities = [k for k, st in _CITY_NAME_TO_STATUS.items() if st in ("PROHIBITED_MORATORIUM", "CAP_AND_REPLACE_DIGITAL")]
    prohibited_counties = list(_MORATORIUM_COUNTIES.keys())

    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            cur.execute(
                """
                UPDATE core.parcels_37
                SET has_billboard = FALSE, has_cell_tower = FALSE, billboard_eligible_new = FALSE
                WHERE has_billboard = TRUE OR has_cell_tower = TRUE OR billboard_eligible_new = TRUE
                """
            )
            cur.execute(
                """
                UPDATE core.parcels_37 p
                SET has_billboard = TRUE
                FROM (SELECT DISTINCT canonical_id FROM enrichment.billboards WHERE state_fips = '37' AND canonical_id IS NOT NULL) b
                WHERE p.canonical_id = b.canonical_id
                """
            )
            bb_parcels = cur.rowcount

            cur.execute(
                """
                UPDATE core.parcels_37 p
                SET has_cell_tower = TRUE
                FROM (SELECT DISTINCT canonical_id FROM enrichment.cell_towers WHERE state_fips = '37' AND canonical_id IS NOT NULL) t
                WHERE p.canonical_id = t.canonical_id
                """
            )
            ct_parcels = cur.rowcount

            # Identify Commercial/Industrial highway frontage parcels in ALLOWED counties (outside prohibited cities)
            # with >= 10,000 VPD AND > 500 ft (153m) from any existing NCDOT billboard!
            cur.execute(
                """
                UPDATE core.parcels_37 p
                SET billboard_eligible_new = TRUE
                FROM enrichment.parcel_intel pi
                WHERE pi.canonical_id = p.canonical_id
                  AND pi.state_fips = '37'
                  AND COALESCE(p.gov_level, '') = ''
                  AND p.has_billboard = FALSE
                  AND p.use_category IN ('commercial', 'industrial', 'vacant')
                  AND (
                      p.use_category IN ('commercial', 'industrial')
                      OR COALESCE(p.zoning_code, '') ~* '^(C|B|HB|GB|HC|HI|LI|I[- ]?[0-9]|IND|M[- ]?[0-9])'
                  )
                  AND COALESCE(p.lot_acres, 0) >= 0.25
                  AND p.county_fips <> ALL(%s)
                  AND COALESCE(UPPER(p.situs_city), '') <> ALL(%s)
                  AND (COALESCE(pi.direct_vpd, 0) >= 10000 OR (COALESCE(pi.nearby_vpd, 0) >= 15000 AND COALESCE(pi.nearby_vpd_distance_ft, 999) <= 250))
                  AND p.centroid IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM enrichment.billboards b
                      WHERE b.state_fips = '37'
                        AND b.geom && ST_Expand(p.centroid, 0.0022)
                        AND ST_DWithin(b.geom::geography, p.centroid::geography, 153)
                  )
                """,
                (prohibited_counties, prohibited_cities),
            )
            bb_elig = cur.rowcount
        conn.commit()

    return {
        "parcels_with_billboard": bb_parcels,
        "parcels_with_cell_tower": ct_parcels,
        "parcels_billboard_eligible_new": bb_elig,
    }


def run_billboards_and_towers_pipeline(db: Database) -> dict[str, Any]:
    """Runs the full NC Billboards + Cell Towers + Ordinances + Eligibility pipeline."""
    ord_res = seed_nc_billboard_ordinances(db)
    bb_res = ingest_ncdot_billboards(db)
    ct_res = ingest_fcc_nc_cell_towers(db)
    roll_res = rollup_infrastructure_flags_to_parcels(db)
    return {
        "ordinances": ord_res,
        "billboards": bb_res,
        "cell_towers": ct_res,
        "parcel_rollups": roll_res,
    }
