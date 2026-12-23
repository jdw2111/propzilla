"""Permit & Deed Matcher (Propzilla Lessons L52 & L53).

Strict publishable matching lanes:
  1. `direct_parcel_id`: exact (state_fips, county_fips, parcel_id / alt_parcel_id / normalized PIN) match.
  2. `pip`: true PostGIS ST_Contains(parcel.geom, point) within state/county.
  2b. `nearest_25m`: curb/right-of-way permit coordinates within 25m of a parcel in the same county.
  3. `county_address`: normalized situs street address bounded strictly by (state_fips, county_fips).

Deliberately excludes unbounded cross-county address matching and coarse nearest-centroid matching.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pzil.db import Database
from pzil.identity import normalize_address


@dataclass
class MatchDecision:
    canonical_id: str | None
    matched_parcel_id: str | None
    county_fips: str | None
    lane: str  # direct_parcel_id | pip | nearest_25m | county_address | unmatched
    confidence: float


def match_record_in_memory(
    *,
    state_fips: str,
    county_fips: str | None,
    raw_parcel_id: str | None,
    raw_address: str | None,
    parcel_by_key: dict[tuple[str, str, str], dict[str, Any]],
    parcel_by_county_addr: dict[tuple[str, str, str], dict[str, Any]],
) -> MatchDecision:
    """Pure deterministic matcher for unit tests and in-memory DuckDB pipelines."""
    st = state_fips.zfill(2)
    co = county_fips.zfill(3) if county_fips else None

    # Lane 1: Direct composite parcel_id
    if co and raw_parcel_id and raw_parcel_id.strip():
        hit = parcel_by_key.get((st, co, raw_parcel_id.strip().upper()))
        if hit:
            return MatchDecision(
                canonical_id=hit["canonical_id"],
                matched_parcel_id=hit["parcel_id"],
                county_fips=co,
                lane="direct_parcel_id",
                confidence=1.0,
            )

    # Lane 3: County-bounded normalized address (NEVER cross-county!)
    norm_addr = normalize_address(raw_address)
    if co and norm_addr:
        hit = parcel_by_county_addr.get((st, co, norm_addr))
        if hit:
            return MatchDecision(
                canonical_id=hit["canonical_id"],
                matched_parcel_id=hit["parcel_id"],
                county_fips=co,
                lane="county_address",
                confidence=0.98,
            )

    return MatchDecision(canonical_id=None, matched_parcel_id=None, county_fips=co, lane="unmatched", confidence=0.0)


def run_postgis_permit_matcher(db: Database, *, state_fips: str = "37") -> dict[str, int]:
    """Matches unmatched permits in `core.permits` across 4 strict county-bounded lanes."""
    st = state_fips.zfill(2)
    counts = {
        "direct_parcel_id": 0,
        "pip": 0,
        "nearest_25m": 0,
        "county_address": 0,
    }

    with db.connection() as conn:
        counties = [
            r["county_fips"]
            for r in conn.execute(
                """
                SELECT DISTINCT county_fips
                FROM core.permits
                WHERE state_fips = %s AND canonical_id IS NULL
                ORDER BY county_fips NULLS LAST
                """,
                (st,),
            ).fetchall()
        ]

    for co in counties:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")

            # Lane 1: Direct parcel_id / PIN extracted from raw_attributes (exact, alt, or stripped PIN)
            if co:
                r0 = conn.execute(
                    """
                    WITH candidates AS (
                        SELECT
                            permit_uid,
                            TRIM(COALESCE(
                                NULLIF(TRIM(raw_attributes->>'ParcelNumber'), ''),
                                NULLIF(TRIM(raw_attributes->>'PARCEL_ID'), ''),
                                NULLIF(TRIM(raw_attributes->>'parcel_id'), ''),
                                NULLIF(TRIM(raw_attributes->>'PIN15'), ''),
                                NULLIF(TRIM(raw_attributes->>'PIN'), ''),
                                NULLIF(TRIM(raw_attributes->>'PID'), ''),
                                NULLIF(TRIM(raw_attributes->>'REID'), ''),
                                NULLIF(TRIM(raw_attributes->>'MAP_PIN'), '')
                            )) AS raw_pid
                        FROM core.permits
                        WHERE state_fips = %s
                          AND county_fips = %s
                          AND canonical_id IS NULL
                    ),
                    norm_c AS (
                        SELECT
                            permit_uid,
                            raw_pid,
                            regexp_replace(upper(raw_pid), '[^A-Z0-9]', '', 'g') AS pid_alnum,
                            ltrim(regexp_replace(upper(raw_pid), '[^A-Z0-9]', '', 'g'), '0') AS pid_trim
                        FROM candidates
                        WHERE raw_pid IS NOT NULL AND raw_pid <> ''
                    ),
                    p_lookup AS (
                        SELECT
                            canonical_id,
                            parcel_id,
                            alt_parcel_id,
                            regexp_replace(upper(parcel_id), '[^A-Z0-9]', '', 'g') AS pid_alnum,
                            ltrim(regexp_replace(upper(parcel_id), '[^A-Z0-9]', '', 'g'), '0') AS pid_trim,
                            regexp_replace(upper(COALESCE(alt_parcel_id, '')), '[^A-Z0-9]', '', 'g') AS alt_alnum,
                            ltrim(regexp_replace(upper(COALESCE(alt_parcel_id, '')), '[^A-Z0-9]', '', 'g'), '0') AS alt_trim
                        FROM core.parcels
                        WHERE state_fips = %s AND county_fips = %s
                    ),
                    matched_raw AS (
                        SELECT c.permit_uid, p.canonical_id, p.parcel_id, 1 AS prio
                        FROM norm_c AS c
                        JOIN p_lookup AS p ON p.pid_alnum = c.pid_alnum
                        UNION ALL
                        SELECT c.permit_uid, p.canonical_id, p.parcel_id, 2 AS prio
                        FROM norm_c AS c
                        JOIN p_lookup AS p ON p.alt_alnum = c.pid_alnum
                        WHERE p.alt_alnum <> ''
                        UNION ALL
                        SELECT c.permit_uid, p.canonical_id, p.parcel_id, 3 AS prio
                        FROM norm_c AS c
                        JOIN p_lookup AS p ON p.pid_trim = c.pid_trim
                        WHERE length(c.pid_trim) >= 4
                        UNION ALL
                        SELECT c.permit_uid, p.canonical_id, p.parcel_id, 4 AS prio
                        FROM norm_c AS c
                        JOIN p_lookup AS p ON p.alt_trim = c.pid_trim
                        WHERE length(c.pid_trim) >= 4 AND p.alt_trim <> ''
                    ),
                    matched AS (
                        SELECT DISTINCT ON (permit_uid) permit_uid, canonical_id, parcel_id
                        FROM matched_raw
                        ORDER BY permit_uid, prio ASC
                    )
                    UPDATE core.permits AS m
                    SET matched_parcel_id = mt.parcel_id,
                        canonical_id = mt.canonical_id,
                        match_lane = 'direct_parcel_id',
                        match_confidence = 1.000
                    FROM matched AS mt
                    WHERE m.permit_uid = mt.permit_uid
                    """,
                    (st, co, st, co),
                )
                counts["direct_parcel_id"] += max(r0.rowcount or 0, 0)
                conn.commit()

            # Lane 2: True point-in-polygon (ST_Contains) — chunked per county
            conn.execute("SET LOCAL statement_timeout = 0")
            if co:
                r1 = conn.execute(
                    """
                    UPDATE core.permits AS m
                    SET matched_parcel_id = sub.parcel_id,
                        canonical_id = sub.canonical_id,
                        county_fips = sub.county_fips,
                        match_lane = 'pip',
                        match_confidence = 0.995
                    FROM (
                        SELECT DISTINCT ON (m2.permit_uid)
                            m2.permit_uid, p.parcel_id, p.canonical_id, p.county_fips
                        FROM core.permits AS m2
                        JOIN core.parcels AS p
                          ON p.state_fips = %s
                         AND p.county_fips = %s
                         AND p.geom IS NOT NULL
                         AND p.geom && ST_SetSRID(ST_MakePoint(m2.longitude, m2.latitude), 4326)
                         AND ST_Contains(p.geom, ST_SetSRID(ST_MakePoint(m2.longitude, m2.latitude), 4326))
                        WHERE m2.state_fips = %s
                          AND m2.county_fips = %s
                          AND m2.canonical_id IS NULL
                          AND m2.longitude IS NOT NULL
                          AND m2.latitude IS NOT NULL
                        ORDER BY m2.permit_uid, p.assessed_total DESC NULLS LAST
                    ) AS sub
                    WHERE m.permit_uid = sub.permit_uid
                    """,
                    (st, co, st, co),
                )
            else:
                r1 = conn.execute(
                    """
                    UPDATE core.permits AS m
                    SET matched_parcel_id = sub.parcel_id,
                        canonical_id = sub.canonical_id,
                        county_fips = sub.county_fips,
                        match_lane = 'pip',
                        match_confidence = 0.995
                    FROM (
                        SELECT DISTINCT ON (m2.permit_uid)
                            m2.permit_uid, p.parcel_id, p.canonical_id, p.county_fips
                        FROM core.permits AS m2
                        JOIN core.parcels AS p
                          ON p.state_fips = %s
                         AND p.geom IS NOT NULL
                         AND p.geom && ST_SetSRID(ST_MakePoint(m2.longitude, m2.latitude), 4326)
                         AND ST_Contains(p.geom, ST_SetSRID(ST_MakePoint(m2.longitude, m2.latitude), 4326))
                        WHERE m2.state_fips = %s
                          AND m2.county_fips IS NULL
                          AND m2.canonical_id IS NULL
                          AND m2.longitude IS NOT NULL
                          AND m2.latitude IS NOT NULL
                        ORDER BY m2.permit_uid, p.assessed_total DESC NULLS LAST
                    ) AS sub
                    WHERE m.permit_uid = sub.permit_uid
                    """,
                    (st, st),
                )
            counts["pip"] += max(r1.rowcount or 0, 0)
            conn.commit()

            # Lane 2b: Nearest parcel within 25m for curb/ROW permit points
            if co:
                conn.execute("SET LOCAL statement_timeout = 0")
                r1b = conn.execute(
                    """
                    UPDATE core.permits AS m
                    SET matched_parcel_id = sub.parcel_id,
                        canonical_id = sub.canonical_id,
                        match_lane = 'nearest_25m',
                        match_confidence = 0.960
                    FROM (
                        SELECT
                            m2.permit_uid,
                            np.parcel_id,
                            np.canonical_id
                        FROM core.permits AS m2
                        CROSS JOIN LATERAL (
                            SELECT p.parcel_id, p.canonical_id
                            FROM core.parcels AS p
                            WHERE p.state_fips = %s
                              AND p.county_fips = %s
                              AND p.geom IS NOT NULL
                              AND ST_DWithin(p.geom, ST_SetSRID(ST_MakePoint(m2.longitude, m2.latitude), 4326), 0.00027)
                            ORDER BY p.geom <-> ST_SetSRID(ST_MakePoint(m2.longitude, m2.latitude), 4326)
                            LIMIT 1
                        ) AS np
                        WHERE m2.state_fips = %s
                          AND m2.county_fips = %s
                          AND m2.canonical_id IS NULL
                          AND m2.longitude IS NOT NULL
                          AND m2.latitude IS NOT NULL
                    ) AS sub
                    WHERE m.permit_uid = sub.permit_uid
                    """,
                    (st, co, st, co),
                )
                counts["nearest_25m"] += max(r1b.rowcount or 0, 0)
                conn.commit()

            # Lane 3: County-bounded normalized street address (strips trailing city/state/zip & normalizes suffixes)
            if co:
                conn.execute("SET LOCAL statement_timeout = 0")
                r2 = conn.execute(
                    """
                    WITH p_addr AS (
                        SELECT DISTINCT ON (norm_street)
                            canonical_id,
                            parcel_id,
                            regexp_replace(
                                regexp_replace(upper(trim(COALESCE(normalized_address, situs_address))), '[^A-Z0-9 ]', ' ', 'g'),
                                '\\s+', ' ', 'g'
                            ) AS norm_street
                        FROM core.parcels
                        WHERE state_fips = %s
                          AND county_fips = %s
                          AND COALESCE(normalized_address, situs_address) IS NOT NULL
                        ORDER BY norm_street, assessed_total DESC NULLS LAST
                    ),
                    m_addr AS (
                        SELECT
                            permit_uid,
                            -- Take street portion before multi-space city/state/zip or comma
                            regexp_replace(
                                regexp_replace(
                                    upper(trim(split_part(regexp_replace(site_address, '\\s{2,}.*$', ''), ',', 1))),
                                    '[^A-Z0-9 ]', ' ', 'g'
                                ),
                                '\\s+', ' ', 'g'
                            ) AS street_clean
                        FROM core.permits
                        WHERE state_fips = %s
                          AND county_fips = %s
                          AND canonical_id IS NULL
                          AND site_address IS NOT NULL
                          AND trim(site_address) <> ''
                    ),
                    m_norm AS (
                        SELECT
                            permit_uid,
                            regexp_replace(
                                regexp_replace(
                                    regexp_replace(
                                        regexp_replace(
                                            regexp_replace(
                                                regexp_replace(street_clean, ' STREET$', ' ST'),
                                                ' ROAD$', ' RD'),
                                            ' DRIVE$', ' DR'),
                                        ' AVENUE$', ' AVE'),
                                    ' BOULEVARD$', ' BLVD'),
                                ' LANE$', ' LN') AS norm_street
                        FROM m_addr
                        WHERE street_clean <> ''
                    )
                    UPDATE core.permits AS m
                    SET matched_parcel_id = pa.parcel_id,
                        canonical_id = pa.canonical_id,
                        match_lane = 'county_address',
                        match_confidence = 0.980
                    FROM m_norm AS mn
                    JOIN p_addr AS pa ON pa.norm_street = mn.norm_street
                    WHERE m.permit_uid = mn.permit_uid
                    """,
                    (st, co, st, co),
                )
                counts["county_address"] += max(r2.rowcount or 0, 0)
                conn.commit()

            print(f"  [permit_matcher] {st}-{co or 'NULL'}: running totals {counts}", flush=True)

    return counts


def run_deed_parcel_matcher(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Reconciles `core.parcel_transfer_members.canonical_id` against live `core.parcels`
    (fixing dash/punctuation/zero-padding PIN mismatches like Buncombe 021) and refreshes
    each parcel's latest transfer rollup.
    """
    st = state_fips.zfill(2)
    summary: dict[str, Any] = {
        "state_fips": st,
        "counties": {},
        "members_relinked": 0,
        "parcels_rollup_updated": 0,
    }

    with db.connection() as conn:
        counties = [
            r["county_fips"]
            for r in conn.execute(
                """
                SELECT DISTINCT county_fips
                FROM core.parcel_transfer_members
                WHERE state_fips = %s
                ORDER BY county_fips
                """,
                (st,),
            ).fetchall()
        ]

    for co in counties:
        with db.connection() as conn:
            conn.execute("SET LOCAL statement_timeout = 0")
            # Re-link any member whose canonical_id does not exist in core.parcels via normalized PIN
            r_fix = conn.execute(
                """
                WITH unmatched_pids AS (
                    SELECT DISTINCT m.parcel_id,
                        regexp_replace(upper(m.parcel_id), '[^A-Z0-9]', '', 'g') AS pid_alnum,
                        ltrim(regexp_replace(upper(m.parcel_id), '[^A-Z0-9]', '', 'g'), '0') AS pid_trim
                    FROM core.parcel_transfer_members AS m
                    WHERE m.state_fips = %s
                      AND m.county_fips = %s
                      AND NOT EXISTS (
                          SELECT 1 FROM core.parcels p
                          WHERE p.state_fips = %s AND p.county_fips = %s AND p.canonical_id = m.canonical_id
                      )
                ),
                p_lookup AS (
                    SELECT
                        canonical_id,
                        parcel_id,
                        regexp_replace(upper(parcel_id), '[^A-Z0-9]', '', 'g') AS pid_alnum,
                        ltrim(regexp_replace(upper(parcel_id), '[^A-Z0-9]', '', 'g'), '0') AS pid_trim,
                        regexp_replace(upper(COALESCE(alt_parcel_id, '')), '[^A-Z0-9]', '', 'g') AS alt_alnum,
                        ltrim(regexp_replace(upper(COALESCE(alt_parcel_id, '')), '[^A-Z0-9]', '', 'g'), '0') AS alt_trim
                    FROM core.parcels
                    WHERE state_fips = %s AND county_fips = %s
                ),
                resolved_raw AS (
                    SELECT u.parcel_id AS raw_pid, p.canonical_id AS live_cid, 'normalized_pin' AS lane, 1 AS prio
                    FROM unmatched_pids AS u
                    JOIN p_lookup AS p ON p.pid_alnum = u.pid_alnum
                    UNION ALL
                    SELECT u.parcel_id AS raw_pid, p.canonical_id AS live_cid, 'alt_parcel_id' AS lane, 2 AS prio
                    FROM unmatched_pids AS u
                    JOIN p_lookup AS p ON p.alt_alnum = u.pid_alnum
                    WHERE p.alt_alnum <> ''
                    UNION ALL
                    SELECT u.parcel_id AS raw_pid, p.canonical_id AS live_cid, 'trimmed_pin' AS lane, 3 AS prio
                    FROM unmatched_pids AS u
                    JOIN p_lookup AS p ON p.pid_trim = u.pid_trim
                    WHERE length(u.pid_trim) >= 5
                    UNION ALL
                    SELECT u.parcel_id AS raw_pid, p.canonical_id AS live_cid, 'trimmed_pin' AS lane, 4 AS prio
                    FROM unmatched_pids AS u
                    JOIN p_lookup AS p ON p.alt_trim = u.pid_trim
                    WHERE length(u.pid_trim) >= 5 AND p.alt_trim <> ''
                ),
                resolved AS (
                    SELECT DISTINCT ON (raw_pid) raw_pid, live_cid, lane
                    FROM resolved_raw
                    ORDER BY raw_pid, prio ASC
                )
                UPDATE core.parcel_transfer_members AS m
                SET canonical_id = r.live_cid,
                    match_lane = r.lane,
                    match_confidence = 0.995
                FROM resolved AS r
                WHERE m.state_fips = %s
                  AND m.county_fips = %s
                  AND m.parcel_id = r.raw_pid
                """,
                (st, co, st, co, st, co, st, co),
            )
            relinked = max(r_fix.rowcount or 0, 0)
            conn.commit()

            # Refresh core.parcels latest sale rollup strictly via live canonical_id
            conn.execute("SET LOCAL statement_timeout = 0")
            r_roll = conn.execute(
                """
                UPDATE core.parcels AS p
                SET last_transfer_id = latest.transfer_id,
                    last_sale_date = latest.sale_date,
                    last_sale_price = latest.allocated_price,
                    last_sale_price_basis = latest.price_basis,
                    last_transfer_total_price = latest.total_consideration,
                    last_transfer_parcel_count = latest.parcel_count
                FROM (
                    SELECT DISTINCT ON (m.canonical_id)
                        m.canonical_id,
                        t.transfer_id,
                        t.sale_date,
                        m.allocated_price,
                        m.price_basis,
                        t.total_consideration,
                        t.parcel_count
                    FROM core.parcel_transfer_members AS m
                    JOIN core.parcel_transfers AS t ON t.transfer_id = m.transfer_id
                    WHERE m.state_fips = %s AND m.county_fips = %s
                    ORDER BY m.canonical_id, t.sale_date DESC NULLS LAST, t.total_consideration DESC NULLS LAST
                ) AS latest
                WHERE p.state_fips = %s
                  AND p.county_fips = %s
                  AND p.canonical_id = latest.canonical_id
                  AND (p.last_transfer_id IS DISTINCT FROM latest.transfer_id OR p.last_sale_date IS DISTINCT FROM latest.sale_date)
                """,
                (st, co, st, co),
            )
            rolled = max(r_roll.rowcount or 0, 0)
            conn.commit()

            summary["counties"][co] = {"members_relinked": relinked, "parcels_rollup_updated": rolled}
            summary["members_relinked"] += relinked
            summary["parcels_rollup_updated"] += rolled
            print(f"  [deed_matcher] {st}-{co}: relinked={relinked:,}, parcels_updated={rolled:,}", flush=True)

    return summary
