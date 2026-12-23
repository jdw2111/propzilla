"""Institutional, Private Equity & Corporate Expansion Shell-LLC Entity Tracker ($0).

Maps fragmented shell-LLC / SPE ownership names in `core.parcels_37` (e.g.
`IH6 PROPERTY NORTH CAROLINA LP`, `FKH SFR PROPCO A LP`, `AMH 2015-2 BORROWER LLC`,
`OHC LENNAR POOL II LLC`, `D R HORTON INC`, `PROGRESS RESIDENTIAL BORROWER 11 LLC`)
to their true parent companies across 7 institutional strategies:
  - `sfr_pe_landlord` (Invitation Homes, AMH, FirstKey/Cerberus, Progress/Pretium, Tricon/Blackstone, Main Street Renewal, Opendoor)
  - `homebuilder_landbank` (D.R. Horton, Lennar, Pulte, Meritage, NVR/Ryan, Taylor Morrison, Toll Brothers, Dream Finders, Mattamy)
  - `carwash_rollup` (Autobell, Sam's Xpress, Zips, Tidal Wave, Whistle Express, ModWash, Driven Brands/Take 5, Caliber)
  - `self_storage_reit` (Public Storage, Extra Space, CubeSmart, U-Haul/AMERCO, StorageMart)
  - `retail_qsr_expansion` (Wawa, Sheetz, QuikTrip, Chick-fil-A, Costco, Publix, Aldi, Lidl, Walmart, Target)
  - `industrial_hyperscale` (Amazon, Apple, Google, Meta, Microsoft, Toyota, Wolfspeed, Duke Energy)
  - `multifamily_reit` (MAA, Camden, AvalonBay, Equity Residential, UDR, Greystar)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pzil.db import Database


@dataclass(frozen=True)
class CorporateParentSpec:
    parent_code: str
    parent_name: str
    category: str
    ticker: str | None
    headquarters: str
    description: str
    regex_pattern: str


CORPORATE_PARENTS: tuple[CorporateParentSpec, ...] = (
    # --- 1. SFR Private Equity Landlords ---
    CorporateParentSpec(
        "amh", "American Homes 4 Rent (AMH)", "sfr_pe_landlord", "AMH", "Las Vegas, NV",
        "Public SFR REIT & built-to-rent operator (AMH NC Properties, AMH Borrower LLCs)",
        r"(^|\s)(AMH\s+(NC|20\d{2}|PROPERTIES|DEVELOPMENT|BORROWER|HOMES)|AMERICAN\s+HOMES\s+4\s+RENT)",
    ),
    CorporateParentSpec(
        "invitation_homes", "Invitation Homes (INVH)", "sfr_pe_landlord", "INVH", "Dallas, TX",
        "Largest US public SFR landlord (IH2-IH6 Property NC LP, THR Property Borrower)",
        r"(^|\s)(INVITATION\s+HOMES|IH[2-9]\s+PROPERTY|201[4-9]-[0-9]\s+IH[0-9]|THR\s+PROPERTY)",
    ),
    CorporateParentSpec(
        "firstkey_homes", "FirstKey Homes (Cerberus)", "sfr_pe_landlord", None, "Marietta, GA",
        "Cerberus-backed institutional SFR landlord (FKH SFR PropCo A-Z / C1-C4 LP)",
        r"(^|\s)(FIRSTKEY\s+HOMES|FKH\s+SFR|CERBERUS\s+SFR)",
    ),
    CorporateParentSpec(
        "progress_residential", "Progress Residential (Pretium)", "sfr_pe_landlord", None, "Scottsdale, AZ",
        "Pretium-backed SFR giant (Progress Residential Borrower LLCs, FREO Progress)",
        r"(^|\s)(PROGRESS\s+RESIDENTIAL|FREO\s+(NC|PROGRESS|BORROWER)|PRETIUM\s+SFR)",
    ),
    CorporateParentSpec(
        "tricon_residential", "Tricon Residential (Blackstone)", "sfr_pe_landlord", None, "Toronto / New York",
        "Blackstone-acquired SFR & BTR portfolio (Tricon SFR Borrower / TAH)",
        r"(^|\s)(TRICON\s+(SFR|AMERICAN|RESIDENTIAL)|TAH\s+20\d{2})",
    ),
    CorporateParentSpec(
        "main_street_renewal", "Main Street Renewal (Amherst)", "sfr_pe_landlord", None, "Austin, TX",
        "Amherst-backed institutional SFR platform (Main Street Renewal / MSR / VB One)",
        r"(^|\s)(MAIN\s+STREET\s+RENEWAL|MSR\s+(BORROWER|NC|SFR)|AMHERST\s+(SFR|RESIDENTIAL)|VB\s+ONE\s+LLC)",
    ),
    CorporateParentSpec(
        "opendoor", "Opendoor Technologies", "sfr_pe_landlord", "OPEN", "Tempe, AZ",
        "iBuyer SFR trading & holding trusts (Opendoor Property Trust / Opendoor Labs)",
        r"(^|\s)OPENDOOR(\s|$)",
    ),
    CorporateParentSpec(
        "offerpad", "Offerpad Solutions", "sfr_pe_landlord", "OPAD", "Chandler, AZ",
        "iBuyer residential inventory trusts (Offerpad SPE Borrower)",
        r"(^|\s)OFFERPAD(\s|$)",
    ),
    # --- 2. National Homebuilders & Land Bankers ---
    CorporateParentSpec(
        "dr_horton", "D.R. Horton", "homebuilder_landbank", "DHI", "Arlington, TX",
        "Largest US homebuilder & land acquirer across NC growth corridors",
        r"(^|\s)D\.?\s*R\.?\s+HORTON(\s|$|,)",
    ),
    CorporateParentSpec(
        "lennar", "Lennar Corporation", "homebuilder_landbank", "LEN", "Miami, FL",
        "National homebuilder & land bank pools (Lennar Carolinas, OHC Lennar Pool)",
        r"(^|\s)(LENNAR\s+(CAROLINAS|HOMES|CORP)|OHC\s+LENNAR|US\s+HOME\s+CORP)",
    ),
    CorporateParentSpec(
        "pulte", "PulteGroup", "homebuilder_landbank", "PHM", "Atlanta, GA",
        "National homebuilder (Pulte Home Company, Del Webb, Centex)",
        r"(^|\s)(PULTE\s+HOME|PULTEGROUP|CENTEX\s+HOMES|DEL\s+WEBB)",
    ),
    CorporateParentSpec(
        "meritage", "Meritage Homes", "homebuilder_landbank", "MTH", "Scottsdale, AZ",
        "High-velocity NC entry-level & move-up homebuilder",
        r"(^|\s)MERITAGE\s+HOMES",
    ),
    CorporateParentSpec(
        "nvr_ryan", "NVR / Ryan Homes", "homebuilder_landbank", "NVR", "Reston, VA",
        "National homebuilder (NVR Inc, Ryan Homes, Heartland Homes)",
        r"(^|\s)(NVR\s+INC|RYAN\s+HOMES)",
    ),
    CorporateParentSpec(
        "taylor_morrison", "Taylor Morrison", "homebuilder_landbank", "TMHC", "Scottsdale, AZ",
        "National homebuilder active across Charlotte & Triangle suburbs",
        r"(^|\s)TAYLOR\s+MORRISON",
    ),
    CorporateParentSpec(
        "toll_brothers", "Toll Brothers", "homebuilder_landbank", "TOL", "Fort Washington, PA",
        "Luxury residential & master-planned community builder",
        r"(^|\s)TOLL\s+(NC|BROTHERS|BROS)",
    ),
    CorporateParentSpec(
        "dream_finders", "Dream Finders / H&H Homes", "homebuilder_landbank", "DFH", "Jacksonville, FL",
        "Fast-growing Southeast production builder active in NC",
        r"(^|\s)(DREAM\s+FINDERS|DFH\s+MANDARIN|H\s*&\s*H\s+CONSTRUCTORS)",
    ),
    CorporateParentSpec(
        "mattamy", "Mattamy Homes", "homebuilder_landbank", None, "Toronto / Charlotte",
        "Large private North American homebuilder with major Charlotte & Raleigh footprint",
        r"(^|\s)MATTAMY\s+(CAROLINA|CHARLOTTE|RALEIGH|HOMES)",
    ),
    # --- 3. Car Wash PE Roll-Ups & Chains ---
    CorporateParentSpec(
        "autobell", "Autobell Car Wash", "carwash_rollup", None, "Charlotte, NC",
        "Charlotte-based #1 NC conveyor car wash operator",
        r"(^|\s)AUTOBELL(\s|$)",
    ),
    CorporateParentSpec(
        "sams_xpress", "Sam's Xpress Car Wash", "carwash_rollup", None, "Matthews, NC",
        "Fast-growing NC express tunnel platform (Sam's Xpress / SXC)",
        r"(^|\s)(SAM'?S\s+X?PRESS|SAMS\s+XPRESS)",
    ),
    CorporateParentSpec(
        "zips_carwash", "Zips Car Wash", "carwash_rollup", None, "Plano, TX",
        "PE-backed national express tunnel chain",
        r"(^|\s)ZIPS\s+CAR\s*WASH",
    ),
    CorporateParentSpec(
        "tidal_wave", "Tidal Wave Auto Spa", "carwash_rollup", None, "Thomaston, GA",
        "Golden Gate Capital-backed express tunnel chain",
        r"(^|\s)TIDAL\s+WAVE\s+(AUTO|CAR\s*WASH|HOLDINGS)",
    ),
    CorporateParentSpec(
        "whistle_express", "Whistle Express / Driven Brands", "carwash_rollup", "DRVN", "Charlotte, NC",
        "Oaktree/Whistle Express & Driven Brands Take 5 Car Wash platform",
        r"(^|\s)(WHISTLE\s+EXPRESS|TAKE\s+5\s+(CAR\s*WASH|PROPERTIES)|DRIVEN\s+BRANDS)",
    ),
    CorporateParentSpec(
        "modwash", "ModWash (Hutton)", "carwash_rollup", None, "Chattanooga, TN",
        "Hutton-developed high-visibility express tunnel brand",
        r"(^|\s)(MODWASH|MOD\s+WASH|HUTTON\s+.*WASH)",
    ),
    # --- 4. Self-Storage Public REITs & National Operators ---
    CorporateParentSpec(
        "public_storage", "Public Storage (PSA)", "self_storage_reit", "PSA", "Glendale, CA",
        "Largest US self-storage REIT (including acquired NSA / Shurgard NC assets)",
        r"(^|\s)(PUBLIC\s+STORAGE|PS\s+SOUTHEAST|PS\s+CAROLINA|SHURGARD|NSA\s+OP\s+LP|NATIONAL\s+STORAGE\s+AFFILIATES)",
    ),
    CorporateParentSpec(
        "extra_space", "Extra Space Storage (EXR)", "self_storage_reit", "EXR", "Salt Lake City, UT",
        "Major US self-storage REIT (including merged Life Storage & Storage Express)",
        r"(^|\s)(EXTRA\s+SPACE|LIFE\s+STORAGE|SOVRAN\s+ACQUISITION|STORAGE\s+EXPRESS)",
    ),
    CorporateParentSpec(
        "cubesmart", "CubeSmart (CUBE)", "self_storage_reit", "CUBE", "Malvern, PA",
        "Public self-storage REIT active across NC metro corridors",
        r"(^|\s)(CUBESMART|U-STORE-IT)",
    ),
    CorporateParentSpec(
        "uhaul_amerco", "U-Haul / AMERCO", "self_storage_reit", "UHAL", "Reno, NV",
        "National moving & self-storage real estate owner (AMERCO Real Estate, U-Haul Co of NC)",
        r"(^|\s)(AMERCO\s+REAL\s+ESTATE|U-?HAUL\s+(CO|REAL|PROPERTIES)|AREC\s+\d+)",
    ),
    # --- 5. High-Velocity Retail / QSR / Fuel Expanders ---
    CorporateParentSpec(
        "wawa", "Wawa", "retail_qsr_expansion", None, "Wawa, PA",
        "Aggressive NC coastal & Triangle c-store/fuel expansion entrant (80+ planned NC stores)",
        r"(^|\s)WAWA\s+(INC|REAL|FLORIDA|NC|MID-ATLANTIC)",
    ),
    CorporateParentSpec(
        "sheetz", "Sheetz", "retail_qsr_expansion", None, "Altoona, PA",
        "Dominant NC convenience store, fuel & car wash corner operator",
        r"(^|\s)SHEETZ(\s|$|,)",
    ),
    CorporateParentSpec(
        "quiktrip", "QuikTrip (QT)", "retail_qsr_expansion", None, "Tulsa, OK",
        "High-volume Charlotte & I-85 corridor fuel/c-store land acquirer",
        r"(^|\s)(QUIKTRIP|QT\s+SOUTH)",
    ),
    CorporateParentSpec(
        "chick_fil_a", "Chick-fil-A", "retail_qsr_expansion", None, "Atlanta, GA",
        "Top US QSR pad acquirer & traffic anchor",
        r"(^|\s)CHICK-?\s*FIL-?\s*A",
    ),
    CorporateParentSpec(
        "publix", "Publix Super Markets", "retail_qsr_expansion", None, "Lakeland, FL",
        "Grocery anchor driving retail/car-wash/storage outparcel traffic across NC",
        r"(^|\s)PUBLIX\s+(NORTH\s+CAROLINA|SUPER\s+MARKETS|NC)",
    ),
    CorporateParentSpec(
        "aldi", "ALDI", "retail_qsr_expansion", None, "Batavia, IL",
        "High-growth discount grocery pad acquirer",
        r"(^|\s)ALDI\s+(NC|INC|NORTH\s+CAROLINA)",
    ),
    CorporateParentSpec(
        "costco", "Costco Wholesale", "retail_qsr_expansion", "COST", "Issaquah, WA",
        "Regional retail & fuel traffic magnet",
        r"(^|\s)COSTCO\s+WHOLESALE",
    ),
    CorporateParentSpec(
        "walmart", "Walmart", "retail_qsr_expansion", "WMT", "Bentonville, AR",
        "Walmart Real Estate Business Trust & Sam's Real Estate",
        r"(^|\s)(WAL-?\s*MART\s+(REAL\s+ESTATE|STORES)|SAM'?S\s+REAL\s+ESTATE)",
    ),
    # --- 6. Industrial, Hyperscale Tech & Energy Anchors ---
    CorporateParentSpec(
        "amazon", "Amazon", "industrial_hyperscale", "AMZN", "Seattle, WA",
        "Fulfillment, sortation, last-mile logistics & AWS data center land acquirer",
        r"(^|\s)(AMAZON\.?COM|AMAZON\s+(DATA|SERVICES|LOGISTICS|NC)|VADATA)",
    ),
    CorporateParentSpec(
        "apple", "Apple", "industrial_hyperscale", "AAPL", "Cupertino, CA",
        "RTP campus & Maiden NC data center holdings",
        r"(^|\s)APPLE\s+(INC|COMPUTER)(\s|$|,)",
    ),
    CorporateParentSpec(
        "google", "Google / Alphabet", "industrial_hyperscale", "GOOGL", "Mountain View, CA",
        "Lenoir NC data center & Durham engineering holdings",
        r"(^|\s)(GOOGLE\s+(LLC|INC|FIBER)|ALPHABET\s+INC)",
    ),
    CorporateParentSpec(
        "meta", "Meta Platforms", "industrial_hyperscale", "META", "Menlo Park, CA",
        "Forest City NC hyperscale data center holdings (Sicily / Raven / Meta)",
        r"(^|\s)(META\s+PLATFORMS|FACEBOOK\s+INC|SICILY\s+DATA)",
    ),
    CorporateParentSpec(
        "microsoft", "Microsoft", "industrial_hyperscale", "MSFT", "Redmond, WA",
        "Person/Catawba NC hyperscale data center land assembly",
        r"(^|\s)MICROSOFT\s+(CORP|CORPORATION)",
    ),
    CorporateParentSpec(
        "duke_energy", "Duke Energy", "industrial_hyperscale", "DUK", "Charlotte, NC",
        "Major NC utility land, substation & transmission corridor owner",
        r"(^|\s)DUKE\s+ENERGY",
    ),
    # --- 7. Institutional Multifamily REITs ---
    CorporateParentSpec(
        "maa", "Mid-America Apartment Communities (MAA)", "multifamily_reit", "MAA", "Germantown, TN",
        "Largest Sunbelt multifamily REIT with massive Charlotte & Raleigh apartment portfolio",
        r"(^|\s)(MID-?\s*AMERICA\s+APARTMENTS|MAA\s+(LP|CAROLINA|NC|CHARLOTTE|RALEIGH)|POST\s+APARTMENT\s+HOMES)",
    ),
    CorporateParentSpec(
        "camden", "Camden Property Trust (CPT)", "multifamily_reit", "CPT", "Houston, TX",
        "Public Sunbelt multifamily REIT active in Charlotte & Raleigh",
        r"(^|\s)CAMDEN\s+(USA|OPERATING|PROPERTY|SUMMIT|DEVELOPMENT)",
    ),
)


def build_corporate_buyer_tracker(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Populates `identity.corporate_parents` and scans `core.parcels_<st>` to map shell LLCs & 12m acquisition velocity."""
    st = state_fips.strip().zfill(2)
    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")
        # 1. Upsert master parent specs
        for spec in CORPORATE_PARENTS:
            conn.execute(
                """
                INSERT INTO identity.corporate_parents (
                    parent_code, parent_name, category, ticker, headquarters, description, regex_pattern
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (parent_code) DO UPDATE SET
                    parent_name = EXCLUDED.parent_name,
                    category = EXCLUDED.category,
                    ticker = EXCLUDED.ticker,
                    headquarters = EXCLUDED.headquarters,
                    description = EXCLUDED.description,
                    regex_pattern = EXCLUDED.regex_pattern,
                    updated_at = now()
                """,
                (
                    spec.parent_code,
                    spec.parent_name,
                    spec.category,
                    spec.ticker,
                    spec.headquarters,
                    spec.description,
                    spec.regex_pattern,
                ),
            )

        # 2. Rebuild parcel links for this state in one fast per-parent pass (uses distinct owner_name first!)
        conn.execute("DELETE FROM identity.corporate_parcel_links WHERE state_fips = %s", (st,))

        # Fetch distinct owner_name_norm / owner_name candidates in a single scan using combined union regex
        combined_rx = "|".join(f"({s.regex_pattern})" for s in CORPORATE_PARENTS)
        matched_owners = conn.execute(
            f"""
            SELECT DISTINCT owner_name
            FROM core.parcels_{st}
            WHERE owner_name IS NOT NULL
              AND owner_name ~* %s
            """,
            (combined_rx,),
        ).fetchall()

        import re as _re

        compiled = [(s, _re.compile(s.regex_pattern, _re.I)) for s in CORPORATE_PARENTS]
        owner_to_parents: list[tuple[str, str, str]] = []  # (owner_name, parent_code, category)
        for row in matched_owners:
            oname = str(row["owner_name"] or "")
            for spec, pat in compiled:
                if pat.search(oname):
                    owner_to_parents.append((oname, spec.parent_code, spec.category))

        # Load matched owner->parent mapping into a temp table, then bulk-join onto parcels_37!
        conn.execute(
            """
            CREATE TEMP TABLE _tmp_owner_parent (
                owner_name TEXT NOT NULL,
                parent_code TEXT NOT NULL,
                category TEXT NOT NULL
            ) ON COMMIT DROP
            """
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO _tmp_owner_parent (owner_name, parent_code, category) VALUES (%s, %s, %s)",
                owner_to_parents,
            )
        conn.execute("CREATE INDEX ON _tmp_owner_parent (owner_name)")

        inserted_links = conn.execute(
            f"""
            INSERT INTO identity.corporate_parcel_links (
                canonical_id, state_fips, county_fips, parent_code, category,
                matched_owner_name, assessed_total, lot_acres, last_sale_date, last_sale_price
            )
            SELECT DISTINCT ON (p.canonical_id, m.parent_code)
                p.canonical_id,
                p.state_fips,
                p.county_fips,
                m.parent_code,
                m.category,
                p.owner_name,
                COALESCE(p.assessed_total, 0)::bigint,
                p.lot_acres,
                p.last_sale_date,
                p.last_sale_price::bigint
            FROM core.parcels_{st} AS p
            JOIN _tmp_owner_parent AS m ON m.owner_name = p.owner_name
            ON CONFLICT (canonical_id, parent_code) DO NOTHING
            """
        ).rowcount

        # 3. Roll up parent-level stats, top counties, sample shell LLC variants, and 12m acquisition velocity
        conn.execute(
            """
            UPDATE identity.corporate_parents AS cp
            SET
                parcel_count = COALESCE(agg.parcel_count, 0),
                entity_variant_count = COALESCE(agg.variant_count, 0),
                counties_count = COALESCE(agg.counties_count, 0),
                total_assessed_usd = COALESCE(agg.total_assessed, 0),
                total_acres = COALESCE(agg.total_acres, 0),
                acquisitions_12m = COALESCE(agg.acq_12m, 0),
                acquisitions_12m_usd = COALESCE(agg.acq_12m_usd, 0),
                top_counties_json = COALESCE(agg.top_counties, '[]'::jsonb),
                sample_entities_json = COALESCE(agg.sample_entities, '[]'::jsonb),
                updated_at = now()
            FROM (
                SELECT
                    l.parent_code,
                    COUNT(*)::int AS parcel_count,
                    COUNT(DISTINCT l.matched_owner_name)::int AS variant_count,
                    COUNT(DISTINCT l.county_fips)::int AS counties_count,
                    SUM(COALESCE(l.assessed_total, 0))::bigint AS total_assessed,
                    ROUND(SUM(COALESCE(l.lot_acres, 0))::numeric, 2) AS total_acres,
                    COUNT(*) FILTER (WHERE l.last_sale_date >= CURRENT_DATE - INTERVAL '365 days')::int AS acq_12m,
                    COALESCE(SUM(COALESCE(l.last_sale_price, 0)) FILTER (WHERE l.last_sale_date >= CURRENT_DATE - INTERVAL '365 days'), 0)::bigint AS acq_12m_usd,
                    (
                        SELECT COALESCE(jsonb_agg(x ORDER BY x.cnt DESC), '[]'::jsonb)
                        FROM (
                            SELECT county_fips, COUNT(*)::int AS cnt, ROUND(SUM(COALESCE(assessed_total,0))/1e6, 2) AS assd_m
                            FROM identity.corporate_parcel_links sub
                            WHERE sub.parent_code = l.parent_code AND sub.state_fips = %s
                            GROUP BY county_fips
                            ORDER BY cnt DESC
                            LIMIT 5
                        ) x
                    ) AS top_counties,
                    (
                        SELECT COALESCE(jsonb_agg(y ORDER BY y.cnt DESC), '[]'::jsonb)
                        FROM (
                            SELECT matched_owner_name AS entity, COUNT(*)::int AS cnt
                            FROM identity.corporate_parcel_links sub
                            WHERE sub.parent_code = l.parent_code AND sub.state_fips = %s
                            GROUP BY matched_owner_name
                            ORDER BY cnt DESC
                            LIMIT 8
                        ) y
                    ) AS sample_entities
                FROM identity.corporate_parcel_links AS l
                WHERE l.state_fips = %s
                GROUP BY l.parent_code
            ) AS agg
            WHERE cp.parent_code = agg.parent_code
            """,
            (st, st, st),
        )

        summary_rows = conn.execute(
            """
            SELECT category, COUNT(*) AS parents, SUM(parcel_count) AS parcels,
                   ROUND(SUM(total_assessed_usd)/1e9, 2) AS assd_bn,
                   SUM(acquisitions_12m) AS acq_12m
            FROM identity.corporate_parents
            WHERE parcel_count > 0
            GROUP BY 1
            ORDER BY parcels DESC
            """
        ).fetchall()
        top_parents = conn.execute(
            """
            SELECT parent_name, category, parcel_count, entity_variant_count,
                   ROUND(total_assessed_usd/1e6, 1) AS assd_m, acquisitions_12m
            FROM identity.corporate_parents
            WHERE parcel_count > 0
            ORDER BY parcel_count DESC
            LIMIT 12
            """
        ).fetchall()
        conn.commit()

    return {
        "state_fips": st,
        "parents_configured": len(CORPORATE_PARENTS),
        "distinct_shell_entities_matched": len(owner_to_parents),
        "parcel_links_created": inserted_links,
        "by_category": [dict(r) for r in summary_rows],
        "top_parents": [dict(r) for r in top_parents],
    }
