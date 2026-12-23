"""Granular Government Ownership Classifier across NC (and SE) Parcels ($0).

Classifies every public/government-owned parcel into:
  - gov_level: federal | state | county | municipal | school_district | special_district | tribal
  - gov_agency_type: granular agency category (e.g. federal_land_forest_park, federal_military_dod,
    federal_housing_va, state_dot_highway, state_university_college, state_parks_wildlife_forest,
    county_government, city_town_village, public_school_board, airport_transit_port,
    water_sewer_sanitary, housing_authority, fire_emergency_conservation, tribal_government)

Strict anti-false-positive exclusions prevent private companies (REAL ESTATE OF NC INC,
US BANK, FIRST FEDERAL, STATE FARM, STATE EMPLOYEES CREDIT UNION, CHARLOTTE COUNTRY DAY SCHOOL,
private LLCs/Corps/Trusts) from ever being misclassified as government owned.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from pzil.db import Database

log = logging.getLogger("pzil.analysis.gov_ownership")

# Official 100 North Carolina county names (uppercase) for high-precision county government matching
NC_COUNTY_NAMES = frozenset({
    "ALAMANCE", "ALEXANDER", "ALLEGHANY", "ANSON", "ASHE", "AVERY", "BEAUFORT", "BERTIE",
    "BLADEN", "BRUNSWICK", "BUNCOMBE", "BURKE", "CABARRUS", "CALDWELL", "CAMDEN", "CARTERET",
    "CASWELL", "CATAWBA", "CHATHAM", "CHEROKEE", "CHOWAN", "CLAY", "CLEVELAND", "COLUMBUS",
    "CRAVEN", "CUMBERLAND", "CURRITUCK", "DARE", "DAVIDSON", "DAVIE", "DUPLIN", "DURHAM",
    "EDGECOMBE", "FORSYTH", "FRANKLIN", "GASTON", "GATES", "GRAHAM", "GRANVILLE", "GREENE",
    "GUILFORD", "HALIFAX", "HARNETT", "HAYWOOD", "HENDERSON", "HERTFORD", "HOKE", "HYDE",
    "IREDELL", "JACKSON", "JOHNSTON", "JONES", "LEE", "LENOIR", "LINCOLN", "MACON", "MADISON",
    "MARTIN", "MCDOWELL", "MECKLENBURG", "MITCHELL", "MONTGOMERY", "MOORE", "NASH",
    "NEW HANOVER", "NORTHAMPTON", "ONSLOW", "ORANGE", "PAMLICO", "PASQUOTANK", "PENDER",
    "PERQUIMANS", "PERSON", "PITT", "POLK", "RANDOLPH", "RICHMOND", "ROBESON", "ROCKINGHAM",
    "ROWAN", "RUTHERFORD", "SAMPSON", "SCOTLAND", "STANLY", "STOKES", "SURRY", "SWAIN",
    "TRANSYLVANIA", "TYRRELL", "UNION", "VANCE", "WAKE", "WARREN", "WASHINGTON", "WATAUGA",
    "WAYNE", "WILKES", "WILSON", "YADKIN", "YANCEY",
})

# Definite private/commercial entity markers — unless overridden by explicit public entity patterns
_PRIVATE_EXCLUDE_RE = re.compile(
    r"\b("
    r"LLC|L L C|PLLC|LP|L P|LLP|LTD|LIMITED|INC|INCORPORATED|CORP|CORPORATION|CO\.?|"
    r"BANK|BANCORP|CREDIT UNION|MORTGAGE|LENDING|FINANCIAL|INSURANCE|FARM BUREAU|"
    r"STATE FARM|FIRST FEDERAL|FEDERAL EXPRESS|FEDEX|US BANK|U S BANK|USAA|USA STORAGE|"
    r"REAL ESTATE|REALTY|PROPERTIES|PROPERTY|INVESTMENTS|HOLDINGS|VENTURES|CAPITAL|"
    r"PARTNERS|PARTNERSHIP|ENTERPRISES|DEVELOPMENT|DEVELOPERS|BUILDERS|CONSTRUCTION|"
    r"CHURCH|BAPTIST|METHODIST|PRESBYTERIAN|CATHOLIC|LUTHERAN|EPISCOPAL|MINISTRIES|"
    r"COUNTRY DAY|ACADEMY|MONTESSORI|CHRISTIAN SCHOOL|DAYCARE|PRESCHOOL|"
    r"HOMEOWNERS|HOME OWNERS|PROPERTY OWNERS|POA\b|HOA\b|CONDOMINIUM|CONDO ASSOC|"
    r"COUNTRY CLUB|GOLF CLUB|YACHT CLUB|MASONIC|LIONS CLUB|ROTARY|ELKS|VFW|AMERICAN LEGION|"
    r"RAILWAY|RAILROAD|NORFOLK SOUTHERN|CSX|DUKE ENERGY|DUKE POWER|DOMINION|PIEDMONT NATURAL GAS|"
    r"AT&T|VERIZON|BELLSOUTH|CHARTER COMM|SPECTRUM"
    r")\b",
    re.IGNORECASE,
)

# Explicit public authorities/entities that sometimes contain words like "CORP" or "TRUSTEES" or "HOUSING"
_EXPLICIT_PUBLIC_OVERRIDE_RE = re.compile(
    r"\b("
    r"UNITED STATES OF AMERICA|U S OF AMERICA|UNITED STATES POSTAL|US POSTAL SERVICE|"
    r"SECRETARY OF HOUSING|SECRETARY OF VETERANS|DEPT OF VETERANS AFFAIRS|"
    r"TENNESSEE VALLEY AUTH|ARMY CORPS OF ENG|NATIONAL PARK SERVICE|US FOREST SERVICE|UNITED STATES FOREST SERVICE|"
    r"STATE OF NORTH CAROLINA|NORTH CAROLINA STATE OF|N C DEPT OF TRANSP|NC DEPT OF TRANSP|NCDOT|"
    r"NORTH CAROLINA DEPT OF TRANSP|DEPT OF TRANSPORTATION|"
    r"HOUSING AUTHORITY OF|INLIVIAN|CHARLOTTE HOUSING AUTH|RALEIGH HOUSING AUTH|DURHAM HOUSING AUTH|"
    r"GREENSBORO HOUSING AUTH|WINSTON SALEM HOUSING|FAYETTEVILLE METROPOLITAN HOUSING|"
    r"REDEVELOPMENT COMMISSION OF|AIRPORT AUTHORITY|WATER AND SEWER AUTHORITY|WATER & SEWER AUTH|"
    r"REGIONAL WATER AUTH|SANITARY DISTRICT|METROPOLITAN SEWERAGE|TRANSIT AUTHORITY|"
    r"BOARD OF EDUCATION|BOARD OF ED\b|PUBLIC SCHOOLS|GRADED SCHOOL|SCHOOL SYSTEM|SCHOOL DISTRICT|"
    r"UNIVERSITY OF NORTH CAROLINA|UNIVERSITY OF N C|UNC |NC STATE UNIV|NORTH CAROLINA STATE UNIV|"
    r"EAST CAROLINA UNIV|APPALACHIAN STATE|WESTERN CAROLINA UNIV|NORTH CAROLINA A ?&? ?T|"
    r"NORTH CAROLINA CENTRAL UNIV|WINSTON SALEM STATE UNIV|FAYETTEVILLE STATE UNIV|"
    r"ELIZABETH CITY STATE UNIV|COMMUNITY COLLEGE|TECHNICAL COLLEGE|"
    r"EASTERN BAND OF CHEROKEE|CHEROKEE INDIANS"
    r")",
    re.IGNORECASE,
)

# --- 1. TRIBAL ---
_TRIBAL_RE = re.compile(
    r"\b(EASTERN BAND OF CHEROKEE|CHEROKEE INDIANS|TRIBAL COUNCIL|LUMBEE TRIBE|CATAWBA INDIAN|COHARIE TRIBE|HALIWA SAPONI|SAPONY TRIBE|WACCAMAW SIOUAN|MEHERRIN INDIAN)\b",
    re.IGNORECASE,
)

# --- 2. FEDERAL ---
_FED_MILITARY_RE = re.compile(
    r"\b(DEPT OF DEFENSE|DEPARTMENT OF DEFENSE|US ARMY|U S ARMY|ARMY CORPS|CORPS OF ENGINEERS|US NAVY|U S NAVY|UNITED STATES NAVY|MARINE CORPS|US AIR FORCE|U S AIR FORCE|COAST GUARD|FORT BRAGG|FORT LIBERTY|CAMP LEJEUNE|CHERRY POINT|SEYMOUR JOHNSON|NATIONAL GUARD BUREAU)\b",
    re.IGNORECASE,
)
_FED_LAND_RE = re.compile(
    r"\b(FOREST SERVICE|USFS|NATIONAL PARK|BLUE RIDGE PARKWAY|FISH AND WILDLIFE|FISH & WILDLIFE|USFWS|BUREAU OF LAND|NATIONAL FOREST|GREAT SMOKY MOUNTAINS|CAPE HATTERAS|CAPE LOOKOUT|WRIGHT BROTHERS|GUILFORD COURTHOUSE)\b",
    re.IGNORECASE,
)
_FED_HOUSING_VA_RE = re.compile(
    r"\b(SECRETARY OF VETERANS|VETERANS AFFAIRS|VETERANS ADMIN\w*|DEPT OF VETERANS|SECRETARY OF HOUSING|HOUSING AND URBAN DEV\w*|HOUSING & URBAN DEV\w*|HUD\b|FEDERAL HOUSING ADMIN\w*|FARMERS HOME ADMIN\w*|RURAL HOUSING SERVICE|SMALL BUSINESS ADMIN\w*|FDIC\b|FEDERAL DEPOSIT INS\w*)",
    re.IGNORECASE,
)
_FED_GENERAL_RE = re.compile(
    r"\b(UNITED STATES OF AMERICA|UNITED STATES GOV\w*|U S A\b|U S OF AMERICA|USA\b|US GOVERNMENT|U S GOVERNMENT|UNITED STATES POSTAL|US POSTAL|U S POSTAL|USPS\b|GENERAL SERVICES ADMIN\w*|TENNESSEE VALLEY AUTH\w*|TVA\b|FEDERAL AVIATION|FAA\b|INTERNAL REVENUE|FEDERAL BUREAU|SOCIAL SECURITY ADMIN\w*|ENVIRONMENTAL PROTECTION AGENCY)",
    re.IGNORECASE,
)

# --- 3. STATE ---
_STATE_DOT_RE = re.compile(
    r"\b(NCDOT|N C D O T|NC DOT|N C DOT|DEPT OF TRANSP\w*|DEPARTMENT OF TRANSP\w*|BOARD OF TRANSP\w*|STATE HIGHWAY COMM\w*|HIGHWAY COMMISSION)\b",
    re.IGNORECASE,
)
_STATE_UNIV_RE = re.compile(
    r"\b(UNIVERSITY OF NORTH CAROLINA|UNIVERSITY OF N C|UNC CHAPEL HILL|UNC CHARLOTTE|UNC GREENSBORO|UNC WILMINGTON|UNC ASHEVILLE|UNC PEMBROKE|UNC SCHOOL OF THE ARTS|NC STATE UNIV\w*|N C STATE UNIV\w*|NORTH CAROLINA STATE UNIV\w*|EAST CAROLINA UNIV\w*|APPALACHIAN STATE|WESTERN CAROLINA UNIV\w*|NORTH CAROLINA A ?&? ?T|NC A ?&? ?T|NORTH CAROLINA CENTRAL UNIV\w*|WINSTON SALEM STATE UNIV\w*|FAYETTEVILLE STATE UNIV\w*|ELIZABETH CITY STATE UNIV\w*|COMMUNITY COLLEGE|TECHNICAL COMMUNITY COLLEGE|TRUSTEES OF .* COMMUNITY COLLEGE)\b",
    re.IGNORECASE,
)
_STATE_PARKS_RE = re.compile(
    r"\b(NC WILDLIFE|N C WILDLIFE|WILDLIFE RESOURCES COMM\w*|NC STATE PARKS|DIVISION OF PARKS|NC FOREST SERVICE|DEPT OF AGRICULTURE|DEPARTMENT OF AGRICULTURE|NC ZOOLOGICAL|NC AQUARIUM|CLEAN WATER MANAGEMENT|LAND AND WATER FUND)",
    re.IGNORECASE,
)
_STATE_GENERAL_RE = re.compile(
    r"\b(STATE OF NORTH CAROLINA|NORTH CAROLINA STATE OF|NORTH CAROLINA STATE\b|STATE OF N C\b|STATE OF NC\b|N C STATE OF|NC STATE OF|NC DEPT OF|N C DEPT OF|NORTH CAROLINA DEPT OF|NC DEPARTMENT OF|NORTH CAROLINA DEPARTMENT OF|NC STATE PORTS|STATE PORTS AUTHORITY|NC RAIL|NORTH CAROLINA RAILROAD|NC TURNPIKE|NC HOUSING FINANCE|NC NATIONAL GUARD|STATE PROPERTY OFFICE)\b",
    re.IGNORECASE,
)

# --- 4. PUBLIC SCHOOL DISTRICTS / BOARDS OF EDUCATION ---
_SCHOOL_BOARD_RE = re.compile(
    r"\b(BOARD OF EDUCATION|BOARD OF ED\b|BD OF EDUCATION|BD OF ED\b|PUBLIC SCHOOLS|COUNTY SCHOOLS|CITY SCHOOLS|SCHOOL SYSTEM|SCHOOL SYS\b|SCHOOL DISTRICT|SCHOOL DIST\b|BOARD OF GRADED SCHOOL|GRADED SCHOOL TRUSTEES|CHARLOTTE MECKLENBURG SCHOOLS|WAKE COUNTY SCHOOLS|GUILFORD COUNTY SCHOOLS|CUMBERLAND COUNTY SCHOOLS|FORSYTH COUNTY SCHOOLS|DURHAM PUBLIC SCHOOLS|NEW HANOVER COUNTY SCHOOLS)\b",
    re.IGNORECASE,
)

# --- 5. SPECIAL DISTRICTS & PUBLIC AUTHORITIES ---
_AUTH_AIRPORT_TRANSIT_RE = re.compile(
    r"\b(AIRPORT AUTH\w*|AIRPORT COMM\w*|RDU AIRPORT|PIEDMONT TRIAD AIRPORT|TRANSIT AUTH\w*|GO TRIANGLE|RESEARCH TRIANGLE REGIONAL PUBLIC TRANS\w*|CHARLOTTE AREA TRANSIT|PORT AUTH\w*|FERRY AUTH\w*|TURNPIKE AUTH\w*|CONVENTION CENTER AUTH\w*|CIVIC CENTER AUTH\w*|SPORTS AUTH\w*|TOURISM DEVELOPMENT AUTH\w*)",
    re.IGNORECASE,
)
_AUTH_WATER_SEWER_RE = re.compile(
    r"\b(WATER AND SEWER AUTH\w*|WATER & SEWER AUTH\w*|WATER SEWER AUTH\w*|WATER AUTH\w*|REGIONAL WATER AUTH\w*|SEWER AUTH\w*|SEWERAGE DIST\w*|METROPOLITAN SEWER\w*|SANITARY DIST\w*|WATER AND SEWER DIST\w*|WATER & SEWER DIST\w*|WATER DIST\w*|UTILITY AUTH\w*|PUBLIC WORKS COMM\w*|FAYETTEVILLE PWC|GREENVILLE UTILITIES|ELECTRI?CITIES|MUNICIPAL POWER AGENCY)",
    re.IGNORECASE,
)
_AUTH_HOUSING_RE = re.compile(
    r"\b(HOUSING AUTH\w*|INLIVIAN|REDEVELOPMENT COMM\w*|REDEVELOPMENT AUTH\w*|URBAN REDEVELOPMENT|PUBLIC HOUSING)",
    re.IGNORECASE,
)
_AUTH_FIRE_HOSP_RE = re.compile(
    r"\b(FIRE DIST\w*|FIRE PROTECTION DIST\w*|RURAL FIRE DEPT|VOLUNTEER FIRE DEPT|VOL FIRE DEPT|RESCUE SQUAD|SOIL AND WATER|SOIL & WATER|CONSERVATION DIST\w*|DRAINAGE DIST\w*|WATERSHED IMPROVEMENT|HOSPITAL AUTH\w*|HEALTH AUTH\w*|MENTAL HEALTH AUTH\w*|LIBRARY BOARD|PUBLIC LIBRARY|ALCOHOLIC BEVERAGE CONTROL|ABC BOARD)",
    re.IGNORECASE,
)

# --- 6. MUNICIPAL (CITY / TOWN / VILLAGE) ---
_MUNICIPAL_RE = re.compile(
    r"(^(CITY|TOWN|VILLAGE) OF |\b(CITY|TOWN|VILLAGE) OF [A-Z]| (CITY|TOWN|VILLAGE) OF$|\bMUNICIPALITY OF |\bBOROUGH OF |\bTOWNSHIP OF )",
    re.IGNORECASE,
)

# --- 7. COUNTY GOVERNMENT ---
_COUNTY_PREFIX_RE = re.compile(
    r"(^COUNTY OF |\bCOUNTY OF [A-Z]| COUNTY OF$|\bBOARD OF COUNTY COMM|\bCOUNTY BOARD OF COMM|\bCOUNTY COMMISSIONERS\b|\bCOUNTY GOVERNMENT\b)",
    re.IGNORECASE,
)
_COUNTY_SUFFIX_RE = re.compile(
    r"^([A-Z]+(?: [A-Z]+)?) COUNTY(?: GOVERNMENT| NC| NORTH CAROLINA| PARKS| LIBRARIES| SHERIFF| HEALTH| WATER| SEWER| LANDFILL| SOLID WASTE| BOARD)?$",
    re.IGNORECASE,
)


def classify_gov_owner(owner_name: str | None) -> tuple[str | None, str | None]:
    """Deterministically classifies an owner name into (gov_level, gov_agency_type) or (None, None)."""
    if not owner_name:
        return (None, None)
    norm = re.sub(r"[^A-Z0-9& ]+", " ", owner_name.upper())
    norm = re.sub(r"\s+", " ", norm).strip()
    if len(norm) < 3:
        return (None, None)

    is_explicit_override = bool(_EXPLICIT_PUBLIC_OVERRIDE_RE.search(norm))
    if not is_explicit_override and _PRIVATE_EXCLUDE_RE.search(norm):
        return (None, None)

    # 1. Tribal
    if _TRIBAL_RE.search(norm):
        return ("tribal", "tribal_government")

    # 2. Federal
    if _FED_MILITARY_RE.search(norm):
        return ("federal", "federal_military_dod")
    if _FED_LAND_RE.search(norm):
        return ("federal", "federal_land_forest_park")
    if _FED_HOUSING_VA_RE.search(norm):
        return ("federal", "federal_housing_va")
    if _FED_GENERAL_RE.search(norm):
        # Guard against "USA" inside personal/random names unless clearly federal
        if norm == "USA" or "UNITED STATES" in norm or "U S OF AMERICA" in norm or "POSTAL" in norm or "TENNESSEE VALLEY" in norm or "GENERAL SERVICES" in norm or "GOVERNMENT" in norm or "U S A" in norm or "FAA" in norm or "TVA" in norm or "USPS" in norm or "INTERNAL REVENUE" in norm:
            return ("federal", "federal_postal_gsa_other")

    # 3. Public School Boards (check before generic County/Municipal since "WAKE COUNTY BOARD OF EDUCATION" has "COUNTY"!)
    if _SCHOOL_BOARD_RE.search(norm):
        return ("school_district", "public_school_board")

    # 4. State (NCDOT, UNC/Community Colleges, Parks/Wildlife, General State of NC)
    if _STATE_DOT_RE.search(norm):
        return ("state", "state_dot_highway")
    if _STATE_UNIV_RE.search(norm):
        return ("state", "state_university_college")
    if _STATE_PARKS_RE.search(norm):
        return ("state", "state_parks_wildlife_forest")
    if _STATE_GENERAL_RE.search(norm):
        return ("state", "state_general_agency")

    # 5. Special Districts & Public Authorities (check before County/City since "NEW HANOVER COUNTY AIRPORT AUTHORITY" has "COUNTY"!)
    if _AUTH_AIRPORT_TRANSIT_RE.search(norm):
        return ("special_district", "airport_transit_port")
    if _AUTH_WATER_SEWER_RE.search(norm):
        return ("special_district", "water_sewer_sanitary")
    if _AUTH_HOUSING_RE.search(norm):
        return ("special_district", "housing_authority")
    if _AUTH_FIRE_HOSP_RE.search(norm):
        return ("special_district", "fire_emergency_conservation")

    # 6. Municipal (City of / Town of / Village of)
    if _MUNICIPAL_RE.search(norm):
        return ("municipal", "city_town_village")

    # 7. County Government (explicit "COUNTY OF X", "BOARD OF COMMISSIONERS", or exact "<NC_COUNTY> COUNTY")
    if _COUNTY_PREFIX_RE.search(norm):
        return ("county", "county_government")
    m_co = _COUNTY_SUFFIX_RE.match(norm)
    if m_co and m_co.group(1) in NC_COUNTY_NAMES:
        return ("county", "county_government")

    return (None, None)


def classify_nc_gov_parcels(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Classifies all government-owned parcels in core.parcels_<state_fips> cleanly in <30s."""
    t0 = time.time()
    st = state_fips.strip().zfill(2)
    tbl = f"core.parcels_{st}"

    # 1. Fetch all distinct candidate owner_name_norm values (already-gov OR matching broad public keywords)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        rows = conn.execute(
            f"""
            SELECT DISTINCT owner_name_norm
            FROM {tbl}
            WHERE owner_name_norm IS NOT NULL
              AND (
                  owner_type = 'gov'
                  OR owner_name_norm ~ '(UNITED STATES|U S A|U S OF|USA|USFS|USPS|FOREST SERVICE|NATIONAL PARK|PARKWAY|CORPS OF ENG|ARMY|NAVY|MARINE|AIR FORCE|COAST GUARD|POSTAL|VETERANS|HOUSING|HUD|TVA|TENNESSEE VALLEY|STATE OF|NORTH CAROLINA|N C |NC |NCDOT|TRANSP|UNIVERSITY|UNC |COLLEGE|WILDLIFE|PARKS|BOARD OF ED|SCHOOL|CITY OF|TOWN OF|VILLAGE OF|COUNTY|COMMISS|AIRPORT|TRANSIT|PORT AUTH|WATER|SEWER|SANITARY|UTILITIES|PUBLIC WORKS|INLIVIAN|REDEVELOPMENT|FIRE DEPT|FIRE DIST|RESCUE|CONSERVATION|LIBRARY|HOSPITAL AUTH|ABC BOARD|CHEROKEE|TRIBE|BOROUGH|TOWNSHIP|MUNICIPAL)'
              )
            """
        ).fetchall()

    classified: list[tuple[str, str, str]] = []
    for r in rows:
        onorm = r["owner_name_norm"]
        lvl, agency = classify_gov_owner(onorm)
        if lvl and agency:
            classified.append((onorm, lvl, agency))

    log.info("Evaluated %d candidate distinct owners -> %d confirmed government owner strings (%.1fs)", len(rows), len(classified), time.time() - t0)

    # 2. Bulk-apply via TEMP table JOIN (uses idx_parcels_37_owner_norm_btree — blazingly fast!)
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        conn.execute("SET LOCAL work_mem = '512MB'")
        conn.execute("CREATE TEMP TABLE tmp_gov_map (owner_name_norm text PRIMARY KEY, gov_level text NOT NULL, gov_agency_type text NOT NULL) ON COMMIT DROP")
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO tmp_gov_map (owner_name_norm, gov_level, gov_agency_type) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                classified,
            )
        conn.execute("ANALYZE tmp_gov_map")

        # Clear any stale gov_level on parcels whose owner is NOT in tmp_gov_map
        cleared = conn.execute(
            f"""
            UPDATE {tbl} AS p
            SET gov_level = NULL, gov_agency_type = NULL
            WHERE p.gov_level IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM tmp_gov_map m WHERE m.owner_name_norm = p.owner_name_norm)
            """
        ).rowcount

        # Update all confirmed government parcels (also promotes misclassified individual/unknown -> owner_type='gov'!)
        updated = conn.execute(
            f"""
            UPDATE {tbl} AS p
            SET
                gov_level = m.gov_level,
                gov_agency_type = m.gov_agency_type,
                owner_type = 'gov'
            FROM tmp_gov_map AS m
            WHERE p.owner_name_norm = m.owner_name_norm
              AND (
                  p.gov_level IS DISTINCT FROM m.gov_level
                  OR p.gov_agency_type IS DISTINCT FROM m.gov_agency_type
                  OR p.owner_type <> 'gov'
              )
            """
        ).rowcount

        # Refresh enrichment.gov_ownership_summary (county-level + statewide '000')
        conn.execute("DELETE FROM enrichment.gov_ownership_summary WHERE state_fips = %s", (st,))
        conn.execute(
            f"""
            INSERT INTO enrichment.gov_ownership_summary (
                state_fips, county_fips, gov_level, gov_agency_type,
                parcel_count, total_acres, total_assessed, updated_at
            )
            SELECT
                %s, county_fips, gov_level, gov_agency_type,
                COUNT(*)::int,
                ROUND(SUM(COALESCE(lot_acres, 0))::numeric, 2),
                ROUND(SUM(COALESCE(assessed_total, 0))::numeric, 2),
                now()
            FROM {tbl}
            WHERE gov_level IS NOT NULL
            GROUP BY county_fips, gov_level, gov_agency_type
            """,
            (st,),
        )
        conn.execute(
            """
            INSERT INTO enrichment.gov_ownership_summary (
                state_fips, county_fips, gov_level, gov_agency_type,
                parcel_count, total_acres, total_assessed, updated_at
            )
            SELECT
                state_fips, '000', gov_level, gov_agency_type,
                SUM(parcel_count)::int,
                SUM(total_acres),
                SUM(total_assessed),
                now()
            FROM enrichment.gov_ownership_summary
            WHERE state_fips = %s AND county_fips <> '000'
            GROUP BY state_fips, gov_level, gov_agency_type
            """,
            (st,),
        )
        conn.commit()

        summary_rows = conn.execute(
            """
            SELECT gov_level, SUM(parcel_count)::int AS parcels,
                   ROUND(SUM(total_acres)::numeric, 1)::float8 AS acres,
                   ROUND(SUM(total_assessed)::numeric, 0)::float8 AS assessed
            FROM enrichment.gov_ownership_summary
            WHERE state_fips = %s AND county_fips = '000'
            GROUP BY gov_level
            ORDER BY parcels DESC
            """,
            (st,),
        ).fetchall()

    return {
        "state_fips": st,
        "candidate_owner_strings": len(rows),
        "confirmed_gov_owner_strings": len(classified),
        "parcels_updated": updated,
        "parcels_cleared": cleared,
        "by_gov_level": [dict(r) for r in summary_rows],
        "elapsed_sec": round(time.time() - t0, 1),
    }
