"""Tier-1 Deterministic NC Property Radar ($0 Continuous SQL Screening).

Screens 100% of North Carolina's Property Master Graph (5.83M parcels, 1,780 car washes,
15.5k+ active listings, 24.8k planned projects, 48.9k NCDOT AADT stations) in seconds,
writes typed `ai.market_events`, enforces Hypothesis Ledger pass-cooldown hygiene, and
promotes only the top daily candidates into `ai.explorations` for Tier-2 Multi-Desk AI.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from pzil.db import Database

log = logging.getLogger("pzil.ai.radar")


def _uid(*parts: Any) -> str:
    raw = "|".join(str(p or "") for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:32]


def _upsert_event(
    conn: Any,
    *,
    event_uid: str,
    canonical_id: str | None,
    state_fips: str,
    county_fips: str | None,
    mandate_code: str,
    event_type: str,
    severity: int,
    title: str,
    summary: str,
    payload: dict[str, Any],
) -> int | None:
    row = conn.execute(
        """
        INSERT INTO ai.market_events (
            event_uid, canonical_id, state_fips, county_fips, mandate_code,
            event_type, severity, title, summary, payload, detected_at
        )
        VALUES (%s, %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, now())
        ON CONFLICT (event_uid) DO UPDATE SET
            severity = GREATEST(ai.market_events.severity, EXCLUDED.severity),
            summary = EXCLUDED.summary,
            payload = EXCLUDED.payload
        RETURNING id
        """,
        (
            event_uid,
            canonical_id,
            state_fips,
            county_fips,
            mandate_code,
            event_type,
            max(1, min(100, int(severity))),
            title[:240],
            summary[:600],
            json.dumps(payload, default=str),
        ),
    ).fetchone()
    return int(row["id"]) if row else None


def _scan_nc_carwash_ops(conn: Any, mandate: dict[str, Any]) -> dict[str, int]:
    """4-lane deterministic NC Car Wash Radar: Dark Turnarounds, Planned Threats, Active Targets, High-VPD Pads."""
    crit = mandate.get("criteria") or {}
    min_vpd_dark = int(crit.get("min_vpd_dark", 12000))
    min_vpd_pad = int(crit.get("min_vpd_pad", 18000))
    min_vpd_active = int(crit.get("min_vpd_active", 15000))
    pad_min_ac = float(crit.get("pad_min_acres", 0.7))
    pad_max_ac = float(crit.get("pad_max_acres", 3.5))
    pad_max_px = float(crit.get("pad_max_price", 3500000))
    max_nearby_pad = int(crit.get("max_nearby_washes_for_pad", 1))
    st = str(mandate.get("state_fips") or "37").zfill(2)

    counts = {"dark_turnaround": 0, "planned_threat": 0, "active_target": 0, "pad_listed": 0}

    # Lane 1: Non-Operating / Dark Car Wash Structures on High-VPD NC Corridors
    dark_rows = conn.execute(
        """
        SELECT
            cw.carwash_uid, cw.canonical_id::text AS cid, cw.county_fips,
            cw.name, cw.address, cw.city, cw.status_evidence,
            p.owner_name, p.assessed_total::float8 AS assessed_total, p.lot_acres::float8 AS lot_acres,
            p.zoning_code, p.land_use_desc,
            pi.direct_vpd, pi.direct_vpd_road, pi.hold_years::float8 AS hold_years,
            ci.pep_pop_growth_4y_pct::float8 AS pop_growth_4y,
            (
                SELECT count(*)::int FROM enrichment.car_washes cw2
                WHERE cw2.state_fips = %s AND cw2.lifecycle_status = 'active'
                  AND cw2.geom IS NOT NULL AND cw.geom IS NOT NULL
                  AND ST_DWithin(cw2.geom::geography, cw.geom::geography, 4828)
            ) AS active_within_3mi,
            (
                SELECT count(*)::int FROM enrichment.car_washes cw3
                WHERE cw3.state_fips = %s AND cw3.lifecycle_status = 'future_planned'
                  AND cw3.geom IS NOT NULL AND cw.geom IS NOT NULL
                  AND ST_DWithin(cw3.geom::geography, cw.geom::geography, 4828)
            ) AS planned_within_3mi
        FROM enrichment.car_washes AS cw
        JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = cw.canonical_id
        LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
        LEFT JOIN enrichment.county_intel AS ci ON ci.state_fips = p.state_fips AND ci.county_fips = p.county_fips
        WHERE cw.state_fips = %s
          AND cw.lifecycle_status = 'non_operating'
          AND cw.canonical_id IS NOT NULL
          AND COALESCE(pi.direct_vpd, 0) >= %s
        ORDER BY pi.direct_vpd DESC NULLS LAST
        LIMIT 30
        """,
        (st, st, st, st, min_vpd_dark),
    ).fetchall()
    for r in dark_rows:
        vpd = int(r["direct_vpd"] or 0)
        act3 = int(r["active_within_3mi"] or 0)
        pln3 = int(r["planned_within_3mi"] or 0)
        sev = min(98, 65 + min(20, vpd // 2500) + (10 if act3 <= 2 else 0) - (8 if pln3 > 0 else 0))
        _upsert_event(
            conn,
            event_uid=f"cw_dark:{_uid(r['cid'])}",
            canonical_id=r["cid"],
            state_fips=st,
            county_fips=r["county_fips"],
            mandate_code="nc_carwash_ops",
            event_type="dark_carwash_high_vpd",
            severity=sev,
            title=f"Dark Car Wash Turnaround: {r['address'] or r['name']} ({vpd:,} VPD)",
            summary=f"Non-operating car wash ({r['status_evidence']}) on {r['direct_vpd_road'] or 'corridor'} ({vpd:,} VPD); {act3} active & {pln3} planned washes within 3 mi.",
            payload=dict(r),
        )
        counts["dark_turnaround"] += 1

    # Lane 2: Future / Planned Car Wash Permits & Commercial Cases (Competitive Threat & Expansion Radar)
    fut_rows = conn.execute(
        """
        SELECT
            cw.carwash_uid, cw.canonical_id::text AS cid, cw.county_fips,
            cw.name, cw.address, cw.city, cw.permit_number, cw.permit_date::text AS permit_date,
            cw.permit_valuation::float8 AS permit_valuation, cw.status_evidence,
            p.owner_name, p.assessed_total::float8 AS assessed_total,
            pi.direct_vpd, pi.direct_vpd_road
        FROM enrichment.car_washes AS cw
        JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = cw.canonical_id
        LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
        WHERE cw.state_fips = %s
          AND cw.lifecycle_status = 'future_planned'
          AND cw.canonical_id IS NOT NULL
        ORDER BY cw.permit_date DESC NULLS LAST, pi.direct_vpd DESC NULLS LAST
        LIMIT 25
        """,
        (st, st),
    ).fetchall()
    for r in fut_rows:
        vpd = int(r["direct_vpd"] or 0)
        sev = min(95, 72 + min(18, vpd // 3000))
        _upsert_event(
            conn,
            event_uid=f"cw_fut:{_uid(r['cid'], r['permit_number'])}",
            canonical_id=r["cid"],
            state_fips=st,
            county_fips=r["county_fips"],
            mandate_code="nc_carwash_ops",
            event_type="planned_carwash_permit",
            severity=sev,
            title=f"Planned Car Wash Filing: {(r['name'] or 'Car Wash')[:80]} ({r['city'] or 'NC'})",
            summary=f"Permit {r['permit_number'] or '—'} ({r['permit_date'] or 'recent'}) · {vpd:,} VPD · Owner: {r['owner_name'] or '—'}.",
            payload=dict(r),
        )
        counts["planned_threat"] += 1

    # Lane 3: Active Car Washes Currently Listed For Sale OR Independent Long-Hold High-VPD Targets
    act_rows = conn.execute(
        """
        SELECT
            cw.carwash_uid, cw.canonical_id::text AS cid, cw.county_fips,
            cw.name, cw.brand_name, cw.address, cw.city,
            p.owner_name, p.owner_type, p.assessed_total::float8 AS assessed_total,
            pi.direct_vpd, pi.direct_vpd_road, pi.hold_years::float8 AS hold_years,
            l.listing_uid, l.asking_price::float8 AS asking_price, l.agent_name, l.brokerage_name
        FROM enrichment.car_washes AS cw
        JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = cw.canonical_id
        LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
        LEFT JOIN market.listings AS l ON l.canonical_id = cw.canonical_id AND l.status = 'active'
        WHERE cw.state_fips = %s
          AND cw.lifecycle_status = 'active'
          AND cw.canonical_id IS NOT NULL
          AND (
              l.listing_uid IS NOT NULL
              OR (
                  COALESCE(pi.direct_vpd, 0) >= %s
                  AND COALESCE(pi.hold_years, 0) >= 8
                  AND COALESCE(cw.brand_name, cw.name, '') !~* '(autobell|zips|whistle|modwash|tommy|tidal\\s*wave|mister|take\\s*5|circle\\s*k|sheetz|bp|shell|exxon|chevron)'
              )
          )
        ORDER BY (l.listing_uid IS NOT NULL) DESC, pi.direct_vpd DESC NULLS LAST
        LIMIT 25
        """,
        (st, st, min_vpd_active),
    ).fetchall()
    for r in act_rows:
        is_listed = bool(r["listing_uid"])
        vpd = int(r["direct_vpd"] or 0)
        sev = 92 if is_listed else min(88, 62 + min(20, vpd // 2500))
        _upsert_event(
            conn,
            event_uid=f"cw_act:{_uid(r['cid'], 'listed' if is_listed else 'hold')}",
            canonical_id=r["cid"],
            state_fips=st,
            county_fips=r["county_fips"],
            mandate_code="nc_carwash_ops",
            event_type="active_carwash_listed" if is_listed else "active_carwash_long_hold",
            severity=sev,
            title=(
                f"Active Car Wash FOR SALE: {r['name']} (${int(r['asking_price'] or 0):,})"
                if is_listed
                else f"Off-Market Independent Car Wash: {r['name']} ({vpd:,} VPD, {r['hold_years'] or 0:.0f}y hold)"
            ),
            summary=f"{r['address'] or ''}, {r['city'] or 'NC'} · {vpd:,} VPD · Owner: {r['owner_name'] or '—'}.",
            payload=dict(r),
        )
        counts["active_target"] += 1

    # Lane 4: Underserved High-VPD Commercial / Land Pads Currently For Sale (Prime Car Wash Development Sites!)
    pad_rows = conn.execute(
        """
        SELECT
            l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
            l.address_raw, l.city, l.asset_class, l.asking_price::float8 AS asking_price,
            l.agent_name, l.brokerage_name, l.listing_url,
            p.lot_acres::float8 AS lot_acres, p.zoning_code, p.assessed_total::float8 AS assessed_total,
            pi.direct_vpd, pi.direct_vpd_road, pi.avm_value::float8 AS avm_value,
            (
                SELECT count(*)::int FROM enrichment.car_washes cw2
                WHERE cw2.state_fips = %s AND cw2.lifecycle_status = 'active'
                  AND cw2.geom IS NOT NULL AND l.geom IS NOT NULL
                  AND ST_DWithin(cw2.geom::geography, l.geom::geography, 4023)
            ) AS active_within_2_5mi,
            (
                SELECT count(*)::int FROM enrichment.car_washes cw3
                WHERE cw3.state_fips = %s AND cw3.lifecycle_status = 'future_planned'
                  AND cw3.geom IS NOT NULL AND l.geom IS NOT NULL
                  AND ST_DWithin(cw3.geom::geography, l.geom::geography, 4828)
            ) AS planned_within_3mi
        FROM market.listings AS l
        JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
        JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
        WHERE l.state_fips = %s
          AND l.status = 'active'
          AND l.listing_type IN ('for_sale', 'for_sale_or_lease')
          AND l.asset_class IN ('commercial', 'retail', 'land', 'industrial', 'mixed_use')
          AND l.canonical_id IS NOT NULL
          AND COALESCE(l.asking_price, 0) BETWEEN 150000 AND %s
          AND COALESCE(p.lot_acres, COALESCE(l.lot_sqft, 0) / 43560.0) BETWEEN %s AND %s
          AND COALESCE(pi.direct_vpd, 0) >= %s
        ORDER BY pi.direct_vpd DESC NULLS LAST
        LIMIT 60
        """,
        (st, st, st, st, pad_max_px, pad_min_ac, pad_max_ac, min_vpd_pad),
    ).fetchall()
    for r in pad_rows:
        act25 = int(r["active_within_2_5mi"] or 0)
        pln3 = int(r["planned_within_3mi"] or 0)
        if act25 > max_nearby_pad or pln3 > 0:
            continue
        vpd = int(r["direct_vpd"] or 0)
        sev = min(96, 70 + min(20, vpd // 2500) + (6 if act25 == 0 else 0))
        _upsert_event(
            conn,
            event_uid=f"cw_pad:{_uid(r['listing_uid'])}",
            canonical_id=r["cid"],
            state_fips=st,
            county_fips=r["county_fips"],
            mandate_code="nc_carwash_ops",
            event_type="carwash_pad_listed",
            severity=sev,
            title=f"Underserved Car Wash Pad FOR SALE: {r['address_raw']} (${int(r['asking_price'] or 0):,}, {vpd:,} VPD)",
            summary=f"{r['lot_acres'] or 0:.2f} ac ({r['zoning_code'] or 'check zoning'}) in {r['city'] or 'NC'} · {vpd:,} VPD · Only {act25} active & 0 planned washes nearby.",
            payload=dict(r),
        )
        counts["pad_listed"] += 1

    return counts


def _scan_optional_mandate(conn: Any, mandate: dict[str, Any]) -> dict[str, int]:
    """Deterministic Tier-1 screeners for toggleable QSR/NNN, Infill Value-Add & Distress mandates."""
    code = mandate["code"]
    st = str(mandate.get("state_fips") or "37").zfill(2)
    found = 0

    if code == "nc_qsr_nnn":
        rows = conn.execute(
            """
            SELECT
                o.canonical_id::text AS cid, p.county_fips, o.brand_name, o.name, o.city,
                p.situs_address, p.owner_name, p.owner_type, p.assessed_total::float8 AS assessed_total,
                pi.direct_vpd, l.asking_price::float8 AS asking_price
            FROM enrichment.parcel_occupants AS o
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = o.canonical_id
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = o.canonical_id
            LEFT JOIN market.listings AS l ON l.canonical_id = o.canonical_id AND l.status = 'active'
            WHERE o.state_fips = %s
              AND o.operating_status = 'open'
              AND o.canonical_id IS NOT NULL
              AND o.name_norm ~* '(MCDONALD|BURGER KING|CHICK FIL A|STARBUCKS|BOJANGLES|WAWA|SHEETZ)'
              AND (l.listing_uid IS NOT NULL OR (p.owner_type = 'individual' AND COALESCE(pi.direct_vpd, 0) >= 18000))
            ORDER BY (l.listing_uid IS NOT NULL) DESC, pi.direct_vpd DESC NULLS LAST
            LIMIT 25
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            _upsert_event(
                conn,
                event_uid=f"qsr:{_uid(r['cid'], r['brand_name'] or r['name'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="qsr_nnn_opportunity",
                severity=85 if r["asking_price"] else 72,
                title=f"QSR / NNN Target: {r['brand_name'] or r['name']} ({r['city'] or 'NC'})",
                summary=f"Landlord: {r['owner_name']} ({r['owner_type']}) · VPD: {r['direct_vpd'] or '—'} · Ask: {r['asking_price'] or 'Off-Market'}.",
                payload=dict(r),
            )
            found += 1

    elif code == "nc_value_add_infill":
        rows = conn.execute(
            """
            SELECT
                l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                l.address_raw, l.city, l.asking_price::float8 AS asking_price,
                pi.avm_value::float8 AS avm_value, pi.deal_score::float8 AS deal_score,
                p.zoning_code, pi.is_opportunity_zone
            FROM market.listings AS l
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
            JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
            WHERE l.state_fips = %s AND l.status = 'active'
              AND l.asking_price BETWEEN 150000 AND 4000000
              AND pi.avm_value IS NOT NULL AND pi.avm_value > l.asking_price * 1.18
            ORDER BY (pi.avm_value - l.asking_price) / l.asking_price DESC
            LIMIT 25
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            disc = round(100.0 * (r["avm_value"] - r["asking_price"]) / r["avm_value"], 1)
            _upsert_event(
                conn,
                event_uid=f"infill:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="new_listing_below_avm",
                severity=min(92, 68 + int(disc)),
                title=f"Listed {disc}% Below AVM: {r['address_raw']} (${int(r['asking_price']):,} vs AVM ${int(r['avm_value']):,})",
                summary=f"{r['city'] or 'NC'} · Zoning: {r['zoning_code'] or '—'} · Deal Score: {r['deal_score'] or '—'}.",
                payload=dict(r),
            )
            found += 1

    elif code == "nc_distress_catalysts":
        rows = conn.execute(
            """
            SELECT
                l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                l.address_raw, l.city, l.asking_price::float8 AS asking_price,
                l.original_price::float8 AS original_price, l.days_on_market
            FROM market.listings AS l
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
            WHERE l.state_fips = %s AND l.status = 'active'
              AND l.canonical_id IS NOT NULL
              AND (
                  (l.original_price > 0 AND l.asking_price > 0 AND l.asking_price <= l.original_price * 0.90)
                  OR COALESCE(l.days_on_market, 0) >= 90
              )
            ORDER BY COALESCE(l.days_on_market, 0) DESC
            LIMIT 25
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            _upsert_event(
                conn,
                event_uid=f"distress:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="listing_price_drop",
                severity=78,
                title=f"Price Cut / Stale Listing ({r['days_on_market'] or 0} DOM): {r['address_raw']}",
                summary=f"{r['city'] or 'NC'} · Ask ${int(r['asking_price'] or 0):,} (Orig ${int(r['original_price'] or 0):,}).",
                payload=dict(r),
            )
            found += 1

    elif code == "carwash_express":
        rows = conn.execute(
            """
            SELECT cw.canonical_id::text AS cid, cw.county_fips, cw.name, cw.address, cw.city,
                   cw.lifecycle_status, cw.opened_year, p.owner_name, pi.direct_vpd,
                   p.assessed_total::float8 AS assessed_total
            FROM enrichment.car_washes AS cw
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = cw.canonical_id
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
            WHERE cw.state_fips = %s AND cw.wash_format = 'express_tunnel'
              AND cw.lifecycle_status = 'non_operating' AND cw.canonical_id IS NOT NULL
              AND COALESCE(pi.direct_vpd, 0) >= 12000
            ORDER BY pi.direct_vpd DESC NULLS LAST
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            vpd = int(r["direct_vpd"] or 0)
            _upsert_event(
                conn,
                event_uid=f"strat_cwe:{_uid(r['cid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="dark_carwash_high_vpd",
                severity=min(95, 72 + min(20, vpd // 2500)),
                title=f"Express Tunnel Turnaround: {r['address'] or r['name']} ({vpd:,} VPD)",
                summary=f"Dark express tunnel in {r['city'] or 'NC'} (Est. {r['opened_year'] or '?'}) · {vpd:,} VPD · Owner: {r['owner_name'] or '—'}.",
                payload=dict(r),
            )
            found += 1

    elif code == "carwash_self_serve_tf":
        rows = conn.execute(
            """
            SELECT cw.canonical_id::text AS cid, cw.county_fips, cw.name, cw.address, cw.city,
                   cw.lifecycle_status, cw.wash_format, cw.is_touch_free, cw.opened_year,
                   p.owner_name, pi.direct_vpd
            FROM enrichment.car_washes AS cw
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = cw.canonical_id
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = cw.canonical_id
            WHERE cw.state_fips = %s
              AND (cw.wash_format IN ('self_serve', 'touch_free_iba') OR cw.is_touch_free IS TRUE)
              AND cw.lifecycle_status = 'non_operating' AND cw.canonical_id IS NOT NULL
              AND COALESCE(pi.direct_vpd, 0) >= 8000
            ORDER BY pi.direct_vpd DESC NULLS LAST
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            vpd = int(r["direct_vpd"] or 0)
            _upsert_event(
                conn,
                event_uid=f"strat_ss:{_uid(r['cid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="dark_self_serve_target",
                severity=min(92, 68 + min(18, vpd // 2500)),
                title=f"Dark {r['wash_format'].replace('_',' ').title()}: {r['address'] or r['name']} ({vpd:,} VPD)",
                summary=f"Closed {r['wash_format']} in {r['city'] or 'NC'} (Est. {r['opened_year'] or '?'}) · {vpd:,} VPD · Owner: {r['owner_name'] or '—'}.",
                payload=dict(r),
            )
            found += 1

    elif code == "self_storage":
        rows = conn.execute(
            """
            SELECT ss.canonical_id::text AS cid, ss.county_fips, ss.name, ss.address, ss.city,
                   ss.lifecycle_status, ss.storage_format, ss.est_nrsf::float8 AS est_nrsf,
                   ss.lot_acres::float8 AS lot_acres, p.owner_name, pi.direct_vpd,
                   p.assessed_total::float8 AS assessed_total
            FROM enrichment.self_storage_facilities AS ss
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = ss.canonical_id
            LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = ss.canonical_id
            WHERE ss.state_fips = %s
              AND ss.canonical_brand = 'Independent / Local'
              AND ss.canonical_id IS NOT NULL
              AND COALESCE(ss.lot_acres, p.lot_acres, 0) >= 2.0
              AND COALESCE(pi.direct_vpd, 0) >= 10000
            ORDER BY (ss.lifecycle_status = 'non_operating') DESC, pi.direct_vpd DESC NULLS LAST, ss.lot_acres DESC NULLS LAST
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            vpd = int(r["direct_vpd"] or 0)
            _upsert_event(
                conn,
                event_uid=f"strat_stor:{_uid(r['cid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="self_storage_independent_target",
                severity=88 if r["lifecycle_status"] == "non_operating" else min(86, 68 + min(15, vpd // 3000)),
                title=f"Independent Self-Storage: {r['name'][:60]} ({r['lot_acres'] or 0:.1f}ac, {vpd:,} VPD)",
                summary=f"{r['address'] or ''}, {r['city'] or 'NC'} · Est. {int(r['est_nrsf'] or 0):,} NRSF · Owner: {r['owner_name'] or '—'}.",
                payload=dict(r),
            )
            found += 1

    elif code == "section8_cashflow":
        rows = conn.execute(
            """
            SELECT l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                   l.address_raw, l.city, l.zip5, l.asking_price::float8 AS asking_price,
                   l.bedrooms, l.building_sqft,
                   z.hud_fmr_2br, z.hud_fmr_3br, z.hud_fmr_4br,
                   ROUND((100.0 * (COALESCE(
                       CASE WHEN COALESCE(l.bedrooms, 3) >= 4 THEN z.hud_fmr_4br
                            WHEN COALESCE(l.bedrooms, 3) = 3 THEN z.hud_fmr_3br
                            ELSE z.hud_fmr_2br END, z.hud_fmr_3br
                   ) * 1.10 * 12.0) / NULLIF(l.asking_price, 0))::numeric, 2)::float8 AS safmr_110_yield_pct
            FROM market.listings AS l
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
            JOIN enrichment.zip_intel AS z ON z.zip5 = COALESCE(l.zip5, p.situs_zip5)
            WHERE l.state_fips = %s AND l.status = 'active'
              AND l.asset_class IN ('residential', 'multifamily')
              AND l.asking_price BETWEEN 75000 AND 325000
              AND COALESCE(l.bedrooms, 0) >= 2
              AND COALESCE(l.building_sqft, p.building_sqft, 0) >= 850
              AND COALESCE(l.address_raw, '') !~* '(dry\\s*slip|boat\\s*slip|ships\\s*watch|fractional|timeshare)'
              AND COALESCE(l.headline, '') !~* '(fractional|timeshare|1/12|1/10|1/8|1/6|1/4\\s*share|co-ownership|boat\\s*slip)'
              AND COALESCE(l.property_type, '') !~* '(timeshare|fractional|mobile|manufactured|condo|co-op)'
              AND z.hud_fmr_3br IS NOT NULL
            ORDER BY safmr_110_yield_pct DESC NULLS LAST
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            yld = float(r["safmr_110_yield_pct"] or 0)
            if yld < 11.5:
                continue
            _upsert_event(
                conn,
                event_uid=f"strat_s8:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="section8_high_yield_listing",
                severity=min(94, 70 + int(min(22, yld - 8))),
                title=f"Section 8 {yld:.1f}% Yield ({r['bedrooms']}BR): {r['address_raw']} (${int(r['asking_price']):,})",
                summary=f"{r['city'] or 'NC'} {r['zip5'] or ''} · FY2027 SAFMR 3BR ${r['hud_fmr_3br']}/mo (110% PHA yield {yld:.1f}%).",
                payload=dict(r),
            )
            found += 1

    elif code == "tax_credit_dev":
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                       l.address_raw, l.city, l.asset_class, l.asking_price::float8 AS asking_price,
                       p.lot_acres::float8 AS lot_acres,
                       ti.is_opportunity_zone, ti.is_lihtc_qct, (dda.zip5 IS NOT NULL) AS is_hud_dda,
                       (pi.is_historic_district OR pi.is_historic_landmark) AS is_historic,
                       (bf.bf_number IS NOT NULL) AS is_brownfield, ct.commerce_tier,
                       (
                           (CASE WHEN ti.is_opportunity_zone THEN 1 ELSE 0 END) +
                           (CASE WHEN ti.is_lihtc_qct THEN 1 ELSE 0 END) +
                           (CASE WHEN dda.zip5 IS NOT NULL THEN 1 ELSE 0 END) +
                           (CASE WHEN pi.is_historic_district OR pi.is_historic_landmark THEN 2 ELSE 0 END) +
                           (CASE WHEN bf.bf_number IS NOT NULL THEN 2 ELSE 0 END) +
                           (CASE WHEN ct.commerce_tier = 1 THEN 1 ELSE 0 END)
                       ) AS stack_score
                FROM market.listings AS l
                JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
                LEFT JOIN enrichment.tract_intel AS ti ON ti.tract_geoid = p.census_tract_geoid
                LEFT JOIN enrichment.hud_dda_zips AS dda ON dda.zip5 = COALESCE(l.zip5, p.situs_zip5)
                LEFT JOIN enrichment.nc_brownfields AS bf ON bf.canonical_id = l.canonical_id
                LEFT JOIN enrichment.nc_commerce_tiers AS ct ON ct.state_fips = p.state_fips AND ct.county_fips = p.county_fips
                WHERE l.state_fips = %s AND l.status = 'active' AND l.asking_price > 50000
            ) q
            WHERE q.stack_score >= 3
            ORDER BY q.stack_score DESC, q.lot_acres DESC NULLS LAST
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            tags = [t for t, ok in [("OZ", r["is_opportunity_zone"]), ("QCT", r["is_lihtc_qct"]), ("DDA-30%", r["is_hud_dda"]), ("Historic-45%", r["is_historic"]), ("Brownfield", r["is_brownfield"]), ("Tier-1", r["commerce_tier"] == 1)] if ok]
            _upsert_event(
                conn,
                event_uid=f"strat_tc:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="tax_credit_stacked_listing",
                severity=min(95, 72 + int(r["stack_score"]) * 4),
                title=f"Tax-Credit Stack ({'+'.join(tags[:3])}): {r['address_raw']} (${int(r['asking_price']):,})",
                summary=f"{r['city'] or 'NC'} ({r['asset_class']}) · Stacked programs: {', '.join(tags)}.",
                payload=dict(r),
            )
            found += 1

    elif code == "path_of_growth_land":
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                       l.address_raw, l.city, l.asking_price::float8 AS asking_price,
                       p.lot_acres::float8 AS lot_acres, pi.direct_vpd,
                       (
                           SELECT s.tip_id || ' ' || COALESCE(s.route, '')
                           FROM enrichment.ncdot_stip_projects s
                           WHERE s.state_fips = '37' AND s.geom IS NOT NULL
                             AND ST_DWithin(s.geom::geography, p.centroid::geography, 8047)
                           ORDER BY ST_Distance(s.geom::geography, p.centroid::geography) ASC
                           LIMIT 1
                       ) AS stip_near
                FROM market.listings AS l
                JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
                LEFT JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
                WHERE l.state_fips = %s AND l.status = 'active'
                  AND l.asset_class IN ('land', 'commercial', 'industrial')
                  AND COALESCE(p.lot_acres, 0) >= 1.0
                  AND p.centroid IS NOT NULL
            ) q
            WHERE q.stip_near IS NOT NULL
            ORDER BY q.direct_vpd DESC NULLS LAST, q.lot_acres DESC NULLS LAST
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            _upsert_event(
                conn,
                event_uid=f"strat_grow:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="path_of_growth_stip_land",
                severity=min(92, 74 + min(16, int((r["direct_vpd"] or 0) // 3000))),
                title=f"STIP Growth Land ({r['lot_acres'] or 0:.1f}ac): {r['address_raw']} (${int(r['asking_price'] or 0):,})",
                summary=f"{r['city'] or 'NC'} · Within 5mi of NCDOT STIP {r['stip_near']} · {int(r['direct_vpd'] or 0):,} VPD.",
                payload=dict(r),
            )
            found += 1

    elif code == "fix_and_flip":
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                       l.address_raw, l.city, l.asking_price::float8 AS asking_price,
                       l.bedrooms, COALESCE(l.building_sqft, p.building_sqft)::float8 AS sqft,
                       pi.avm_value::float8 AS est_arv,
                       ROUND((pi.avm_value * 0.89 - l.asking_price - GREATEST(25000, COALESCE(l.building_sqft, p.building_sqft, 1400) * (CASE WHEN COALESCE(p.year_built, 1995) <= 1978 OR COALESCE(p.open_violation_count, 0) > 0 THEN 65 ELSE 42 END)))::numeric, 0)::float8 AS est_profit
                FROM market.listings AS l
                JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
                JOIN enrichment.parcel_intel AS pi ON pi.canonical_id = l.canonical_id
                WHERE l.state_fips = %s AND l.status = 'active'
                  AND l.asset_class = 'residential'
                  AND l.asking_price BETWEEN 75000 AND 650000
                  AND COALESCE(l.bedrooms, 0) >= 2
                  AND COALESCE(l.building_sqft, p.building_sqft, 0) BETWEEN 900 AND 4500
                  AND COALESCE(p.lot_acres, 0.5) <= 5.0
                  AND COALESCE(l.address_raw, '') !~* '(dry\\s*slip|boat\\s*slip|ships\\s*watch|fractional|timeshare)'
                  AND COALESCE(l.headline, '') !~* '(fractional|timeshare|1/12|1/10|1/8|1/6|1/4\\s*share|co-ownership|mobile\\s*home\\s*only)'
                  AND COALESCE(l.property_type, '') !~* '(timeshare|fractional|mobile|manufactured|condo|co-op|townhome|townhouse)'
                  AND pi.avm_value IS NOT NULL
                  AND pi.avm_value BETWEEN l.asking_price * 1.25 AND LEAST(1500000, l.asking_price * 2.5)
            ) q
            WHERE q.est_profit >= 45000
            ORDER BY q.est_profit DESC
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            _upsert_event(
                conn,
                event_uid=f"strat_flip:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="fix_and_flip_spread",
                severity=min(94, 72 + int(min(20, (r["est_profit"] or 0) // 10000))),
                title=f"Fix & Flip (+${int(r['est_profit']):,} Est. Profit): {r['address_raw']} (${int(r['asking_price']):,})",
                summary=f"{r['city'] or 'NC'} · {int(r['sqft'] or 0):,} sf · Ask ${int(r['asking_price']):,} vs ARV ${int(r['est_arv']):,}.",
                payload=dict(r),
            )
            found += 1

    elif code == "large_building_cre_rental":
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                       l.address_raw, l.city, l.asset_class, l.asking_price::float8 AS asking_price,
                       COALESCE(l.building_sqft, p.building_sqft)::float8 AS sqft,
                       ROUND((l.asking_price / NULLIF(COALESCE(l.building_sqft, p.building_sqft), 0))::numeric, 1)::float8 AS psf,
                       ROUND((100.0 * (COALESCE(l.building_sqft, p.building_sqft) * (CASE WHEN COALESCE(l.building_sqft, p.building_sqft, 0) >= 20000 THEN 10.5 ELSE 13.5 END) * 0.92) / NULLIF(l.asking_price, 0))::numeric, 2)::float8 AS est_cap
                FROM market.listings AS l
                JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
                WHERE l.state_fips = %s AND l.status = 'active'
                  AND l.asset_class IN ('industrial', 'commercial', 'office', 'retail', 'mixed_use')
                  AND COALESCE(l.building_sqft, p.building_sqft, 0) BETWEEN 10000 AND 600000
                  AND COALESCE(l.building_sqft, p.building_sqft, 0) <= GREATEST(60000, COALESCE(p.lot_acres, 10) * 43560 * 3.0)
                  AND COALESCE(l.asking_price, 0) >= 350000
                  AND (l.asking_price / NULLIF(COALESCE(l.building_sqft, p.building_sqft), 0)) >= 25
            ) q
            ORDER BY q.est_cap DESC NULLS LAST, q.sqft DESC
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            _upsert_event(
                conn,
                event_uid=f"strat_cre:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="large_building_cre_rental",
                severity=min(93, 74 + int(min(18, (r["est_cap"] or 0)))),
                title=f"Large {r['asset_class'].title()} ({int(r['sqft']):,} sf · ${r['psf']}/sf): {r['address_raw']}",
                summary=f"{r['city'] or 'NC'} · Ask ${int(r['asking_price']):,} · Est. NNN Cap {r['est_cap'] or '—'}%.",
                payload=dict(r),
            )
            found += 1

    elif code == "multifamily_value_add":
        rows = conn.execute(
            """
            SELECT l.listing_uid, l.canonical_id::text AS cid, p.county_fips,
                   l.address_raw, l.city, l.asking_price::float8 AS asking_price, l.units,
                   ci.pep_pop_growth_4y_pct::float8 AS pop_g4y
            FROM market.listings AS l
            JOIN core.parcels AS p ON p.state_fips = %s AND p.canonical_id = l.canonical_id
            LEFT JOIN enrichment.county_intel AS ci ON ci.state_fips = p.state_fips AND ci.county_fips = p.county_fips
            WHERE l.state_fips = %s AND l.status = 'active'
              AND l.asset_class = 'multifamily'
              AND COALESCE(l.asking_price, 0) BETWEEN 150000 AND 5000000
            ORDER BY ci.pep_pop_growth_4y_pct DESC NULLS LAST, l.asking_price ASC
            LIMIT 12
            """,
            (st, st),
        ).fetchall()
        for r in rows:
            _upsert_event(
                conn,
                event_uid=f"strat_mf:{_uid(r['listing_uid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="multifamily_value_add_target",
                severity=82,
                title=f"Multifamily Value-Add: {r['address_raw']} (${int(r['asking_price']):,})",
                summary=f"{r['city'] or 'NC'} · {r['units'] or '?'} units · 4y County Pop Growth: {r['pop_g4y'] or '—'}%.",
                payload=dict(r),
            )
            found += 1

    elif code == "distressed_off_market":
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT p.canonical_id::text AS cid, p.county_fips, p.situs_address, p.situs_city,
                       p.owner_name, p.assessed_total::float8 AS assessed_total, p.open_violation_count,
                       td.status AS tax_status, td.amount_due::float8 AS tax_due,
                       (sba.loan_uid IS NOT NULL) AS sba_co,
                       oc.motivation_score::float8 AS motiv
                FROM core.parcels AS p
                LEFT JOIN LATERAL (
                    SELECT status, amount_due FROM core.tax_delinquency
                    WHERE canonical_id = p.canonical_id ORDER BY (status = 'tax_foreclosure') DESC, amount_due DESC NULLS LAST LIMIT 1
                ) td ON TRUE
                LEFT JOIN LATERAL (
                    SELECT loan_uid FROM identity.sba_loans
                    WHERE matched_canonical_id = p.canonical_id AND is_chargeoff IS TRUE LIMIT 1
                ) sba ON TRUE
                LEFT JOIN identity.entities ent ON ent.state_fips = p.state_fips AND ent.entity_name_norm = p.owner_name_norm
                LEFT JOIN identity.owner_clusters oc ON oc.cluster_id = ent.cluster_id
                WHERE p.state_fips = %s
                  AND p.gov_level IS NULL
                  AND COALESCE(p.owner_type, '') <> 'gov'
                  AND COALESCE(p.assessed_total, 0) >= 150000
                  AND (td.status = 'tax_foreclosure' OR sba.loan_uid IS NOT NULL OR COALESCE(p.open_violation_count, 0) >= 2)
            ) q
            ORDER BY (q.tax_status = 'tax_foreclosure') DESC, q.sba_co DESC, q.motiv DESC NULLS LAST, q.assessed_total DESC
            LIMIT 12
            """,
            (st,),
        ).fetchall()
        for r in rows:
            why = []
            if r["tax_status"] == "tax_foreclosure":
                why.append(f"Tax Foreclosure (${int(r['tax_due'] or 0):,})")
            if r["sba_co"]:
                why.append("SBA Charge-Off")
            if r["open_violation_count"]:
                why.append(f"{r['open_violation_count']} Violations")
            _upsert_event(
                conn,
                event_uid=f"strat_dist:{_uid(r['cid'])}",
                canonical_id=r["cid"],
                state_fips=st,
                county_fips=r["county_fips"],
                mandate_code=code,
                event_type="distressed_special_situation",
                severity=92 if (r["tax_status"] == "tax_foreclosure" or r["sba_co"]) else 84,
                title=f"Distressed Off-Market ({' + '.join(why[:2])}): {r['situs_address'] or 'Parcel'}",
                summary=f"{r['situs_city'] or 'NC'} · Assessed ${int(r['assessed_total'] or 0):,} · Owner: {r['owner_name'] or '—'} (Motiv {r['motiv'] or '—'}).",
                payload=dict(r),
            )
            found += 1

    return {"events_detected": found}


def promote_events_to_explorations(
    db: Database,
    *,
    mandate_code: str | None = None,
    max_new: int | None = None,
) -> dict[str, Any]:
    """Promotes highest-severity unprocessed events into `ai.explorations` while enforcing Hypothesis Ledger cooldown."""
    promoted = 0
    skipped_passed = 0
    skipped_active = 0

    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        m_rows = conn.execute(
            """
            SELECT * FROM ai.mandates
            WHERE enabled = true AND (%s::text IS NULL OR code = %s)
            ORDER BY code
            """,
            (mandate_code, mandate_code),
        ).fetchall()

        for m in m_rows:
            cap = int(max_new if max_new is not None else m["daily_trigger_cap"])
            # Count how many explorations already opened today for this mandate
            today_cnt = int(
                conn.execute(
                    "SELECT count(*) AS c FROM ai.explorations WHERE mandate_code = %s AND created_at >= date_trunc('day', now())",
                    (m["code"],),
                ).fetchone()["c"]
            )
            remaining = max(0, cap - today_cnt)
            if remaining <= 0:
                continue

            # Round-robin across event_types so every cycle evaluates diverse opportunities (pads, dark washes, planned threats, active targets)
            events = conn.execute(
                """
                WITH ranked AS (
                    SELECT *,
                        ROW_NUMBER() OVER (PARTITION BY event_type ORDER BY severity DESC, detected_at DESC) AS type_rn
                    FROM ai.market_events
                    WHERE mandate_code = %s
                      AND canonical_id IS NOT NULL
                      AND processed_at IS NULL
                )
                SELECT * FROM ranked
                ORDER BY type_rn ASC, severity DESC, detected_at DESC
                LIMIT %s
                """,
                (m["code"], remaining * 3),
            ).fetchall()

            for ev in events:
                if remaining <= 0:
                    break
                cid = str(ev["canonical_id"])

                # 1. Skip if an open/running exploration already exists for this (parcel, mandate)
                existing_open = conn.execute(
                    """
                    SELECT id FROM ai.explorations
                    WHERE canonical_id = %s::uuid AND mandate_code = %s AND status IN ('open', 'running', 'paused')
                    LIMIT 1
                    """,
                    (cid, m["code"]),
                ).fetchone()
                if existing_open:
                    conn.execute("UPDATE ai.market_events SET processed_at = now() WHERE id = %s", (ev["id"],))
                    skipped_active += 1
                    continue

                # 2. Hypothesis Ledger Hygiene: do NOT re-pitch a parcel the user already PASSED unless a newer event occurred!
                prior_pass = conn.execute(
                    """
                    SELECT decided_at, decision_reason FROM ai.deal_approvals
                    WHERE canonical_id = %s::uuid AND mandate_code = %s AND decision = 'passed'
                    ORDER BY decided_at DESC LIMIT 1
                    """,
                    (cid, m["code"]),
                ).fetchone()
                if prior_pass and prior_pass["decided_at"] and ev["detected_at"] <= prior_pass["decided_at"]:
                    conn.execute("UPDATE ai.market_events SET processed_at = now() WHERE id = %s", (ev["id"],))
                    skipped_passed += 1
                    continue

                # Create Exploration + Root Dual-Graph Nodes (begin -> mandate -> hypothesis) + Anchor!
                exp_row = conn.execute(
                    """
                    INSERT INTO ai.explorations (
                        canonical_id, mandate_code, title, trigger_source, trigger_event_id, status, priority
                    )
                    VALUES (%s::uuid, %s, %s, %s, %s, 'open', %s)
                    RETURNING id
                    """,
                    (cid, m["code"], ev["title"], f"radar:{ev['event_type']}", ev["id"], int(ev["severity"])),
                ).fetchone()
                exp_id = int(exp_row["id"])

                n_begin = int(
                    conn.execute(
                        """
                        INSERT INTO ai.exploration_nodes (exploration_id, kind, state, origin, payload)
                        VALUES (%s, 'begin', 'open', 'tier1_radar', %s::jsonb) RETURNING id
                        """,
                        (exp_id, json.dumps({"event_id": ev["id"], "event_type": ev["event_type"]})),
                    ).fetchone()["id"]
                )
                n_mandate = int(
                    conn.execute(
                        """
                        INSERT INTO ai.exploration_nodes (exploration_id, kind, state, origin, payload)
                        VALUES (%s, 'mandate', 'open', 'tier1_radar', %s::jsonb) RETURNING id
                        """,
                        (exp_id, json.dumps({"mandate_code": m["code"], "title": ev["title"], "summary": ev["summary"]})),
                    ).fetchone()["id"]
                )
                hyp_state = "reopened" if prior_pass else "open"
                hyp_payload = {
                    "thesis": ev["title"],
                    "event_type": ev["event_type"],
                    "reopen_reason": f"New catalyst detected after prior pass ({prior_pass['decision_reason']})" if prior_pass else None,
                }
                n_hyp = int(
                    conn.execute(
                        """
                        INSERT INTO ai.exploration_nodes (exploration_id, kind, state, origin, payload)
                        VALUES (%s, 'hypothesis', %s, 'tier1_radar', %s::jsonb) RETURNING id
                        """,
                        (exp_id, hyp_state, json.dumps(hyp_payload)),
                    ).fetchone()["id"]
                )
                conn.execute(
                    """
                    INSERT INTO ai.exploration_edges (exploration_id, src_id, dst_id, rel)
                    VALUES (%s, %s, %s, 'spawns'), (%s, %s, %s, 'spawns')
                    ON CONFLICT DO NOTHING
                    """,
                    (exp_id, n_begin, n_mandate, exp_id, n_mandate, n_hyp),
                )
                conn.execute(
                    """
                    INSERT INTO ai.exploration_anchors (node_id, canonical_id)
                    VALUES (%s, %s::uuid), (%s, %s::uuid)
                    ON CONFLICT DO NOTHING
                    """,
                    (n_mandate, cid, n_hyp, cid),
                )
                conn.execute("UPDATE ai.market_events SET processed_at = now() WHERE id = %s", (ev["id"],))
                promoted += 1
                remaining -= 1

        conn.commit()

    return {
        "promoted_explorations": promoted,
        "skipped_already_active": skipped_active,
        "skipped_hypothesis_passed": skipped_passed,
    }


def run_tier1_radar(
    db: Database,
    *,
    mandate_code: str | None = None,
    max_new_explorations: int | None = None,
) -> dict[str, Any]:
    """Runs all enabled Tier-1 NC Radar screeners ($0 SQL) and queues top targets for Tier-2 Multi-Desk AI."""
    results: dict[str, Any] = {"mandates": {}}
    with db.connection() as conn:
        conn.execute("SET LOCAL statement_timeout = 0")
        mandates = conn.execute(
            """
            SELECT * FROM ai.mandates
            WHERE enabled = true AND (%s::text IS NULL OR code = %s)
            ORDER BY code
            """,
            (mandate_code, mandate_code),
        ).fetchall()

        for m in mandates:
            code = m["code"]
            if code == "nc_carwash_ops":
                results["mandates"][code] = _scan_nc_carwash_ops(conn, dict(m))
            else:
                results["mandates"][code] = _scan_optional_mandate(conn, dict(m))
        conn.commit()

    promo = promote_events_to_explorations(db, mandate_code=mandate_code, max_new=max_new_explorations)
    results["promotion"] = promo
    return results
