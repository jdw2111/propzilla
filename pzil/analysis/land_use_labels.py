"""Unified NC Parcel Land-Use Shading (`use_category`) & On-Map Label (`map_label`, `map_label_type`) Engine.

Populates 3 indexed columns across all 5.83M NC parcels (`core.parcels_37`):
  1. `map_label` & `map_label_type`: High-signal real-world building/tenant labels from:
     - Curated NC Car Wash Registry (1,797 washes)
     - Curated NC Self-Storage Registry (2,774 facilities)
     - Official FDIC Bank Branches (1,871 matched branches)
     - HUD LIHTC Multifamily Complexes (2,350 matched complexes)
     - Matched Overture/OSM Parcel Occupants (600k+ POIs across 249k+ NC parcels), ranked by
       landmark importance (QSRs, Schools, Hospitals, Gov Buildings, Major Retail/Gas, Parks,
       Churches — explicitly deprioritizing generic ATMs/kiosks/real-estate agents!)
     - Classified 7-Tier Government / Public School / University / Authority Parcels (82k+)
  2. `use_category`: 9-category normalized shading across 100% of NC parcels:
     residential | multifamily | commercial | industrial | government |
     school_civic | agricultural | vacant | other
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from pzil.db import Database

log = logging.getLogger("pzil.analysis.land_use_labels")

# Tier 1 Major Grocery & Big-Box Anchors (ALWAYS outrank in-store kiosks, QSRs & small suites)
_MAJOR_ANCHOR_RE = re.compile(
    r"\b(WALMART|WAL-MART|TARGET|COSTCO|SAM'S CLUB|BJ'S WHOLESALE|LOWE'S|HOME DEPOT|"
    r"PUBLIX|HARRIS TEETER|FOOD LION|KROGER|ALDI|LIDL|WEGMANS|TRADER JOE|WHOLE FOODS|INGLES|"
    r"BEST BUY|KOHL'S|BELK|MACY'S|NORDSTROM|DICK'S SPORTING|ACADEMY SPORTS|BASS PRO|CABELA'S|IKEA)\b",
    re.IGNORECASE,
)

# Sub-departments / kiosks inside an anchor store that must NOT masquerade as the anchor itself
_ANCHOR_SUBDEPT_RE = re.compile(
    r"\b(PHARMACY|DELI|BAKERY|OPTICAL|VISION|PHOTO|AUTO CARE|TIRE|GAS|FUEL|EXPRESS|BEER|WINE|BAR|"
    r"MONEY|WESTERN UNION|LOCATING|DISTRIBUTION|PRC\b|CLINIC|PICKUP)\b",
    re.IGNORECASE,
)

# High-value iconic QSR / fast food / coffee brands (win standalone pads, lose to Grocery/Big-Box & Malls)
_ICONIC_QSR_RE = re.compile(
    r"\b(MCDONALD|CHICK-?FIL-?A|BOJANGLES|COOK ?OUT|STARBUCKS|WENDY|BURGER KING|TACO BELL|"
    r"ZAXBY|DUNKIN|SUBWAY|CHIPOTLE|PANERA|POPEYES|ARBY|SONIC|KFC|DOMINO|PIZZA HUT|"
    r"PAPA JOHN|WAFFLE HOUSE|CULVER|RAISING CANE|JERSEY MIKE|FIVE GUYS|DAIRY QUEEN|"
    r"HARDEE|JACK IN THE BOX|LITTLE CAESARS|FIREHOUSE SUBS|JIMMY JOHN|KRISPY KREME|"
    r"CRACKER BARREL|APPLEBEE|CHILI'S|OUTBACK|OLIVE GARDEN|TEXAS ROADHOUSE|IHOP|DENNY)\b",
    re.IGNORECASE,
)

_ICONIC_RETAIL_GAS_RE = re.compile(
    r"\b(SHEETZ|WAWA|QUIKTRIP|QT |RACETRAC|LOVE'S|PILOT|FLYING J|BUC-EE|CIRCLE K|SPEEDWAY|EXXON|SHELL|BP |CHEVRON|MARATHON|CITGO|SUNOCO|"
    r"CVS|WALGREENS|DOLLAR GENERAL|DOLLAR TREE|FAMILY DOLLAR|TRACTOR SUPPLY|"
    r"MARRIOTT|HILTON|HAMPTON INN|HOLIDAY INN|HYATT|COURTYARD|FAIRFIELD INN|COMFORT INN)\b",
    re.IGNORECASE,
)

# Commercial specialty schools / tutoring / daycares in strip malls (must NOT outrank grocery anchors!)
_COMMERCIAL_SCHOOL_RE = re.compile(
    r"\b(SWIM|BARTEND|DRIVING|MUSIC|DANCE|BALLET|MARTIAL|KARATE|TAEKWONDO|JIU|KUMON|MATHNASIUM|"
    r"TUTOR|SYLVAN|HUNTINGTON LEARNING|DAYCARE|DAY CARE|CHILD CARE|PRESCHOOL|MONTESSORI|"
    r"AVIATION|FLIGHT|BEAUTY|COSMETOLOGY|BARBER|CULINARY|DOG TRAIN|EDITING|TEST PREP|YOGA|PILATES)\b",
    re.IGNORECASE,
)

# Noise POIs that should NEVER steal a parcel's label or inflate real-tenant counts
_NOISE_CATEGORY_SET = frozenset({
    "atm", "money_transfer_service", "vending_machine", "kiosk", "rental_kiosk",
    "parking", "parking_lot", "propane_supplier",
    "ev_charging_station", "electric_vehicle_charging_station", "dropbox", "mailbox",
    "real_estate_agent", "real_estate_service", "notary_public",
})

_NOISE_NAME_RE = re.compile(
    r"\b(ATM\b|BITCOIN|COINME|COINSTAR|ECOATM|REDBOX|WESTERN UNION|MONEYGRAM|AMAZON LOCKER|"
    r"UPS DROP BOX|FEDEX DROP BOX|BLUE RHINO|AMERIGAS|KEYME|PRIMO WATER|MINUTE KEY|VINTED GO)\b",
    re.IGNORECASE,
)


def is_noise_occupant(primary_category: str | None, name: str | None, brand: str | None) -> bool:
    cat = (primary_category or "").strip().lower()
    txt = f"{brand or ''} {name or ''}".strip()
    return cat in _NOISE_CATEGORY_SET or bool(_NOISE_NAME_RE.search(txt))


def classify_poi_label_type(primary_category: str | None, name: str | None, brand: str | None) -> tuple[str, int]:
    """Maps an occupant's category/brand/name to (map_label_type, priority_score). Higher score wins."""
    cat = (primary_category or "").strip().lower()
    txt = f"{brand or ''} {name or ''}".strip()

    if is_noise_occupant(primary_category, name, brand):
        return ("office_service", 10)

    # 1. Major Grocery & Big-Box Anchors (priority 97 — always beat in-store Starbucks/Subway/Urgent Care/Swim Schools!)
    if _MAJOR_ANCHOR_RE.search(txt) and not _ANCHOR_SUBDEPT_RE.search(txt):
        if any(k in cat for k in ("grocery", "supermarket", "department_store", "hardware", "home_improvement", "warehouse_club", "wholesale", "discount", "electronics", "sporting", "furniture", "retail", "store", "shopping")) or not cat:
            return ("retail_gas", 97)

    # 2. True K-12 Schools, Universities, Colleges & Public Libraries (exclude strip-mall swim/bartending/tutoring/daycare!)
    if any(k in cat for k in ("school", "university", "college", "library", "academy", "kindergarten")):
        if _COMMERCIAL_SCHOOL_RE.search(txt) or any(k in cat for k in ("preschool", "driving", "music", "dance", "swim", "martial", "tutoring", "specialty", "trade", "vocational")):
            return ("office_service", 64)
        return ("school_edu", 96)

    # 3. True Government Buildings & Emergency Services (exclude recruiting offices & private "public_service" tenants!)
    if any(k in cat for k in ("city_hall", "town_hall", "courthouse", "post_office", "police", "fire_station", "fire_department", "dmv")) or cat in ("government", "government_office", "local_government_office"):
        return ("gov_building", 95)

    # 4. Major Hospitals & Medical Centers (strip-mall urgent cares stay at 84 so grocery anchors win!)
    if any(k in cat for k in ("hospital", "medical_center", "emergency_room")):
        return ("medical", 95)

    # 5. Named Shopping Malls & Shopping Centers (priority 94 — beats individual QSRs when no named big-box anchor is present)
    if any(k in cat for k in ("shopping_mall", "shopping_center")):
        return ("retail_gas", 94)

    # 6. Iconic QSRs & Fast Food / Coffee (priority 92 — wins standalone pads, loses to Grocery/Big-Box & Shopping Centers)
    if _ICONIC_QSR_RE.search(txt):
        return ("qsr_food", 92)

    # 7. Iconic Gas / C-Store, Pharmacies, Dollar Stores & Hotels
    if _ICONIC_RETAIL_GAS_RE.search(txt):
        return ("retail_gas", 90)

    # 8. Standalone Grocery / Supermarket / Big-Box / Auto Dealer / Hotel
    if any(k in cat for k in ("supermarket", "grocery", "department_store", "hardware", "home_improvement")):
        return ("retail_gas", 91)
    if any(k in cat for k in ("fast_food", "coffee", "burger", "pizza", "chicken", "sandwich", "donut", "ice_cream", "taco", "cafe", "bakery")):
        return ("qsr_food", 87)
    if any(k in cat for k in ("gas_station", "convenience_store", "hotel", "motel", "auto_dealer", "car_dealer")):
        return ("retail_gas", 86)

    # 9. Banks & Credit Unions
    if any(k in cat for k in ("bank", "credit_union")):
        return ("bank", 86)

    # 10. Urgent Care Clinics
    if "urgent_care" in cat:
        return ("medical", 84)

    # 11. Car Wash & Self-Storage (curated registries handle standalone sites at prio 98/97;
    #     raw Overture car_wash POIs stay below anchor/HQ/retail so parking-deck detailers never hijack towers!)
    if "car_wash" in cat:
        return ("car_wash", 38)
    if "self_storage" in cat or "storage_facility" in cat:
        return ("self_storage", 82)

    # 8. Sit-down Restaurants & Bars
    if any(k in cat for k in ("restaurant", "bar", "brewery", "pub", "diner", "steakhouse", "seafood", "barbecue")):
        return ("qsr_food", 82)

    # 9. Parks, Recreation & Historic Sites
    if any(k in cat for k in ("park", "golf", "stadium", "recreation", "playground", "campground", "zoo", "museum", "historic_site", "marina", "trail")):
        return ("park_rec", 80)

    # 10. Medical Offices, Clinics & Pharmacies
    if any(k in cat for k in ("pharmacy", "drugstore", "clinic", "health_care", "doctor", "dentist", "optometr", "veterinar", "chiropract")):
        return ("medical", 76)

    # 11. Places of Worship / Churches
    if any(k in cat for k in ("worship", "church", "synagogue", "mosque", "temple", "cathedral", "chapel")):
        return ("worship", 74)

    # 12. Industrial, Warehouse, Manufacturing & Auto Repair
    if any(k in cat for k in ("warehouse", "manufacturing", "industrial", "distribution", "factory", "truck", "automotive_repair", "auto_repair", "tire", "lumber", "contractor", "building_supply")):
        return ("industrial_auto", 70)

    # 13. General Shopping / Retail / Fitness / Entertainment
    if any(k in cat for k in ("shopping", "store", "retail", "boutique", "gym", "fitness", "theater", "cinema", "bowling", "salon", "spa")):
        return ("retail_gas", 62)

    # 14. General Office / Professional Services
    return ("office_service", 40)


def clean_short_label(raw: str | None, max_len: int = 34) -> str | None:
    """Normalizes a display label for crisp on-map rendering."""
    if not raw:
        return None
    s = re.sub(r"\s+", " ", raw).strip()
    if not s or s.upper() in ("UNKNOWN", "N/A", "NONE", "NULL"):
        return None
    if s.isupper() and len(s) > 5 and not s.startswith(("NCDOT", "USPS", "UNC ", "ECU ", "USFS", "VA ", "HUD ", "TVA ", "RDU ", "CATS", "OWASA", "KFC", "CVS")):
        s = s.title()
        # Preserve common acronyms cleanly
        for acr in ("Nc ", "Ncdot", "Usps", "Usfs", "Unc ", "Usa", "Llc", "Ii", "Iii", "Se ", "Ne ", "Sw ", "Nw "):
            s = re.sub(rf"\b{re.escape(acr.strip())}\b", acr.strip().upper(), s)
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip(" -,/") + "…"
    return s


def format_anchor_label_with_count(label: str, real_tenant_count: int, ltype: str) -> str:
    """Appends crisp ` (+N)` multi-tenant suffix when a commercial parcel hosts >= 4 real businesses."""
    if real_tenant_count < 4 or ltype in ("gov_building", "school_edu", "worship", "park_rec", "multifamily"):
        return label
    other_cnt = real_tenant_count - 1
    suffix = f" (+{other_cnt})"
    base = label
    if len(base) + len(suffix) > 34:
        base = base[: max(8, 34 - len(suffix) - 1)].rstrip(" -,/…") + "…"
    return f"{base}{suffix}"


def classify_nc_land_use_and_labels(
    db: Database, *, state_fips: str = "37", labels_only: bool = False
) -> dict[str, Any]:
    """Populates `map_label`, `map_label_type`, and `use_category` across all NC parcels."""
    t0 = time.time()
    st = state_fips.strip().zfill(2)
    tbl = f"core.parcels_{st}"

    # -----------------------------------------------------------------------
    # STEP 1: Build best `map_label` + `map_label_type` for every labeled NC parcel
    # -----------------------------------------------------------------------
    best_labels: dict[str, tuple[str, str, int]] = {}  # canonical_id -> (label, ltype, priority)
    real_tenant_counts: dict[str, int] = {}            # canonical_id -> count of distinct real (non-noise) tenants

    def _put(cid: str, label: str | None, ltype: str, prio: int) -> None:
        cl = clean_short_label(label)
        if not cl:
            return
        cur = best_labels.get(cid)
        if cur is None or prio > cur[2]:
            best_labels[cid] = (cl, ltype, prio)

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")

        # 1a-0. Major Corporate HQs & Landmark Retail/Office Anchors (priority 99)
        # Prevents basement detailers, lobby cafes, or pad kiosks from hijacking $15M+ towers & anchors!
        _CORPORATE_LANDMARKS = [
            ("WELLS FARGO PROPERTIES", "Wells Fargo Regional HQ", "bank"),
            ("WELLS FARGO BANK", "Wells Fargo", "bank"),
            ("BANK OF AMERICA", "Bank of America", "bank"),
            ("TRUIST", "Truist Center", "bank"),
            ("DUKE ENERGY", "Duke Energy", "office_service"),
            ("NORTH HILLS TOWER", "North Hills Tower", "office_service"),
            ("KBSIII CARILLON", "Carillon Tower", "office_service"),
            ("WALMART REAL ESTATE", "Walmart Supercenter", "retail_gas"),
            ("WAL-MART", "Walmart Supercenter", "retail_gas"),
            ("TARGET CORP", "Target", "retail_gas"),
            ("LOWE'S HOME", "Lowe's", "retail_gas"),
            ("HOME DEPOT", "Home Depot", "retail_gas"),
            ("COSTCO WHOLESALE", "Costco", "retail_gas"),
            ("INGLES MARKETS", "Ingles Markets", "retail_gas"),
        ]
        for r in conn.execute(
            f"""
            SELECT canonical_id::text AS cid, owner_name, situs_address, assessed_total::float8 AS assessed_total
            FROM {tbl}
            WHERE gov_level IS NULL
              AND COALESCE(assessed_total, 0) >= 10000000
              AND owner_name IS NOT NULL
              AND owner_name ~* '(WELLS FARGO|BANK OF AMERICA|TRUIST|DUKE ENERGY|NORTH HILLS TOWER|CARILLON|WAL-?MART|TARGET CORP|LOWE''S HOME|HOME DEPOT|COSTCO WHOLESALE|INGLES MARKETS)'
            """
        ).fetchall():
            own_u = (r["owner_name"] or "").upper()
            addr_u = (r["situs_address"] or "").upper()
            for pat, disp, ltype in _CORPORATE_LANDMARKS:
                if pat in own_u:
                    lbl = disp
                    if pat == "WELLS FARGO PROPERTIES" and "550 S TRYON" in addr_u:
                        lbl = "Wells Fargo Regional HQ"
                    elif pat == "WELLS FARGO PROPERTIES":
                        lbl = "Wells Fargo Tower"
                    _put(r["cid"], lbl, ltype, 99)
                    break

        # 1a. Curated NC Car Washes (priority 98 ONLY when standalone/dominant; 35 if outparcel on $12M+ / >5-tenant center)
        for r in conn.execute(
            f"""
            SELECT
                cw.canonical_id::text AS cid,
                COALESCE(NULLIF(btrim(cw.brand_name), ''), cw.name) AS lbl,
                COALESCE(p.assessed_total, 0)::float8 AS assessed_total,
                p.gov_level,
                COALESCE(p.land_use_desc, '') AS land_use_desc,
                (
                    SELECT COUNT(*)::int FROM enrichment.parcel_occupants o
                    WHERE o.canonical_id = cw.canonical_id
                      AND COALESCE(o.operating_status, 'open') <> 'permanently_closed'
                ) AS occ_cnt
            FROM enrichment.car_washes cw
            LEFT JOIN {tbl} p ON p.canonical_id = cw.canonical_id
            WHERE cw.state_fips = %s AND cw.canonical_id IS NOT NULL
            """,
            (st,),
        ).fetchall():
            is_dominant = (
                not r["gov_level"]
                and float(r["assessed_total"] or 0) < 12_000_000
                and int(r["occ_cnt"] or 0) <= 5
                and not re.search(r"air\s*right|multi[- ]?family|apart|apt\b", r["land_use_desc"] or "", re.I)
            )
            _put(r["cid"], r["lbl"], "car_wash", 98 if is_dominant else 35)

        # 1b. Curated NC Self-Storage (priority 97)
        for r in conn.execute(
            "SELECT canonical_id::text AS cid, COALESCE(NULLIF(btrim(name), ''), canonical_brand) AS lbl FROM enrichment.self_storage_facilities WHERE state_fips = %s AND canonical_id IS NOT NULL",
            (st,),
        ).fetchall():
            _put(r["cid"], r["lbl"], "self_storage", 97)

        # 1c. Official FDIC Bank Branches (95 when standalone bank; 86 inside multi-tenant shopping centers so grocery anchors win!)
        for r in conn.execute(
            f"""
            SELECT
                b.canonical_id::text AS cid,
                b.institution_name AS lbl,
                COALESCE(p.assessed_total, 0)::float8 AS assessed_total,
                (
                    SELECT COUNT(*)::int FROM enrichment.parcel_occupants o
                    WHERE o.canonical_id = b.canonical_id
                      AND COALESCE(o.operating_status, 'open') <> 'permanently_closed'
                      AND COALESCE(o.primary_category, '') NOT IN ('atm', 'money_transfer_service', 'kiosk', 'vending_machine')
                ) AS occ_cnt
            FROM enrichment.fdic_branches b
            LEFT JOIN {tbl} p ON p.canonical_id = b.canonical_id
            WHERE b.state_fips = %s AND b.canonical_id IS NOT NULL
            """,
            (st,),
        ).fetchall():
            is_standalone_bank = float(r["assessed_total"] or 0) < 8_000_000 and int(r["occ_cnt"] or 0) <= 4
            _put(r["cid"], r["lbl"], "bank", 95 if is_standalone_bank else 86)

        # 1d. Matched HUD LIHTC Multifamily Complexes (priority 90)
        for r in conn.execute(
            "SELECT canonical_id::text AS cid, project_name AS lbl FROM enrichment.hud_lihtc_projects WHERE state_fips = %s AND canonical_id IS NOT NULL",
            (st,),
        ).fetchall():
            _put(r["cid"], r["lbl"], "multifamily", 90)

        # 1e. Matched Overture/OSM Parcel Occupants (600k+ POIs across 249k+ parcels!)
        seen_names_by_parcel: dict[str, set[str]] = {}
        for r in conn.execute(
            """
            SELECT canonical_id::text AS cid, brand_name, name, primary_category
            FROM enrichment.parcel_occupants
            WHERE state_fips = %s AND canonical_id IS NOT NULL
              AND COALESCE(operating_status, 'open') <> 'permanently_closed'
            """,
            (st,),
        ).fetchall():
            ltype, prio = classify_poi_label_type(r["primary_category"], r["name"], r["brand_name"])
            if prio <= 10:
                continue  # skip pure ATM/kiosk/Redbox/Western Union/Blue Rhino noise
            lbl = (r["brand_name"] or "").strip() or (r["name"] or "").strip()
            if lbl:
                nm_key = re.sub(r"[^a-z0-9]+", "", lbl.lower())[:24]
                if nm_key:
                    seen_names_by_parcel.setdefault(r["cid"], set()).add(nm_key)
            _put(r["cid"], lbl, ltype, prio)
        for cid, nset in seen_names_by_parcel.items():
            real_tenant_counts[cid] = len(nset)

        # 1f. Classified Government / School / University / Authority Parcels (priority 55 — fills gov/school parcels that didn't have a more specific building POI!)
        for r in conn.execute(
            f"""
            SELECT canonical_id::text AS cid, gov_level, gov_agency_type, owner_name
            FROM {tbl}
            WHERE gov_level IS NOT NULL
            """
        ).fetchall():
            gl = r["gov_level"]
            ag = r["gov_agency_type"] or ""
            own = (r["owner_name"] or "").strip()
            if gl == "school_district" or ag == "state_university_college":
                ltype = "school_edu"
                lbl = own
            elif ag == "state_dot_highway":
                ltype = "gov_building"
                lbl = "NCDOT"
            elif ag == "federal_land_forest_park":
                ltype = "park_rec"
                lbl = "US Forest Service" if "FOREST" in own.upper() else own
            elif ag == "state_parks_wildlife_forest":
                ltype = "park_rec"
                lbl = own
            else:
                ltype = "gov_building"
                lbl = own
            _put(r["cid"], lbl, ltype, 55)

    # Append crisp ` (+N)` multi-tenant suffix on shopping centers & multi-business commercial parcels
    for cid, (lbl, ltype, prio) in list(best_labels.items()):
        rcnt = real_tenant_counts.get(cid, 0)
        if rcnt >= 4:
            best_labels[cid] = (format_anchor_label_with_count(lbl, rcnt, ltype), ltype, prio)

    log.info("Resolved %d distinct labeled NC parcels in %.1fs; applying to %s...", len(best_labels), time.time() - t0, tbl)

    # Apply labels via TEMP table JOIN (fast PK/canonical_id lookup!)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("SET LOCAL work_mem = '512MB'")
        conn.execute("CREATE TEMP TABLE tmp_parcel_labels (canonical_id uuid PRIMARY KEY, map_label text NOT NULL, map_label_type text NOT NULL) ON COMMIT DROP")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO tmp_parcel_labels (canonical_id, map_label, map_label_type) VALUES (%s::uuid, %s, %s) ON CONFLICT DO NOTHING",
                [(cid, v[0], v[1]) for cid, v in best_labels.items()],
            )
        conn.execute("ANALYZE tmp_parcel_labels")
        labels_applied = conn.execute(
            f"""
            UPDATE {tbl} AS p
            SET map_label = t.map_label,
                map_label_type = t.map_label_type
            FROM tmp_parcel_labels AS t
            WHERE p.canonical_id = t.canonical_id
              AND (p.map_label IS DISTINCT FROM t.map_label OR p.map_label_type IS DISTINCT FROM t.map_label_type)
            """
        ).rowcount
        # Clear any stale car_wash map labels that were purged from tmp_parcel_labels
        conn.execute(
            f"""
            UPDATE {tbl} AS p
            SET map_label = NULL,
                map_label_type = NULL
            WHERE p.map_label_type = 'car_wash'
              AND NOT EXISTS (SELECT 1 FROM tmp_parcel_labels AS t WHERE t.canonical_id = p.canonical_id)
            """
        )
        conn.commit()

    # -----------------------------------------------------------------------
    # STEP 2: Populate unified 9-category `use_category` across all 100 NC counties
    # -----------------------------------------------------------------------
    use_updated = 0
    if not labels_only:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            counties = [
                r["county_fips"]
                for r in conn.execute(f"SELECT DISTINCT county_fips FROM {tbl} ORDER BY county_fips").fetchall()
            ]

        for idx, cf in enumerate(counties, 1):
            with db.connection() as conn:
                conn.execute("SET LOCAL statement_timeout = 0")
                conn.execute("SET LOCAL work_mem = '256MB'")
                n = conn.execute(
                    f"""
                    UPDATE {tbl}
                    SET use_category = CASE
                        -- 1. Schools, Universities, Hospitals, Churches, Parks & Civic
                        WHEN gov_level = 'school_district'
                          OR gov_agency_type IN ('state_university_college', 'fire_emergency_conservation')
                          OR map_label_type IN ('school_edu', 'medical', 'worship', 'park_rec')
                          OR COALESCE(land_use_desc, property_class, '') ~* '(SCHOOL|COLLEGE|UNIV|CHURCH|RELIG|WORSHIP|HOSP|CEMET|CHARIT|INSTITUTION|PARKS?\\b|RECREATION|LIBRARY|CIVIC|FRATERNAL|BENEVOLENT|EXEMPT.*EDUC|EXEMPT.*RELIG)'
                        THEN 'school_civic'

                        -- 2. Government (Federal, State, County, Municipal, Special Districts, Tribal)
                        WHEN gov_level IS NOT NULL
                          OR owner_type = 'gov'
                          OR map_label_type = 'gov_building'
                          OR COALESCE(land_use_desc, property_class, '') ~* '(GOVERNMENT|MUNICIPAL|FEDERAL|STATE OWNED|COUNTY OWNED|PUBLIC LAND|MILITARY|PUBLIC UTIL|POST OFFICE)'
                        THEN 'government'

                        -- 3. Industrial, Warehouse, Manufacturing, Self-Storage & Auto Repair
                        WHEN map_label_type IN ('self_storage', 'industrial_auto')
                          OR COALESCE(land_use_desc, property_class, '') ~* '(INDUST|WAREHOUSE|MANUF|FACTORY|DISTRIB|MINI.?STORAGE|SELF.?STORAGE|STORAGE|UTILITY|RAIL|QUARRY|MINING|SALVAGE|WHOLESALE|TRUCK|LUMBER|TEXTILE|PLANT)'
                          OR COALESCE(zoning_code, '') ~* '^(I[- ]?[0-9]|IND|M[- ]?[0-9]|HI|LI|IL|IH|IG|ML|MH|BP|GM|LM)'
                        THEN 'industrial'

                        -- 4. Commercial, Retail, QSR, Car Wash, Office, Hotel & Bank
                        WHEN map_label_type IN ('qsr_food', 'car_wash', 'retail_gas', 'bank', 'office_service')
                          OR COALESCE(land_use_desc, property_class, '') ~* '(COMM|RETAIL|OFFICE|STORE|SHOP|RESTAURANT|HOTEL|MOTEL|BANK|CAR ?WASH|GAS|SERVICE STA|AUTO|MERCANTILE|BUSINESS|MIXED.?USE|MALL|PLAZA|THEATER|CLINIC|GARAGE|BARBER|SALON|FUNERAL|GOLF|MARINA|RESORT|PARKING)'
                          OR COALESCE(zoning_code, '') ~* '^(C[- ]?[0-9]|B[- ]?[0-9]|CG|CC|CB|CN|CR|CS|CM|O[- ]?[0-9]|OI|O&I|OD|MU|MX|MUDD|TOD|UMUD|CBD|NB|GB|HB|HC|LC|NC|SC|TC|RC|GC|DX|CX|NX|OX|PD-?C|MXD|B-?G|B-?N)'
                        THEN 'commercial'

                        -- 5. Multifamily (Apartments, Duplex/Triplex/Quad, MHP, LIHTC)
                        WHEN map_label_type = 'multifamily'
                          OR COALESCE(land_use_desc, property_class, '') ~* '(MULTI|APARTMENT|APT\\b|DUPLEX|TRIPLEX|QUAD|FOURPLEX|2.?4.?FAM|2-?FAMILY|3-?FAMILY|4-?FAMILY|MOBILE HOME PARK|MHP\\b|TRAILER PARK|GROUP HOME|ASSISTED LIVING|NURSING)'
                          OR COALESCE(zoning_code, '') ~* '^(MF|RM|R-?MF|UR|MR|APT|R-?M)'
                        THEN 'multifamily'

                        -- 6. Agricultural, Farm, Timber & Present-Use-Value (PUV)
                        WHEN COALESCE(land_use_desc, property_class, '') ~* '(AGRI|FARM|TIMBER|FOREST|PASTURE|CROP|HORTIC|ORCHARD|POULTRY|LIVESTOCK|PUV|PRESENT.?USE|WOODLAND|RURAL|ACREAGE|CROPLAND|SILVICULT)'
                          OR COALESCE(zoning_code, '') ~* '^(AG|A-?[0-9]|AR|RA|FA)'
                          OR (COALESCE(improvement_value, 0) <= 5000 AND COALESCE(lot_acres, 0) >= 15)
                        THEN 'agricultural'

                        -- 7. Vacant Land, Undeveloped Lots & HOA Common Areas
                        WHEN COALESCE(land_use_desc, property_class, '') ~* '(VACANT|UNIMPROVED|UNDEVELOPED|OPEN SPACE|COMMON AREA|HOA\\b|LOT ONLY|LAND ONLY|WASTE|SWAMP|WATER|MARSH|SUBMERGED|RESID.*VAC|VAC.*LOT|NON.?BUILD|BUFFER)'
                          OR owner_type = 'hoa'
                          OR (COALESCE(improvement_value, 0) <= 2500 AND COALESCE(building_sqft, 0) <= 0)
                        THEN 'vacant'

                        -- 8. Residential (SFR, Townhome, Condo, Mobile Home)
                        WHEN COALESCE(land_use_desc, property_class, '') ~* '(RES|SINGLE|SFR|SFD|DWELLING|HOME|HOUSE|TOWNHOUSE|TOWNHOME|CONDO|MOBILE|MANUF|MODULAR|1.?FAMILY|CABIN|COTTAGE|ESTATE|IMPROVED|^R$|^R[0-9]|^1\\.)'
                          OR COALESCE(zoning_code, '') ~* '^(R[- ]?[0-9]|RS|RD|RL|RN|RE|RR|RES|N1|N2|SFR|SF|TR|GR|HR)'
                          OR COALESCE(improvement_value, 0) > 2500
                        THEN 'residential'

                        ELSE 'other'
                    END
                    WHERE county_fips = %s
                    """,
                    (cf,),
                ).rowcount
                conn.commit()
                use_updated += n
            if idx % 20 == 0 or idx == len(counties):
                log.info("[%d/%d] Classified use_category across %d NC parcels (%.1fs)", idx, len(counties), use_updated, time.time() - t0)

    # Gather final summary breakdown
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        use_dist = [
            dict(r)
            for r in conn.execute(
                f"SELECT use_category, count(*)::int AS parcels FROM {tbl} GROUP BY 1 ORDER BY 2 DESC"
            ).fetchall()
        ]
        lbl_dist = [
            dict(r)
            for r in conn.execute(
                f"SELECT map_label_type, count(*)::int AS parcels FROM {tbl} WHERE map_label IS NOT NULL GROUP BY 1 ORDER BY 2 DESC"
            ).fetchall()
        ]

    return {
        "state_fips": st,
        "labels_resolved": len(best_labels),
        "labels_applied": labels_applied,
        "parcels_use_classified": use_updated,
        "by_use_category": use_dist,
        "by_label_type": lbl_dist,
        "elapsed_sec": round(time.time() - t0, 1),
    }
