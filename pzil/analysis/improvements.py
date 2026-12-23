"""AI-Ready Zoning x Building Codes Property Improvement Advisor (NC-first).

Combines:
  1. Parcel physical & legal facts (core.parcels + zoning + FEMA SFHA + permits)
  2. Deterministic Rule Atlas bundles (Charlotte UDO, Raleigh UDO, etc.)
  3. Live full-text search across NC State Building Codes (NC OSFM PDFs),
     NC General Statutes (Ch. 143 Art. 9, Ch. 160D Art. 7 & 11), and
     municipal UDO ordinance texts (codes.sections).

Designed both for direct human inspection in Propzilla ("What Can I Build?") and
as a grounded, structured tool (`analyze_parcel_improvements`) for AI agents so
every recommendation carries exact zoning & building code citations and honestly
flags site-specific unknowns.
"""

from __future__ import annotations

import re
from typing import Any

from pzil.db import Database
from pzil.queries import (
    evaluate_rule_atlas_from_db,
    get_parcel_dossier,
    search_building_codes,
)

# Charlotte UDO N1-A..N1-F minimum lot sizes (Article 4.1)
_CLT_N1_MIN_LOT_SQFT: dict[str, int] = {
    "N1-A": 10000,
    "N1-B": 8000,
    "N1-C": 6000,
    "N1-D": 3500,
    "N1-E": 3000,
    "N1-F": 3000,
}


def classify_zoning_regime(zoning_code: str | None, land_use_desc: str | None = None) -> dict[str, Any]:
    """Classifies raw NC/SE zoning code into a structured development regime."""
    raw = (zoning_code or "").strip().upper()
    # Strip conditional/overlay suffixes like (CD), -CD, -CU, -SHOD
    base = re.split(r"[\s(/]", raw)[0] if raw else ""
    base = re.sub(r"-(CD|CU|SPA|HDO|SHOD|NCOD|SRPOD)$", "", base)

    if not base:
        lu = (land_use_desc or "").lower()
        if any(k in lu for k in ("commercial", "retail", "office", "warehouse", "industrial")):
            return {"regime": "commercial_inferred", "base_code": None, "summary": "Zoning not yet loaded; land use indicates commercial/industrial."}
        if any(k in lu for k in ("resid", "single", "home", "dwelling", "condo", "townhouse")):
            return {"regime": "residential_inferred", "base_code": None, "summary": "Zoning not yet loaded; land use indicates residential."}
        return {"regime": "unknown", "base_code": None, "summary": "Zoning district is not yet populated for this parcel."}

    # Charlotte UDO Neighborhood 1 (N1-A..N1-F): SFR, Duplex, Triplex allowed by right
    if re.match(r"^N1-[A-F]$", base):
        min_lot = _CLT_N1_MIN_LOT_SQFT.get(base)
        return {
            "regime": "residential_missing_middle",
            "base_code": base,
            "min_lot_sqft_hint": min_lot,
            "summary": f"Charlotte UDO {base}: allows Single-Family, Duplex, and Triplex dwellings by right (min lot {min_lot:,} sqft; ADU allowed; quadraplex on arterials with affordable unit).",
        }
    if base.startswith("N2-") or base.startswith(("RM-", "MF", "R-MF", "UR-", "RX")):
        return {
            "regime": "multifamily",
            "base_code": base,
            "summary": f"District {base}: residential multifamily / townhome / missing-middle scale development.",
        }
    if base.startswith(("ML-", "I-", "IH", "IX", "IND", "M-1", "M-2", "HI", "LI")):
        return {
            "regime": "industrial",
            "base_code": base,
            "summary": f"District {base}: industrial / manufacturing / logistics / flex commercial uses.",
        }
    if base.startswith(("CG", "CR", "NC", "CAC", "TOD", "MUDD", "UMUD", "CX", "DX", "NX", "OX", "B-", "C-", "O-", "MU", "CB", "GB", "NB", "HB", "COMMERCIAL")):
        regime = "mixed_use" if base.startswith(("TOD", "MUDD", "UMUD", "CAC", "MU", "DX", "NX", "CX", "NC")) else "commercial"
        return {
            "regime": regime,
            "base_code": base,
            "summary": f"District {base}: {regime.replace('_', ' ')} development (retail, office, mixed-use, or commercial buildout under NC Building & Fire Codes).",
        }
    if re.match(r"^(R|RS|RR|RA|SF|RE|RES|AG|AR)[-_]?\d*[A-Z]*$", base):
        regime = "agricultural_rural" if base.startswith(("RA", "RR", "AG", "AR")) else "residential_sfr"
        return {
            "regime": regime,
            "base_code": base,
            "summary": f"District {base}: low-to-medium density residential (single-family, additions, accessory structures, and potentially ADU/duplex per local UDO).",
        }

    return {
        "regime": "other",
        "base_code": base,
        "summary": f"District {base}: specialized or municipal-specific zoning district; verify permitted uses in local UDO.",
    }


def _dedupe_citations(hits: list[dict[str, Any]], limit: int = 4) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for h in hits:
        key = f"{h.get('doc_id')}:{h.get('section_ref')}"
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "doc_id": h.get("doc_id"),
                "code_family": h.get("code_family"),
                "section_ref": h.get("section_ref"),
                "heading": h.get("heading"),
                "excerpt": (h.get("excerpt") or "")[:320],
                "source_url": h.get("source_url"),
            }
        )
        if len(out) >= limit:
            break
    return out


def _fetch_citations(
    db: Database,
    *,
    state_fips: str,
    queries: list[tuple[str, str | None]],
    limit: int = 4,
) -> list[dict[str, Any]]:
    all_hits: list[dict[str, Any]] = []
    for q, fam in queries:
        try:
            all_hits.extend(search_building_codes(db, q, state_fips=state_fips, code_family=fam, limit=3))
        except Exception:
            continue
    return _dedupe_citations(all_hits, limit=limit)


def analyze_parcel_improvements(
    db: Database,
    canonical_id: str,
    *,
    proposed_improvement: str | None = None,
) -> dict[str, Any] | None:
    """Produces a grounded Zoning x NC Building Codes improvement feasibility analysis."""
    dossier = get_parcel_dossier(db, canonical_id)
    if not dossier:
        return None

    parcel = dossier["parcel"]
    enrichment = dossier.get("enrichment") or {}
    historic = enrichment.get("historic") or {}
    seismic = enrichment.get("seismic") or {}
    incentives = enrichment.get("incentives") or {}
    state_fips = str(parcel.get("state_fips") or "37").zfill(2)
    county_fips = str(parcel.get("county_fips") or "").zfill(3)
    zoning_code = parcel.get("zoning_code")
    zoning_juris = parcel.get("zoning_jurisdiction_id")
    lot_sqft = float(parcel["lot_sqft"]) if parcel.get("lot_sqft") is not None else None
    bldg_sqft = float(parcel["building_sqft"]) if parcel.get("building_sqft") is not None else None
    year_built = parcel.get("year_built")
    is_sfha = parcel.get("is_sfha")
    flood_zone = parcel.get("fema_flood_zone")
    split_zoned = parcel.get("split_zoned")
    is_historic_district = historic.get("is_historic_district")
    is_historic_landmark = historic.get("is_historic_landmark")
    historic_site_name = historic.get("historic_site_name")
    historic_ref = historic.get("historic_nris_refnum")
    seismic_sdc = seismic.get("seismic_sdc")

    zinfo = classify_zoning_regime(zoning_code, parcel.get("land_use_desc"))
    regime = zinfo["regime"]
    base_code = zinfo.get("base_code")

    # Infer exact Rule Atlas jurisdiction_id (matches rule_atlas.bundle_releases)
    juris_id = zoning_juris
    if not juris_id:
        city_u = str(parcel.get("situs_city") or "").upper()
        if state_fips == "37" and (county_fips == "119" or "CHARLOTTE" in city_u):
            juris_id = "nc-37119-charlotte"
        elif state_fips == "37" and (county_fips == "183" or "RALEIGH" in city_u):
            juris_id = "nc-37183-raleigh"
        elif state_fips == "45" and (county_fips == "045" or "GREENVILLE" in city_u):
            juris_id = "sc-45045-greenville"

    # Run deterministic Rule Atlas bundles if available for this jurisdiction
    rule_atlas_evals: dict[str, Any] = {}
    if juris_id and base_code:
        ra_inputs: dict[str, Any] = {}
        if lot_sqft is not None:
            ra_inputs["lot_sqft"] = lot_sqft
        if bldg_sqft is not None:
            ra_inputs["existing_sqft"] = bldg_sqft
        ra_project_types = (
            ("adu", "adu_accessory_dwelling"),
            ("duplex", "duplex_new_detached"),
            ("triplex", "triplex_new"),
            ("quadraplex", "quadraplex_new"),
            ("single_family_new", "single_family_new_detached"),
        )
        for alias, ptype in ra_project_types:
            try:
                ev = evaluate_rule_atlas_from_db(
                    db,
                    jurisdiction_id=juris_id,
                    project_type=ptype,
                    district=base_code,
                    inputs=ra_inputs,
                    split_zoned=split_zoned,
                    save_receipt=False,
                )
                if ev and not ev.get("error"):
                    rule_atlas_evals[alias] = {
                        "project_type": ptype,
                        "verdict": ev.get("verdict"),
                        "bundle_digest": ev.get("bundle_digest"),
                        "evaluated_rules": len(ev.get("evaluated_rules", [])),
                        "blocking_rules": [
                            r.get("rule_id") for r in ev.get("evaluated_rules", []) if r.get("status") == "FAIL"
                        ],
                        "unknown_rules": [
                            r.get("rule_id") for r in ev.get("evaluated_rules", []) if r.get("status") == "UNKNOWN"
                        ],
                    }
            except Exception:
                continue

    udo_city_hint = "Charlotte" if (juris_id and "charlotte" in juris_id) else ("Raleigh" if (juris_id and "raleigh" in juris_id) else "")
    is_res_like = regime in ("residential_sfr", "residential_missing_middle", "multifamily", "agricultural_rural", "residential_inferred")
    is_comm_like = regime in ("commercial", "mixed_use", "industrial", "commercial_inferred")

    pathways: list[dict[str, Any]] = []

    # 1. Accessory Dwelling Unit (ADU) / Backyard Cottage
    if is_res_like or regime in ("mixed_use", "unknown"):
        adu_ra = rule_atlas_evals.get("adu")
        if adu_ra and adu_ra.get("verdict") == "PASS":
            status = "LIKELY_ALLOWED"
        elif adu_ra and adu_ra.get("verdict") == "FAIL":
            status = "RESTRICTED"
        elif regime in ("residential_missing_middle", "residential_sfr"):
            status = "LIKELY_ALLOWED" if (lot_sqft is None or lot_sqft >= 4000) else "CONDITIONAL"
        else:
            status = "NEEDS_VERIFICATION"
        pathways.append(
            {
                "improvement_type": "adu_backyard_cottage",
                "label": "Accessory Dwelling Unit (ADU) / Detached Cottage",
                "status": status,
                "zoning_notes": (
                    f"Zoning {zoning_code or 'UNKNOWN'} ({zinfo['summary']}). "
                    + (f"Rule Atlas ADU verdict: {adu_ra['verdict']}." if adu_ra else "Verify local UDO ADU size cap (typically <=800–1,000 sqft or 50% of principal), rear/side setbacks, and owner-occupancy rules.")
                ),
                "building_code_requirements": [
                    "Must comply with 2018/2024 NC Residential Code (1- & 2-family dwellings) when detached or <=2 dwelling units.",
                    "Fire-resistant exterior wall separation (R302.1) required if within 5 ft of property line or adjacent dwelling.",
                    "Habitable sleeping rooms require emergency escape & rescue openings (R310) and interconnected smoke/CO alarms.",
                    "Separate electrical subpanel/service (2020 NC Electrical Code), plumbing tie-in or sewer/septic capacity verification, and NC Energy Conservation Code thermal envelope compliance.",
                    "N.C.G.S. § 160D-702(b) preempts municipalities from enforcing aesthetic/building-design rules (roof pitch, siding, window style) on 1- & 2-family residential dwellings outside historic districts.",
                ],
                "citations": _fetch_citations(
                    db,
                    state_fips=state_fips,
                    queries=[
                        ("accessory dwelling", "zoning_ordinance"),
                        ("R302 fire separation dwelling", "residential"),
                        ("160D-702", "statute"),
                        ("service feeder dwelling", "electrical"),
                    ],
                ),
            }
        )

    # 2. Addition / Structural Renovation / Interior Upfit
    add_ra = rule_atlas_evals.get("single_family_addition")
    pathways.append(
        {
            "improvement_type": "addition_or_renovation",
            "label": "Building Addition / Structural Renovation / Upfit",
            "status": (
                "LIKELY_ALLOWED"
                if (add_ra and add_ra.get("verdict") == "PASS") or not is_sfha
                else "CONDITIONAL"
            ),
            "zoning_notes": (
                f"Subject to district {zoning_code or 'UNKNOWN'} setbacks, max building height, and impervious / lot-coverage limits. "
                + (f"Existing heated area: {bldg_sqft:,.0f} sqft on {lot_sqft:,.0f} sqft lot." if (bldg_sqft and lot_sqft) else "Verify existing footprint against setbacks.")
            ),
            "building_code_requirements": [
                "NC Existing Building Code (IEBC w/ NC amendments) governs alterations (Level 1/2/3), repairs, and additions without forcing full-building code upgrades unless structural/occupancy thresholds are crossed.",
                "Building permit required under N.C.G.S. § 160D-1110 for structural changes, additions, electrical/plumbing/mechanical work, or projects exceeding statutory minor-repair thresholds.",
                "NC Energy Conservation Code applies to new thermal envelope, windows, and HVAC expansions.",
                "If commercial/mixed-use: ADA/NC Accessibility path-of-travel upgrades and commercial plan review apply.",
            ],
            "citations": _fetch_citations(
                db,
                state_fips=state_fips,
                queries=[
                    ("alteration addition existing", "existing_building"),
                    ("160D-1110", "statute"),
                    ("envelope insulation", "energy"),
                    (f"{udo_city_hint} setback height".strip(), "zoning_ordinance"),
                ],
            ),
        }
    )

    # 3. Teardown / New Build / Missing Middle (Duplex / Triplex)
    if is_res_like:
        dup_ra = rule_atlas_evals.get("duplex")
        tri_ra = rule_atlas_evals.get("triplex")
        if regime == "residential_missing_middle" or (dup_ra and dup_ra.get("verdict") == "PASS"):
            mm_status = "LIKELY_ALLOWED"
        elif regime == "multifamily":
            mm_status = "LIKELY_ALLOWED"
        elif regime == "residential_sfr":
            mm_status = "CONDITIONAL"
        else:
            mm_status = "NEEDS_VERIFICATION"

        pathways.append(
            {
                "improvement_type": "teardown_new_build_or_missing_middle",
                "label": "Teardown / New Construction (Single-Family, Duplex, or Triplex)",
                "status": mm_status,
                "zoning_notes": (
                    f"{zinfo['summary']} "
                    + (f"Rule Atlas verdicts: duplex={dup_ra['verdict'] if dup_ra else 'N/A'}, triplex={tri_ra['verdict'] if tri_ra else 'N/A'}." if (dup_ra or tri_ra) else "")
                ),
                "building_code_requirements": [
                    "1- & 2-family dwellings and townhouses (up to 3 stories, separate means of egress) are governed by the NC Residential Code; 3+ stacked units (triplex/quadraplex/apartments) cross into the NC Building Code (IBC) with stricter fire, accessibility, and sprinkler requirements!",
                    "CRITICAL NC AMENDMENT: NC Residential Code modifies IRC R313 / P2904 residential fire sprinkler mandates (1- & 2-family dwellings are generally NOT forced to install sprinklers statewide unless triggered by townhouse fire-wall / local water-supply exceptions — check R302.2 / R302.4).",
                    "Two-family / townhouse separation requires fire-resistance-rated walls/floors (R302.2 / R302.3).",
                    "Demolition permit + asbestos inspection (N.C.G.S. / NC DHHS for non-exempt structures) required prior to teardown.",
                ],
                "citations": _fetch_citations(
                    db,
                    state_fips=state_fips,
                    queries=[
                        ("sprinkler R302 townhouse", "residential"),
                        ("duplex triplex N1", "zoning_ordinance"),
                        ("occupancy sprinkler egress", "building"),
                        ("143-138", "statute"),
                    ],
                ),
            }
        )

    # 4. Accessory Structures, Detached Garage, Deck, Porch, Pool (NC Permit Exemptions!)
    if is_res_like or regime == "unknown":
        pathways.append(
            {
                "improvement_type": "accessory_deck_garage_pool",
                "label": "Detached Garage, Shed, Deck, Porch, or Pool",
                "status": "LIKELY_ALLOWED" if not is_sfha else "CONDITIONAL",
                "zoning_notes": "Must meet rear/side accessory setbacks and max lot coverage in local zoning ordinance; check corner-lot street-side setbacks.",
                "building_code_requirements": [
                    "NC STATUTORY PERMIT EXEMPTION (N.C.G.S. § 160D-1110(c)): No building permit is required for non-commercial construction/installation of single-story detached accessory structures with NO dimension greater than 12 feet (and farm buildings outside municipal jurisdiction), though zoning/HOA setbacks still apply.",
                    "Decks, porches, and guardrails must meet NC Residential Code ledger attachment, footing frost depth, and guardrail load/height requirements (typically required when >30 inches above grade).",
                    "Swimming pools (>24 in depth) require compliant barrier/fencing and electrical equipotential bonding (2020 NC Electrical Code Art. 680).",
                ],
                "citations": _fetch_citations(
                    db,
                    state_fips=state_fips,
                    queries=[
                        ("160D-1110", "statute"),
                        ("deck guard stair", "residential"),
                        ("accessory structure", "zoning_ordinance"),
                        ("grounding bonding", "electrical"),
                    ],
                ),
            }
        )

    # 5. Commercial / Industrial / Mixed-Use Buildout or Change of Occupancy
    if is_comm_like or regime in ("multifamily", "other"):
        pathways.append(
            {
                "improvement_type": "commercial_buildout_or_change_of_use",
                "label": "Commercial / Mixed-Use / Industrial Buildout or Change of Occupancy",
                "status": "LIKELY_ALLOWED" if is_comm_like else "CONDITIONAL",
                "zoning_notes": f"District {zoning_code or 'UNKNOWN'} ({zinfo['summary']}). Confirm use table (permitted by-right vs prescribed conditions vs conditional rezoning), parking minimums, and transitional buffers.",
                "building_code_requirements": [
                    "Governed by NC Building Code (IBC w/ NC amendments), NC Fire Prevention Code, NC Mechanical, Plumbing, Fuel Gas, Energy, and 2020 NC Electrical Codes.",
                    "Change of Occupancy (e.g., warehouse → retail/restaurant/assembly, or office → residential) triggers NC Existing Building Code Chapter 10 (egress capacity, fire-alarm/sprinkler thresholds, structural live-load upgrades, and plumbing fixture counts).",
                    "NC OSFM / local commercial plan review required; projects above statutory size/value thresholds require NC-licensed architect/engineer sealed drawings (N.C.G.S. § 160D-1110 & Ch. 83A/89C).",
                    "Grease traps, commercial hoods (Type I/II under NC Mechanical Code), and fire suppression (NC Fire Code) apply for food/assembly uses.",
                ],
                "citations": _fetch_citations(
                    db,
                    state_fips=state_fips,
                    queries=[
                        ("occupancy sprinkler fire", "building"),
                        ("fire alarm suppression", "fire"),
                        ("change of occupancy", "existing_building"),
                        ("commercial ventilation exhaust", "mechanical"),
                    ],
                ),
            }
        )

    # 6. Floodplain / FEMA SFHA Constraint Pathway (always surfaced if SFHA!)
    if is_sfha or (flood_zone and str(flood_zone).upper().startswith(("A", "V"))):
        pathways.append(
            {
                "improvement_type": "floodplain_sfha_compliance",
                "label": "CRITICAL: FEMA Special Flood Hazard Area (SFHA) Construction Rules",
                "status": "RESTRICTED",
                "zoning_notes": f"Parcel intersects FEMA Flood Zone {flood_zone or 'SFHA'}. Local Floodplain Development Permit and Elevation Certificate required before building permits are issued.",
                "building_code_requirements": [
                    "Lowest floor (including ductwork/mechanical/electrical equipment) must be elevated to or above Base Flood Elevation (BFE) + local NC freeboard (typically +2 ft in Charlotte/Mecklenburg and Wake/Raleigh).",
                    "Substantial Improvement / Substantial Damage 50% Rule: renovations costing >=50% of structure market value trigger bringing the ENTIRE structure into current flood-elevation compliance.",
                    "Enclosures below BFE must use flood-damage-resistant materials and engineered hydrostatic flood vents (NC Residential R322 / ASCE 24).",
                ],
                "citations": _fetch_citations(
                    db,
                    state_fips=state_fips,
                    queries=[
                        ("flood elevation", "residential"),
                        ("flood hazard", "building"),
                        ("floodplain", "zoning_ordinance"),
                    ],
                ),
            }
        )

    # 7. National Register of Historic Places Constraint & Tax Credit Pathway (N.C.G.S. § 160D-702(b))
    if is_historic_district is True or is_historic_landmark is True:
        pathways.append(
            {
                "improvement_type": "historic_district_compliance",
                "label": f"HISTORIC OVERLAY: NPS NRHP — {historic_site_name or 'Registered Historic Site'}",
                "status": "CONDITIONAL",
                "zoning_notes": (
                    f"Parcel intersects National Register of Historic Places site '{historic_site_name or 'Unknown'}' "
                    f"(NRIS #{historic_ref or 'N/A'}). Under N.C.G.S. § 160D-702(b), historic districts are EXEMPT from "
                    "statewide residential design preemption — exterior alterations, additions, or teardowns may require "
                    "a local Historic District Commission Certificate of Appropriateness (COA)."
                ),
                "building_code_requirements": [
                    "NC Existing Building Code Chapter 12 (Historic Buildings) provides flexible compliance alternatives for stairs, headroom, glazing, and energy upgrades that preserve historic fabric.",
                    "Exterior additions, siding, roof pitch, window replacement, and demolition may require local Historic Preservation Commission review prior to permit issuance.",
                    "POTENTIAL UPSIDE: Income-producing historic rehabilitations may qualify for Federal (20%) + North Carolina State Historic Preservation Tax Credits (15–25%) when meeting Secretary of the Interior Standards.",
                ],
                "citations": _fetch_citations(
                    db,
                    state_fips=state_fips,
                    queries=[
                        ("160D-702 historic", "statute"),
                        ("historic building", "existing_building"),
                        ("historic district", "zoning_ordinance"),
                    ],
                ),
            }
        )

    # 8. Seismic Structural Advisory (if ASCE 7-22 SDC is C or higher)
    if seismic_sdc and str(seismic_sdc).upper() in ("C", "D", "E", "F"):
        pathways.append(
            {
                "improvement_type": "seismic_structural_requirements",
                "label": f"Seismic Structural Design: ASCE 7-22 Category {seismic_sdc}",
                "status": "CONDITIONAL",
                "zoning_notes": (
                    f"USGS ASCE 7-22 Seismic Design Category {seismic_sdc} "
                    f"(SDS={seismic.get('seismic_sds')}g, SD1={seismic.get('seismic_sd1')}g, PGAM={seismic.get('seismic_pgam')}g)."
                ),
                "building_code_requirements": [
                    f"NC Residential/Building Code lateral bracing, foundation anchorage, and shear-wall detailing for Seismic Design Category {seismic_sdc} apply to new builds and structural additions.",
                    "Unreinforced masonry modifications or irregular framing layouts in SDC C+ typically require NC-licensed structural engineer calculations.",
                ],
                "citations": _fetch_citations(
                    db,
                    state_fips=state_fips,
                    queries=[
                        ("seismic bracing", "residential"),
                        ("seismic structural", "building"),
                    ],
                ),
            }
        )

    # Optional filter if caller asked about a specific improvement type
    if proposed_improvement and proposed_improvement.strip().lower() not in ("all", "any", ""):
        needle = proposed_improvement.strip().lower()
        filtered = [
            p for p in pathways
            if needle in p["improvement_type"].lower() or needle in p["label"].lower()
        ]
        if filtered:
            pathways = filtered

    historic_unknown = (
        "Not in National Register of Historic Places (verify whether a municipal-only local historic overlay district applies)."
        if is_historic_district is False and is_historic_landmark is False
        else (
            f"Confirmed NPS National Register site ({historic_site_name or historic_ref}) — verify local Historic District Commission COA rules."
            if (is_historic_district is True or is_historic_landmark is True)
            else "Local historic district designation (which overrides N.C.G.S. § 160D-702(b) residential design preemption)."
        )
    )
    unknowns = [
        "Private deed restrictions, HOA covenants, and recorded easements (not in public zoning/building codes).",
        "Exact existing building footprint setbacks, impervious surface ratio, and tree-save/stream-buffer overlays (require boundary survey).",
        "Water/sewer tap availability vs county septic permit capacity (critical for ADUs, duplexes, and commercial change-of-use).",
        historic_unknown,
    ]
    if not zoning_code:
        unknowns.insert(0, "Parcel zoning_code is not yet populated for this county — verify official municipal/county zoning map first.")
    if is_sfha is None:
        unknowns.insert(0, "FEMA flood zone has not yet been spatially joined for this county — verify FEMA NFHL map before site design.")

    return {
        "canonical_id": canonical_id,
        "state_fips": state_fips,
        "county_fips": county_fips,
        "address": parcel.get("situs_address"),
        "city": parcel.get("situs_city"),
        "zoning_code": zoning_code,
        "zoning_jurisdiction_id": juris_id,
        "zoning_classification": zinfo,
        "parcel_snapshot": {
            "lot_sqft": lot_sqft,
            "building_sqft": bldg_sqft,
            "year_built": year_built,
            "land_use_desc": parcel.get("land_use_desc"),
            "fema_flood_zone": flood_zone,
            "is_sfha": is_sfha,
            "split_zoned": split_zoned,
            "permit_count": parcel.get("permit_count"),
            "assessed_total": float(parcel["assessed_total"]) if parcel.get("assessed_total") is not None else None,
            "is_historic_district": is_historic_district,
            "is_historic_landmark": is_historic_landmark,
            "historic_site_name": historic_site_name,
            "seismic_sdc": seismic_sdc,
            "seismic_sds": float(seismic["seismic_sds"]) if seismic.get("seismic_sds") is not None else None,
            "is_opportunity_zone": incentives.get("is_opportunity_zone"),
            "is_lihtc_qct": incentives.get("is_lihtc_qct"),
        },
        "rule_atlas_evaluations": rule_atlas_evals,
        "improvement_pathways": pathways,
        "unknowns_to_verify": unknowns,
        "code_corpus_note": (
            "Grounded in official NC OSFM State Building Code Amendments (2018/2020/2024), "
            "NC General Statutes (Ch. 143 Art. 9, Ch. 160D Art. 7 & 11), and municipal UDOs."
            if state_fips == "37"
            else "NC building code corpus is prioritized; verify state-specific building code adoption for non-NC parcels."
        ),
    }
