"""Strict Read-Only MCP Stdio Server for pzil (Zero Public HTTP Exposure).

Mirrors `bud-fox-capital/bfc/mcp/server.py`:
  - Pure JSON-RPC 2.0 over stdin/stdout via SSH Ed25519 tunnel:
      `ssh localhost docker exec -i pzil-worker pzil mcp-stdio`
  - Uses least-privilege `pzil_app` database role.
  - Records every `tools/call` into `ops.mcp_audit_log`.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, TextIO
from uuid import UUID

from pzil.analysis.improvements import analyze_parcel_improvements
from pzil.config import Settings
from pzil.db import Database
from pzil.queries import (
    evaluate_rule_atlas_from_db,
    find_comps,
    get_data_freshness,
    get_parcel_dossier,
    list_building_code_docs,
    resolve_owner_portfolio,
    search_building_codes,
    search_car_washes,
    search_contractors,
    search_listings,
    search_owner_portfolios,
    search_parcels,
    search_planned_projects,
    search_sales,
    search_tenants,
)
from pzil.rule_atlas.k1_screen import K1UnderwriteInputs, run_k1_teardown_screen

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "pzil-nc-readonly", "version": "0.1.0"}
MAX_TEXT_CHARS = 24_000


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, UUID):
        return str(obj)
    return str(obj)


def _safe_dumps(data: Any) -> str:
    text = json.dumps(data, default=_json_default, indent=2)
    if len(text) <= MAX_TEXT_CHARS:
        return text
    compact = json.dumps(data, default=_json_default, separators=(",", ":"))
    if len(compact) <= MAX_TEXT_CHARS:
        return compact
    # Structurally compact verbose Rule Atlas citations before ever falling back to preview truncation
    if isinstance(data, dict) and isinstance(data.get("evaluated_rules"), list):
        trimmed = dict(data)
        compact_rules = []
        for r in data["evaluated_rules"]:
            rc = dict(r)
            cites = rc.get("citations") or []
            rc["citations"] = [
                {
                    "section_id": c.get("section_id"),
                    "cite_url": c.get("cite_url"),
                    "quote": (c.get("quote") or "")[:200],
                }
                for c in cites[:2]
            ]
            if len(rc.get("explanation") or "") > 320:
                rc["explanation"] = rc["explanation"][:320] + "…"
            compact_rules.append(rc)
        trimmed["evaluated_rules"] = compact_rules
        trimmed["_citations_compacted"] = True
        cand = json.dumps(trimmed, default=_json_default, separators=(",", ":"))
        if len(cand) <= MAX_TEXT_CHARS:
            return cand
        # Ultra-compact mode for 40+ rule bundles (preserve every verdict, rule_id, family, outcome, receipt)
        trimmed["evaluated_rules"] = [
            {
                "rule_id": r.get("rule_id"),
                "family": r.get("family"),
                "outcome": r.get("outcome"),
                "severity": r.get("severity"),
                "review_status": r.get("review_status"),
                "explanation": (r.get("explanation") or "")[:140],
                "cite_urls": [c.get("cite_url") for c in (r.get("citations") or [])[:1] if c.get("cite_url")],
            }
            for r in data["evaluated_rules"]
        ]
        cand2 = json.dumps(trimmed, default=_json_default, separators=(",", ":"))
        if len(cand2) <= MAX_TEXT_CHARS:
            return cand2
    return json.dumps({"truncated": True, "preview": compact[: MAX_TEXT_CHARS - 120]}, separators=(",", ":"))


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "search_parcels",
        "description": "Search NC (or enabled regional) parcels by address, owner, county FIPS, ZIP, zoning, assessed value, lot size, absentee or FEMA flood status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "county_fips": {"type": "string"},
                "address": {"type": "string"},
                "owner": {"type": "string"},
                "zip5": {"type": "string"},
                "zoning_code": {"type": "string"},
                "min_value": {"type": "number"},
                "max_value": {"type": "number"},
                "min_lot_sqft": {"type": "number"},
                "absentee_only": {"type": "boolean", "default": False},
                "sfha_only": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "get_parcel_dossier",
        "description": "Get full parcel dossier by canonical_id including provenance dates, withheld fields, transfers/deeds, permits, code violations, zoning, FEMA flood, Census ACS tract context, and NC Identity Graph links.",
        "inputSchema": {
            "type": "object",
            "properties": {"canonical_id": {"type": "string"}},
            "required": ["canonical_id"],
        },
    },
    {
        "name": "find_comps",
        "description": "Find comparable single-parcel sales within radius (multi-parcel bundle transfers excluded).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "canonical_id": {"type": "string"},
                "radius_miles": {"type": "number", "default": 1.0},
                "days": {"type": "integer", "default": 365},
                "limit": {"type": "integer", "default": 15},
            },
            "required": ["canonical_id"],
        },
    },
    {
        "name": "evaluate_rule_atlas",
        "description": "Deterministically evaluate a zoning proposal (e.g. Charlotte or Raleigh single_family/duplex/triplex/quadraplex/adu) against compiled Rule Atlas bundles with verbatim ordinance citations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "jurisdiction_id": {"type": "string"},
                "project_type": {"type": "string"},
                "district": {"type": "string"},
                "inputs": {"type": "object"},
                "split_zoned": {"type": "boolean"},
                "overlays": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["jurisdiction_id", "project_type", "district", "inputs"],
        },
    },
    {
        "name": "screen_k1_teardown",
        "description": "Run deterministic Decimal residual-land-value (RLV) Charlotte K1 teardown screen (`teardown.rlv@1`).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lot_sqft": {"type": "number"},
                "asking_or_basis_usd": {"type": "number"},
                "est_arv_usd": {"type": "number"},
                "target_new_sqft": {"type": "number"},
                "build_cost_per_sqft": {"type": "number", "default": 225},
                "demo_and_site_usd": {"type": "number", "default": 35000},
                "fema_sfha": {"type": "boolean"},
                "split_zoned": {"type": "boolean"},
                "zoning_code": {"type": "string"},
            },
            "required": ["lot_sqft", "asking_or_basis_usd", "est_arv_usd", "target_new_sqft"],
        },
    },
    {
        "name": "resolve_owner_portfolio",
        "description": "Resolve an owner/LLC name into owned parcels and NC Identity Graph person links (SOS/voter/mailing evidence).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "owner_query": {"type": "string"},
                "state_fips": {"type": "string", "default": "37"},
                "limit": {"type": "integer", "default": 40},
            },
            "required": ["owner_query"],
        },
    },
    {
        "name": "list_building_codes",
        "description": "List ingested official state building code volumes & statutes (NC prioritized: NC OSFM 2018/2024 codes + G.S. 143/160D).",
        "inputSchema": {
            "type": "object",
            "properties": {"state_fips": {"type": "string", "default": "37"}},
        },
    },
    {
        "name": "search_building_codes",
        "description": "Full-text and section-number search across official NC State Building Code amendments (residential, building, fire, energy, mechanical, plumbing, existing_building, administrative) and NC General Statutes (G.S. 143 Art. 9, G.S. 160D Art. 7 & 11) with verbatim excerpts and source URLs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "state_fips": {"type": "string", "default": "37"},
                "code_family": {"type": "string"},
                "limit": {"type": "integer", "default": 12},
            },
            "required": ["query"],
        },
    },
    {
        "name": "analyze_parcel_improvements",
        "description": "AI-ready Zoning x Building Codes feasibility advisor: given a parcel canonical_id, evaluates what property or land improvements can be made (ADU, addition/renovation, teardown/new SFR/duplex/triplex, accessory structure/deck/pool permit exemptions, commercial/mixed-use buildout/change-of-occupancy, FEMA SFHA flood rules) with Rule Atlas verdicts and exact NC State Building Code, N.C.G.S. 143/160D, and municipal UDO citations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "canonical_id": {"type": "string"},
                "proposed_improvement": {"type": "string", "description": "Optional filter: adu, addition, teardown, duplex, deck, commercial, flood, or all"},
            },
            "required": ["canonical_id"],
        },
    },
    {
        "name": "search_listings",
        "description": "Search active and historical residential & commercial listings (asking price, lease rate, cap rate, listing agent/brokerage, address, MLS #, and matched parcel/owner/zoning).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "asset_class": {"type": "string", "description": "all, residential, commercial_all, commercial, industrial, retail, office, mixed_use, multifamily, land"},
                "listing_type": {"type": "string", "description": "all, for_sale, for_lease, auction"},
                "status": {"type": "string", "default": "active"},
                "address": {"type": "string"},
                "city": {"type": "string"},
                "agent": {"type": "string"},
                "min_price": {"type": "number"},
                "max_price": {"type": "number"},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "search_sales",
        "description": "Search official recorded county sales & deed transfers (NC prioritized: Mecklenburg, Wake, Buncombe, Durham) with price, date, deed book/page, grantor/grantee, and multi-parcel bundle safety.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "county_fips": {"type": "string"},
                "address": {"type": "string"},
                "party": {"type": "string", "description": "Grantor or grantee name"},
                "min_price": {"type": "number"},
                "max_price": {"type": "number"},
                "since_date": {"type": "string", "description": "YYYY-MM-DD"},
                "single_parcel_only": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "search_contractors",
        "description": "Search derived NC/SE contractor profiles built from 1.25M+ live building permits (volume, total valuation, counties active, new-construction vs renovation mix).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "query": {"type": "string", "description": "Contractor name substring"},
                "county_fips": {"type": "string"},
                "min_permits": {"type": "integer", "default": 5},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "search_owner_portfolios",
        "description": "Search multi-asset & institutional property owner portfolios across NC/SE parcels (total parcel count, assessed value, acreage, absentee ratio, institutional tier).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "query": {"type": "string", "description": "Owner/LLC name substring"},
                "owner_type": {"type": "string", "description": "individual, llc, corp, trust, gov, hoa"},
                "tier": {"type": "string", "description": "institutional, regional, multi_asset"},
                "min_parcels": {"type": "integer", "default": 5},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "search_tenants",
        "description": "Search parcel tenants/occupants across NC (Overture Maps Places + OSM) by brand or business name (e.g. McDonald's, Burger King, Starbucks), category, operating status (open/permanently_closed), city, or county, returning the matched parcel & landlord.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "query": {"type": "string", "description": "Brand or business name e.g. McDonald's, Burger King, Autobell"},
                "category": {"type": "string", "description": "Category e.g. fast_food_restaurant, car_wash, coffee_shop, self_storage"},
                "operating_status": {"type": "string", "default": "open", "description": "open, permanently_closed, temporarily_closed, or all"},
                "county_fips": {"type": "string"},
                "city": {"type": "string"},
                "matched_only": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "search_car_washes",
        "description": "Search the NC Car Wash Lifecycle, Format & Opening-Vintage Registry by status, format (express_tunnel, touch_free_iba, self_serve, gas_station_wash, full_service_hand, mobile_detail), and vintage_cohort (new_wave_2022_plus, boom_2017_2021, modern_2010_2016, legacy, planned).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "lifecycle_status": {"type": "string", "description": "active, non_operating, future_planned, or all"},
                "wash_format": {
                    "type": "string",
                    "description": "express_tunnel, touch_free_iba, touch_free, self_serve, gas_station_wash, full_service_hand, mobile_detail, or all",
                },
                "vintage_cohort": {
                    "type": "string",
                    "description": "new_wave_2022_plus, boom_2017_2021, modern_2010_2016, legacy, planned, or all",
                },
                "touch_free_only": {"type": "boolean", "default": False},
                "query": {"type": "string", "description": "Brand, name, or address filter"},
                "county_fips": {"type": "string"},
                "city": {"type": "string"},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "analyze_carwash_market",
        "description": "Analyze local car wash competitive dynamics & market share for a parcel trade area (radius_miles) or NC county: brand shares, HHI concentration, people-per-tunnel saturation, opening entry waves (2022+ vs 2017-2021 vs legacy), and recent entrants.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "canonical_id": {"type": "string", "description": "Optional parcel UUID for radius trade-area analysis"},
                "county_fips": {"type": "string", "description": "Optional 3-digit NC county FIPS (e.g. 119=Mecklenburg, 183=Wake)"},
                "radius_miles": {"type": "number", "default": 5.0},
            },
        },
    },
    {
        "name": "search_planned_projects",
        "description": "Search planned & active NC development projects (Charlotte Commercial/Rezonings/Subdivisions, Durham Development Cases, and statewide NC building permit pipeline) by category (car_wash, qsr_retail, multifamily, subdivision, industrial_logistics, rezoning) or keyword.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "category": {"type": "string", "description": "car_wash, qsr_retail, multifamily, subdivision, industrial_logistics, commercial_mixed, rezoning"},
                "query": {"type": "string", "description": "Project name, description, or developer keyword"},
                "county_fips": {"type": "string"},
                "since_date": {"type": "string", "description": "YYYY-MM-DD"},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "get_ai_deals",
        "description": "Retrieve high-conviction NC property deals & competitive car wash threat alerts produced by pzil's Dual-Graph Multi-Desk AI (with desk consensus scores, Bear Critic risks, and offer guidance).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision": {"type": "string", "default": "pending", "description": "pending, approved, watching, passed, or all"},
                "mandate_code": {"type": "string", "description": "Optional mandate filter e.g. nc_carwash_ops"},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "get_ai_morning_briefing",
        "description": "Fetch today's NC Property Intelligence AI Morning Briefing with radar signal counts and top deals.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_ai_desk_calibration",
        "description": "Inspect Phase 4 Closed-Loop Learning desk calibration metrics: provenance verification rate, directional hit rate, confidence averages, and suggested consensus weights across all specialist desks.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_owner_network",
        "description": "Inspect the evidence-backed Owner Identity & Knowledge Graph for any parcel: reversible sister-LLC cluster, veil-pierced principals (with voter age/status & evidence tier), SBA 504/7(a) + CMBS + SEC Form D financing/syndication, 24-month buy/sell velocity, and seller motivation score.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "canonical_id": {"type": "string", "description": "Parcel canonical UUID"},
            },
            "required": ["canonical_id"],
        },
    },
    {
        "name": "get_fdic_bank_market_share",
        "description": "Retrieve official FDIC Summary of Deposits bank market share %, branch counts, total deposits, county Deposit HHI, and 3-year deposit CAGR for any NC county (or county_fips='000' for statewide).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "county_fips": {"type": "string", "default": "000", "description": "3-digit county FIPS (e.g. 119=Mecklenburg, 183=Wake) or 000 for statewide"},
                "limit": {"type": "integer", "default": 15},
            },
        },
    },
    {
        "name": "search_corporate_buyers",
        "description": "Search institutional, private-equity SFR landlord (Invitation Homes, AMH, FirstKey/Cerberus, Progress, Tricon), homebuilder (D.R. Horton, Lennar, Pulte), retail/QSR expander (Wawa, Sheetz, QuikTrip), self-storage REIT, car wash roll-up, and hyperscale tech shell-LLC rollups & 12-month NC acquisition velocity.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "sfr_pe_landlord, homebuilder_landbank, carwash_rollup, self_storage_reit, retail_qsr_expansion, industrial_hyperscale, multifamily_reit, or all",
                },
                "query": {"type": "string", "description": "Parent company, ticker, or shell LLC substring"},
                "limit": {"type": "integer", "default": 25},
            },
        },
    },
    {
        "name": "analyze_self_storage_market",
        "description": "Analyze NC self-storage supply & demand (NRSF per capita, planned pipeline NRSF, brand market share & HHI, and public REIT PSA/EXR/CUBE benchmarks) for a parcel trade area or county.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "state_fips": {"type": "string", "default": "37"},
                "canonical_id": {"type": "string"},
                "county_fips": {"type": "string"},
                "radius_miles": {"type": "number", "default": 3.0},
            },
        },
    },
    {
        "name": "get_public_sector_benchmarks",
        "description": "Retrieve distilled 10-year SEC 10-K/10-Q & earnings call transcript benchmarks synced read-only from an optional SEC warehouse across 24 public real estate tickers: car wash operators (MCW, DRVN), net-lease REITs (EPRT, GTY, FCPT, NNN), self-storage REITs (PSA, EXR, CUBE, NSA, UHAL), industrial/warehouse CRE REITs (PLD, EGP, STAG, FR), retail NNN REITs (O, KIM), homebuilders (DHI, LEN, PHM), and SFR/multifamily REITs (INVH, AMH, MAA, CPT).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "re_sector": {
                    "type": "string",
                    "description": "car_wash_operator, car_wash_net_lease_reit, self_storage_reit, industrial_cre_reit, retail_nnn_reit, homebuilder, sfr_landlord_reit, multifamily_reit, or all",
                },
                "ticker": {"type": "string"},
            },
        },
    },
    {
        "name": "screen_by_investment_strategy",
        "description": "Screen & rank NC opportunities under one of 10 investment strategies: carwash_express, carwash_self_serve_tf, self_storage, section8_cashflow, tax_credit_dev, path_of_growth_land, fix_and_flip, large_building_cre_rental, multifamily_value_add, or distressed_off_market.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "strategy_code": {"type": "string"},
                "state_fips": {"type": "string", "default": "37"},
                "county_fips": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["strategy_code"],
        },
    },
    {
        "name": "get_parcel_rent_and_tax_incentives",
        "description": "Compute ZIP-level FY2027 HUD Section 8 SAFMR (100% & 110% PHA voucher) gross yields, DSCR, Section 8 vs market spread, PE SFR presence, and stacked Federal+NC tax incentives (OZ, QCT, 2025 DDA 30% LIHTC boost, Historic 40-45%, NC Commerce Tier 1/2) plus nearby NCDOT STIP projects.",
        "inputSchema": {
            "type": "object",
            "properties": {"canonical_id": {"type": "string"}},
            "required": ["canonical_id"],
        },
    },
    {
        "name": "get_data_freshness",
        "description": "Inspect active state builds, source registry health, and loaded Rule Atlas bundles.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class PzilMcpServer:
    def __init__(self, db: Database, *, handle: str = "local") -> None:
        self._db = db
        self._handle = handle
        self._handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "search_parcels": self._t_search_parcels,
            "get_parcel_dossier": self._t_get_parcel_dossier,
            "find_comps": self._t_find_comps,
            "evaluate_rule_atlas": self._t_evaluate_rule_atlas,
            "screen_k1_teardown": self._t_screen_k1_teardown,
            "resolve_owner_portfolio": self._t_resolve_owner_portfolio,
            "list_building_codes": self._t_list_building_codes,
            "search_building_codes": self._t_search_building_codes,
            "analyze_parcel_improvements": self._t_analyze_parcel_improvements,
            "search_listings": self._t_search_listings,
            "search_sales": self._t_search_sales,
            "search_contractors": self._t_search_contractors,
            "search_owner_portfolios": self._t_search_owner_portfolios,
            "search_tenants": self._t_search_tenants,
            "search_car_washes": self._t_search_car_washes,
            "analyze_carwash_market": self._t_analyze_carwash_market,
            "search_planned_projects": self._t_search_planned_projects,
            "get_ai_deals": self._t_get_ai_deals,
            "get_ai_morning_briefing": self._t_get_ai_morning_briefing,
            "get_ai_desk_calibration": self._t_get_ai_desk_calibration,
            "get_owner_network": self._t_get_owner_network,
            "get_fdic_bank_market_share": self._t_get_fdic_bank_market_share,
            "search_corporate_buyers": self._t_search_corporate_buyers,
            "analyze_self_storage_market": self._t_analyze_self_storage_market,
            "get_public_sector_benchmarks": self._t_get_public_sector_benchmarks,
            "screen_by_investment_strategy": self._t_screen_by_investment_strategy,
            "get_parcel_rent_and_tax_incentives": self._t_get_parcel_rent_and_tax_incentives,
            "get_data_freshness": self._t_get_data_freshness,
        }

    def _t_search_parcels(self, a: dict[str, Any]) -> Any:
        return search_parcels(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            county_fips=a.get("county_fips"),
            address=a.get("address"),
            owner=a.get("owner"),
            zip5=a.get("zip5"),
            zoning_code=a.get("zoning_code"),
            min_value=a.get("min_value"),
            max_value=a.get("max_value"),
            min_lot_sqft=a.get("min_lot_sqft"),
            absentee_only=bool(a.get("absentee_only", False)),
            sfha_only=bool(a.get("sfha_only", False)),
            limit=int(a.get("limit", 25)),
        )

    def _t_get_parcel_dossier(self, a: dict[str, Any]) -> Any:
        return get_parcel_dossier(self._db, str(a["canonical_id"])) or {"error": "Parcel not found"}

    def _t_find_comps(self, a: dict[str, Any]) -> Any:
        return find_comps(
            self._db,
            str(a["canonical_id"]),
            radius_miles=float(a.get("radius_miles", 1.0)),
            days=int(a.get("days", 365)),
            limit=int(a.get("limit", 15)),
        )

    def _t_evaluate_rule_atlas(self, a: dict[str, Any]) -> Any:
        return evaluate_rule_atlas_from_db(
            self._db,
            jurisdiction_id=str(a["jurisdiction_id"]),
            project_type=str(a["project_type"]),
            district=a.get("district"),
            inputs=dict(a.get("inputs") or {}),
            split_zoned=a.get("split_zoned"),
            overlays=a.get("overlays"),
            save_receipt=False,
        )

    def _t_screen_k1_teardown(self, a: dict[str, Any]) -> Any:
        inp = K1UnderwriteInputs(
            lot_sqft=Decimal(str(a["lot_sqft"])) if a.get("lot_sqft") is not None else None,
            asking_or_basis_usd=Decimal(str(a["asking_or_basis_usd"])) if a.get("asking_or_basis_usd") is not None else None,
            est_arv_usd=Decimal(str(a["est_arv_usd"])) if a.get("est_arv_usd") is not None else None,
            target_new_sqft=Decimal(str(a["target_new_sqft"])) if a.get("target_new_sqft") is not None else None,
            build_cost_per_sqft=Decimal(str(a.get("build_cost_per_sqft", 225))),
            demo_and_site_usd=Decimal(str(a.get("demo_and_site_usd", 35000))),
            fema_sfha=a.get("fema_sfha"),
            split_zoned=a.get("split_zoned"),
            zoning_code=a.get("zoning_code"),
        )
        return run_k1_teardown_screen(inp)

    def _t_resolve_owner_portfolio(self, a: dict[str, Any]) -> Any:
        return resolve_owner_portfolio(
            self._db,
            str(a["owner_query"]),
            state_fips=str(a.get("state_fips", "37")),
            limit=int(a.get("limit", 40)),
        )

    def _t_list_building_codes(self, a: dict[str, Any]) -> Any:
        return list_building_code_docs(self._db, state_fips=str(a.get("state_fips", "37")))

    def _t_search_building_codes(self, a: dict[str, Any]) -> Any:
        return search_building_codes(
            self._db,
            str(a["query"]),
            state_fips=str(a.get("state_fips", "37")),
            code_family=a.get("code_family"),
            limit=int(a.get("limit", 12)),
        )

    def _t_analyze_parcel_improvements(self, a: dict[str, Any]) -> Any:
        return analyze_parcel_improvements(
            self._db,
            str(a["canonical_id"]),
            proposed_improvement=a.get("proposed_improvement"),
        ) or {"error": "Parcel not found"}

    def _t_search_listings(self, a: dict[str, Any]) -> Any:
        return search_listings(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            asset_class=a.get("asset_class"),
            listing_type=a.get("listing_type"),
            status=a.get("status", "active"),
            address=a.get("address"),
            city=a.get("city"),
            agent=a.get("agent"),
            min_price=a.get("min_price"),
            max_price=a.get("max_price"),
            limit=int(a.get("limit", 25)),
        )

    def _t_search_sales(self, a: dict[str, Any]) -> Any:
        return search_sales(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            county_fips=a.get("county_fips"),
            address=a.get("address"),
            party=a.get("party"),
            min_price=a.get("min_price"),
            max_price=a.get("max_price"),
            since_date=a.get("since_date"),
            single_parcel_only=bool(a.get("single_parcel_only", False)),
            limit=int(a.get("limit", 25)),
        )

    def _t_search_contractors(self, a: dict[str, Any]) -> Any:
        return search_contractors(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            query=a.get("query"),
            county_fips=a.get("county_fips"),
            min_permits=int(a.get("min_permits", 5)),
            limit=int(a.get("limit", 25)),
        )

    def _t_search_owner_portfolios(self, a: dict[str, Any]) -> Any:
        return search_owner_portfolios(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            query=a.get("query"),
            owner_type=a.get("owner_type"),
            tier=a.get("tier"),
            min_parcels=int(a.get("min_parcels", 5)),
            limit=int(a.get("limit", 25)),
        )

    def _t_search_tenants(self, a: dict[str, Any]) -> Any:
        return search_tenants(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            query=a.get("query"),
            category=a.get("category"),
            operating_status=str(a.get("operating_status", "open")),
            county_fips=a.get("county_fips"),
            city=a.get("city"),
            matched_only=bool(a.get("matched_only", False)),
            limit=int(a.get("limit", 25)),
        )

    def _t_search_car_washes(self, a: dict[str, Any]) -> Any:
        return search_car_washes(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            lifecycle_status=a.get("lifecycle_status"),
            wash_format=a.get("wash_format"),
            vintage_cohort=a.get("vintage_cohort"),
            touch_free_only=bool(a.get("touch_free_only", False)),
            query=a.get("query"),
            county_fips=a.get("county_fips"),
            city=a.get("city"),
            limit=int(a.get("limit", 25)),
        )

    def _t_analyze_carwash_market(self, a: dict[str, Any]) -> Any:
        from pzil.analysis.carwash_vintage import analyze_carwash_market_dynamics

        return analyze_carwash_market_dynamics(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            canonical_id=a.get("canonical_id"),
            county_fips=a.get("county_fips"),
            radius_miles=float(a.get("radius_miles", 5.0)),
        )

    def _t_search_planned_projects(self, a: dict[str, Any]) -> Any:
        return search_planned_projects(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            category=a.get("category"),
            query=a.get("query"),
            county_fips=a.get("county_fips"),
            since_date=a.get("since_date"),
            limit=int(a.get("limit", 25)),
        )

    def _t_get_ai_deals(self, a: dict[str, Any]) -> Any:
        dec = str(a.get("decision") or "pending").strip().lower()
        mcode = a.get("mandate_code")
        lim = max(1, min(int(a.get("limit", 15)), 50))
        clauses = ["1=1"]
        params: list[Any] = []
        if dec != "all":
            clauses.append("a.decision = %s")
            params.append(dec)
        if mcode:
            clauses.append("a.mandate_code = %s")
            params.append(str(mcode).strip())
        params.append(lim)
        with self._db.connection() as conn:
            return conn.execute(
                f"""
                SELECT
                    a.id, a.exploration_id, a.canonical_id::text AS canonical_id, a.mandate_code,
                    a.action_type, a.headline, a.consensus_score::float8 AS consensus_score,
                    a.desks_aligned, a.offer_guidance, a.bear_summary, a.decision, a.decision_reason,
                    p.situs_address, p.situs_city, p.owner_name, pi.direct_vpd
                FROM ai.deal_approvals AS a
                LEFT JOIN core.parcels AS p ON p.canonical_id = a.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = a.canonical_id
                WHERE {' AND '.join(clauses)}
                ORDER BY a.consensus_score DESC, a.created_at DESC
                LIMIT %s
                """,
                params,
            ).fetchall()

    def _t_get_ai_morning_briefing(self, _: dict[str, Any]) -> Any:
        with self._db.connection() as conn:
            row = conn.execute(
                "SELECT briefing_date, headline, summary_md, stats, top_deals, created_at FROM ai.morning_briefings ORDER BY briefing_date DESC LIMIT 1"
            ).fetchone()
            return row or {"status": "No morning briefing generated yet"}

    def _t_get_ai_desk_calibration(self, _: dict[str, Any]) -> Any:
        with self._db.connection() as conn:
            return conn.execute(
                """
                SELECT c.desk_code, d.name, d.lab_family, c.total_verdicts,
                       c.provenance_rate_pct::float8 AS provenance_rate_pct,
                       c.scored_outcomes, c.hit_rate_pct::float8 AS hit_rate_pct,
                       c.avg_confidence::float8 AS avg_confidence,
                       c.suggested_weight::float8 AS suggested_weight, c.calibrated_at
                FROM ai.desk_calibration AS c
                JOIN ai.desk_registry AS d ON d.code = c.desk_code
                ORDER BY c.desk_code
                """
            ).fetchall()

    def _t_get_owner_network(self, a: dict[str, Any]) -> Any:
        from pzil.queries import get_owner_network

        return get_owner_network(self._db, str(a["canonical_id"]))

    def _t_get_fdic_bank_market_share(self, a: dict[str, Any]) -> Any:
        st = str(a.get("state_fips", "37")).strip().zfill(2)
        cf = str(a.get("county_fips", "000")).strip().zfill(3)
        lim = max(1, min(int(a.get("limit", 15)), 50))
        with self._db.connection() as conn:
            return conn.execute(
                """
                SELECT cert, institution_name, branch_count, total_deposits_usd,
                       market_share_pct::float8 AS market_share_pct,
                       county_total_deposits_usd, county_hhi,
                       deposits_3y_cagr_pct::float8 AS deposits_3y_cagr_pct,
                       rank_in_county, sod_year
                FROM enrichment.fdic_bank_market_share
                WHERE state_fips = %s AND county_fips = %s
                ORDER BY rank_in_county ASC
                LIMIT %s
                """,
                (st, cf, lim),
            ).fetchall()

    def _t_search_corporate_buyers(self, a: dict[str, Any]) -> Any:
        cat = a.get("category")
        q = a.get("query")
        lim = max(1, min(int(a.get("limit", 25)), 60))
        clauses = ["parcel_count > 0"]
        params: list[Any] = []
        if cat and str(cat).lower() != "all":
            clauses.append("category = %s")
            params.append(str(cat).strip().lower())
        if q and str(q).strip():
            pat = f"%{str(q).strip()}%"
            clauses.append("(parent_name ILIKE %s OR COALESCE(ticker, '') ILIKE %s OR sample_entities_json::text ILIKE %s)")
            params.extend([pat, pat, pat])
        params.append(lim)
        with self._db.connection() as conn:
            return conn.execute(
                f"""
                SELECT parent_code, parent_name, category, ticker, headquarters,
                       parcel_count, entity_variant_count, counties_count,
                       total_assessed_usd, total_acres::float8 AS total_acres,
                       acquisitions_12m, acquisitions_12m_usd,
                       top_counties_json, sample_entities_json
                FROM identity.corporate_parents
                WHERE {' AND '.join(clauses)}
                ORDER BY parcel_count DESC
                LIMIT %s
                """,
                params,
            ).fetchall()

    def _t_analyze_self_storage_market(self, a: dict[str, Any]) -> Any:
        from pzil.collect.self_storage import analyze_self_storage_market

        return analyze_self_storage_market(
            self._db,
            state_fips=str(a.get("state_fips", "37")),
            canonical_id=a.get("canonical_id"),
            county_fips=a.get("county_fips"),
            radius_miles=float(a.get("radius_miles", 3.0)),
        )

    def _t_get_public_sector_benchmarks(self, a: dict[str, Any]) -> Any:
        sec = a.get("re_sector")
        tkr = a.get("ticker")
        clauses = ["1=1"]
        params: list[Any] = []
        if sec and str(sec).lower() != "all":
            clauses.append("re_sector = %s")
            params.append(str(sec).strip().lower())
        if tkr and str(tkr).strip():
            clauses.append("ticker = %s")
            params.append(str(tkr).strip().upper())
        with self._db.connection() as conn:
            return conn.execute(
                f"""
                SELECT ticker, company_name, re_sector, filings_10k_count, filings_10q_count,
                       transcripts_count, latest_transcript_date::text AS latest_transcript_date,
                       latest_tone_score::float8 AS latest_tone_score, guidance_raised_flag,
                       key_quotes_json, sector_metrics_json
                FROM enrichment.public_sector_intel
                WHERE {' AND '.join(clauses)}
                ORDER BY re_sector, ticker
                """,
                params,
            ).fetchall()

    def _t_screen_by_investment_strategy(self, a: dict[str, Any]) -> Any:
        from pzil.analysis.strategies import screen_by_strategy

        return screen_by_strategy(
            self._db,
            strategy_code=str(a["strategy_code"]),
            state_fips=str(a.get("state_fips", "37")),
            county_fips=a.get("county_fips"),
            limit=int(a.get("limit", 20)),
        )

    def _t_get_parcel_rent_and_tax_incentives(self, a: dict[str, Any]) -> Any:
        from pzil.analysis.strategies import compute_parcel_rent_and_incentives

        return compute_parcel_rent_and_incentives(self._db, str(a["canonical_id"]))

    def _t_get_data_freshness(self, _: dict[str, Any]) -> Any:
        return get_data_freshness(self._db)

    def _audit(self, tool_name: str, args: dict[str, Any], latency_ms: int, status: str, err: str | None = None) -> None:
        try:
            with self._db.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO ops.mcp_audit_log (tool_name, caller_handle, args_sanitized, latency_ms, status, error_message)
                    VALUES (%s, %s, %s::jsonb, %s, %s, %s)
                    """,
                    (tool_name, self._handle, json.dumps(args, default=str), latency_ms, status, err),
                )
                conn.commit()
        except Exception:
            pass

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method")
        req_id = req.get("id")

        if method == "notifications/initialized":
            return None
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": SERVER_INFO,
                },
            }
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_SCHEMAS}}
        if method == "tools/call":
            params = req.get("params") or {}
            name = str(params.get("name") or "")
            args = dict(params.get("arguments") or {})
            fn = self._handlers.get(name)
            if not fn:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unknown tool: {name}"}}
            t0 = time.monotonic()
            try:
                out = fn(args)
                ms = int((time.monotonic() - t0) * 1000)
                self._audit(name, args, ms, "ok")
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": _safe_dumps(out)}]},
                }
            except Exception as exc:
                ms = int((time.monotonic() - t0) * 1000)
                self._audit(name, args, ms, "error", str(exc))
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"isError": True, "content": [{"type": "text", "text": f"Error: {exc}"}]},
                }
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Unsupported method: {method}"}}

    def serve_stdio(self, inp: TextIO = sys.stdin, out: TextIO = sys.stdout) -> None:
        for line in inp:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                continue
            resp = self.handle_request(req)
            if resp is not None:
                out.write(json.dumps(resp, default=_json_default) + "\n")
                out.flush()


def run_mcp_stdio(settings: Settings, *, handle: str = "local") -> None:
    db = Database.from_settings(settings, role="app", max_size=4)
    try:
        PzilMcpServer(db, handle=handle).serve_stdio()
    finally:
        db.close()
