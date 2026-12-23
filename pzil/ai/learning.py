"""Phase 4 Closed-Loop Learning, Event-Driven Invalidation & Desk Weight Calibration.

Completes the continuous feedback loop in the Dual-Graph Architecture:
  1. `sweep_event_invalidations`: watches live NC market changes (listing price cuts,
     newly recorded deeds, new competing car wash permits within 3 mi, or expired TTLs)
     and automatically marks affected `ai.desk_verdicts` stale + re-wakes impacted explorations.
  2. `evaluate_deal_outcomes`: compares historical AI explorations & deal approvals against
     subsequent real-world market outcomes (deed sales, listing price drops, competing wash
     filings, and operator Approve/Pass decisions) in `ai.deal_outcomes`.
  3. `recalibrate_desk_weights`: computes per-desk provenance reliability, confidence stats,
     and directional hit rates into `ai.desk_calibration` (with bounded safe weights 0.60–1.80).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from pzil.db import Database

log = logging.getLogger("pzil.ai.learning")


def sweep_event_invalidations(db: Database) -> dict[str, Any]:
    """Detects live market changes on tracked parcels, marks stale verdicts, and re-wakes explorations."""
    summary = {
        "ttl_expired_verdicts": 0,
        "price_drop_invalidations": 0,
        "deed_invalidations": 0,
        "competing_carwash_invalidations": 0,
        "explorations_reopened": 0,
    }

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")

        # 1. Standard TTL expiry across all verdicts
        r_ttl = conn.execute(
            """
            UPDATE ai.desk_verdicts
            SET is_stale = true
            WHERE NOT is_stale AND valid_until <= now()
            """
        )
        summary["ttl_expired_verdicts"] = max(r_ttl.rowcount or 0, 0)

        # 2. Listing price-cut invalidation (>=5% cut after exploration's latest verdict)
        price_hits = conn.execute(
            """
            SELECT DISTINCT
                e.id AS exploration_id,
                e.canonical_id::text AS canonical_id,
                le.old_price::float8 AS old_price,
                le.new_price::float8 AS new_price
            FROM ai.explorations AS e
            JOIN market.listings AS l ON l.canonical_id = e.canonical_id AND l.status = 'active'
            JOIN market.listing_events AS le ON le.listing_uid = l.listing_uid
            WHERE le.event_type = 'price_change'
              AND le.old_price > 0 AND le.new_price > 0
              AND le.new_price <= le.old_price * 0.95
              AND le.event_at > e.updated_at
              AND e.status IN ('settled', 'paused')
            """
        ).fetchall()
        for h in price_hits:
            cur = conn.execute(
                """
                UPDATE ai.desk_verdicts
                SET is_stale = true
                WHERE exploration_id = %s
                  AND desk_code IN ('comps_valuation', 'financial_underwriting', 'ownership_motivation', 'adversarial_bear')
                  AND NOT is_stale
                """,
                (h["exploration_id"],),
            )
            inv_cnt = max(cur.rowcount or 0, 0)
            if inv_cnt > 0:
                conn.execute(
                    "UPDATE ai.explorations SET status = 'open', updated_at = now() WHERE id = %s",
                    (h["exploration_id"],),
                )
                conn.execute(
                    """
                    UPDATE ai.exploration_nodes
                    SET state = 'reopened',
                        payload = payload || %s::jsonb,
                        updated_at = now()
                    WHERE exploration_id = %s AND kind = 'hypothesis' AND state = 'closed'
                    """,
                    (
                        json.dumps({"reopen_reason": f"Listing price dropped {h['old_price']} -> {h['new_price']}"}),
                        h["exploration_id"],
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO ai.invalidation_log (exploration_id, canonical_id, trigger_reason, verdicts_invalidated, reopened_exploration)
                    VALUES (%s, %s::uuid, 'price_drop', %s, true)
                    """,
                    (h["exploration_id"], h["canonical_id"], inv_cnt),
                )
                summary["price_drop_invalidations"] += inv_cnt
                summary["explorations_reopened"] += 1

        # 3. Newly recorded deed on a tracked parcel
        deed_hits = conn.execute(
            """
            SELECT DISTINCT
                e.id AS exploration_id,
                e.canonical_id::text AS canonical_id
            FROM ai.explorations AS e
            JOIN core.parcel_transfer_members AS m ON m.canonical_id = e.canonical_id
            JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
            WHERE t.sale_date > e.created_at::date
              AND e.status IN ('settled', 'paused')
              AND NOT EXISTS (
                  SELECT 1 FROM ai.invalidation_log il
                  WHERE il.exploration_id = e.id AND il.trigger_reason = 'deed_recorded' AND il.created_at >= now() - INTERVAL '14 days'
              )
            """
        ).fetchall()
        for h in deed_hits:
            cur = conn.execute(
                """
                UPDATE ai.desk_verdicts
                SET is_stale = true
                WHERE exploration_id = %s
                  AND desk_code IN ('ownership_motivation', 'comps_valuation', 'adversarial_bear')
                  AND NOT is_stale
                """,
                (h["exploration_id"],),
            )
            inv_cnt = max(cur.rowcount or 0, 0)
            if inv_cnt > 0:
                conn.execute(
                    """
                    INSERT INTO ai.invalidation_log (exploration_id, canonical_id, trigger_reason, verdicts_invalidated, reopened_exploration)
                    VALUES (%s, %s::uuid, 'deed_recorded', %s, false)
                    """,
                    (h["exploration_id"], h["canonical_id"], inv_cnt),
                )
                summary["deed_invalidations"] += inv_cnt

        # 4. New competing car wash permit filed within 3 mi of a tracked car wash exploration
        cw_hits = conn.execute(
            """
            SELECT DISTINCT
                e.id AS exploration_id,
                e.canonical_id::text AS canonical_id
            FROM ai.explorations AS e
            JOIN core.parcels AS p ON p.state_fips = '37' AND p.canonical_id = e.canonical_id AND p.centroid IS NOT NULL
            JOIN enrichment.car_washes AS cw
              ON cw.state_fips = '37'
             AND cw.lifecycle_status = 'future_planned'
             AND cw.canonical_id IS DISTINCT FROM e.canonical_id
             AND cw.geom IS NOT NULL
             AND cw.permit_date > e.created_at::date
             AND ST_DWithin(cw.geom::geography, p.centroid::geography, 4828)
            WHERE e.mandate_code = 'nc_carwash_ops'
              AND e.status IN ('settled', 'paused')
              AND NOT EXISTS (
                  SELECT 1 FROM ai.invalidation_log il
                  WHERE il.exploration_id = e.id AND il.trigger_reason = 'new_planned_carwash_3mi' AND il.created_at >= now() - INTERVAL '14 days'
              )
            """
        ).fetchall()
        for h in cw_hits:
            cur = conn.execute(
                """
                UPDATE ai.desk_verdicts
                SET is_stale = true
                WHERE exploration_id = %s
                  AND desk_code IN ('location_traffic', 'development_pipeline', 'adversarial_bear')
                  AND NOT is_stale
                """,
                (h["exploration_id"],),
            )
            inv_cnt = max(cur.rowcount or 0, 0)
            if inv_cnt > 0:
                conn.execute("UPDATE ai.explorations SET status = 'open', updated_at = now() WHERE id = %s", (h["exploration_id"],))
                conn.execute(
                    """
                    INSERT INTO ai.invalidation_log (exploration_id, canonical_id, trigger_reason, verdicts_invalidated, reopened_exploration)
                    VALUES (%s, %s::uuid, 'new_planned_carwash_3mi', %s, true)
                    """,
                    (h["exploration_id"], h["canonical_id"], inv_cnt),
                )
                summary["competing_carwash_invalidations"] += inv_cnt
                summary["explorations_reopened"] += 1

        conn.commit()
    return summary


def evaluate_deal_outcomes(db: Database) -> dict[str, Any]:
    """Records observed market & operator feedback outcomes for closed-loop desk calibration."""
    recorded = 0
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")

        # 1. Operator approval / pass feedback signals (immediate human-in-the-loop calibration!)
        dec_rows = conn.execute(
            """
            SELECT
                a.id AS approval_id, a.exploration_id, a.canonical_id::text AS canonical_id,
                a.mandate_code, a.consensus_score::float8 AS consensus_score,
                a.decision, a.decision_reason,
                pi.avm_value::float8 AS avm_value,
                (SELECT asking_price::float8 FROM market.listings l WHERE l.canonical_id = a.canonical_id ORDER BY last_seen_at DESC LIMIT 1) AS ask_price
            FROM ai.deal_approvals AS a
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = a.canonical_id
            WHERE a.decision IN ('approved', 'passed')
            """
        ).fetchall()
        for r in dec_rows:
            okind = "user_approved_signal" if r["decision"] == "approved" else "user_passed_signal"
            oscore = 1.0 if r["decision"] == "approved" else -1.0
            cur = conn.execute(
                """
                INSERT INTO ai.deal_outcomes (
                    exploration_id, approval_id, canonical_id, mandate_code,
                    initial_consensus, initial_ask_price, initial_avm_value,
                    user_decision, outcome_kind, outcome_score, notes
                )
                VALUES (%s, %s, %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (exploration_id, outcome_kind) DO UPDATE SET
                    outcome_score = EXCLUDED.outcome_score,
                    notes = EXCLUDED.notes,
                    observed_at = now()
                """,
                (
                    r["exploration_id"], r["approval_id"], r["canonical_id"], r["mandate_code"],
                    r["consensus_score"], r["ask_price"], r["avm_value"],
                    r["decision"], okind, oscore, r["decision_reason"] or f"Operator marked {r['decision']}",
                ),
            )
            recorded += max(cur.rowcount or 0, 0)

        # 2. Subsequent deed sales recorded after exploration creation
        sale_rows = conn.execute(
            """
            SELECT
                e.id AS exploration_id,
                (SELECT id FROM ai.deal_approvals a WHERE a.exploration_id = e.id LIMIT 1) AS approval_id,
                e.canonical_id::text AS canonical_id,
                e.mandate_code,
                c.consensus_score::float8 AS consensus_score,
                m.allocated_price::float8 AS sale_price,
                t.sale_date,
                pi.avm_value::float8 AS avm_value,
                (SELECT asking_price::float8 FROM market.listings l WHERE l.canonical_id = e.canonical_id ORDER BY last_seen_at DESC LIMIT 1) AS ask_price
            FROM ai.explorations AS e
            LEFT JOIN ai.v_deal_consensus AS c ON c.exploration_id = e.id
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = e.canonical_id
            JOIN core.parcel_transfer_members AS m ON m.canonical_id = e.canonical_id
            JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
            WHERE t.sale_date > e.created_at::date
              AND m.allocated_price IS NOT NULL AND m.allocated_price > 0
            """
        ).fetchall()
        for r in sale_rows:
            ref_px = r["ask_price"] or r["avm_value"]
            delta = round(100.0 * (r["sale_price"] - ref_px) / ref_px, 2) if ref_px and ref_px > 0 else None
            okind = "sold_below_ask" if (delta is not None and delta <= 0) else "sold_above_ask"
            oscore = 0.8 if okind == "sold_below_ask" else 0.4
            cur = conn.execute(
                """
                INSERT INTO ai.deal_outcomes (
                    exploration_id, approval_id, canonical_id, mandate_code,
                    initial_consensus, initial_ask_price, initial_avm_value,
                    outcome_kind, observed_price, price_delta_pct, outcome_score, notes
                )
                VALUES (%s, %s, %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (exploration_id, outcome_kind) DO UPDATE SET
                    observed_price = EXCLUDED.observed_price,
                    price_delta_pct = EXCLUDED.price_delta_pct,
                    observed_at = now()
                """,
                (
                    r["exploration_id"], r["approval_id"], r["canonical_id"], r["mandate_code"],
                    r["consensus_score"], r["ask_price"], r["avm_value"],
                    okind, r["sale_price"], delta, oscore, f"Recorded deed on {r['sale_date']}",
                ),
            )
            recorded += max(cur.rowcount or 0, 0)

        conn.commit()
    return {"outcomes_recorded": recorded}


def recalibrate_desk_weights(db: Database) -> list[dict[str, Any]]:
    """Computes live provenance reliability, confidence calibration, and directional hit rates per desk."""
    rows_out: list[dict[str, Any]] = []
    with db.connection() as conn:
        stats = conn.execute(
            """
            SELECT
                d.code AS desk_code,
                d.default_weight::float8 AS default_weight,
                COUNT(v.id)::int AS total_verdicts,
                COUNT(v.id) FILTER (WHERE v.verified_provenance)::int AS verified_verdicts,
                AVG(v.confidence)::float8 AS avg_confidence,
                AVG(ABS(v.stance))::float8 AS avg_abs_stance,
                COUNT(o.id)::int AS scored_outcomes,
                COUNT(o.id) FILTER (
                    WHERE (v.stance > 0 AND o.outcome_score > 0)
                       OR (v.stance < 0 AND o.outcome_score < 0)
                )::int AS directional_hits
            FROM ai.desk_registry AS d
            LEFT JOIN ai.desk_verdicts AS v ON v.desk_code = d.code
            LEFT JOIN ai.deal_outcomes AS o ON o.exploration_id = v.exploration_id AND o.outcome_score IS NOT NULL
            WHERE d.category <> 'structuring'
            GROUP BY d.code, d.default_weight
            ORDER BY d.code
            """
        ).fetchall()

        for r in stats:
            tot = int(r["total_verdicts"] or 0)
            ver = int(r["verified_verdicts"] or 0)
            prov_pct = round(100.0 * ver / tot, 2) if tot > 0 else 100.0
            scored = int(r["scored_outcomes"] or 0)
            hits = int(r["directional_hits"] or 0)
            hit_pct = round(100.0 * hits / scored, 2) if scored > 0 else None

            # Bounded safe weight adjustment once >= 3 scored outcomes exist
            base_w = float(r["default_weight"] or 1.0)
            if scored >= 3 and hit_pct is not None:
                mult = 0.75 + (hit_pct / 100.0) * 0.50  # 0.75x at 0% hit .. 1.25x at 100% hit
                prov_mult = 0.85 + 0.15 * (prov_pct / 100.0)
                sugg = round(max(0.60, min(1.80, base_w * mult * prov_mult)), 2)
            else:
                sugg = round(base_w, 2)

            conn.execute(
                """
                INSERT INTO ai.desk_calibration (
                    desk_code, total_verdicts, verified_verdicts, provenance_rate_pct,
                    scored_outcomes, directional_hits, hit_rate_pct,
                    avg_confidence, avg_abs_stance, suggested_weight, calibrated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (desk_code) DO UPDATE SET
                    total_verdicts = EXCLUDED.total_verdicts,
                    verified_verdicts = EXCLUDED.verified_verdicts,
                    provenance_rate_pct = EXCLUDED.provenance_rate_pct,
                    scored_outcomes = EXCLUDED.scored_outcomes,
                    directional_hits = EXCLUDED.directional_hits,
                    hit_rate_pct = EXCLUDED.hit_rate_pct,
                    avg_confidence = EXCLUDED.avg_confidence,
                    avg_abs_stance = EXCLUDED.avg_abs_stance,
                    suggested_weight = EXCLUDED.suggested_weight,
                    calibrated_at = now()
                """,
                (
                    r["desk_code"], tot, ver, prov_pct,
                    scored, hits, hit_pct,
                    round(float(r["avg_confidence"]), 3) if r["avg_confidence"] is not None else None,
                    round(float(r["avg_abs_stance"]), 3) if r["avg_abs_stance"] is not None else None,
                    sugg,
                ),
            )
            rows_out.append(
                {
                    "desk_code": r["desk_code"],
                    "total_verdicts": tot,
                    "provenance_rate_pct": prov_pct,
                    "scored_outcomes": scored,
                    "hit_rate_pct": hit_pct,
                    "avg_confidence": round(float(r["avg_confidence"]), 3) if r["avg_confidence"] is not None else None,
                    "suggested_weight": sugg,
                }
            )
        conn.commit()
    return rows_out


def run_learning_cycle(db: Database) -> dict[str, Any]:
    """Runs invalidation sweep -> outcome evaluation -> desk weight calibration."""
    inval = sweep_event_invalidations(db)
    outcomes = evaluate_deal_outcomes(db)
    cal = recalibrate_desk_weights(db)
    return {"invalidations": inval, "outcomes": outcomes, "calibration": cal}
