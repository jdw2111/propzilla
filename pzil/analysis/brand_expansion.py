"""Major Brand Expansion, NC Saturation & White-Space Site-Selection Engine (Schema 32).

Tracks 65 market-driving brands across North Carolina:
  - 31 Top QSR / Coffee / Fast-Casual chains (Chick-fil-A, McDonald's, Bojangles,
    Cook Out, Starbucks, Dutch Bros, 7 Brew, Scooter's, Dunkin', Chipotle,
    Raising Cane's, Culver's, Shake Shack, CAVA, Sweetgreen, Panera, Jersey Mike's,
    Wingstop, Zaxby's, Wendy's, Burger King, Taco Bell, Popeyes, Whataburger,
    Freddy's, Panda Express, Sonic, Arby's, Waffle House, Five Guys, Jimmy John's)
  - 14 Major Grocery & Fuel-Convenience Anchors (Publix, Harris Teeter, Food Lion,
    Aldi, Lidl, Wegmans, Trader Joe's, Whole Foods, Ingles, Sprouts, Wawa, Sheetz,
    QuikTrip, Buc-ee's)
  - 10 Major Big-Box & Home Improvement Anchors (Walmart, Target, Costco,
    Sam's Club, BJ's, Home Depot, Lowe's Home Improvement, Tractor Supply,
    Academy Sports, Best Buy)
  - 10 Major Hotel Chains (Marriott, Hilton, IHG, Hyatt, Choice, Wyndham,
    Extended Stay America, Best Western, Drury, Loews Hotels)

For every brand:
  1. Tracks stated national/NC growth strategy & site-selection prototype DNA
  2. Measures live deduplicated NC footprint, saturation tier & 24m additions vs stated plan
  3. Extracts planned/announced NC sites from planned_projects, permits & corporate buys
  4. Predicts top white-space NC ZIPs (peer co-location + 2-3yr growth + income + VPD + spacing)
     and matches actual candidate NC parcels (prioritizing active For-Sale listings!)
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from dataclasses import dataclass
from typing import Any

from pzil.db import Database

log = logging.getLogger(__name__)

NC_POP_MILLIONS = 11.05


@dataclass(frozen=True, slots=True)
class BrandSpec:
    code: str
    name: str
    sector: str                 # 'qsr' | 'grocery_fuel' | 'big_box_anchor' | 'hotel'
    sub_sector: str
    ticker: str | None
    parent: str
    match_re: str               # strict PostgreSQL / Python regex
    exclude_re: str | None      # optional exclusion regex
    occ_cat_re: str             # Overture primary_category guard
    us_annual: int              # stated annual US unit openings
    nc_annual: int              # estimated annual NC unit target
    min_acres: float
    max_acres: float
    min_vpd: int
    min_income: int
    wealth_tiers: tuple[str, ...]
    re_structure: str
    prototype: str
    strategy: str


_QSR_CAT = r"(restaurant|fast_food|coffee|cafe|bakery|donut|burger|chicken|pizza|sandwich|taco|mexican|ice_cream|smoothie|salad|food|diner|barbecue|asian|seafood|wings)"
_GROC_CAT = r"(grocery|supermarket|organic|health_food|convenience|gas_station|fuel|warehouse_club|discount|department|shopping)"
_BIGBOX_CAT = r"(department|discount|warehouse_club|wholesale|hardware|home_improvement|garden|farm|sporting|electronics|furniture|retail|supermarket|grocery|shopping)"
_HOTEL_CAT = r"(hotel|motel|lodging|resort|inn|extended_stay|bed_and_breakfast|hospitality)"

BRAND_CATALOG: tuple[BrandSpec, ...] = (
    # ==================== TOP 31 QSR / COFFEE / FAST-CASUAL ====================
    BrandSpec(
        "chick_fil_a", "Chick-fil-A", "qsr", "chicken_qsr", None, "Chick-fil-A Inc.",
        r"\bchick[- ]?fil[- ]?a\b", r"\b(express|campus|airport|hospital)\b", _QSR_CAT,
        100, 7, 1.2, 2.5, 25000, 65000, ("upper_middle", "affluent", "middle"), "ground_lease",
        "5,000 sf dual-lane drive-thru on 1.3–2.2 ac hard corner pad, >=25k VPD",
        "Selective high-AUV (~$9M/store) standalone drive-thru & mobile-thru infill across booming NC suburbs (Wake, Mecklenburg, Durham, Wilmington, Triad).",
    ),
    BrandSpec(
        "mcdonalds", "McDonald's", "qsr", "burger_qsr", "MCD", "McDonald's Corp.",
        r"\bmcdonald'?s\b", r"\b(ronald\s+mcdonald|law|realty|construction|plumbing)\b", _QSR_CAT,
        220, 8, 0.9, 1.8, 22000, 48000, ("middle", "upper_middle", "entry"), "ground_lease",
        "4,200 sf dual drive-thru on 1.0–1.5 ac pad, >=22k VPD",
        "Targeting 50,000 global units by 2027 (Accelerating the Arches); in NC focusing on high-growth exurban corridors (Johnston, Union, Cabarrus, Brunswick) + rebuilds.",
    ),
    BrandSpec(
        "bojangles", "Bojangles", "qsr", "chicken_qsr", None, "Durational / Jordan Co.",
        r"\bbojangles\b", r"\b(coliseum|entertainment)\b", _QSR_CAT,
        45, 8, 0.8, 1.6, 18000, 45000, ("middle", "entry", "upper_middle"), "franchise_bts",
        "3,200 sf drive-thru on 0.9–1.4 ac pad, >=18k VPD",
        "Charlotte-HQ icon expanding aggressively nationally while backfilling high-growth NC exurbs and I-95/I-40/I-85 exits with streamlined drive-thru prototypes.",
    ),
    BrandSpec(
        "cook_out", "Cook Out", "qsr", "burger_qsr", None, "Cook Out Restaurants",
        r"\bcook\s*out\b", None, _QSR_CAT,
        25, 6, 0.6, 1.4, 18000, 45000, ("middle", "entry", "upper_middle"), "fee_simple",
        "1,800–2,400 sf double drive-thru (often 2nd-gen QSR conversion) on 0.7–1.2 ac",
        "Thomasville-NC-based cash buyer targeting 2nd-gen QSR teardowns/conversions and college/commuter corridors statewide.",
    ),
    BrandSpec(
        "starbucks", "Starbucks", "qsr", "coffee_drive_thru", "SBUX", "Starbucks Corp.",
        r"\bstarbucks\b", r"\b(target|harris\s+teeter|ingles|barnes|hotel|hospital|airport)\b", _QSR_CAT,
        450, 18, 0.6, 1.3, 22000, 65000, ("upper_middle", "affluent", "middle"), "bts_inline",
        "2,200–2,500 sf drive-thru pad or endcap on 0.7–1.2 ac, AM commuter side >=22k VPD",
        "Shifting to drive-thru-heavy & pickup suburban pads across NC's fastest-growing residential ZIPs while pruning lower-margin urban walk-ups.",
    ),
    BrandSpec(
        "dutch_bros", "Dutch Bros Coffee", "qsr", "coffee_drive_thru", "BROS", "Dutch Bros Inc.",
        r"\bdutch\s+bros\b", None, _QSR_CAT,
        160, 14, 0.5, 1.1, 20000, 58000, ("middle", "upper_middle", "affluent"), "ground_lease",
        "950 sf double drive-thru kiosk on 0.6–1.0 ac pad with deep stacking, >=20k VPD",
        "HYPER-GROWTH NC WAVE: Targeting 2,029 shops by 2029 (160+/yr); Southeast/NC is a primary 2025–2028 expansion frontier (Charlotte, Triangle, Triad, Coastal).",
    ),
    BrandSpec(
        "7_brew", "7 Brew Coffee", "qsr", "coffee_drive_thru", None, "Blackstone / 7 Brew",
        r"\b7\s*brew\b", None, _QSR_CAT,
        180, 16, 0.45, 1.0, 18000, 55000, ("middle", "upper_middle", "affluent"), "ground_lease",
        "510 sf modular double drive-thru stand on 0.5–0.9 ac pad, >=18k VPD",
        "HYPER-GROWTH NC WAVE: Blackstone-backed fastest-growing drive-thru coffee chain in the US, aggressively signing ground leases across all NC metros & secondary towns.",
    ),
    BrandSpec(
        "scooters_coffee", "Scooter's Coffee", "qsr", "coffee_drive_thru", None, "Scooter's Coffee LLC",
        r"\bscooter'?s\s+coffee\b", None, _QSR_CAT,
        120, 8, 0.4, 0.9, 15000, 55000, ("middle", "upper_middle"), "franchise_bts",
        "664 sf drive-thru kiosk on 0.45–0.8 ac pad, >=15k VPD",
        "Franchise-led drive-thru kiosk rollout targeting NC secondary cities & suburban commuter arterials underserved by Starbucks.",
    ),
    BrandSpec(
        "dunkin", "Dunkin'", "qsr", "coffee_drive_thru", None, "Inspire Brands",
        r"\bdunkin'?(?:\s+donuts)?\b", None, _QSR_CAT,
        200, 10, 0.6, 1.2, 18000, 55000, ("middle", "upper_middle", "affluent"), "franchise_bts",
        "1,800–2,200 sf Next-Gen drive-thru pad or endcap on 0.6–1.0 ac",
        "Northeast-to-NC migrant demand driving steady Next-Gen drive-thru infill across Wake, Mecklenburg, New Hanover, Brunswick & I-95 corridors.",
    ),
    BrandSpec(
        "chipotle", "Chipotle Mexican Grill", "qsr", "fast_casual", "CMG", "Chipotle Mexican Grill",
        r"\bchipotle\b", None, _QSR_CAT,
        330, 14, 0.6, 1.3, 22000, 68000, ("upper_middle", "affluent", "middle"), "bts_inline",
        "2,400 sf with Chipotlane digital drive-thru on 0.7–1.2 ac pad or endcap",
        "Stated target of 7,000 North American units (8–10% annual growth, 80%+ Chipotlane); pushing hard into NC small-town & suburban white-space ZIPs.",
    ),
    BrandSpec(
        "raising_canes", "Raising Cane's", "qsr", "chicken_qsr", None, "Raising Cane's Restaurants",
        r"\braising\s+cane'?s\b", None, _QSR_CAT,
        100, 8, 1.0, 1.8, 28000, 62000, ("upper_middle", "affluent", "middle"), "ground_lease",
        "3,300 sf dual drive-thru on 1.1–1.7 ac high-VPD pad near colleges/power centers",
        "AGGRESSIVE NC ENTRY: Massive AUV ($6M+) brand still in early innings in NC (~10 stores) — targeting every major Charlotte, Triangle, Triad & college corridor.",
    ),
    BrandSpec(
        "culvers", "Culver's", "qsr", "burger_qsr", None, "Culver Franchising System",
        r"\bculver'?s\b", r"\b(realty|auto|law|dental|farm)\b", _QSR_CAT,
        55, 6, 1.1, 2.0, 20000, 65000, ("upper_middle", "affluent", "middle"), "franchise_bts",
        "4,500 sf standalone drive-thru on 1.2–1.8 ac suburban pad, >=20k VPD",
        "Midwest powerhouse expanding aggressively into NC's booming suburban family markets (Wake, Cabarrus, Union, Johnston, Wilmington, Lake Norman).",
    ),
    BrandSpec(
        "shake_shack", "Shake Shack", "qsr", "fast_casual", "SHAK", "Shake Shack Inc.",
        r"\bshake\s+shack\b", None, _QSR_CAT,
        45, 4, 0.7, 1.4, 25000, 82000, ("affluent", "upper_middle"), "bts_inline",
        "3,200 sf urban mixed-use or suburban drive-thru pad in affluent $80k+ trade areas",
        "Expanding toward 1,500 domestic Shacks with new drive-thru prototype; NC still very early — targeting affluent Charlotte, Triangle, Wilmington & Asheville corridors.",
    ),
    BrandSpec(
        "cava", "CAVA", "qsr", "fast_casual", "CAVA", "CAVA Group Inc.",
        r"\bcava(?:\s+(?:grill|mezze))?\b", r"\b(excavat|cavalier|cavalry|cavaillon|wine|champagne|liquor|salon|spa)\b", _QSR_CAT,
        65, 6, 0.5, 1.2, 22000, 80000, ("affluent", "upper_middle"), "bts_inline",
        "2,500 sf endcap or digital drive-thru pick-up lane in affluent $80k+ retail centers",
        "Stated target of 1,000+ restaurants by 2032 (~15–17% annual unit growth); NC is a top core Southeast growth market targeting affluent suburban & urban nodes.",
    ),
    BrandSpec(
        "sweetgreen", "Sweetgreen", "qsr", "fast_casual", "SG", "Sweetgreen Inc.",
        r"\bsweetgreen\b", None, _QSR_CAT,
        35, 3, 0.3, 1.0, 20000, 90000, ("affluent",), "bts_inline",
        "2,400 sf urban mixed-use or affluent lifestyle center endcap (Infinite Kitchen)",
        "15%+ unit growth focused on dense, high-income ($90k+) urban & inner-ring suburban hubs (Charlotte South End/Myers Park, Raleigh North Hills/Village, Durham, Chapel Hill).",
    ),
    BrandSpec(
        "panera", "Panera Bread", "qsr", "fast_casual", None, "JAB Holding",
        r"\bpanera\s+bread\b", None, _QSR_CAT,
        40, 3, 0.8, 1.5, 22000, 72000, ("affluent", "upper_middle"), "bts_inline",
        "3,500–4,200 sf drive-thru cafe pad/endcap in grocery-anchored centers",
        "Selective suburban backfill with smaller-footprint digital drive-thru cafes in affluent NC growth nodes.",
    ),
    BrandSpec(
        "jersey_mikes", "Jersey Mike's Subs", "qsr", "fast_casual", None, "Blackstone / Jersey Mike's",
        r"\bjersey\s+mike'?s\b", None, _QSR_CAT,
        300, 12, 0.3, 1.0, 18000, 58000, ("middle", "upper_middle", "affluent"), "bts_inline",
        "1,400–1,600 sf grocery-anchored inline/endcap in high-traffic suburban centers",
        "Blackstone-backed 300+/yr powerhouse expanding rapidly into newly built NC grocery-anchored shopping centers & secondary towns.",
    ),
    BrandSpec(
        "wingstop", "Wingstop", "qsr", "fast_casual", "WING", "Wingstop Inc.",
        r"\bwingstop\b", None, _QSR_CAT,
        280, 12, 0.3, 1.0, 18000, 48000, ("middle", "entry", "upper_middle"), "bts_inline",
        "1,600–1,800 sf high-margin delivery/carryout inline suite in dense residential corridors",
        "Stated long-term US target of 6,000+ restaurants (14%+ unit growth); high-velocity NC suburban & urban infill.",
    ),
    BrandSpec(
        "zaxbys", "Zaxby's", "qsr", "chicken_qsr", None, "Goldman Sachs / Zaxby's",
        r"\bzaxby'?s\b", None, _QSR_CAT,
        35, 4, 0.9, 1.6, 18000, 52000, ("middle", "upper_middle"), "franchise_bts",
        "3,000 sf double drive-thru (or drive-thru-only To-Go) on 1.0–1.4 ac pad",
        "Mature Southeast leader selectively adding smaller To-Go drive-thru-only pads in fast-growing NC exurbs.",
    ),
    BrandSpec(
        "wendys", "Wendy's", "qsr", "burger_qsr", "WEN", "The Wendy's Co.",
        r"\bwendy'?s\b", r"\b(salon|hair|nail|floral|cleaning|daycare|boutique)\b", _QSR_CAT,
        120, 5, 0.8, 1.5, 20000, 48000, ("middle", "entry", "upper_middle"), "franchise_bts",
        "2,400 sf Global Next Gen drive-thru pad on 0.85–1.3 ac",
        "Global Next Gen prototype (smaller footprint, dedicated delivery window) targeting NC growth corridors & highway exits.",
    ),
    BrandSpec(
        "burger_king", "Burger King", "qsr", "burger_qsr", "QSR", "Restaurant Brands Intl",
        r"\bburger\s+king\b", None, _QSR_CAT,
        80, 4, 0.8, 1.5, 20000, 45000, ("middle", "entry"), "franchise_bts",
        "2,800 sf Sizzle prototype drive-thru on 0.9–1.3 ac",
        "Reclaim the Flame remodel cycle + selective new Sizzle drive-thru builds in growing NC exurban highway corridors.",
    ),
    BrandSpec(
        "taco_bell", "Taco Bell", "qsr", "burger_qsr", "YUM", "Yum! Brands Inc.",
        r"\btaco\s+bell\b", None, _QSR_CAT,
        220, 9, 0.7, 1.4, 20000, 48000, ("middle", "entry", "upper_middle"), "franchise_bts",
        "2,200 sf Go Mobile / Defy dual drive-thru pad on 0.8–1.2 ac",
        "Yum!'s top domestic growth engine rolling out high-throughput Go Mobile drive-thru pads across growing NC commuter suburbs.",
    ),
    BrandSpec(
        "popeyes", "Popeyes Louisiana Kitchen", "qsr", "chicken_qsr", "QSR", "Restaurant Brands Intl",
        r"\bpopeyes\b", None, _QSR_CAT,
        150, 7, 0.7, 1.4, 20000, 46000, ("middle", "entry", "upper_middle"), "franchise_bts",
        "2,300 sf double drive-thru on 0.8–1.2 ac pad, >=20k VPD",
        "Easy-to-Run kitchen rollout driving 150+/yr US openings with strong franchise demand across NC urban & highway corridors.",
    ),
    BrandSpec(
        "whataburger", "Whataburger", "qsr", "burger_qsr", None, "BDT Capital / Whataburger",
        r"\bwhataburger\b", None, _QSR_CAT,
        65, 10, 1.0, 1.8, 22000, 52000, ("middle", "upper_middle", "affluent"), "ground_lease",
        "3,300–3,700 sf 24-hour dual drive-thru on 1.1–1.6 ac high-VPD pad",
        "MAJOR NC MARKET ENTRY: Actively rolling out across Charlotte, Triad, Triangle & Coastal NC — high-AUV 24/7 highway & suburban pad demand.",
    ),
    BrandSpec(
        "freddys", "Freddy's Frozen Custard & Steakburgers", "qsr", "burger_qsr", None, "Thompson Street Capital",
        r"\bfreddy'?s\s+(?:frozen|steakburger)\b", None, _QSR_CAT,
        55, 5, 0.8, 1.4, 18000, 58000, ("middle", "upper_middle", "affluent"), "franchise_bts",
        "2,800 sf prototype drive-thru on 0.9–1.3 ac suburban pad",
        "Steady 50+/yr franchise rollout targeting family-oriented NC suburban corridors (Wake, Mecklenburg, Durham, Cabarrus, Brunswick).",
    ),
    BrandSpec(
        "panda_express", "Panda Express", "qsr", "fast_casual", None, "Panda Restaurant Group",
        r"\bpanda\s+express\b", None, _QSR_CAT,
        100, 6, 0.8, 1.4, 22000, 58000, ("middle", "upper_middle", "affluent"), "ground_lease",
        "2,300–2,600 sf standalone drive-thru pad on 0.9–1.3 ac near big-box anchors",
        "Privately funded 100+/yr drive-thru expansion seeking outparcels in front of Walmart, Target, Lowe's & grocery power centers across NC.",
    ),
    BrandSpec(
        "sonic", "Sonic Drive-In", "qsr", "burger_qsr", None, "Inspire Brands",
        r"\bsonic\s+drive[- ]?in\b", r"\b(automotive|motors|honda|toyota|bmw|ford|chevrolet|auto)\b", _QSR_CAT,
        50, 4, 0.7, 1.3, 15000, 46000, ("middle", "entry"), "franchise_bts",
        "1,600 sf Delight prototype with 16–20 stalls + drive-thru on 0.8–1.2 ac",
        "Expanding in NC small towns, county seats & exurban arterials with lower land basis.",
    ),
    BrandSpec(
        "arbys", "Arby's", "qsr", "burger_qsr", None, "Inspire Brands",
        r"\barby'?s\b", None, _QSR_CAT,
        45, 3, 0.7, 1.3, 18000, 48000, ("middle", "entry"), "franchise_bts",
        "2,300 sf drive-thru pad on 0.8–1.2 ac along highway corridors",
        "Selective NC highway-exit & rural/exurban infill.",
    ),
    BrandSpec(
        "waffle_house", "Waffle House", "qsr", "burger_qsr", None, "Waffle House Inc.",
        r"\bwaffle\s+house\b", None, _QSR_CAT,
        35, 5, 0.5, 1.1, 20000, 42000, ("entry", "middle", "upper_middle"), "fee_simple",
        "1,850 sf 24/7 diner on 0.6–1.0 ac Interstate interchange pad (fee-simple buyer)",
        "Disciplined fee-simple buyer targeting Interstate exits (I-95, I-40, I-85, I-77, I-26) and growing NC industrial/hospitality clusters.",
    ),
    BrandSpec(
        "five_guys", "Five Guys", "qsr", "fast_casual", None, "Five Guys Enterprises",
        r"\bfive\s+guys\b", None, _QSR_CAT,
        35, 3, 0.3, 1.0, 18000, 65000, ("upper_middle", "affluent"), "bts_inline",
        "2,400 sf inline/endcap in upscale grocery or power retail centers",
        "Selective suburban power-center infill in upper-middle/affluent NC growth markets.",
    ),
    BrandSpec(
        "jimmy_johns", "Jimmy John's", "qsr", "fast_casual", None, "Inspire Brands",
        r"\bjimmy\s+john'?s\b", None, _QSR_CAT,
        65, 4, 0.3, 1.0, 16000, 58000, ("middle", "upper_middle", "affluent"), "bts_inline",
        "1,500 sf drive-thru endcap near dense daytime employment & college hubs",
        "Targeting high-daytime-job NC corridors (RTP, Charlotte, Triad, Wilmington, Greenville) with drive-thru endcaps.",
    ),

    # ==================== 14 MAJOR GROCERY & FUEL-CONVENIENCE ANCHORS ====================
    BrandSpec(
        "publix", "Publix", "grocery_fuel", "grocery_premium", None, "Publix Super Markets",
        r"\bpublix\b", r"\b(pharmacy|liquor|deli)\b", _GROC_CAT,
        45, 8, 5.0, 14.0, 20000, 72000, ("affluent", "upper_middle"), "fee_simple",
        "48,000–55,000 sf grocery anchor on 6–12 ac suburban corner (often buys the whole center)",
        "AGGRESSIVE NC ANCHOR LEADER: Actively buying/anchoring new neighborhood centers across Wake, Mecklenburg, Durham, Cabarrus, Union, Johnston, Wilmington & Asheville.",
    ),
    BrandSpec(
        "harris_teeter", "Harris Teeter", "grocery_fuel", "grocery_premium", "KR", "The Kroger Co.",
        r"\bharris\s+teeter\b", r"\b(pharmacy|fuel|gas|western\s+union|beer|wine|express)\b", _GROC_CAT,
        12, 6, 4.5, 12.0, 20000, 75000, ("affluent", "upper_middle"), "bts_inline",
        "52,000–65,000 sf flagship grocery anchor (often w/ fuel center) on 5–11 ac",
        "Matthews-NC-HQ dominant upscale NC grocer defending share vs Publix/Wegmans with new anchors in high-income Triangle, Charlotte & coastal growth pockets.",
    ),
    BrandSpec(
        "food_lion", "Food Lion", "grocery_fuel", "grocery_value", None, "Ahold Delhaize",
        r"\bfood\s+lion\b", r"\b(distribution|prc\b|pharmacy)\b", _GROC_CAT,
        15, 6, 3.5, 10.0, 14000, 48000, ("middle", "entry", "upper_middle"), "bts_inline",
        "35,000–42,000 sf value grocery anchor on 4–8 ac in suburban & rural growth corridors",
        "Salisbury-NC-HQ statewide volume leader (500+ NC stores) remodeling fleet + adding anchors in fast-growing exurban/secondary NC counties.",
    ),
    BrandSpec(
        "aldi", "ALDI", "grocery_fuel", "grocery_value", None, "ALDI US",
        r"\baldi\b", None, _GROC_CAT,
        180, 12, 1.8, 4.0, 16000, 52000, ("middle", "upper_middle", "entry"), "fee_simple",
        "20,000–22,000 sf small-box grocer on 2.0–3.5 ac pad (often fee-simple)",
        "NATIONAL EXPANSION BLITZ: Committed to 800 new US stores (2024–2028) — NC is a top-5 priority state targeting both metro infill & secondary towns.",
    ),
    BrandSpec(
        "lidl", "Lidl", "grocery_fuel", "grocery_value", None, "Schwarz Group",
        r"\blidl\b", None, _GROC_CAT,
        20, 4, 2.5, 5.5, 18000, 58000, ("middle", "upper_middle"), "fee_simple",
        "28,000–32,000 sf European discount grocer on 3–5 ac pad",
        "Selective East Coast expansion focused on suburban Triangle, Charlotte, Triad & coastal NC nodes.",
    ),
    BrandSpec(
        "wegmans", "Wegmans", "grocery_fuel", "grocery_premium", None, "Wegmans Food Markets",
        r"\bwegmans\b", None, _GROC_CAT,
        4, 2, 10.0, 22.0, 25000, 92000, ("affluent",), "fee_simple",
        "90,000–110,000 sf destination flagship grocer on 12–20 ac in ultra-affluent $90k+ hubs",
        "ULTRA-SELECTIVE MARKET MOVER: Expanding from Triangle (Raleigh/Cary/Wake Forest/Chapel Hill) into Charlotte (Ballantyne) — every store transforms surrounding land values!",
    ),
    BrandSpec(
        "trader_joes", "Trader Joe's", "grocery_fuel", "grocery_premium", None, "Aldi Nord",
        r"\btrader\s+joe'?s\b", None, _GROC_CAT,
        25, 3, 1.5, 5.0, 20000, 90000, ("affluent",), "bts_inline",
        "12,500–15,000 sf specialty grocer in dense, highly educated $90k+ mixed-use/lifestyle centers",
        "Ultra-high sales/sf specialty anchor targeting affluent, college-educated NC enclaves (Apex/Holly Springs, SouthPark/Lake Norman, Durham, Wilmington).",
    ),
    BrandSpec(
        "whole_foods", "Whole Foods Market", "grocery_fuel", "grocery_premium", "AMZN", "Amazon.com Inc.",
        r"\bwhole\s+foods\b", None, _GROC_CAT,
        30, 3, 3.5, 9.0, 22000, 92000, ("affluent",), "bts_inline",
        "40,000–50,000 sf organic flagship (plus new smaller Daily Shop urban format) in $90k+ ZIPs",
        "Amazon resuming 30+/yr openings targeting affluent NC metros & mixed-use town centers.",
    ),
    BrandSpec(
        "ingles", "Ingles Markets", "grocery_fuel", "grocery_value", "IMKTA", "Ingles Markets Inc.",
        r"\bingles(?:\s+market)?\b", r"\b(gas|fuel|pharmacy|car\s*wash|express)\b", _GROC_CAT,
        6, 4, 6.0, 18.0, 14000, 52000, ("middle", "upper_middle"), "fee_simple",
        "65,000–85,000 sf grocer + fuel center on 8–16 ac (buys fee-simple shopping centers)",
        "Asheville-based real-estate powerhouse owning ~160+ shopping centers across Western NC & Foothills; land-banks key mountain/piedmont intersections.",
    ),
    BrandSpec(
        "sprouts", "Sprouts Farmers Market", "grocery_fuel", "grocery_premium", "SFM", "Sprouts Farmers Market",
        r"\bsprouts\s+farmers\b", None, _GROC_CAT,
        35, 4, 2.0, 5.0, 20000, 78000, ("affluent", "upper_middle"), "bts_inline",
        "23,000 sf smaller-box natural grocer anchor in high-growth $75k+ suburban centers",
        "10% annual unit growth (~35/yr) with NC as a core East Coast expansion state (Charlotte, Wake, Durham, Wilmington, Asheville).",
    ),
    BrandSpec(
        "wawa", "Wawa", "grocery_fuel", "fuel_cstore", None, "Wawa Inc.",
        r"\bwawa\b", None, _GROC_CAT,
        75, 16, 1.6, 3.5, 25000, 55000, ("middle", "upper_middle", "affluent"), "ground_lease",
        "6,000 sf fresh-food travel center + 16 fuel positions on 1.8–3.0 ac signalized corner, >=25k VPD",
        "MASSIVE NC MARKET ENTRY: Publicly committed to ~90 NC stores over 8–10 years (80+ active NC sites/permits already moving across Eastern NC, Triangle, Coastal & Piedmont!).",
    ),
    BrandSpec(
        "sheetz", "Sheetz", "grocery_fuel", "fuel_cstore", None, "Sheetz Inc.",
        r"\bsheetz\b", None, _GROC_CAT,
        55, 14, 1.6, 3.5, 22000, 52000, ("middle", "upper_middle", "affluent"), "fee_simple",
        "6,100 sf MTO c-store + drive-thru + 16 pumps on 1.8–3.0 ac hard corner, >=22k VPD",
        "AGGRESSIVE NC DEFENDER: Accelerating NC store builds (150+ recent NC projects/permits!) across Triangle, Triad, Charlotte & I-85/I-40/I-95 to defend turf against Wawa & QuikTrip.",
    ),
    BrandSpec(
        "quiktrip", "QuikTrip (QT)", "grocery_fuel", "fuel_cstore", None, "QuikTrip Corp.",
        r"\b(quiktrip|quick\s*trip)\b", None, _GROC_CAT,
        60, 8, 1.8, 4.5, 25000, 52000, ("middle", "upper_middle"), "fee_simple",
        "5,300 sf Gen-3 c-store or 7,500 sf truck travel center on 2–4 ac Interstate/arterial corner",
        "Charlotte & I-85 powerhouse expanding north/east into Triad, Triangle & I-77/I-40/I-95 travel corridors.",
    ),
    BrandSpec(
        "bucees", "Buc-ee's", "grocery_fuel", "fuel_cstore", None, "Buc-ee's Ltd.",
        r"\bbuc-?ee'?s\b", None, _GROC_CAT,
        5, 1, 25.0, 65.0, 50000, 50000, ("middle", "upper_middle"), "fee_simple",
        "74,000 sf mega travel center + 120 fuel pumps on 30–55 ac Interstate interchange",
        "MEGA INTERSTATE CATALYST: Entering NC (Mebane I-85/I-40) — scouts major I-95, I-40, I-77 & I-26 interchanges; transforms entire exit land economics.",
    ),

    # ==================== 10 MAJOR BIG-BOX & HOME IMPROVEMENT ANCHORS ====================
    BrandSpec(
        "walmart", "Walmart", "big_box_anchor", "discount_mass", "WMT", "Walmart Inc.",
        r"\bwal-?mart\b", r"\b(pharmacy|vision|optical|photo|auto\s*care|tire|money|deli|bakery|fuel|gas|pickup)\b", _BIGBOX_CAT,
        30, 3, 12.0, 35.0, 22000, 48000, ("middle", "entry", "upper_middle"), "fee_simple",
        "180,000 sf Supercenter (18–28 ac) or 42,000 sf Neighborhood Market (5–8 ac)",
        "Resumed building 150+ new/converted US large-format stores over 5 years while remodeling 650+/yr; targets booming NC exurbs (Johnston, Brunswick, Union, Harnett, Iredell).",
    ),
    BrandSpec(
        "target", "Target", "big_box_anchor", "discount_mass", "TGT", "Target Corp.",
        r"\btarget\b", r"\b(pharmacy|optical|starbucks|cvs|shooting|gun|staffing|locating|logistics|media|marketing|auto|pest|tire)\b", _BIGBOX_CAT,
        30, 4, 8.0, 20.0, 22000, 68000, ("upper_middle", "affluent"), "fee_simple",
        "140,000–150,000 sf large-format prototype on 10–16 ac in growing $68k+ suburban nodes",
        "Committed to 300+ new mostly full-size stores over 10 years (30/yr) — actively expanding into booming NC suburbs (Fuquay-Varina, Wesley Chapel, Mooresville, Leland, Wendell).",
    ),
    BrandSpec(
        "costco", "Costco Wholesale", "big_box_anchor", "warehouse_club", "COST", "Costco Wholesale Corp.",
        r"\bcostco\b", r"\b(pharmacy|optical|tire|gas|fuel|hearing|food\s*court|business\s*center)\b", _BIGBOX_CAT,
        20, 2, 14.0, 28.0, 28000, 78000, ("affluent", "upper_middle"), "fee_simple",
        "155,000–165,000 sf club + 24–32 pump fuel station on 16–24 ac regional highway site",
        "HIGHEST-GRAVITY RETAIL ANCHOR: Opens ~15–20 US clubs/yr targeting booming $75k+ metro corridors (South/East Wake, Lake Norman/Iredell, Brunswick/Wilmington, Cabarrus, Asheville).",
    ),
    BrandSpec(
        "sams_club", "Sam's Club", "big_box_anchor", "warehouse_club", "WMT", "Walmart Inc.",
        r"\bsam'?s\s+club\b", r"\b(pharmacy|optical|tire|fuel|gas|cafe|xpress)\b", _BIGBOX_CAT,
        15, 2, 12.0, 24.0, 25000, 62000, ("middle", "upper_middle", "affluent"), "fee_simple",
        "160,000 sf next-gen club (Scan & Go + larger fulfillment) on 15–22 ac",
        "Renewed US club expansion (30+ new clubs announced) targeting fast-growing Southeast & NC metros.",
    ),
    BrandSpec(
        "bjs_wholesale", "BJ's Wholesale Club", "big_box_anchor", "warehouse_club", "BJ", "BJ's Wholesale Club",
        r"\bbj'?s\s+wholesale\b", r"\b(gas|fuel|tire|optical|restaurant|brewhouse)\b", _BIGBOX_CAT,
        12, 2, 10.0, 20.0, 22000, 65000, ("middle", "upper_middle", "affluent"), "fee_simple",
        "105,000 sf club + gas station on 11–16 ac suburban highway site",
        "East Coast club expander adding 10–12 clubs/yr with NC (Southern Pines, Charlotte, Triangle, Coastal) as a top Southeast target.",
    ),
    BrandSpec(
        "home_depot", "The Home Depot", "big_box_anchor", "home_improvement", "HD", "The Home Depot Inc.",
        r"\b(?:the\s+)?home\s+depot\b", r"\b(tool\s+rental|truck\s+rental|pro\s+desk|distribution)\b", _BIGBOX_CAT,
        15, 2, 10.0, 22.0, 22000, 62000, ("middle", "upper_middle", "affluent"), "fee_simple",
        "105,000–135,000 sf store + garden center on 12–18 ac in high-permit residential boom corridors",
        "Resumed opening ~12–15 new US stores/yr + Pro distribution hubs focused on fastest-growing housing permit markets (Wake, Johnston, Union, Brunswick, Iredell).",
    ),
    BrandSpec(
        "lowes", "Lowe's Home Improvement", "big_box_anchor", "home_improvement", "LOW", "Lowe's Companies Inc.",
        r"\blowe'?s\b", r"\b(lowe'?s\s+foods|lowes\s+foods|hotel|cinema|theater|distribution)\b", _BIGBOX_CAT,
        12, 2, 10.0, 22.0, 20000, 58000, ("middle", "upper_middle", "affluent"), "fee_simple",
        "112,000 sf home improvement store + lumber/garden on 11–18 ac",
        "Mooresville-NC-HQ home improvement leader selectively backfilling high-housing-growth NC corridors + expanding rural/Pro fulfillment.",
    ),
    BrandSpec(
        "tractor_supply", "Tractor Supply Co.", "big_box_anchor", "home_improvement", "TSCO", "Tractor Supply Co.",
        r"\btractor\s+supply\b", None, _BIGBOX_CAT,
        90, 7, 3.0, 7.0, 10000, 50000, ("middle", "entry", "upper_middle"), "bts_inline",
        "21,000 sf store + 20,000 sf fenced outdoor garden/feed yard on 3.5–6.0 ac exurban highway site",
        "EXURBAN / RURAL NC POWERHOUSE: Opening 90+/yr US stores (targeting 3,200 total) — thrives in growing NC exurban & rural counties where traditional big-boxes won't go!",
    ),
    BrandSpec(
        "academy_sports", "Academy Sports + Outdoors", "big_box_anchor", "discount_mass", "ASO", "Academy Sports + Outdoors",
        r"\bacademy\s+sports\b", None, _BIGBOX_CAT,
        22, 3, 5.0, 12.0, 20000, 58000, ("middle", "upper_middle"), "bts_inline",
        "63,000 sf junior anchor box in regional power centers",
        "Stated target of 160–180 new US stores over 5 years — NC is a core Southeast/Mid-Atlantic expansion market.",
    ),
    BrandSpec(
        "best_buy", "Best Buy", "big_box_anchor", "discount_mass", "BBY", "Best Buy Co.",
        r"\bbest\s+buy\b", r"\b(geek\s+squad|mobile|outlet|distribution)\b", _BIGBOX_CAT,
        5, 1, 3.0, 8.0, 25000, 70000, ("upper_middle", "affluent"), "bts_inline",
        "30,000–45,000 sf regional power-center anchor",
        "Mature footprint focused on experiential remodels & selective smaller-format hubs in high-growth NC metros.",
    ),

    # ==================== 10 MAJOR HOTEL CHAINS ====================
    BrandSpec(
        "marriott", "Marriott International", "hotel", "hotel_upscale", "MAR", "Marriott International",
        r"\b(marriott|courtyard\s+by\s+marriott|residence\s+inn|fairfield\s+(?:inn|by)|springhill\s+suites|towneplace\s+suites|ac\s+hotel|moxy\s+hotel|aloft\s+hotel|westin|sheraton|jw\s+marriott|ritz[- ]?carlton|element\s+by\s+westin)\b",
        r"\b(vacation\s+club\s+office|realty)\b", _HOTEL_CAT,
        280, 14, 1.5, 4.5, 18000, 65000, ("affluent", "upper_middle", "middle"), "franchise_bts",
        "100–160 key select-service (Fairfield/SpringHill/TownePlace/StudioRes) on 2–4 ac near I-40/I-85/I-77/airports/hospitals",
        "Record US pipeline led by extended-stay (StudioRes, TownePlace, Residence Inn) & upscale lifestyle (AC, Moxy) targeting NC job-catalyst & coastal/mountain tourist nodes.",
    ),
    BrandSpec(
        "hilton", "Hilton Worldwide", "hotel", "hotel_upscale", "HLT", "Hilton Worldwide",
        r"\b(hilton|hampton\s+inn|home2\s+suites|homewood\s+suites|tru\s+by\s+hilton|embassy\s+suites|doubletree|curio\s+collection|tapestry\s+collection|spark\s+by\s+hilton|livsmart)\b",
        None, _HOTEL_CAT,
        320, 16, 1.5, 4.5, 18000, 62000, ("affluent", "upper_middle", "middle"), "franchise_bts",
        "100–140 key Hampton / Home2 / Tru / LivSmart on 1.8–3.5 ac near corporate/medical/university hubs",
        "Fastest-growing US hotel pipeline (6–7% net unit growth) led by Home2 Suites, Tru, Spark & LivSmart Studios across NC's booming metro & industrial-job corridors.",
    ),
    BrandSpec(
        "ihg", "IHG Hotels & Resorts", "hotel", "hotel_select_service", "IHG", "IHG Hotels & Resorts",
        r"\b(holiday\s+inn|candlewood\s+suites|staybridge\s+suites|avid\s+hotel|atwell\s+suites|kimpton|crowne\s+plaza|intercontinental|hotel\s+indigo)\b",
        None, _HOTEL_CAT,
        180, 9, 1.5, 4.0, 16000, 55000, ("middle", "upper_middle", "affluent"), "franchise_bts",
        "95–125 key Holiday Inn Express / Avid / Atwell / Candlewood on 1.8–3.2 ac highway/suburban site",
        "Expanding Avid, Atwell Suites & Holiday Inn Express along NC Interstate corridors, military bases (Fayetteville/Jacksonville) & medical/university markets.",
    ),
    BrandSpec(
        "hyatt", "Hyatt Hotels", "hotel", "hotel_upscale", "H", "Hyatt Hotels Corp.",
        r"\b(hyatt|grand\s+hyatt|andaz|thompson\s+hotel|caption\s+by\s+hyatt|hyatt\s+studios)\b",
        None, _HOTEL_CAT,
        85, 5, 1.5, 4.5, 20000, 75000, ("affluent", "upper_middle"), "franchise_bts",
        "120–150 key Hyatt Place / Hyatt House / new Hyatt Studios upper-midscale extended stay on 2–4 ac",
        "Pushing hard into NC via new Hyatt Studios extended-stay brand + Hyatt Place/House in high-income Triangle, Charlotte, Wilmington & Asheville corridors.",
    ),
    BrandSpec(
        "choice_hotels", "Choice Hotels", "hotel", "hotel_select_service", "CHH", "Choice Hotels Intl",
        r"\b(comfort\s+inn|comfort\s+suites|cambria\s+hotel|woodspring\s+suites|sleep\s+inn|quality\s+inn|clarion|everhome\s+suites|radisson|country\s+inn)\b",
        None, _HOTEL_CAT,
        220, 10, 1.5, 3.8, 15000, 48000, ("middle", "entry", "upper_middle"), "franchise_bts",
        "110–122 key WoodSpring / Everhome extended-stay or Cambria upscale on 1.8–3.0 ac near industrial/logistics jobs",
        "Dominating NC extended-stay construction (WoodSpring Suites & Everhome Suites) directly adjacent to new NC manufacturing/industrial mega-sites & highway corridors.",
    ),
    BrandSpec(
        "wyndham", "Wyndham Hotels & Resorts", "hotel", "hotel_select_service", "WH", "Wyndham Hotels & Resorts",
        r"\b(wyndham|la\s+quinta|microtel|wingate|hawthorn|echo\s+suites|ramada|days\s+inn|super\s+8|baymont|tryp)\b",
        None, _HOTEL_CAT,
        200, 9, 1.4, 3.5, 15000, 46000, ("middle", "entry"), "franchise_bts",
        "124-key ECHO Suites extended stay or La Quinta on 1.8–2.8 ac near infrastructure/industrial corridors",
        "Rolling out ECHO Suites Extended Stay by Wyndham (~250+ US pipeline) targeting NC's surging manufacturing, construction & STIP highway workforces.",
    ),
    BrandSpec(
        "extended_stay", "Extended Stay America", "hotel", "hotel_extended_stay", None, "Blackstone / Starwood",
        r"\bextended\s+stay\s+america\b", None, _HOTEL_CAT,
        45, 4, 1.6, 3.5, 15000, 50000, ("middle", "upper_middle"), "franchise_bts",
        "120-key Premier Suites prototype on 2.0–3.2 ac near employment/hospital/airport hubs",
        "Charlotte-NC-HQ extended-stay leader expanding franchised Premier Suites near NC industrial, medical & corporate job centers.",
    ),
    BrandSpec(
        "best_western", "Best Western / BWH Hotels", "hotel", "hotel_select_service", None, "BWH Hotels",
        r"\b(best\s+western|surestay|vib\s+hotel|glo\s+hotel|aiden\s+by)\b", None, _HOTEL_CAT,
        75, 4, 1.4, 3.5, 14000, 48000, ("middle", "entry"), "franchise_bts",
        "80–110 key midscale highway/secondary-market hotel on 1.5–3.0 ac",
        "Steady secondary-city, mountain & coastal highway franchise additions.",
    ),
    BrandSpec(
        "drury_hotels", "Drury Hotels", "hotel", "hotel_upscale", None, "Drury Hotels Co.",
        r"\bdrury\s+(?:inn|plaza|hotel)\b", None, _HOTEL_CAT,
        8, 1, 2.5, 5.0, 22000, 62000, ("upper_middle", "affluent"), "fee_simple",
        "180–220 key fee-simple upper-midscale hotel on 3–5 ac Interstate/medical/airport hub",
        "Privately owned fee-simple operator expanding selectively across NC's major Interstate gateways (Charlotte, Raleigh, Greensboro, Asheville, Wilmington).",
    ),
    BrandSpec(
        "loews_hotels", "Loews Hotels", "hotel", "hotel_upscale", "L", "Loews Corp.",
        r"\bloews\s+hotel\b", None, _HOTEL_CAT,
        2, 1, 2.0, 8.0, 25000, 88000, ("affluent",), "fee_simple",
        "300–500+ key luxury convention / urban / resort flagship in top-tier downtown or destination hub",
        "Ultra-selective luxury trophy operator targeting premier convention/sports/resort districts (zero NC properties today — Uptown Charlotte, Downtown Raleigh & Asheville are top long-term NC white-space candidates).",
    ),
)

BRAND_BY_CODE: dict[str, BrandSpec] = {b.code: b for b in BRAND_CATALOG}


def match_brand_text(spec: BrandSpec, text: str, category: str | None = None, *, require_cat: bool = False) -> bool:
    """Strict word-boundary + exclusion + optional category match for a brand."""
    if not text:
        return False
    if not re.search(spec.match_re, text, re.I):
        return False
    if spec.exclude_re and re.search(spec.exclude_re, text, re.I):
        return False
    if require_cat and category is not None:
        if not re.search(spec.occ_cat_re, category, re.I):
            return False
    return True


def classify_saturation_and_pace(
    *,
    sector: str,
    existing_nc: int,
    recent_24m: int,
    planned: int,
    nc_annual_target: int,
) -> tuple[str, float, str]:
    """Returns (saturation_tier, pace_vs_plan_pct, pace_vs_plan_status)."""
    per_1m = existing_nc / NC_POP_MILLIONS
    if sector == "qsr":
        if existing_nc <= 15:
            sat = "EARLY_ENTRY"
        elif existing_nc <= 60:
            sat = "EXPANSION_WAVE"
        elif existing_nc <= 180:
            sat = "GROWTH_MATURING"
        elif existing_nc <= 350:
            sat = "MATURE_SELECTIVE"
        else:
            sat = "SATURATED"
    elif sector == "grocery_fuel":
        if existing_nc <= 20:
            sat = "EARLY_ENTRY"
        elif existing_nc <= 75:
            sat = "EXPANSION_WAVE"
        elif existing_nc <= 180:
            sat = "GROWTH_MATURING"
        elif existing_nc <= 350:
            sat = "MATURE_SELECTIVE"
        else:
            sat = "SATURATED"
    elif sector == "big_box_anchor":
        if existing_nc <= 15:
            sat = "EARLY_ENTRY"
        elif existing_nc <= 45:
            sat = "EXPANSION_WAVE"
        elif existing_nc <= 95:
            sat = "GROWTH_MATURING"
        elif existing_nc <= 160:
            sat = "MATURE_SELECTIVE"
        else:
            sat = "SATURATED"
    else:  # hotel
        if existing_nc <= 10:
            sat = "EARLY_ENTRY"
        elif existing_nc <= 45:
            sat = "EXPANSION_WAVE"
        elif existing_nc <= 140:
            sat = "GROWTH_MATURING"
        elif existing_nc <= 260:
            sat = "MATURE_SELECTIVE"
        else:
            sat = "SATURATED"

    # Compare annualized recent + active pipeline vs stated 1-year NC target
    # (planned projects represent ~1.5-2.0 years of forward pipeline)
    annualized_activity = (recent_24m / 2.0) + (planned / 1.5)
    denom = max(1.0, float(nc_annual_target))
    pace_pct = round(min(400.0, (annualized_activity / denom) * 100.0), 1)
    if pace_pct >= 135.0:
        pace_status = "SURGING_AHEAD"
    elif pace_pct >= 65.0:
        pace_status = "ON_PACE"
    elif sat in ("EARLY_ENTRY", "EXPANSION_WAVE") and nc_annual_target >= 3:
        pace_status = "RAMPING_WHITE_SPACE"
    else:
        pace_status = "SELECTIVE_MAINTAIN"
    return sat, pace_pct, pace_status


def _haversine_mi(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _loc_uid(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:24]


def _seed_brand_profiles(db: Database) -> int:
    rows = [
        (
            b.code, b.name, b.sector, b.sub_sector, b.ticker, b.parent,
            b.strategy, b.us_annual, b.nc_annual, b.prototype,
            b.min_acres, b.max_acres, b.min_vpd, b.min_income,
            list(b.wealth_tiers), b.re_structure,
        )
        for b in BRAND_CATALOG
    ]
    with db.connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO enrichment.brand_expansion_profiles (
                    brand_code, brand_name, sector, sub_sector, ticker, parent_company,
                    stated_growth_strategy, stated_annual_us_openings, stated_annual_nc_target,
                    target_prototype_summary, min_acres, max_acres, min_vpd, min_med_income,
                    target_wealth_tiers, re_structure
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s
                )
                ON CONFLICT (brand_code) DO UPDATE SET
                    brand_name = EXCLUDED.brand_name,
                    sector = EXCLUDED.sector,
                    sub_sector = EXCLUDED.sub_sector,
                    ticker = EXCLUDED.ticker,
                    parent_company = EXCLUDED.parent_company,
                    stated_growth_strategy = EXCLUDED.stated_growth_strategy,
                    stated_annual_us_openings = EXCLUDED.stated_annual_us_openings,
                    stated_annual_nc_target = EXCLUDED.stated_annual_nc_target,
                    target_prototype_summary = EXCLUDED.target_prototype_summary,
                    min_acres = EXCLUDED.min_acres,
                    max_acres = EXCLUDED.max_acres,
                    min_vpd = EXCLUDED.min_vpd,
                    min_med_income = EXCLUDED.min_med_income,
                    target_wealth_tiers = EXCLUDED.target_wealth_tiers,
                    re_structure = EXCLUDED.re_structure,
                    updated_at = now()
                """,
                rows,
            )
        conn.commit()
    return len(rows)


def _extract_brand_locations(db: Database) -> dict[str, Any]:
    """Extracts deduplicated existing, recent_opening & planned_announced NC locations for all 65 brands."""
    # Precompile regexes
    compiled = [
        (
            b,
            re.compile(b.match_re, re.I),
            re.compile(b.exclude_re, re.I) if b.exclude_re else None,
            re.compile(b.occ_cat_re, re.I),
        )
        for b in BRAND_CATALOG
    ]
    # Single union pre-filter regex so Python only scans relevant rows!
    union_re = re.compile("|".join(f"(?:{b.match_re})" for b in BRAND_CATALOG), re.I)

    loc_rows: dict[tuple[str, str], tuple[Any, ...]] = {}  # (brand_code, dedup_key) -> tuple
    existing_parcels: set[tuple[str, str]] = set()          # (brand_code, canonical_id)
    existing_grid: set[tuple[str, str]] = set()             # (brand_code, lat3:lon3)

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")

        # 1. Existing NC footprints from `enrichment.parcel_occupants` (strict dedup by parcel/100m grid!)
        occ_rows = conn.execute(
            """
            SELECT
                o.canonical_id::text AS cid,
                COALESCE(o.county_fips, p.county_fips) AS county_fips,
                COALESCE(o.city, p.situs_city) AS city,
                COALESCE(o.zip5, p.situs_zip5) AS zip5,
                COALESCE(o.address, p.situs_address) AS address,
                o.name, o.brand_name, o.primary_category,
                COALESCE(pi.direct_vpd, pi.nearby_vpd) AS vpd,
                ST_X(o.geom) AS lon, ST_Y(o.geom) AS lat
            FROM enrichment.parcel_occupants o
            LEFT JOIN core.parcels_37 p ON p.canonical_id = o.canonical_id
            LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = o.canonical_id AND pi.state_fips = '37'
            WHERE o.state_fips = '37'
              AND COALESCE(o.operating_status, 'open') <> 'permanently_closed'
            """
        ).fetchall()

        for r in occ_rows:
            txt = f"{r['brand_name'] or ''} {r['name'] or ''}".strip()
            if not txt or not union_re.search(txt):
                continue
            cat = r["primary_category"] or ""
            for b, mre, ere, cre in compiled:
                if not mre.search(txt):
                    continue
                if ere and ere.search(txt):
                    continue
                if cat and not cre.search(cat):
                    continue
                lon, lat = r["lon"], r["lat"]
                cid = r["cid"]
                gkey = f"{round(float(lat), 3)}:{round(float(lon), 3)}" if (lat is not None and lon is not None) else (r["address"] or txt[:30])
                dkey = f"cid:{cid}" if cid else f"g:{gkey}"
                if (b.code, dkey) in loc_rows:
                    continue
                if lat is not None and lon is not None and (b.code, gkey) in existing_grid:
                    continue
                if cid:
                    existing_parcels.add((b.code, cid))
                if lat is not None and lon is not None:
                    existing_grid.add((b.code, gkey))
                loc_rows[(b.code, dkey)] = (
                    _loc_uid("ex", b.code, dkey),
                    "37", b.code, b.name, b.sector, "existing",
                    cid, r["county_fips"], r["city"], r["zip5"], r["address"],
                    (r["name"] or b.name)[:140], "parcel_occupants", cat or None,
                    None, None, r["vpd"], lon, lat,
                )
                break  # 1 brand per occupant row

        # 2. Planned / Announced & Recent Additions from `enrichment.planned_projects` (2023+)
        pp_rows = conn.execute(
            """
            SELECT
                pp.project_uid, pp.canonical_id::text AS cid,
                COALESCE(pp.county_fips, p.county_fips) AS county_fips,
                COALESCE(pp.city, p.situs_city) AS city,
                COALESCE(pp.zip5, p.situs_zip5) AS zip5,
                COALESCE(pp.address, p.situs_address) AS address,
                pp.project_name, pp.description, pp.applicant_or_developer,
                pp.project_source, pp.project_status,
                COALESCE(pp.submitted_date, pp.status_date) AS evt_date,
                pp.valuation::float8 AS valuation,
                COALESCE(pi.direct_vpd, pi.nearby_vpd) AS vpd,
                ST_X(pp.geom) AS lon, ST_Y(pp.geom) AS lat
            FROM enrichment.planned_projects pp
            LEFT JOIN core.parcels_37 p ON p.canonical_id = pp.canonical_id
            LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = pp.canonical_id AND pi.state_fips = '37'
            WHERE pp.state_fips = '37'
              AND COALESCE(pp.submitted_date, pp.status_date, CURRENT_DATE) >= '2023-01-01'
              AND COALESCE(pp.project_status, '') !~* '(denied|withdrawn|void|cancel)'
            """
        ).fetchall()

        _remodel_re = re.compile(r"\b(sign\s+permit|re-?roof|reroof|interior\s+remodel|upfit\s+only|awning|canopy\s+repair|menu\s+board|hood\s+suppression|water\s+heater)\b", re.I)

        for r in pp_rows:
            txt = f"{r['project_name'] or ''} {r['description'] or ''} {r['applicant_or_developer'] or ''}".strip()
            if not txt or not union_re.search(txt):
                continue
            if _remodel_re.search(txt):
                continue
            for b, mre, ere, _ in compiled:
                if not mre.search(txt):
                    continue
                if ere and ere.search(txt):
                    continue
                cid = r["cid"]
                lon, lat = r["lon"], r["lat"]
                gkey = f"{round(float(lat), 3)}:{round(float(lon), 3)}" if (lat is not None and lon is not None) else r["project_uid"]
                # Skip if already an existing store on this exact parcel (likely minor remodel)
                is_existing_here = (cid and (b.code, cid) in existing_parcels) or ((b.code, gkey) in existing_grid)
                if is_existing_here:
                    continue
                dkey = f"pp:{cid or gkey}"
                if (b.code, dkey) in loc_rows:
                    continue
                st_l = (r["project_status"] or "").lower()
                is_recent = "complet" in st_l or "co issued" in st_l or "closed" in st_l
                status = "recent_opening" if is_recent else "planned_announced"
                loc_rows[(b.code, dkey)] = (
                    _loc_uid("pp", b.code, dkey),
                    "37", b.code, b.name, b.sector, status,
                    cid, r["county_fips"], r["city"], r["zip5"], r["address"],
                    (r["project_name"] or f"{b.name} Planned Site")[:140],
                    r["project_source"] or "planned_projects",
                    (r["project_status"] or "")[:100],
                    r["evt_date"], r["valuation"], r["vpd"], lon, lat,
                )
                break

        # 3. Supplement Recent Additions & Active Construction from `core.permits` (2024+ new commercial builds >= $100k)
        pm_rows = conn.execute(
            """
            SELECT
                pm.permit_uid, pm.canonical_id::text AS cid,
                COALESCE(pm.county_fips, p.county_fips) AS county_fips,
                p.situs_city AS city, p.situs_zip5 AS zip5,
                COALESCE(pm.site_address, p.situs_address) AS address,
                pm.description, pm.permit_type, pm.status,
                COALESCE(pm.issued_date, pm.applied_date) AS evt_date,
                pm.completed_date,
                pm.valuation::float8 AS valuation,
                COALESCE(pi.direct_vpd, pi.nearby_vpd) AS vpd,
                COALESCE(pm.longitude, p.longitude) AS lon,
                COALESCE(pm.latitude, p.latitude) AS lat
            FROM core.permits pm
            LEFT JOIN core.parcels_37 p ON p.canonical_id = pm.canonical_id
            LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = pm.canonical_id AND pi.state_fips = '37'
            WHERE pm.state_fips = '37'
              AND COALESCE(pm.issued_date, pm.applied_date) >= '2024-01-01'
              AND (COALESCE(pm.valuation, 0) >= 150000 OR COALESCE(pm.description, '') ~* '(new\\s+(?:build|const|shell|store|restaurant|hotel)|ground[- ]?up)')
              AND COALESCE(pm.description, '') !~* '(sign|reroof|re-roof|water heater|hvac|electrical\\s+only)'
            """
        ).fetchall()

        for r in pm_rows:
            txt = f"{r['description'] or ''}".strip()
            if not txt or not union_re.search(txt):
                continue
            for b, mre, ere, _ in compiled:
                if not mre.search(txt):
                    continue
                if ere and ere.search(txt):
                    continue
                cid = r["cid"]
                lon, lat = r["lon"], r["lat"]
                gkey = f"{round(float(lat), 3)}:{round(float(lon), 3)}" if (lat is not None and lon is not None) else r["permit_uid"]
                if (cid and (b.code, cid) in existing_parcels) or (b.code, gkey) in existing_grid:
                    continue
                if (b.code, f"pp:{cid or gkey}") in loc_rows:
                    continue
                dkey = f"pm:{cid or gkey}"
                if (b.code, dkey) in loc_rows:
                    continue
                status = "recent_opening" if r["completed_date"] else "planned_announced"
                loc_rows[(b.code, dkey)] = (
                    _loc_uid("pm", b.code, dkey),
                    "37", b.code, b.name, b.sector, status,
                    cid, r["county_fips"], r["city"], r["zip5"], r["address"],
                    f"{b.name} — {(r['description'] or '')[:100]}",
                    "core.permits", (r["status"] or r["permit_type"] or "")[:100],
                    r["evt_date"], r["valuation"], r["vpd"], lon, lat,
                )
                break

        # Persist cleanly
        with conn.cursor() as cur:
            cur.execute("DELETE FROM enrichment.brand_locations WHERE state_fips = '37'")
            sql = """
                INSERT INTO enrichment.brand_locations (
                    location_uid, state_fips, brand_code, brand_name, sector, status,
                    canonical_id, county_fips, city, zip5, address, location_name,
                    evidence_source, evidence_detail, event_date, valuation, vpd, geom
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s::uuid, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    CASE WHEN %s::float8 IS NOT NULL AND %s::float8 IS NOT NULL THEN ST_SetSRID(ST_MakePoint(%s::float8, %s::float8), 4326) ELSE NULL END
                )
                ON CONFLICT (location_uid) DO NOTHING
            """
            batch_vals = [
                (*row[:-2], row[-2], row[-1], row[-2], row[-1])
                for row in loc_rows.values()
            ]
            for i in range(0, len(batch_vals), 2000):
                cur.executemany(sql, batch_vals[i : i + 2000])
        conn.commit()

    return {"total_brand_locations": len(loc_rows)}


def _compute_saturation_and_whitespace(db: Database) -> dict[str, Any]:
    """Computes per-brand NC saturation, pace vs stated plan & predicts top white-space NC ZIPs + candidate parcels."""
    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")

        # 1. Load all NC ZIP growth forecasts & max highway VPD per ZIP
        zip_rows = conn.execute(
            """
            WITH zip_vpd AS (
                SELECT p.situs_zip5 AS zip5,
                       MAX(COALESCE(pi.direct_vpd, pi.nearby_vpd))::int AS max_vpd
                FROM core.parcels_37 p
                JOIN enrichment.parcel_intel pi ON pi.canonical_id = p.canonical_id AND pi.state_fips = '37'
                WHERE p.situs_zip5 IS NOT NULL AND COALESCE(pi.direct_vpd, pi.nearby_vpd) IS NOT NULL
                GROUP BY p.situs_zip5
            )
            SELECT
                z.zip5, z.city, z.county_fips,
                z.growth_forecast_score, z.forecast_tier,
                z.est_new_residents_2_3yr, z.net_jobs_2_3yr,
                z.incoming_retail_projects,
                z.baseline_med_income::float8 AS med_income,
                z.wealth_shift_label,
                COALESCE(v.max_vpd, 0) AS max_vpd,
                ST_X(z.centroid) AS lon, ST_Y(z.centroid) AS lat
            FROM enrichment.zip_growth_forecast_2_3yr z
            LEFT JOIN zip_vpd v ON v.zip5 = z.zip5
            WHERE z.state_fips = '37' AND z.centroid IS NOT NULL
            """
        ).fetchall()
        zips_by_code = {r["zip5"]: dict(r) for r in zip_rows}

        # 2. Load all extracted brand_locations grouped by brand & by ZIP
        bl_rows = conn.execute(
            """
            SELECT brand_code, brand_name, sector, status, county_fips, zip5,
                   ST_X(geom) AS lon, ST_Y(geom) AS lat
            FROM enrichment.brand_locations
            WHERE state_fips = '37'
            """
        ).fetchall()

        by_brand: dict[str, list[dict[str, Any]]] = {}
        brands_in_zip: dict[str, dict[str, set[str]]] = {}  # zip5 -> sector -> set(brand_name)
        brand_zip_counts: dict[tuple[str, str], dict[str, int]] = {}  # (brand_code, zip5) -> {ex, pl}
        for r in bl_rows:
            bc = r["brand_code"]
            by_brand.setdefault(bc, []).append(dict(r))
            z5 = r["zip5"]
            if z5:
                st_b = "ex" if r["status"] == "existing" else "pl"
                cdict = brand_zip_counts.setdefault((bc, z5), {"ex": 0, "pl": 0})
                cdict[st_b] += 1
                if r["status"] == "existing":
                    brands_in_zip.setdefault(z5, {}).setdefault(r["sector"], set()).add(r["brand_name"])

        # 3. Pre-load candidate commercial / vacant-commercial / active-listing pads by ZIP
        #    (Top 8 highest-signal parcels per ZIP: active CRE/Land listings first, then high-VPD commercial pads!)
        cand_rows = conn.execute(
            """
            WITH ranked AS (
                SELECT
                    p.situs_zip5 AS zip5,
                    p.canonical_id::text AS canonical_id,
                    p.situs_address AS address,
                    p.situs_city AS city,
                    p.lot_acres::float8 AS acres,
                    p.use_category,
                    p.zoning_code,
                    p.assessed_total::float8 AS assessed,
                    COALESCE(pi.direct_vpd, pi.nearby_vpd) AS vpd,
                    l.asking_price::float8 AS asking_price,
                    l.listing_url,
                    l.asset_class AS listing_asset_class,
                    ROW_NUMBER() OVER (
                        PARTITION BY p.situs_zip5
                        ORDER BY (l.listing_url IS NOT NULL) DESC,
                                 COALESCE(pi.direct_vpd, pi.nearby_vpd, 0) DESC,
                                 COALESCE(p.lot_acres, 0) DESC
                    ) AS rn
                FROM core.parcels_37 p
                LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = p.canonical_id AND pi.state_fips = '37'
                LEFT JOIN LATERAL (
                    SELECT asking_price, listing_url, asset_class
                    FROM market.listings ml
                    WHERE ml.canonical_id = p.canonical_id AND ml.status = 'active'
                      AND ml.asset_class IN ('commercial', 'retail', 'office', 'mixed_use', 'industrial', 'land')
                    ORDER BY ml.last_seen_at DESC
                    LIMIT 1
                ) l ON TRUE
                WHERE p.situs_zip5 IS NOT NULL
                  AND COALESCE(p.gov_level, '') = ''
                  AND p.use_category IN ('commercial', 'vacant', 'industrial')
                  AND COALESCE(p.lot_acres, 0) BETWEEN 0.35 AND 60.0
                  AND (l.listing_url IS NOT NULL OR COALESCE(pi.direct_vpd, pi.nearby_vpd, 0) >= 12000)
            )
            SELECT * FROM ranked WHERE rn <= 12
            """
        ).fetchall()
        cands_by_zip: dict[str, list[dict[str, Any]]] = {}
        for cr in cand_rows:
            cands_by_zip.setdefault(cr["zip5"], []).append(dict(cr))

        # 4. Score White-Space ZIPs & update Brand Profiles for all 65 brands
        pred_tuples: list[tuple[Any, ...]] = []
        profile_updates: list[tuple[Any, ...]] = []

        for b in BRAND_CATALOG:
            locs = by_brand.get(b.code, [])
            ex_locs = [x for x in locs if x["status"] == "existing"]
            rec_locs = [x for x in locs if x["status"] == "recent_opening"]
            pl_locs = [x for x in locs if x["status"] == "planned_announced"]

            ex_cnt = len(ex_locs)
            rec_cnt = len(rec_locs)
            pl_cnt = len(pl_locs)
            counties = {x["county_fips"] for x in ex_locs if x["county_fips"]}
            zips_p = {x["zip5"] for x in ex_locs if x["zip5"]}
            per_1m = round(ex_cnt / NC_POP_MILLIONS, 2)
            sat_tier, pace_pct, pace_status = classify_saturation_and_pace(
                sector=b.sector,
                existing_nc=ex_cnt,
                recent_24m=rec_cnt,
                planned=pl_cnt,
                nc_annual_target=b.nc_annual,
            )

            # Top expansion counties from planned + recent locations
            co_counts: dict[str, int] = {}
            for x in pl_locs + rec_locs:
                if x["county_fips"]:
                    co_counts[x["county_fips"]] = co_counts.get(x["county_fips"], 0) + 1
            top_cos = sorted(co_counts.items(), key=lambda kv: -kv[1])[:5]

            # Existing brand points for nearest-store distance calculation
            ex_pts = [(float(x["lat"]), float(x["lon"])) for x in ex_locs if x["lat"] is not None and x["lon"] is not None]

            # Score every NC ZIP for white-space suitability
            zip_scores: list[tuple[int, dict[str, Any]]] = []
            for z5, z in zips_by_code.items():
                zc = brand_zip_counts.get((b.code, z5), {"ex": 0, "pl": 0})
                if zc["ex"] > 0:
                    continue  # Strict white-space: brand NOT yet in this ZIP!

                gf = int(z["growth_forecast_score"] or 0)
                med_inc = int(z["med_income"] or 0)
                vpd = int(z["max_vpd"] or 0)
                est_res = int(z["est_new_residents_2_3yr"] or 0)
                net_jobs = int(z["net_jobs_2_3yr"] or 0)
                ftier = z["forecast_tier"] or "STABLE"

                # Income filter: premium brands (Wegmans, Trader Joe's, Whole Foods, Sweetgreen, CAVA, Shake Shack, Loews) need affluent ZIPs
                if b.min_income >= 80_000 and med_inc < b.min_income * 0.80 and ftier != "BOOM_AFFLUENT":
                    continue
                if gf < 15 and est_res < 300 and net_jobs < 200:
                    continue

                # Peer co-location proof in this ZIP (same sector + major retail anchors)
                sec_peers = set(brands_in_zip.get(z5, {}).get(b.sector, set()))
                anchor_peers = set(brands_in_zip.get(z5, {}).get("grocery_fuel", set())) | set(brands_in_zip.get(z5, {}).get("big_box_anchor", set()))
                all_peers = sorted((sec_peers | anchor_peers) - {b.name})
                peer_cnt = len(all_peers)

                # Pillar A: Peer Co-Location Proof (0..30)
                if b.sector == "qsr":
                    peer_pts = min(30, len(sec_peers) * 4 + len(anchor_peers) * 3)
                elif b.sector == "hotel":
                    peer_pts = min(30, len(sec_peers) * 6 + (10 if net_jobs >= 1500 else 4 if net_jobs >= 400 else 0))
                else:
                    peer_pts = min(30, len(anchor_peers) * 5 + min(12, len(brands_in_zip.get(z5, {}).get("qsr", set())) * 2))

                # Pillar B: 2-3yr Growth & Income/Wealth Fit (0..32)
                g_pts = min(20, int(round(gf * 0.20)))
                if med_inc >= b.min_income:
                    g_pts += 7
                elif med_inc >= b.min_income * 0.85:
                    g_pts += 4
                if ftier == "BOOM_AFFLUENT" and "affluent" in b.wealth_tiers:
                    g_pts += 5
                elif ftier in ("BOOM_VOLUME", "JOB_CATALYST"):
                    g_pts += 4
                g_pts = min(32, g_pts)

                # Pillar C: Traffic VPD Fit (0..18)
                if vpd >= b.min_vpd:
                    v_pts = 18
                elif vpd >= int(b.min_vpd * 0.70):
                    v_pts = 12
                elif vpd >= int(b.min_vpd * 0.45):
                    v_pts = 6
                else:
                    v_pts = 2

                # Pillar D: Spatial White-Space Separation (0..20)
                zlat, zlon = float(z["lat"]), float(z["lon"])
                nearest_mi = None
                if ex_pts:
                    nearest_mi = min(_haversine_mi(zlat, zlon, elat, elon) for elat, elon in ex_pts)
                    if nearest_mi < 1.5:
                        sp_pts = 2
                    elif nearest_mi < 3.0:
                        sp_pts = 10
                    elif nearest_mi <= 18.0:
                        sp_pts = 20
                    elif nearest_mi <= 45.0:
                        sp_pts = 16
                    else:
                        sp_pts = 12 if sat_tier in ("EARLY_ENTRY", "EXPANSION_WAVE") else 8
                else:
                    sp_pts = 18  # Brand has 0 NC locations (e.g. Loews Hotels)

                # Bonus if brand already has a planned site in this ZIP -> imminent!
                if zc["pl"] > 0:
                    sp_pts = min(20, sp_pts + 4)

                score = max(0, min(100, peer_pts + g_pts + v_pts + sp_pts))
                if score < 48:
                    continue

                # Match actual candidate parcels in this ZIP fitting brand's acreage & VPD!
                z_cands = cands_by_zip.get(z5, [])
                fit_cands = [
                    c for c in z_cands
                    if (c["acres"] or 0) >= b.min_acres * 0.75
                    and (c["acres"] or 0) <= b.max_acres * 2.5
                ]
                if not fit_cands:
                    fit_cands = z_cands[:3]

                top_cands = [
                    {
                        "canonical_id": c["canonical_id"],
                        "address": c["address"],
                        "city": c["city"],
                        "acres": round(float(c["acres"]), 2) if c["acres"] else None,
                        "vpd": c["vpd"],
                        "asking_price": c["asking_price"],
                        "listing_url": c["listing_url"],
                        "zoning_code": c["zoning_code"],
                    }
                    for c in fit_cands[:3]
                ]

                ltier = "IMMINENT_HIGH_FIT" if score >= 78 else ("STRONG_WHITESPACE" if score >= 64 else "EMERGING_CORRIDOR")
                dist_txt = f"{nearest_mi:.1f}mi from nearest {b.name}" if nearest_mi is not None else f"0 existing {b.name} in NC"
                peer_txt = f"Peers proven: {', '.join(all_peers[:4])}" if all_peers else "Emerging corridor"
                rationale = (
                    f"{z['city'] or z5} ({z5}): {ftier.replace('_', ' ')} ({gf}/100, +{est_res:,} est. residents, "
                    f"Med Inc ${med_inc:,}, {vpd:,} max VPD) · {dist_txt} · {peer_txt}"
                )

                zip_scores.append(
                    (
                        score,
                        {
                            "zip5": z5,
                            "city": z["city"],
                            "county_fips": z["county_fips"],
                            "score": score,
                            "ltier": ltier,
                            "ex_in_zip": zc["ex"],
                            "pl_in_zip": zc["pl"],
                            "nearest_mi": round(nearest_mi, 2) if nearest_mi is not None else None,
                            "peer_cnt": peer_cnt,
                            "peers": all_peers[:8],
                            "gf": gf,
                            "ftier": ftier,
                            "est_res": est_res,
                            "net_jobs": net_jobs,
                            "med_inc": med_inc,
                            "vpd": vpd,
                            "cand_cnt": len(fit_cands),
                            "top_cands": top_cands,
                            "rationale": rationale[:280],
                            "lon": zlon,
                            "lat": zlat,
                        },
                    )
                )

            zip_scores.sort(key=lambda x: (-x[0], -x[1]["est_res"]))
            top_ws = [x[1] for x in zip_scores[:15]]
            for ws in top_ws:
                pred_tuples.append(
                    (
                        f"{b.code}:{ws['zip5']}",
                        "37", b.code, b.name, b.sector,
                        ws["zip5"], ws["city"], ws["county_fips"],
                        ws["score"], ws["ltier"], ws["ex_in_zip"], ws["pl_in_zip"],
                        ws["nearest_mi"], ws["peer_cnt"], ws["peers"],
                        ws["gf"], ws["ftier"], ws["est_res"], ws["net_jobs"],
                        ws["med_inc"], ws["vpd"], ws["cand_cnt"],
                        json.dumps(ws["top_cands"]), ws["rationale"],
                        ws["lon"], ws["lat"],
                    )
                )

            ws_summary = [
                {"zip5": w["zip5"], "city": w["city"], "score": w["score"], "tier": w["ltier"], "est_res": w["est_res"]}
                for w in top_ws[:5]
            ]
            profile_updates.append(
                (
                    ex_cnt, len(counties), len(zips_p), per_1m, sat_tier,
                    rec_cnt, pl_cnt, pace_pct, pace_status,
                    json.dumps([{"county_fips": cf, "pipeline_count": c} for cf, c in top_cos]),
                    json.dumps(ws_summary),
                    b.code,
                )
            )

        with conn.cursor() as cur:
            cur.executemany(
                """
                UPDATE enrichment.brand_expansion_profiles
                SET existing_nc_locations = %s,
                    counties_present = %s,
                    zips_present = %s,
                    nc_stores_per_1m_pop = %s,
                    saturation_tier = %s,
                    recent_additions_24m = %s,
                    planned_announced_count = %s,
                    pace_vs_plan_pct = %s,
                    pace_vs_plan_status = %s,
                    top_expansion_counties_json = %s::jsonb,
                    top_whitespace_zips_json = %s::jsonb,
                    updated_at = now()
                WHERE brand_code = %s
                """,
                profile_updates,
            )
            cur.execute("DELETE FROM enrichment.brand_whitespace_predictions WHERE state_fips = '37'")
            sql = """
                INSERT INTO enrichment.brand_whitespace_predictions (
                    prediction_uid, state_fips, brand_code, brand_name, sector,
                    zip5, city, county_fips,
                    likelihood_score, likelihood_tier, existing_in_zip, planned_in_zip,
                    nearest_brand_store_mi, peer_brands_present_count, peer_brands_present,
                    zip_growth_score, zip_forecast_tier, est_new_residents_2_3yr, net_jobs_2_3yr,
                    baseline_med_income, max_corridor_vpd, matching_candidate_parcels,
                    top_candidate_parcels_json, rationale, centroid
                ) VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s::jsonb, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326)
                )
            """
            for i in range(0, len(pred_tuples), 1000):
                cur.executemany(sql, pred_tuples[i : i + 1000])
        conn.commit()

    return {
        "profiles_updated": len(profile_updates),
        "whitespace_predictions": len(pred_tuples),
    }


def run_nc_brand_expansion_engine(db: Database) -> dict[str, Any]:
    """Runs the full 65-brand NC QSR, Grocery/Fuel, Big-Box & Hotel Expansion Engine."""
    t0 = time.time()
    seeded = _seed_brand_profiles(db)
    locs = _extract_brand_locations(db)
    ws = _compute_saturation_and_whitespace(db)
    return {
        "brands_tracked": seeded,
        **locs,
        **ws,
        "elapsed_sec": round(time.time() - t0, 1),
    }
