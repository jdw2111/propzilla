"""Verified Real Estate Evidence Packet Builder & Frozen SHA-256 Snapshot Store.

Builds a single ground-truth JSON evidence packet from live PostgreSQL/PostGIS tables
for any parcel (dossier, 1-3 mi comps, 1/3/5 mi car wash trade-area competition,
nearby planned projects, zoning x NC building code feasibility, ownership history)
and persists it immutably to `ai.evidence_snapshots` so specialist desks can NEVER
hallucinate numbers.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pzil.analysis.carwash_vintage import analyze_carwash_market_dynamics
from pzil.analysis.improvements import analyze_parcel_improvements
from pzil.analysis.strategies import compute_parcel_rent_and_incentives
from pzil.collect.self_storage import analyze_self_storage_market
from pzil.db import Database
from pzil.queries import find_comps, get_owner_network, get_parcel_dossier


def build_and_store_parcel_snapshot(
    db: Database,
    canonical_id: str,
    *,
    mandate_code: str = "nc_carwash_ops",
) -> tuple[str, dict[str, Any]]:
    """Builds a comprehensive, SQL-grounded property packet, updates Graph A relations, and freezes SHA-256 receipt."""
    dossier = get_parcel_dossier(db, canonical_id)
    if not dossier:
        raise ValueError(f"Parcel {canonical_id} not found")

    p = dossier["parcel"]
    lat = p.get("latitude")
    lon = p.get("longitude")

    # 1. Sales Comps within 2.5 miles (last 3 years, single-parcel arms-length)
    comps = find_comps(db, canonical_id, radius_miles=2.5, days=1095, limit=10)

    # 2. Zoning x NC Building Code Improvement Analysis
    improvements = analyze_parcel_improvements(db, canonical_id, proposed_improvement="commercial car wash / retail")

    # 2b. Evidence-backed Owner Knowledge Graph packet (sister LLCs, principals+age, SBA/CMBS/Form D, velocity)
    try:
        owner_network = get_owner_network(db, canonical_id)
    except Exception:
        owner_network = {}

    # 3. Format-Aware & Vintage-Aware Trade-Area Car Wash Competition (1 mi, 3 mi, 5 mi) + Market Share Dynamics
    carwash_trade_area: dict[str, Any] = {
        "subject_wash_format": None,
        "subject_is_touch_free": False,
        "subject_has_fuel_ust": False,
        "subject_opened_year": None,
        "subject_opened_is_pre_2014": False,
        "subject_vintage_cohort": None,
        "active_within_1mi": 0,
        "active_within_3mi": 0,
        "active_within_5mi": 0,
        "tunnels_within_1mi": 0,
        "tunnels_within_3mi": 0,
        "tunnels_within_5mi": 0,
        "tunnels_opened_2022_plus_3mi": 0,
        "tunnels_opened_2017_2021_3mi": 0,
        "newest_tunnel_within_3mi_year": None,
        "touch_free_within_3mi": 0,
        "self_serve_within_3mi": 0,
        "gas_station_within_3mi": 0,
        "hand_mobile_within_3mi": 0,
        "dark_within_3mi": 0,
        "planned_within_3mi": 0,
        "planned_tunnels_within_3mi": 0,
        "nearest_washes": [],
        "market_dynamics_5mi": {},
    }
    nearby_projects: list[dict[str, Any]] = []

    if lat is not None and lon is not None:
        try:
            md5 = analyze_carwash_market_dynamics(
                db, state_fips=str(p["state_fips"]), canonical_id=canonical_id, radius_miles=5.0
            )
            carwash_trade_area["market_dynamics_5mi"] = {
                "population_5mi": md5.get("population_estimate"),
                "demand_saturation": md5.get("demand_saturation"),
                "tunnel_market_share": md5.get("tunnel_market_share"),
                "tunnel_vintage_cohorts": (md5.get("competitive_dynamics") or {}).get("tunnel_vintage_cohorts"),
                "newest_tunnel_year": (md5.get("competitive_dynamics") or {}).get("newest_tunnel_year"),
                "median_tunnel_year": (md5.get("competitive_dynamics") or {}).get("median_tunnel_year"),
                "median_self_serve_year": (md5.get("competitive_dynamics") or {}).get("median_self_serve_year"),
            }
        except Exception:
            pass

        with db.connection() as conn:
            cw_rows = conn.execute(
                """
                SELECT
                    cw.carwash_uid, cw.canonical_id::text AS canonical_id,
                    cw.lifecycle_status, cw.status_evidence, cw.name, cw.brand_name,
                    cw.wash_format, cw.is_touch_free, cw.has_fuel_ust,
                    cw.opened_year, cw.opened_is_pre_2014, cw.opened_source, cw.vintage_cohort,
                    cw.address, cw.city, cw.permit_number, cw.permit_date::text AS permit_date,
                    pi.direct_vpd,
                    ROUND((ST_Distance(cw.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2) AS dist_mi
                FROM enrichment.car_washes AS cw
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
                WHERE cw.state_fips = %s
                  AND cw.geom IS NOT NULL
                  AND ST_DWithin(cw.geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 8047)
                ORDER BY dist_mi ASC
                LIMIT 35
                """,
                (lon, lat, p["state_fips"], lon, lat),
            ).fetchall()

            for r in cw_rows:
                dmi = float(r["dist_mi"] or 99)
                fmt = str(r.get("wash_format") or "unknown")
                tf = bool(r.get("is_touch_free"))
                ust = bool(r.get("has_fuel_ust"))
                oy = r.get("opened_year")
                pre14 = bool(r.get("opened_is_pre_2014"))
                vc = str(r.get("vintage_cohort") or "unknown")
                is_self = r["canonical_id"] == canonical_id
                if is_self:
                    carwash_trade_area["subject_wash_format"] = fmt
                    carwash_trade_area["subject_is_touch_free"] = tf
                    carwash_trade_area["subject_has_fuel_ust"] = ust
                    carwash_trade_area["subject_opened_year"] = int(oy) if oy else None
                    carwash_trade_area["subject_opened_is_pre_2014"] = pre14
                    carwash_trade_area["subject_vintage_cohort"] = vc
                    continue
                st = r["lifecycle_status"]
                if st == "active":
                    if fmt == "mobile_detail":
                        if dmi <= 3.0:
                            carwash_trade_area["hand_mobile_within_3mi"] += 1
                    else:
                        if dmi <= 1.0:
                            carwash_trade_area["active_within_1mi"] += 1
                        if dmi <= 3.0:
                            carwash_trade_area["active_within_3mi"] += 1
                        if dmi <= 5.0:
                            carwash_trade_area["active_within_5mi"] += 1
                        if fmt == "express_tunnel":
                            if dmi <= 1.0:
                                carwash_trade_area["tunnels_within_1mi"] += 1
                            if dmi <= 3.0:
                                carwash_trade_area["tunnels_within_3mi"] += 1
                                if vc == "new_wave_2022_plus":
                                    carwash_trade_area["tunnels_opened_2022_plus_3mi"] += 1
                                elif vc == "boom_2017_2021":
                                    carwash_trade_area["tunnels_opened_2017_2021_3mi"] += 1
                                if oy and not pre14:
                                    cur_max = carwash_trade_area["newest_tunnel_within_3mi_year"]
                                    if cur_max is None or int(oy) > cur_max:
                                        carwash_trade_area["newest_tunnel_within_3mi_year"] = int(oy)
                            if dmi <= 5.0:
                                carwash_trade_area["tunnels_within_5mi"] += 1
                        elif dmi <= 3.0:
                            if fmt == "self_serve":
                                carwash_trade_area["self_serve_within_3mi"] += 1
                            elif fmt == "gas_station_wash":
                                carwash_trade_area["gas_station_within_3mi"] += 1
                            elif fmt == "full_service_hand":
                                carwash_trade_area["hand_mobile_within_3mi"] += 1
                        if dmi <= 3.0 and (fmt == "touch_free_iba" or tf):
                            carwash_trade_area["touch_free_within_3mi"] += 1
                elif st == "non_operating" and dmi <= 3.0:
                    carwash_trade_area["dark_within_3mi"] += 1
                elif st == "future_planned" and dmi <= 3.0:
                    carwash_trade_area["planned_within_3mi"] += 1
                    if fmt == "express_tunnel":
                        carwash_trade_area["planned_tunnels_within_3mi"] += 1

                if len(carwash_trade_area["nearest_washes"]) < 12:
                    carwash_trade_area["nearest_washes"].append(
                        {
                            "name": r["brand_name"] or r["name"],
                            "status": st,
                            "wash_format": fmt,
                            "is_touch_free": tf,
                            "has_fuel_ust": ust,
                            "opened_year": int(oy) if oy else None,
                            "opened_is_pre_2014": pre14,
                            "vintage_cohort": vc,
                            "dist_mi": dmi,
                            "address": r["address"],
                            "city": r["city"],
                            "vpd": r["direct_vpd"],
                            "permit_number": r["permit_number"],
                            "permit_date": r["permit_date"],
                        }
                    )

                # Write Graph A spatial competitor edges into ai.parcel_relations (skip mobile detailers!)
                if r["canonical_id"] and dmi <= 3.0 and st in ("active", "future_planned") and fmt != "mobile_detail":
                    rel_kind = "competing_carwash" if st == "active" else "planned_carwash_threat"
                    conn.execute(
                        """
                        INSERT INTO ai.parcel_relations (src_canonical_id, dst_canonical_id, rel, distance_mi, metadata)
                        VALUES (%s::uuid, %s::uuid, %s, %s, %s::jsonb)
                        ON CONFLICT (src_canonical_id, rel, dst_canonical_id) DO UPDATE SET
                            distance_mi = EXCLUDED.distance_mi, metadata = EXCLUDED.metadata
                        """,
                        (
                            canonical_id,
                            r["canonical_id"],
                            rel_kind,
                            dmi,
                            json.dumps(
                                {
                                    "name": r["brand_name"] or r["name"],
                                    "status": st,
                                    "wash_format": fmt,
                                    "is_touch_free": tf,
                                }
                            ),
                        ),
                    )

            # Write top comp_sale edges into Graph A ai.parcel_relations
            for cp in comps[:6]:
                if cp.get("canonical_id") and cp["canonical_id"] != canonical_id:
                    conn.execute(
                        """
                        INSERT INTO ai.parcel_relations (src_canonical_id, dst_canonical_id, rel, distance_mi, metadata)
                        VALUES (%s::uuid, %s::uuid, 'comp_sale', %s, %s::jsonb)
                        ON CONFLICT (src_canonical_id, rel, dst_canonical_id) DO UPDATE SET
                            distance_mi = EXCLUDED.distance_mi, metadata = EXCLUDED.metadata
                        """,
                        (
                            canonical_id,
                            cp["canonical_id"],
                            cp.get("distance_miles"),
                            json.dumps(
                                {
                                    "sale_date": str(cp.get("last_sale_date") or ""),
                                    "sale_price": float(cp["last_sale_price"]) if cp.get("last_sale_price") else None,
                                }
                            ),
                        ),
                    )

            nearby_projects = [
                dict(x)
                for x in conn.execute(
                    """
                    SELECT
                        project_name, project_category, project_status, project_source,
                        COALESCE(submitted_date, status_date)::text AS dt,
                        valuation::float8 AS valuation, applicant_or_developer,
                        ROUND((ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography) / 1609.344)::numeric, 2) AS dist_mi
                    FROM enrichment.planned_projects
                    WHERE state_fips = %s
                      AND geom IS NOT NULL
                      AND ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography, 3219)
                    ORDER BY COALESCE(submitted_date, status_date) DESC NULLS LAST, valuation DESC NULLS LAST
                    LIMIT 12
                    """,
                    (lon, lat, p["state_fips"], lon, lat),
                ).fetchall()
            ]
            conn.commit()

    # 4. Section 8 SAFMR Rental Yields, Stacked Tax Incentives, Self-Storage 3mi NRSF & Public Sector Benchmarks
    try:
        rent_and_incentives = compute_parcel_rent_and_incentives(db, canonical_id)
    except Exception:
        rent_and_incentives = {}

    storage_3mi: dict[str, Any] = {}
    if lat is not None and lon is not None and ("storage" in mandate_code or "land" in mandate_code):
        try:
            storage_3mi = analyze_self_storage_market(
                db, state_fips=str(p["state_fips"]), canonical_id=canonical_id, radius_miles=3.0
            )
        except Exception:
            storage_3mi = {}

    public_benchmarks: list[dict[str, Any]] = []
    try:
        sector_filter = (
            ("self_storage_reit",)
            if "storage" in mandate_code
            else (
                ("industrial_cre_reit", "retail_nnn_reit")
                if "cre" in mandate_code or "building" in mandate_code
                else (
                    ("homebuilder", "sfr_landlord_reit")
                    if "flip" in mandate_code or "growth" in mandate_code
                    else (
                        ("sfr_landlord_reit", "multifamily_reit")
                        if ("section8" in mandate_code or "tax_credit" in mandate_code or "multifamily" in mandate_code)
                        else ("car_wash_operator", "car_wash_net_lease_reit")
                    )
                )
            )
        )
        with db.connection() as conn:
            public_benchmarks = [
                dict(x)
                for x in conn.execute(
                    """
                    SELECT ticker, company_name, re_sector,
                           latest_transcript_date::text AS latest_date,
                           latest_tone_score::float8 AS tone_score,
                           guidance_raised_flag, sector_metrics_json
                    FROM enrichment.public_sector_intel
                    WHERE re_sector = ANY(%s)
                    ORDER BY ticker
                    """,
                    (list(sector_filter),),
                ).fetchall()
            ]
    except Exception:
        public_benchmarks = []

    macro_rates: dict[str, Any] = {}
    try:
        with db.connection() as conn:
            for mr in conn.execute(
                "SELECT series_id, label, obs_date::text AS obs_date, value_num::float8 AS value_num, unit FROM enrichment.macro_financing_rates"
            ).fetchall():
                macro_rates[mr["series_id"]] = dict(mr)
    except Exception:
        macro_rates = {}

    # Strip heavy polygon geometry from snapshot so LLM prompts stay crisp & token-efficient
    parcel_clean = {k: v for k, v in p.items() if k != "geom_geojson"}
    packet: dict[str, Any] = {
        "mandate_code": mandate_code,
        "parcel": parcel_clean,
        "enrichment": dossier.get("enrichment") or {},
        "occupants": (dossier.get("occupants") or [])[:10],
        "listings": (dossier.get("listings") or [])[:5],
        "ownership_history": (dossier.get("ownership_history") or [])[:12],
        "permits": (dossier.get("permits") or [])[:12],
        "planned_projects_on_parcel": (dossier.get("planned_projects") or [])[:6],
        "nearby_planned_projects_2mi": nearby_projects,
        "sales_comps_2_5mi": comps[:8],
        "carwash_trade_area": carwash_trade_area,
        "self_storage_trade_area_3mi": storage_3mi,
        "rent_and_tax_incentives": rent_and_incentives,
        "public_sector_benchmarks": public_benchmarks,
        "macro_financing_rates": macro_rates,
        "zoning_code_feasibility": {
            "zoning_classification": (improvements or {}).get("zoning_classification"),
            "pathways": [
                {
                    "label": pw.get("label"),
                    "status": pw.get("status"),
                    "zoning_notes": pw.get("zoning_notes"),
                    "code_reqs": (pw.get("building_code_requirements") or [])[:3],
                }
                for pw in ((improvements or {}).get("improvement_pathways") or [])[:5]
            ],
        },
        "identity_links": (dossier.get("identity_links") or [])[:6],
        "corporate_parent": dossier.get("corporate_parent"),
        "county_top_banks_fdic": (dossier.get("county_top_banks") or [])[:5],
        "owner_intelligence": owner_network,
        "census_tract": dossier.get("census_tract_context") or {},
    }

    raw_json = json.dumps(packet, default=str, sort_keys=True)
    digest = hashlib.sha256(raw_json.encode("utf-8")).hexdigest()

    with db.connection() as conn:
        snap_id = str(
            conn.execute(
                """
                INSERT INTO ai.evidence_snapshots (canonical_id, snapshot_kind, sha256, payload)
                VALUES (%s::uuid, 'parcel_packet', %s, %s::jsonb)
                RETURNING id::text AS id
                """,
                (canonical_id, digest, raw_json),
            ).fetchone()["id"]
        )
        conn.commit()

    return snap_id, packet
