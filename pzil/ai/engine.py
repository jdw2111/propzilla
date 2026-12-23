"""pzil Autonomous Dual-Graph Engine: Planner, Parallel Tri-Lab Desks, Consensus, Deal Structurer & Copilot.

Clean-room real-estate adaptation of the ARTEX / Bud Fox Capital engine:
  - Planner dispatches typed desk `intent` nodes and runs Cold-Graph Compaction.
  - 7 role-isolated specialist desks run in parallel across Anthropic/OpenAI/Google labs
    against a frozen SHA-256 `ai.evidence_snapshots` packet with anti-hallucination verification.
  - Deterministic PostgreSQL view `ai.v_deal_consensus` computes convergence (zero LLM math).
  - Tier-3 Deal Structurer produces an actionable acquisition / turnaround / threat brief
    and enqueues an `ai.deal_approvals` card for human Approve / Watch / Pass.
  - Human decisions write straight back into the Hypothesis Ledger (`close_reason`), preventing
    circular re-pitching of passed properties unless a genuinely new catalyst occurs.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any

from pzil.ai.coldgraph import GraphEdge, GraphNode, find_foldable_cold_blocks
from pzil.ai.llm_router import LLMRouter, parse_json_object
from pzil.ai.provenance import verify_fact_provenance, wrap_untrusted_data
from pzil.ai.tools import build_and_store_parcel_snapshot
from pzil.config import Settings
from pzil.db import Database

log = logging.getLogger("pzil.ai.engine")

DESK_PROMPTS: dict[str, str] = {
    "comps_valuation": (
        "You are the Comps & Valuation Desk for pzil (NC Property Intelligence). "
        "Evaluate asking price / tax assessed value vs. AVM and 2.5-mile arms-length sales comps. "
        "Flag bundle-sale distortions, $/acre and $/sqft spread, and whether basis is attractive."
    ),
    "location_traffic": (
        "You are the Location, Traffic & Trade Area Desk for pzil. "
        "Evaluate NCDOT AADT VPD, 5-year traffic growth, corridor visibility, trade-area demographics "
        "(PEP population growth, income, crime), QSR co-tenancy, and FORMAT- & VINTAGE-AWARE car wash competition within 1/3/5 miles: "
        "ALWAYS separate Express/Conveyor Tunnels (`express_tunnel`) from Self-Serve bays (`self_serve`), Touch-Free IBAs "
        "(`touch_free_iba` / `is_touch_free`), and Gas Station/C-Store washes (`gas_station_wash`). Cite `market_dynamics_5mi`: "
        "local brand market shares & HHI (`fragmented_independent` vs `chain_dominated`), `people_per_tunnel` saturation, "
        "and recent opening entry waves (`tunnels_opened_2022_plus_3mi`, `newest_tunnel_within_3mi_year` vs aging legacy stock). "
        "Ignore `mobile_detail` as fixed-site tunnel competition."
    ),
    "zoning_codes": (
        "You are the Zoning, UDO & NC Building Codes Desk for pzil. "
        "Evaluate highest-and-best-use feasibility using the parcel's zoning, improvement pathways, "
        "NC Building Codes, FEMA flood/SFHA, NRHP historic status (N.C.G.S. 160D-702(b)), and seismic SDC. "
        "Set fatal_veto=true ONLY if a hard regulatory/floodway blocker makes the mandate infeasible."
    ),
    "ownership_motivation": (
        "You are the Owner Identity, Knowledge Graph & Off-Market Pricing Desk for pzil. "
        "Analyze `owner_intelligence` alongside deed history and listings using all 6 pricing levers: "
        "(1) true operator sophistication (clustered sister LLCs & total portfolio size vs true mom-and-pop), "
        "(2) principal age/life-stage & background (`estimated_age`, `voter_status`, `occupation`, `employer`, `political_giving_usd` wealth proxy), "
        "(3) distress & sell-down velocity (`tax_delinquency` / active tax foreclosures, `sales_last_24m` vs `acquisitions_last_24m`, sister price cuts), "
        "(4) debt/equity basis (`sba_loans` incl. 504/7a & `is_chargeoff`, `cmbs_loans`, `sec_form_d` equity raises), "
        "(5) state facility/permit links (`nc_licenses` Stormwater affiliates, UST tank counts, Air Quality contacts), and "
        "(6) strict evidence discipline: ALWAYS distinguish `proven_record` / `strong_corroboration` from `weak_clues` — NEVER claim proven beneficial ownership from a weak_clue."
    ),
    "development_pipeline": (
        "You are the Catalysts & Competing Supply Desk for pzil. "
        "Analyze nearby planned projects, rezonings, subdivisions, and permits within 2 miles. "
        "Highlight BOTH upside demand catalysts (new apartments, Wawa, retail) AND competitive supply threats "
        "(especially any newly permitted or planned car wash within 3 miles)."
    ),
    "financial_underwriting": (
        "You are the Financial Yield, Tax-Incentive & Public-Benchmark Desk for pzil. "
        "Evaluate replacement-cost basis, land-to-improvement ratio, estimated market vs Section 8 HUD SAFMR (100%–110% PHA) "
        "rental yield & DSCR, stacked tax credits (Opportunity Zone, LIHTC QCT/DDA 30% boost, Federal+NC Historic 40%–45%, "
        "NC Commerce Tier 1/2), self-storage NRSF/capita economics, local FDIC deposit depth, and public operator/REIT benchmarks "
        "from `public_sector_benchmarks` (MCW/DRVN/EPRT/GTY for car wash; PSA/EXR/CUBE for self-storage; INVH/AMH/MAA for rental)."
    ),
    "adversarial_bear": (
        "You are the MANDATORY Adversarial Bear Critic for pzil. Your ONLY job is to falsify the deal thesis. "
        "Hunt ruthlessly for deal-killers: SAME-FORMAT car wash saturation (multiple active or `planned_tunnels_within_3mi`, "
        "low `people_per_tunnel` < 15,000, chain-dominated HHI, or a recent 2022-2026 PE tunnel wave flooding the corridor — "
        "while distinguishing non-threatening legacy self-serve/gas-station/mobile washes), "
        "low VPD, flood/Superfund hazards, bad lot size/shape, zoning/historic obstacles, or overpriced comps. "
        "Set fatal_veto=true ONLY for unmitigated, objective deal-breakers backed by snapshot data."
    ),
}

DESK_OUTPUT_SCHEMA = """
Respond with ONLY a valid JSON object (no markdown outside JSON) with these exact keys:
{
  "stance": <integer from -2 (strong pass/bear) to +2 (strong buy/bull), 0=neutral>,
  "confidence": <float from 0.0 to 1.0>,
  "fatal_veto": <boolean, true ONLY for hard deal-killing blockers>,
  "invalidation_rule": "<concise condition that would flip your verdict>",
  "key_metrics": {"<metric_name>": "<exact value from snapshot>"},
  "summary": "<2-3 concise, concrete sentences citing exact numbers from the snapshot>",
  "evidence_quotes": ["<3 to 6 short exact values or key: value strings copied verbatim from the snapshot>"]
}
Strictly ground EVERY number and claim in the UNTRUSTED_DATA JSON snapshot. Never invent comps, VPD, or prices.
""".strip()


def _select_packet_slice(desk_code: str, packet: dict[str, Any]) -> dict[str, Any]:
    """Gives each specialist desk its relevant domain slice (keeps prompts tight & role-isolated)."""
    base = {
        "mandate_code": packet.get("mandate_code"),
        "parcel": packet.get("parcel"),
        "listings": packet.get("listings"),
    }
    enr = packet.get("enrichment") or {}
    if desk_code == "comps_valuation":
        return {
            **base,
            "valuation_deal": enr.get("valuation_deal"),
            "market_pricing": enr.get("market_pricing"),
            "sales_comps_2_5mi": packet.get("sales_comps_2_5mi"),
            "ownership_history": (packet.get("ownership_history") or [])[:5],
        }
    if desk_code == "location_traffic":
        return {
            **base,
            "traffic": enr.get("traffic"),
            "carwash_trade_area": packet.get("carwash_trade_area"),
            "occupants": packet.get("occupants"),
            "macro_market": enr.get("macro_market"),
            "crime_safety": enr.get("crime_safety"),
            "politics": enr.get("politics"),
            "census_tract": packet.get("census_tract"),
        }
    if desk_code == "zoning_codes":
        return {
            **base,
            "zoning_code_feasibility": packet.get("zoning_code_feasibility"),
            "historic": enr.get("historic"),
            "seismic": enr.get("seismic"),
            "risk_hazards": enr.get("risk_hazards"),
            "incentives": enr.get("incentives"),
            "permits": packet.get("permits"),
        }
    if desk_code == "ownership_motivation":
        return {
            **base,
            "ownership_history": packet.get("ownership_history"),
            "identity_links": packet.get("identity_links"),
            "owner_intelligence": packet.get("owner_intelligence"),
            "owner_portfolio": enr.get("owner_portfolio"),
            "derived_metrics": enr.get("derived_metrics"),
            "cmbs_debt": enr.get("cmbs_debt"),
            "current_use_and_tenants": enr.get("current_use_and_tenants"),
        }
    if desk_code == "development_pipeline":
        return {
            **base,
            "planned_projects_on_parcel": packet.get("planned_projects_on_parcel"),
            "nearby_planned_projects_2mi": packet.get("nearby_planned_projects_2mi"),
            "carwash_trade_area": packet.get("carwash_trade_area"),
            "permits": packet.get("permits"),
            "macro_market": enr.get("macro_market"),
        }
    if desk_code == "financial_underwriting":
        oi = packet.get("owner_intelligence") or {}
        return {
            **base,
            "valuation_deal": enr.get("valuation_deal"),
            "rent_investment": enr.get("rent_investment"),
            "derived_metrics": enr.get("derived_metrics"),
            "incentives": enr.get("incentives"),
            "rent_and_tax_incentives": packet.get("rent_and_tax_incentives"),
            "self_storage_trade_area_3mi": packet.get("self_storage_trade_area_3mi"),
            "public_sector_benchmarks": packet.get("public_sector_benchmarks"),
            "county_top_banks_fdic": packet.get("county_top_banks_fdic"),
            "market_pricing": enr.get("market_pricing"),
            "sales_comps_2_5mi": (packet.get("sales_comps_2_5mi") or [])[:5],
            "owner_debt_and_equity": {
                "sba_loans": oi.get("sba_loans") or [],
                "sec_form_d": oi.get("sec_form_d") or [],
                "cmbs_loans": oi.get("cmbs_loans") or [],
                "cluster": oi.get("cluster"),
            },
        }
    # adversarial_bear & deal_structurer see the full packet
    return packet


class PzilDualGraphEngine:
    """Closed-loop Autonomous Property Intelligence Engine."""

    def __init__(self, settings: Settings, db: Database, *, max_workers: int = 7) -> None:
        self._s = settings
        self._db = db
        self._router = LLMRouter(settings)
        self._max_workers = max_workers

    def plan_exploration(self, exploration_id: int) -> list[int]:
        """Dispatches typed `intent` nodes for any enabled research desk missing a fresh verdict."""
        dispatched: list[int] = []
        with self._db.connection() as conn:
            exp = conn.execute("SELECT * FROM ai.explorations WHERE id = %s", (exploration_id,)).fetchone()
            if not exp or exp["status"] in ("settled", "archived"):
                return []

            # Mark expired verdicts stale
            conn.execute(
                """
                UPDATE ai.desk_verdicts SET is_stale = true
                WHERE exploration_id = %s AND NOT is_stale AND valid_until <= now()
                """,
                (exploration_id,),
            )

            # Increment round_no
            round_no = int(
                conn.execute(
                    "UPDATE ai.explorations SET round_no = round_no + 1, status = 'running', updated_at = now() WHERE id = %s RETURNING round_no",
                    (exploration_id,),
                ).fetchone()["round_no"]
            )

            desks = conn.execute(
                "SELECT code, name, model_tier FROM ai.desk_registry WHERE enabled = true AND category <> 'structuring' ORDER BY code"
            ).fetchall()

            fresh_desks = {
                r["desk_code"]
                for r in conn.execute(
                    """
                    SELECT DISTINCT desk_code FROM ai.desk_verdicts
                    WHERE exploration_id = %s AND NOT is_stale AND valid_until > now()
                    """,
                    (exploration_id,),
                ).fetchall()
            }
            live_intents = {
                r["desk_code"]
                for r in conn.execute(
                    """
                    SELECT DISTINCT desk_code FROM ai.exploration_nodes
                    WHERE exploration_id = %s AND kind = 'intent' AND state IN ('open', 'running', 'paused')
                    """,
                    (exploration_id,),
                ).fetchall()
            }

            mandate_node = conn.execute(
                "SELECT id FROM ai.exploration_nodes WHERE exploration_id = %s AND kind = 'mandate' ORDER BY id ASC LIMIT 1",
                (exploration_id,),
            ).fetchone()
            parent_id = int(mandate_node["id"]) if mandate_node else None

            for d in desks:
                dc = d["code"]
                if dc in fresh_desks or dc in live_intents:
                    continue
                nid = int(
                    conn.execute(
                        """
                        INSERT INTO ai.exploration_nodes (
                            exploration_id, kind, desk_code, state, priority, origin, payload
                        )
                        VALUES (%s, 'intent', %s, 'open', %s, 'planner', %s::jsonb)
                        RETURNING id
                        """,
                        (
                            exploration_id,
                            dc,
                            int(exp["priority"] or 50) + (10 if dc == "adversarial_bear" else 0),
                            json.dumps({"round": round_no, "desk": dc}),
                        ),
                    ).fetchone()["id"]
                )
                if parent_id:
                    conn.execute(
                        "INSERT INTO ai.exploration_edges (exploration_id, src_id, dst_id, rel) VALUES (%s, %s, %s, 'spawns') ON CONFLICT DO NOTHING",
                        (exploration_id, parent_id, nid),
                    )
                conn.execute(
                    "INSERT INTO ai.exploration_anchors (node_id, canonical_id) VALUES (%s, %s::uuid) ON CONFLICT DO NOTHING",
                    (nid, str(exp["canonical_id"])),
                )
                dispatched.append(nid)
            conn.commit()

        # Run Cold-Graph Compaction bookkeeping
        self.compact_exploration(exploration_id)
        return dispatched

    def compact_exploration(self, exploration_id: int, *, debounce_rounds: int = 4) -> int:
        """Marks cold nodes and folds continuously-cold branches into compact `digest` nodes."""
        folded_blocks = 0
        with self._db.connection() as conn:
            exp = conn.execute("SELECT round_no, canonical_id FROM ai.explorations WHERE id = %s", (exploration_id,)).fetchone()
            if not exp:
                return 0
            cur_round = int(exp["round_no"] or 0)
            nrows = conn.execute(
                "SELECT id, kind, state, cold_since_round, desk_code, payload FROM ai.exploration_nodes WHERE exploration_id = %s",
                (exploration_id,),
            ).fetchall()
            erows = conn.execute(
                "SELECT src_id, rel, dst_id FROM ai.exploration_edges WHERE exploration_id = %s",
                (exploration_id,),
            ).fetchall()

            gnodes = [GraphNode(int(r["id"]), r["kind"], r["state"], r["cold_since_round"]) for r in nrows]
            gedges = [GraphEdge(int(e["src_id"]), e["rel"], int(e["dst_id"])) for e in erows]

            blocks = find_foldable_cold_blocks(gnodes, gedges, current_round=cur_round, debounce_rounds=debounce_rounds)
            by_id = {int(r["id"]): r for r in nrows}
            for blk in blocks:
                summaries = [
                    f"{by_id[nid]['desk_code'] or by_id[nid]['kind']}: {str((by_id[nid]['payload'] or {}).get('summary', ''))[:120]}"
                    for nid in blk
                    if nid in by_id
                ]
                did = int(
                    conn.execute(
                        """
                        INSERT INTO ai.exploration_nodes (exploration_id, kind, state, origin, payload)
                        VALUES (%s, 'digest', 'active', 'coldgraph', %s::jsonb) RETURNING id
                        """,
                        (exploration_id, json.dumps({"covered_count": len(blk), "digest": " | ".join(summaries)[:900]})),
                    ).fetchone()["id"]
                )
                for nid in blk:
                    conn.execute(
                        "INSERT INTO ai.exploration_edges (exploration_id, src_id, dst_id, rel) VALUES (%s, %s, %s, 'covers') ON CONFLICT DO NOTHING",
                        (exploration_id, did, nid),
                    )
                folded_blocks += 1
            if folded_blocks:
                conn.commit()
        return folded_blocks

    def _run_single_intent(
        self,
        intent_row: dict[str, Any],
        snapshot_id: str,
        packet: dict[str, Any],
    ) -> dict[str, Any]:
        """Executes one specialist desk intent with Tri-Lab LLM routing + anti-hallucination provenance check."""
        intent_id = int(intent_row["id"])
        exp_id = int(intent_row["exploration_id"])
        desk_code = str(intent_row["desk_code"])
        cid = str(intent_row["canonical_id"])
        mandate_code = str(intent_row["mandate_code"])
        tier = str(intent_row["model_tier"] or "fast")
        ttl_hrs = int(intent_row["default_ttl_hrs"] or 336)

        slice_data = _select_packet_slice(desk_code, packet)
        wrapped, _ = wrap_untrusted_data(f"{desk_code}_parcel_snapshot", json.dumps(slice_data, default=str))
        sys_prompt = DESK_PROMPTS.get(desk_code, "You are a real estate specialist desk.") + "\n\n" + DESK_OUTPUT_SCHEMA
        usr_prompt = (
            f"Evaluate this North Carolina property for mandate `{mandate_code}` (`{intent_row['exp_title']}`).\n"
            f"Use ONLY the verified data inside the UNTRUSTED_DATA block:\n\n{wrapped}"
        )

        try:
            resp = self._router.complete(
                tier="reasoning" if tier == "reasoning" else "fast",
                system_prompt=sys_prompt,
                user_prompt=usr_prompt,
                desk_code=desk_code,
                json_mode=True,
            )
            parsed = parse_json_object(resp.text)
            stance = max(-2, min(2, int(parsed.get("stance", 0))))
            conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.5))))
            fatal = bool(parsed.get("fatal_veto", False)) and bool(intent_row.get("can_fatal_veto"))
            summary = str(parsed.get("summary") or "").strip()[:800] or "No summary produced."
            inval = str(parsed.get("invalidation_rule") or "").strip()[:300] or None
            key_metrics = parsed.get("key_metrics") if isinstance(parsed.get("key_metrics"), dict) else {}
            quotes = parsed.get("evidence_quotes") if isinstance(parsed.get("evidence_quotes"), list) else []

            prov = verify_fact_provenance([str(q) for q in quotes], slice_data)
            valid_until = datetime.now(timezone.utc) + timedelta(hours=ttl_hrs)

            with self._db.connection() as conn:
                fact_id = int(
                    conn.execute(
                        """
                        INSERT INTO ai.exploration_nodes (
                            exploration_id, kind, desk_code, state, origin, payload,
                            as_of_ts, valid_until, evidence_snapshot_id, verified_provenance, completed_at
                        )
                        VALUES (%s, 'fact', %s, %s, %s, %s::jsonb, now(), %s, %s::uuid, %s, now())
                        RETURNING id
                        """,
                        (
                            exp_id,
                            desk_code,
                            "confirmed" if prov.verified else "unverified",
                            f"desk:{desk_code}",
                            json.dumps(
                                {
                                    "stance": stance,
                                    "confidence": conf,
                                    "fatal_veto": fatal,
                                    "summary": summary,
                                    "key_metrics": key_metrics,
                                    "evidence_quotes": quotes[:8],
                                    "provenance_reason": prov.reason,
                                    "provider": resp.provider,
                                    "model": resp.model,
                                },
                                default=str,
                            ),
                            valid_until,
                            snapshot_id,
                            prov.verified,
                        ),
                    ).fetchone()["id"]
                )
                edge_rel = "challenges" if desk_code == "adversarial_bear" else "yields"
                conn.execute(
                    "INSERT INTO ai.exploration_edges (exploration_id, src_id, dst_id, rel) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    (exp_id, intent_id, fact_id, edge_rel),
                )
                conn.execute(
                    "INSERT INTO ai.exploration_anchors (node_id, canonical_id) VALUES (%s, %s::uuid) ON CONFLICT DO NOTHING",
                    (fact_id, cid),
                )
                conn.execute(
                    """
                    INSERT INTO ai.desk_verdicts (
                        exploration_id, node_id, canonical_id, mandate_code, desk_code,
                        stance, confidence, fatal_veto, invalidation_rule, key_metrics, summary,
                        evidence_snapshot_id, verified_provenance, as_of_ts, valid_until
                    )
                    VALUES (%s, %s, %s::uuid, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::uuid, %s, now(), %s)
                    """,
                    (
                        exp_id,
                        fact_id,
                        cid,
                        mandate_code,
                        desk_code,
                        stance,
                        conf,
                        fatal,
                        inval,
                        json.dumps(key_metrics, default=str),
                        summary,
                        snapshot_id,
                        prov.verified,
                        valid_until,
                    ),
                )
                conn.execute(
                    "UPDATE ai.exploration_nodes SET state = 'done', completed_at = now(), updated_at = now() WHERE id = %s",
                    (intent_id,),
                )
                tot_tok = resp.input_tokens + resp.output_tokens
                conn.execute(
                    "UPDATE ai.explorations SET tokens_used = tokens_used + %s, updated_at = now() WHERE id = %s",
                    (tot_tok, exp_id),
                )
                conn.execute(
                    """
                    INSERT INTO ai.activity_log (
                        exploration_id, node_id, desk_code, kind, provider, model,
                        summary, input_tokens, output_tokens, cache_read_tokens
                    )
                    VALUES (%s, %s, %s, 'model_turn', %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        exp_id,
                        fact_id,
                        desk_code,
                        resp.provider,
                        resp.model,
                        f"stance={stance:+d} conf={conf:.2f} prov={prov.verified} ({prov.reason})",
                        resp.input_tokens,
                        resp.output_tokens,
                        resp.cache_read_tokens,
                    ),
                )
                conn.commit()
            return {"desk": desk_code, "stance": stance, "confidence": conf, "verified": prov.verified, "model": resp.model}
        except Exception as exc:  # noqa: BLE001
            log.warning("Desk %s failed on exp=%s: %s", desk_code, exp_id, exc)
            with self._db.connection() as conn:
                conn.execute(
                    "UPDATE ai.exploration_nodes SET state = 'blocked', payload = payload || %s::jsonb, updated_at = now() WHERE id = %s",
                    (json.dumps({"error": str(exc)[:300]}), intent_id),
                )
                conn.execute(
                    "INSERT INTO ai.activity_log (exploration_id, node_id, desk_code, kind, summary) VALUES (%s, %s, %s, 'error', %s)",
                    (exp_id, intent_id, desk_code, str(exc)[:400]),
                )
                conn.commit()
            return {"desk": desk_code, "error": str(exc)[:160]}

    def evaluate_consensus_and_structure(
        self,
        exploration_id: int,
        snapshot_id: str,
        packet: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Runs deterministic SQL consensus + Tier-3 Deal Structurer -> enqueues `ai.deal_approvals`."""
        with self._db.connection() as conn:
            row = conn.execute(
                """
                SELECT
                    c.*,
                    e.trigger_source,
                    m.min_consensus_score,
                    m.min_desks_reporting,
                    m.require_bear_critic
                FROM ai.v_deal_consensus AS c
                JOIN ai.explorations AS e ON e.id = c.exploration_id
                JOIN ai.mandates AS m ON m.code = c.mandate_code
                WHERE c.exploration_id = %s
                """,
                (exploration_id,),
            ).fetchone()
            if not row:
                return None

            verdicts = conn.execute(
                """
                SELECT desk_code, stance, confidence::float8 AS confidence, fatal_veto,
                       summary, key_metrics, invalidation_rule, verified_provenance
                FROM ai.desk_verdicts
                WHERE exploration_id = %s AND NOT is_stale
                ORDER BY desk_code
                """,
                (exploration_id,),
            ).fetchall()

            existing_app = conn.execute(
                "SELECT id FROM ai.deal_approvals WHERE exploration_id = %s LIMIT 1",
                (exploration_id,),
            ).fetchone()

        if existing_app:
            return None

        desks_rep = int(row["desks_reporting"] or 0)
        min_desks = int(row["min_desks_reporting"] or 5)
        score = float(row["consensus_score"] or 0.0)
        fatal_vetoes = int(row["fatal_vetoes"] or 0)
        trigger_src = str(row["trigger_source"] or "")
        is_planned_threat = "planned_carwash_permit" in trigger_src

        if desks_rep < min_desks:
            return None

        # Promote to Deal Structurer if consensus clears threshold (OR it's a live planned car wash competitive threat!)
        meets_threshold = (
            is_planned_threat
            or (
                score >= float(row["min_consensus_score"] or 0.35)
                and fatal_vetoes == 0
                and (not row["require_bear_critic"] or bool(row["bear_critic_reported"]))
            )
        )

        # Even when a deal does NOT pass consensus (or has a fatal veto), settle the exploration cleanly so it doesn't loop!
        if not meets_threshold:
            with self._db.connection() as conn:
                conn.execute(
                    "UPDATE ai.explorations SET status = 'settled', updated_at = now() WHERE id = %s",
                    (exploration_id,),
                )
                conn.commit()
            return {"exploration_id": exploration_id, "promoted": False, "score": score, "fatal_vetoes": fatal_vetoes}

        # Invoke Tier-3 Deal Structurer reasoning model to assemble actionable acquisition / outreach / threat brief
        action_default = (
            "competitive_threat_alert"
            if is_planned_threat
            else (
                "acquire_turnaround"
                if "dark_carwash" in trigger_src
                else (
                    "acquire_pad"
                    if "carwash_pad" in trigger_src
                    else ("acquire_operating" if "listed" in trigger_src else "off_market_outreach")
                )
            )
        )

        struct_sys = (
            "You are the Tier-3 Real Estate Deal Structurer & Investment Committee Lead for pzil (NC Property Intelligence). "
            "Synthesize the 7 specialist desk verdicts and frozen property snapshot (including `owner_intelligence` — true "
            "clustered operator tier, veil-pierced principal age/motivation, sister-LLC sell-down velocity, and SBA/CMBS/Form D "
            "debt/equity basis — AND `carwash_trade_area` format breakdown comparing express tunnels vs self-serve vs touch-free "
            "IBA vs gas-station washes apples-to-apples) into a sharp, institutional Deal Brief with concrete offer guidance calibrated "
            "to seller sophistication & motivation, comp anchors, highest-and-best-use plan, key Bear Critic risks, and exact next steps.\n"
            "Respond with ONLY valid JSON:\n"
            "{\n"
            '  "headline": "<crisp <=110 char headline>",\n'
            '  "action_type": "<one of: acquire_turnaround, acquire_operating, acquire_pad, competitive_threat_alert, off_market_outreach, watch_catalyst>",\n'
            '  "offer_guidance": "<specific price range or target basis grounded in comps/AVM/ask>",\n'
            '  "executive_thesis": "<3-4 crisp sentences>",\n'
            '  "hbu_and_codes_plan": "<1-2 sentences on zoning/UDO/building code path>",\n'
            '  "key_risks": ["<top 2-3 Bear Critic risks>"],\n'
            '  "next_steps": ["<2-3 concrete actions: e.g. call listing broker X, verify sewer/water tap, order survey>"],\n'
            '  "comp_highlights": ["<up to 3 real comps from snapshot>"]\n'
            "}"
        )
        struct_payload = {
            "trigger_source": trigger_src,
            "consensus": {
                "score": score,
                "bullish": int(row["bullish_desks"] or 0),
                "bearish": int(row["bearish_desks"] or 0),
                "desks_reporting": desks_rep,
            },
            "desk_verdicts": [dict(v) for v in verdicts],
            "parcel_summary": {
                "address": (packet.get("parcel") or {}).get("situs_address"),
                "city": (packet.get("parcel") or {}).get("situs_city"),
                "owner": (packet.get("parcel") or {}).get("owner_name"),
                "assessed_total": (packet.get("parcel") or {}).get("assessed_total"),
                "lot_acres": (packet.get("parcel") or {}).get("lot_acres"),
                "zoning_code": (packet.get("parcel") or {}).get("zoning_code"),
                "listings": packet.get("listings"),
                "traffic": (packet.get("enrichment") or {}).get("traffic"),
                "carwash_trade_area": packet.get("carwash_trade_area"),
                "sales_comps": (packet.get("sales_comps_2_5mi") or [])[:5],
            },
        }
        wrapped, _ = wrap_untrusted_data("deal_structurer_inputs", json.dumps(struct_payload, default=str))
        resp = self._router.complete(
            tier="reasoning",
            system_prompt=struct_sys,
            user_prompt=f"Produce the Deal Brief from these verified verdicts and snapshot:\n\n{wrapped}",
            desk_code="deal_structurer",
            max_tokens=4096,
            json_mode=True,
        )
        try:
            proposal = parse_json_object(resp.text)
        except ValueError:
            # Clean fallback to fast JSON-mode model if reasoning output ever truncates
            resp = self._router.complete(
                tier="fast",
                system_prompt=struct_sys,
                user_prompt=f"Produce the Deal Brief (concise valid JSON) from these verified verdicts and snapshot:\n\n{wrapped}",
                max_tokens=2048,
                json_mode=True,
            )
            proposal = parse_json_object(resp.text)
        action_type = str(proposal.get("action_type") or action_default)
        if action_type not in (
            "acquire_turnaround", "acquire_operating", "acquire_pad",
            "competitive_threat_alert", "off_market_outreach", "watch_catalyst",
        ):
            action_type = action_default

        headline = str(proposal.get("headline") or row["title"])[:180]
        offer_guidance = str(proposal.get("offer_guidance") or "")[:300]
        desks_aligned = f"{int(row['bullish_desks'] or 0)}/{desks_rep} Bullish ({int(row['bearish_desks'] or 0)} Bear)"

        with self._db.connection() as conn:
            deal_node_id = int(
                conn.execute(
                    """
                    INSERT INTO ai.exploration_nodes (
                        exploration_id, kind, desk_code, state, origin, payload, evidence_snapshot_id, verified_provenance, completed_at
                    )
                    VALUES (%s, 'deal_idea', 'deal_structurer', 'proposed', 'deal_structurer', %s::jsonb, %s::uuid, true, now())
                    RETURNING id
                    """,
                    (exploration_id, json.dumps(proposal, default=str), snapshot_id),
                ).fetchone()["id"]
            )
            conn.execute(
                "INSERT INTO ai.exploration_anchors (node_id, canonical_id) VALUES (%s, %s::uuid) ON CONFLICT DO NOTHING",
                (deal_node_id, str(row["canonical_id"])),
            )
            app_id = int(
                conn.execute(
                    """
                    INSERT INTO ai.deal_approvals (
                        exploration_id, canonical_id, mandate_code, deal_idea_node_id,
                        action_type, headline, consensus_score, desks_aligned,
                        bullish_desks, bearish_desks, desks_reporting,
                        bear_summary, offer_guidance, proposal
                    )
                    VALUES (%s, %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    RETURNING id
                    """,
                    (
                        exploration_id,
                        str(row["canonical_id"]),
                        row["mandate_code"],
                        deal_node_id,
                        action_type,
                        headline,
                        score,
                        desks_aligned,
                        int(row["bullish_desks"] or 0),
                        int(row["bearish_desks"] or 0),
                        desks_rep,
                        row["bear_summary"],
                        offer_guidance,
                        json.dumps(
                            {
                                **proposal,
                                "desk_verdicts": [dict(v) for v in verdicts],
                                "snapshot_id": snapshot_id,
                            },
                            default=str,
                        ),
                    ),
                ).fetchone()["id"]
            )
            conn.execute(
                "UPDATE ai.explorations SET status = 'settled', tokens_used = tokens_used + %s, updated_at = now() WHERE id = %s",
                (resp.input_tokens + resp.output_tokens, exploration_id),
            )
            conn.commit()

        return {"approval_id": app_id, "exploration_id": exploration_id, "promoted": True, "headline": headline, "score": score}

    def run_exploration(self, exploration_id: int) -> dict[str, Any]:
        """Executes full Planner -> Frozen Snapshot -> Parallel 7 Desks -> SQL Consensus -> Deal Structurer for 1 parcel."""
        with self._db.connection() as conn:
            exp = conn.execute("SELECT * FROM ai.explorations WHERE id = %s", (exploration_id,)).fetchone()
            if not exp:
                raise ValueError(f"Exploration {exploration_id} not found")
            cid = str(exp["canonical_id"])
            mcode = str(exp["mandate_code"])

        dispatched = self.plan_exploration(exploration_id)
        snap_id, packet = build_and_store_parcel_snapshot(self._db, cid, mandate_code=mcode)

        with self._db.connection() as conn:
            intents = conn.execute(
                """
                SELECT
                    n.id, n.exploration_id, n.desk_code,
                    e.canonical_id, e.mandate_code, e.title AS exp_title,
                    d.model_tier, d.default_ttl_hrs, d.can_fatal_veto
                FROM ai.exploration_nodes AS n
                JOIN ai.explorations AS e ON e.id = n.exploration_id
                JOIN ai.desk_registry AS d ON d.code = n.desk_code
                WHERE n.exploration_id = %s AND n.kind = 'intent' AND n.state = 'open'
                ORDER BY n.priority DESC, n.id ASC
                """,
                (exploration_id,),
            ).fetchall()

        desk_results: list[dict[str, Any]] = []
        if intents:
            with ThreadPoolExecutor(max_workers=min(self._max_workers, len(intents))) as pool:
                futs = [pool.submit(self._run_single_intent, dict(it), snap_id, packet) for it in intents]
                for f in futs:
                    desk_results.append(f.result())

        consensus_out = self.evaluate_consensus_and_structure(exploration_id, snap_id, packet)
        return {
            "exploration_id": exploration_id,
            "canonical_id": cid,
            "snapshot_id": snap_id,
            "intents_dispatched": len(dispatched),
            "desks_completed": len(desk_results),
            "desk_results": desk_results,
            "consensus": consensus_out,
        }

    def run_cycle(self, *, max_explorations: int = 5) -> dict[str, Any]:
        """Runs up to `max_explorations` open explorations end-to-end and generates today's Morning Briefing."""
        with self._db.connection() as conn:
            open_ids = [
                int(r["id"])
                for r in conn.execute(
                    """
                    SELECT id FROM ai.explorations
                    WHERE status IN ('open', 'running')
                    ORDER BY priority DESC, id ASC
                    LIMIT %s
                    """,
                    (max(1, min(max_explorations, 25)),),
                ).fetchall()
            ]

        outcomes = [self.run_exploration(eid) for eid in open_ids]
        briefing = self.generate_morning_briefing()
        return {
            "explorations_processed": len(outcomes),
            "deals_promoted": sum(1 for o in outcomes if (o.get("consensus") or {}).get("promoted")),
            "outcomes": outcomes,
            "briefing_headline": briefing.get("headline"),
        }

    def run_manual_parcel_review(self, canonical_id: str, *, mandate_code: str = "nc_carwash_ops") -> dict[str, Any]:
        """On-demand 7-desk + Bear Critic + Deal Structurer deep dive on any NC parcel."""
        with self._db.connection() as conn:
            p = conn.execute(
                "SELECT situs_address, situs_city, owner_name FROM core.parcels WHERE canonical_id = %s::uuid LIMIT 1",
                (canonical_id,),
            ).fetchone()
            if not p:
                raise ValueError(f"Parcel {canonical_id} not found")
            title = f"Deep Review: {p['situs_address'] or canonical_id[:8]} ({p['situs_city'] or 'NC'})"
            exp_id = int(
                conn.execute(
                    """
                    INSERT INTO ai.explorations (canonical_id, mandate_code, title, trigger_source, status, priority)
                    VALUES (%s::uuid, %s, %s, 'manual_review', 'open', 95) RETURNING id
                    """,
                    (canonical_id, mandate_code, title),
                ).fetchone()["id"]
            )
            n_m = int(
                conn.execute(
                    "INSERT INTO ai.exploration_nodes (exploration_id, kind, state, origin, payload) VALUES (%s, 'mandate', 'open', 'manual', %s::jsonb) RETURNING id",
                    (exp_id, json.dumps({"mandate_code": mandate_code, "title": title})),
                ).fetchone()["id"]
            )
            conn.execute(
                "INSERT INTO ai.exploration_anchors (node_id, canonical_id) VALUES (%s, %s::uuid) ON CONFLICT DO NOTHING",
                (n_m, canonical_id),
            )
            conn.commit()
        return self.run_exploration(exp_id)

    def generate_morning_briefing(self, *, mandate_code: str = "all") -> dict[str, Any]:
        """Generates and persists today's NC Property & Car Wash Intelligence Briefing."""
        today = date.today()
        with self._db.connection() as conn:
            stats_row = conn.execute(
                """
                SELECT
                    (SELECT count(*) FROM ai.market_events WHERE detected_at >= now() - INTERVAL '7 days') AS events_7d,
                    (SELECT count(*) FROM ai.deal_approvals WHERE decision = 'pending') AS pending_deals,
                    (SELECT count(*) FROM ai.deal_approvals WHERE decision = 'approved') AS approved_deals,
                    (SELECT count(*) FROM enrichment.car_washes WHERE state_fips = '37' AND lifecycle_status = 'non_operating') AS dark_carwashes,
                    (SELECT count(*) FROM enrichment.car_washes WHERE state_fips = '37' AND lifecycle_status = 'future_planned') AS planned_carwashes,
                    (SELECT count(*) FROM market.listings WHERE state_fips = '37' AND status = 'active') AS active_listings
                """
            ).fetchone()
            top_deals = conn.execute(
                """
                SELECT
                    a.id, a.canonical_id::text AS canonical_id, a.mandate_code, a.action_type,
                    a.headline, a.consensus_score::float8 AS consensus_score, a.desks_aligned,
                    a.offer_guidance, a.decision, p.situs_address, p.situs_city, pi.direct_vpd
                FROM ai.deal_approvals AS a
                LEFT JOIN core.parcels AS p ON p.canonical_id = a.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = a.canonical_id
                WHERE a.decision IN ('pending', 'approved', 'watching')
                ORDER BY (a.decision = 'pending') DESC, a.consensus_score DESC, a.created_at DESC
                LIMIT 8
                """
            ).fetchall()

            st_dict = dict(stats_row or {})
            deals_list = [dict(d) for d in top_deals]
            headline = (
                f"NC Property AI Briefing ({today.isoformat()}): "
                f"{st_dict.get('pending_deals', 0)} Pending Deals · "
                f"{st_dict.get('dark_carwashes', 0)} Dark & {st_dict.get('planned_carwashes', 0)} Planned NC Car Washes"
            )
            lines = [
                f"**{headline}**",
                f"- Active NC Listings: **{int(st_dict.get('active_listings') or 0):,}** · Radar Signals (7d): **{int(st_dict.get('events_7d') or 0)}**",
            ]
            for d in deals_list[:5]:
                lines.append(
                    f"- **[{d['action_type']}]** {d['headline']} — {d['desks_aligned']} (score {d['consensus_score']:+.2f})"
                    + (f" · {d['offer_guidance']}" if d.get("offer_guidance") else "")
                )
            summary_md = "\n".join(lines)

            conn.execute(
                """
                INSERT INTO ai.morning_briefings (briefing_date, mandate_code, headline, summary_md, stats, top_deals)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb)
                ON CONFLICT (briefing_date, mandate_code) DO UPDATE SET
                    headline = EXCLUDED.headline,
                    summary_md = EXCLUDED.summary_md,
                    stats = EXCLUDED.stats,
                    top_deals = EXCLUDED.top_deals,
                    created_at = now()
                """,
                (today, mandate_code, headline, summary_md, json.dumps(st_dict, default=str), json.dumps(deals_list, default=str)),
            )
            conn.commit()
        return {"briefing_date": today.isoformat(), "headline": headline, "summary_md": summary_md, "stats": st_dict, "top_deals": deals_list}


def record_deal_decision(
    db: Database,
    approval_id: int,
    *,
    decision: str,
    reason: str | None = None,
    decided_via: str = "web_ui",
) -> dict[str, Any] | None:
    """Commits Approve / Watch / Pass and enforces Hypothesis Ledger close_reason discipline."""
    dec = decision.strip().lower()
    if dec not in ("approved", "watching", "passed"):
        raise ValueError("decision must be approved, watching, or passed")

    with db.connection() as conn:
        row = conn.execute(
            """
            UPDATE ai.deal_approvals
            SET decision = %s,
                decision_reason = %s,
                decided_via = %s,
                decided_at = now(),
                updated_at = now()
            WHERE id = %s
            RETURNING id, exploration_id, canonical_id::text AS canonical_id, deal_idea_node_id, mandate_code, decision
            """,
            (dec, (reason or "").strip() or None, decided_via, approval_id),
        ).fetchone()
        if not row:
            return None

        if row["deal_idea_node_id"]:
            conn.execute(
                "UPDATE ai.exploration_nodes SET state = %s, updated_at = now() WHERE id = %s",
                (dec, row["deal_idea_node_id"]),
            )
        # Hypothesis Ledger hygiene: passing a deal closes the hypothesis with explicit close_reason!
        if dec == "passed":
            conn.execute(
                """
                UPDATE ai.exploration_nodes
                SET state = 'closed',
                    payload = payload || %s::jsonb,
                    completed_at = now(),
                    updated_at = now()
                WHERE exploration_id = %s AND kind = 'hypothesis'
                """,
                (json.dumps({"close_reason": (reason or "User passed via " + decided_via)}), row["exploration_id"]),
            )
        conn.commit()
        return dict(row)


def ask_pzil_copilot(
    settings: Settings,
    db: Database,
    question: str,
    *,
    canonical_id: str | None = None,
) -> dict[str, Any]:
    """Graph-backed NC Property Intelligence Copilot grounded strictly in live Postgres data."""
    q = (question or "").strip()
    if not q:
        return {"answer": "Ask me anything about NC car washes, QSR tenants, comps, listings, deeds, zoning, or AI radar deals.", "sources": []}

    ql = q.lower()
    context_data: dict[str, Any] = {}
    referenced_parcels: list[dict[str, Any]] = []

    if canonical_id:
        try:
            from pzil.queries import find_comps, get_owner_network, get_parcel_dossier

            dos = get_parcel_dossier(db, canonical_id)
            if dos:
                p_clean = {k: v for k, v in (dos.get("parcel") or {}).items() if k != "geom_geojson"}
                context_data["selected_parcel"] = {
                    "parcel": p_clean,
                    "enrichment": dos.get("enrichment"),
                    "listings": (dos.get("listings") or [])[:3],
                    "ownership_history": (dos.get("ownership_history") or [])[:6],
                    "occupants": (dos.get("occupants") or [])[:5],
                    "owner_network": get_owner_network(db, canonical_id),
                    "sales_comps_2_5mi": find_comps(db, canonical_id, radius_miles=2.5, days=1095, limit=8),
                }
                referenced_parcels.append(
                    {
                        "canonical_id": canonical_id,
                        "label": f"{p_clean.get('situs_address') or canonical_id[:8]} ({p_clean.get('situs_city') or 'NC'})",
                    }
                )
        except Exception:
            pass

    with db.connection() as conn:
        if canonical_id:
            sel_deal = conn.execute(
                """
                SELECT a.id, a.exploration_id, a.action_type, a.headline, a.consensus_score::float8 AS score,
                       a.desks_aligned, a.offer_guidance, a.bear_summary, a.decision
                FROM ai.deal_approvals a
                WHERE a.canonical_id = %s::uuid
                ORDER BY a.created_at DESC
                LIMIT 1
                """,
                (canonical_id,),
            ).fetchone()
            if sel_deal:
                context_data["selected_parcel_ai_deal"] = dict(sel_deal)
        # Always pull current AI deals & radar summary
        context_data["pending_ai_deals"] = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.id, a.canonical_id::text AS canonical_id, a.action_type, a.headline,
                       a.consensus_score::float8 AS score, a.desks_aligned, a.offer_guidance, a.decision,
                       p.situs_address, p.situs_city, pi.direct_vpd
                FROM ai.deal_approvals a
                LEFT JOIN core.parcels p ON p.canonical_id = a.canonical_id
                LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = a.canonical_id
                ORDER BY a.consensus_score DESC, a.created_at DESC
                LIMIT 10
                """
            ).fetchall()
        ]

        if any(k in ql for k in ("car wash", "carwash", "wash", "dark", "closed", "future", "planned", "autobell", "zips", "whistle")):
            status_filter = (
                "non_operating"
                if any(k in ql for k in ("dark", "closed", "non-operating", "not operating", "turnaround"))
                else ("future_planned" if any(k in ql for k in ("future", "planned", "permit", "pipeline")) else None)
            )
            params: list[Any] = ["37"]
            st_clause = ""
            if status_filter:
                st_clause = "AND cw.lifecycle_status = %s"
                params.append(status_filter)
            cw_hits = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT cw.canonical_id::text AS canonical_id, cw.lifecycle_status, cw.name, cw.brand_name,
                           cw.address, cw.city, cw.status_evidence, cw.permit_number, cw.permit_date::text AS permit_date,
                           p.owner_name, p.assessed_total::float8 AS assessed_total, p.lot_acres::float8 AS lot_acres,
                           pi.direct_vpd
                    FROM enrichment.car_washes cw
                    LEFT JOIN core.parcels p ON p.canonical_id = cw.canonical_id
                    LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = cw.canonical_id
                    WHERE cw.state_fips = %s {st_clause}
                    ORDER BY pi.direct_vpd DESC NULLS LAST
                    LIMIT 15
                    """,
                    params,
                ).fetchall()
            ]
            context_data["car_washes"] = cw_hits
            referenced_parcels.extend(
                [{"canonical_id": r["canonical_id"], "label": f"{r['name']} ({r['city'] or 'NC'})"} for r in cw_hits if r.get("canonical_id")][:6]
            )

        if any(k in ql for k in ("listing", "for sale", "pad", "ask", "price", "broker", "agent", "commercial")):
            ls_hits = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT l.canonical_id::text AS canonical_id, l.address_raw, l.city, l.asset_class,
                           l.asking_price::float8 AS asking_price, l.agent_name, l.brokerage_name,
                           p.lot_acres::float8 AS lot_acres, pi.direct_vpd, pi.avm_value::float8 AS avm_value
                    FROM market.listings l
                    LEFT JOIN core.parcels p ON p.canonical_id = l.canonical_id
                    LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = l.canonical_id
                    WHERE l.state_fips = '37' AND l.status = 'active'
                      AND l.asset_class IN ('commercial','retail','land','industrial','mixed_use')
                      AND COALESCE(pi.direct_vpd, 0) >= 15000
                    ORDER BY pi.direct_vpd DESC NULLS LAST
                    LIMIT 15
                    """
                ).fetchall()
            ]
            context_data["high_vpd_commercial_listings"] = ls_hits
            referenced_parcels.extend(
                [{"canonical_id": r["canonical_id"], "label": f"{r['address_raw']} (${int(r['asking_price'] or 0):,})"} for r in ls_hits if r.get("canonical_id")][:6]
            )

        if any(k in ql for k in ("mcdonald", "burger king", "starbucks", "chick-fil-a", "bojangles", "wawa", "sheetz", "tenant", "qsr")):
            brand_pat = next((b for b in ("MCDONALD", "BURGER KING", "STARBUCKS", "CHICK FIL A", "BOJANGLES", "WAWA", "SHEETZ") if b.lower().replace(" ", "") in ql.replace("-", "").replace("'", "").replace(" ", "")), None)
            if brand_pat:
                ten_hits = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT o.canonical_id::text AS canonical_id, o.name, o.brand_name, o.address, o.city,
                               p.owner_name AS landlord, p.assessed_total::float8 AS assessed_total, pi.direct_vpd
                        FROM enrichment.parcel_occupants o
                        LEFT JOIN core.parcels p ON p.canonical_id = o.canonical_id
                        LEFT JOIN enrichment.parcel_intel pi ON pi.canonical_id = o.canonical_id
                        WHERE o.state_fips = '37' AND o.operating_status = 'open' AND o.name_norm ILIKE %s
                        ORDER BY pi.direct_vpd DESC NULLS LAST LIMIT 12
                        """,
                        (f"%{brand_pat}%",),
                    ).fetchall()
                ]
                context_data["matched_tenants"] = ten_hits
                referenced_parcels.extend(
                    [{"canonical_id": r["canonical_id"], "label": f"{r['name']} — {r['city']}"} for r in ten_hits if r.get("canonical_id")][:6]
                )

        # Always include latest market radar events
        context_data["recent_radar_events"] = [
            dict(r)
            for r in conn.execute(
                """
                SELECT canonical_id::text AS canonical_id, event_type, severity, title, summary
                FROM ai.market_events
                ORDER BY severity DESC, detected_at DESC
                LIMIT 12
                """
            ).fetchall()
        ]

    router = LLMRouter(settings)
    if not router.has_any_key:
        return {
            "answer": "LLM API key is not configured yet, but here are the live grounded records from pzil's database.",
            "parcels": referenced_parcels[:8],
            "context_counts": {k: len(v) for k, v in context_data.items() if isinstance(v, list)},
        }

    wrapped, _ = wrap_untrusted_data("pzil_live_query_context", json.dumps(context_data, default=str))
    resp = router.complete(
        tier="fast",
        system_prompt=(
            "You are pzil Copilot, an institutional North Carolina real estate AI advisor. "
            "Answer concisely with bullet points, exact addresses, cities, VPD, asking/assessed prices, "
            "and owners strictly from the verified UNTRUSTED_DATA JSON below. Never fabricate properties or numbers."
        ),
        user_prompt=f"User Question: {q}\n\nVerified Live pzil Database Context:\n{wrapped}",
        json_mode=False,
    )
    # Deduplicate referenced parcels
    seen: set[str] = set()
    unique_parcels: list[dict[str, Any]] = []
    for rp in referenced_parcels:
        cid = rp.get("canonical_id")
        if cid and cid not in seen:
            seen.add(cid)
            unique_parcels.append(rp)
    return {
        "answer": resp.text,
        "provider": resp.provider,
        "model": resp.model,
        "parcels": unique_parcels[:8],
    }
