"""NC Owner Identity & Knowledge Graph Engine (Graph A Extension).

Builds an evidence-backed, temporal, reversible Owner Knowledge Graph directly on
PostgreSQL (`identity.*`) at $0 data cost, connecting:
  1. Canonicalized entities (`D R HORTON INC` == `DR HORTON INC`) including LLCs,
     corps, trusts, AND individual owners (car washes, active listings, multi-parcel,
     high-value commercial).
  2. Related-party <= $100 county deed transfers (`DEED_VEIL_PIERCE`, proven_record 0.90)
     where an individual transferred directly into/out of an LLC/corp/trust.
  3. NC State Board of Elections public voter links (`VOTER_ADDRESS_MATCH` 0.82 &
     `VOTER_OWNER_DIRECT` 0.88) enriching principals with `birth_year` (age) and
     `voter_status` (`ACTIVE`/`REMOVED`/inactive).
  4. Filtered shared street mailing address clustering (`SHARED_MAIL_ADDRESS`),
     explicitly blocking PO Boxes, UPS/FedEx stores, commercial registered-agent mills,
     and high-density office towers (> 25 entities) to prevent false merges.
  5. CMBS commercial loans (`CMBS_SPONSOR`), SBA 504/7(a) loans (`SBA_LOAN_BORROWER`),
     and SEC EDGAR Form D syndications (`FORM_D_RELATED_PERSON`).
  6. Permit & planned-project developer links (`PERMIT_DEVELOPER_LINK`).
  7. Reversible connected-component `identity.owner_clusters` (respecting human
     `identity.cluster_overrides` splits/merges) with full portfolio rollups,
     24-month buy/sell velocity, sister active listings, debt/equity flags, and a
     deterministic `motivation_score` (0-100).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date
from typing import Any

from pzil.db import Database

# Commercial registered-agent mills, virtual mailrooms, and non-ownership shared addresses
# that MUST NEVER be auto-clustered into beneficial-ownership portfolios.
BLOCKED_SHARED_ADDR_PATTERNS = (
    "PO BOX%",
    "P O BOX%",
    "POST OFFICE BOX%",
    "PMB %",
    "%C T CORP%",
    "%CT CORP%",
    "%CORPORATION SERVICE%",
    "%CSC %",
    "%LEGALZOOM%",
    "%REGISTERED AGENTS%",
    "%NORTHWEST REGISTERED%",
    "%CAPITOL CORPORATE%",
    "%INCORP SERVICES%",
    "%UNITED AGENT%",
    "%UPS STORE%",
    "%FEDEX%",
    "%160 MINE LAKE%",       # Major NC registered agent office (Raleigh)
    "%2626 GLENWOOD AVE%",   # Major NC registered agent office (Raleigh)
    "%327 HILLSBOROUGH%",    # NC RA office
    "%150 FAYETTEVILLE%",    # Major downtown Raleigh RA/law tower
    "%4208 SIX FORKS%",      # Major Raleigh executive/virtual suite
    "%8480 HONEYCUTT%",      # Virtual office / RA hub
    "%101 N TRYON%",         # Bank of America / law tower
    "%301 S COLLEGE%",       # Wells Fargo / law tower
    "%201 S TRYON%",         # Charlotte tower
    "%600 S TRYON%",         # Charlotte tower
    "%100 N TRYON%",         # Charlotte tower
)

_ENTITY_SUFFIX_RE = re.compile(
    r"\b(L\s*L\s*C|LLC|L\s*P|LP|L\s*L\s*P|LLP|INC|INCORPORATED|CORP|CORPORATION|"
    r"CO|COMPANY|LTD|LIMITED|TRUST|REVOCABLE|IRREVOCABLE|LIVING|FAMILY|ET\s+AL|ET\s+UX|ET\s+VIR)\b",
    re.I,
)
_NON_ALNUM_RE = re.compile(r"[^A-Z0-9]+")


def canonical_owner_key(name: str | None) -> str | None:
    """Computes a collapsed alphanumeric key so `D R HORTON INC` == `DR HORTON INC`."""
    if not name:
        return None
    s = _NON_ALNUM_RE.sub(" ", name.upper()).strip()
    s = _ENTITY_SUFFIX_RE.sub(" ", s)
    s = _NON_ALNUM_RE.sub("", s)
    return s[:80] if len(s) >= 3 else None


def canonical_person_key(name: str | None) -> str | None:
    """Computes an order-tolerant normalized person key (`SMITH, JOHN A` -> `JOHNSMITH`)."""
    if not name:
        return None
    s = name.upper().strip()
    if "," in s:
        parts = [p.strip() for p in s.split(",", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            s = f"{parts[1]} {parts[0]}"
    tokens = [t for t in re.split(r"[^A-Z]+", s) if t and t not in ("JR", "SR", "II", "III", "IV", "MR", "MRS", "MS", "DR", "ESTATE", "OF", "THE", "TRUSTEE", "ET", "AL", "UX", "VIR")]
    if len(tokens) < 2:
        return None
    # First + Last (drop single-letter middle initial for consistent matching)
    first = tokens[0]
    last = tokens[-1]
    if len(first) < 2 or len(last) < 2:
        return None
    return f"{first}_{last}"[:80]


def normalize_street_key(addr: str | None) -> str | None:
    """Normalizes a street address to a clean uppercase alphanumeric string for exact matching."""
    if not addr:
        return None
    s = re.sub(r"[^A-Z0-9 ]", " ", addr.upper())
    s = re.sub(r"\s+", " ", s).strip()
    # Strip trailing suite/unit designators only when matching base street carefully; keep core
    if len(s) < 6:
        return None
    return s[:120]


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        root = x
        while self.parent.get(root, root) != root:
            root = self.parent[root]
        while x != root:
            nxt = self.parent.get(x, root)
            self.parent[x] = root
            x = nxt
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def rebuild_owner_knowledge_graph(
    db: Database,
    *,
    state_fips: str = "37",
    include_all_individuals_min_value: float = 1_500_000.0,
) -> dict[str, Any]:
    """Rebuilds the full NC Owner Knowledge Graph (`identity.*`) deterministically in Postgres."""
    st = state_fips.zfill(2)
    cur_year = date.today().year
    stats: dict[str, Any] = {
        "state_fips": st,
        "entities_upserted": 0,
        "persons_upserted": 0,
        "edges": {},
        "clusters_built": 0,
        "multi_entity_clusters": 0,
    }

    blocked_sql = " AND ".join(
        f"e.primary_addr_norm NOT LIKE '{pat.replace('%', '%%')}'" for pat in BLOCKED_SHARED_ADDR_PATTERNS
    )

    with db.connection() as conn:
        conn.execute("SET statement_timeout = 0")

        # ------------------------------------------------------------------
        # 1. Upsert ALL corporate/LLC/trust entities + targeted individual owners
        #    (all car-wash owners, all active-listing owners, multi-parcel owners,
        #     or commercial/high-value individual owners >= $400k).
        # ------------------------------------------------------------------
        r_corp = conn.execute(
            """
            INSERT INTO identity.entities (
                state_fips, entity_name, entity_name_norm, entity_kind,
                canonical_key, primary_addr_norm, primary_city, primary_state, primary_zip5,
                parcel_count, total_assessed_usd, updated_at
            )
            SELECT
                state_fips,
                MIN(owner_name) AS entity_name,
                owner_name_norm,
                MIN(owner_type) AS entity_kind,
                NULLIF(
                    regexp_replace(
                        regexp_replace(
                            upper(owner_name_norm),
                            '\\y(LLC|L L C|LP|L P|LLP|INC|INCORPORATED|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|TRUST|REVOCABLE|IRREVOCABLE|LIVING|FAMILY)\\y',
                            ' ', 'g'
                        ),
                        '[^A-Z0-9]+', '', 'g'
                    ),
                    ''
                ) AS canonical_key,
                MAX(NULLIF(upper(regexp_replace(trim(coalesce(mail_address, '')), '[^A-Za-z0-9 ]', ' ', 'g')), '')) AS primary_addr_norm,
                MAX(upper(NULLIF(trim(mail_city), ''))) AS primary_city,
                MAX(upper(NULLIF(trim(mail_state), ''))) AS primary_state,
                MAX(NULLIF(left(regexp_replace(coalesce(mail_zip5, ''), '[^0-9]', '', 'g'), 5), '')) AS primary_zip5,
                COUNT(*)::int AS parcel_count,
                COALESCE(SUM(assessed_total), 0) AS total_assessed_usd,
                now()
            FROM core.parcels
            WHERE state_fips = %s
              AND owner_name_norm IS NOT NULL
              AND length(owner_name_norm) >= 3
              AND owner_type IN ('llc', 'corp', 'trust')
            GROUP BY state_fips, owner_name_norm
            ON CONFLICT (state_fips, entity_name_norm) DO UPDATE SET
                canonical_key = EXCLUDED.canonical_key,
                primary_addr_norm = EXCLUDED.primary_addr_norm,
                primary_city = EXCLUDED.primary_city,
                primary_state = EXCLUDED.primary_state,
                primary_zip5 = EXCLUDED.primary_zip5,
                parcel_count = EXCLUDED.parcel_count,
                total_assessed_usd = EXCLUDED.total_assessed_usd,
                updated_at = now()
            """,
            (st,),
        )

        # Upsert individual owners of car washes, active listings, commercial parcels, or >= $1.5M parcels
        # Single-pass UNION (zero self-join on 5.8M rows) -> completes in ~3 seconds!
        r_ind = conn.execute(
            """
            WITH target_parcels AS (
                SELECT p.canonical_id, p.state_fips, p.owner_name, p.owner_name_norm,
                       p.mail_address, p.mail_city, p.mail_state, p.mail_zip5, p.assessed_total
                FROM enrichment.car_washes AS cw
                JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id AND p.state_fips = %s
                WHERE cw.state_fips = %s AND p.owner_type = 'individual' AND p.owner_name_norm IS NOT NULL
                UNION
                SELECT p.canonical_id, p.state_fips, p.owner_name, p.owner_name_norm,
                       p.mail_address, p.mail_city, p.mail_state, p.mail_zip5, p.assessed_total
                FROM market.listings AS ml
                JOIN core.parcels AS p ON p.canonical_id = ml.canonical_id AND p.state_fips = %s
                WHERE ml.status = 'active' AND ml.canonical_id IS NOT NULL
                  AND p.owner_type = 'individual' AND p.owner_name_norm IS NOT NULL
                UNION
                SELECT p.canonical_id, p.state_fips, p.owner_name, p.owner_name_norm,
                       p.mail_address, p.mail_city, p.mail_state, p.mail_zip5, p.assessed_total
                FROM core.parcels AS p
                WHERE p.state_fips = %s
                  AND p.owner_type = 'individual'
                  AND p.owner_name_norm IS NOT NULL
                  AND length(p.owner_name_norm) >= 4
                  AND (p.property_class ILIKE 'comm%%' OR p.assessed_total >= %s)
            )
            INSERT INTO identity.entities (
                state_fips, entity_name, entity_name_norm, entity_kind,
                canonical_key, primary_addr_norm, primary_city, primary_state, primary_zip5,
                parcel_count, total_assessed_usd, updated_at
            )
            SELECT
                state_fips,
                MIN(owner_name) AS entity_name,
                owner_name_norm,
                'individual' AS entity_kind,
                NULLIF(regexp_replace(upper(owner_name_norm), '[^A-Z0-9]+', '', 'g'), '') AS canonical_key,
                MAX(NULLIF(upper(regexp_replace(trim(coalesce(mail_address, '')), '[^A-Za-z0-9 ]', ' ', 'g')), '')) AS primary_addr_norm,
                MAX(upper(NULLIF(trim(mail_city), ''))) AS primary_city,
                MAX(upper(NULLIF(trim(mail_state), ''))) AS primary_state,
                MAX(NULLIF(left(regexp_replace(coalesce(mail_zip5, ''), '[^0-9]', '', 'g'), 5), '')) AS primary_zip5,
                COUNT(*)::int AS parcel_count,
                COALESCE(SUM(assessed_total), 0) AS total_assessed_usd,
                now()
            FROM target_parcels
            GROUP BY state_fips, owner_name_norm
            ON CONFLICT (state_fips, entity_name_norm) DO UPDATE SET
                canonical_key = EXCLUDED.canonical_key,
                primary_addr_norm = EXCLUDED.primary_addr_norm,
                primary_city = EXCLUDED.primary_city,
                primary_state = EXCLUDED.primary_state,
                primary_zip5 = EXCLUDED.primary_zip5,
                parcel_count = EXCLUDED.parcel_count,
                total_assessed_usd = EXCLUDED.total_assessed_usd,
                updated_at = now()
            """,
            (st, st, st, st, include_all_individuals_min_value),
        )
        stats["entities_upserted"] = (r_corp.rowcount or 0) + (r_ind.rowcount or 0)
        conn.commit()

        # Cleanly refresh derived edges (keep manual links & overrides)
        conn.execute(
            "DELETE FROM identity.edges WHERE state_fips = %s AND rel_type <> 'MANUAL_LINK'",
            (st,),
        )
        conn.commit()

        # ------------------------------------------------------------------
        # 2. EDGE TYPE A: CANONICAL_NAME_ALIAS (fixes "D R HORTON" == "DR HORTON")
        # ------------------------------------------------------------------
        r_alias = conn.execute(
            """
            WITH grouped AS (
                SELECT
                    canonical_key,
                    MIN(entity_id::text)::uuid AS anchor_id,
                    COUNT(*) AS cnt
                FROM identity.entities
                WHERE state_fips = %s
                  AND entity_kind IN ('llc', 'corp', 'trust')
                  AND canonical_key IS NOT NULL
                  AND length(canonical_key) >= 6
                GROUP BY canonical_key
                HAVING COUNT(*) BETWEEN 2 AND 12
            )
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, source_id, redistribution_policy, evidence_json
            )
            SELECT
                %s, 'entity', LEAST(e.entity_id::text, g.anchor_id::text),
                'entity', GREATEST(e.entity_id::text, g.anchor_id::text),
                'CANONICAL_NAME_ALIAS', 'proven_record', 0.940,
                'pzil_canonical_name', 'public_unrestricted',
                jsonb_build_object('canonical_key', g.canonical_key, 'entity_name', e.entity_name)
            FROM identity.entities AS e
            JOIN grouped AS g ON g.canonical_key = e.canonical_key
            WHERE e.state_fips = %s
              AND e.entity_kind IN ('llc', 'corp', 'trust')
              AND e.entity_id <> g.anchor_id
            ON CONFLICT DO NOTHING
            """,
            (st, st, st),
        )
        stats["edges"]["CANONICAL_NAME_ALIAS"] = r_alias.rowcount or 0
        conn.commit()

        # ------------------------------------------------------------------
        # 3. EDGE TYPE B: SHARED_MAIL_ADDRESS (sister LLC clustering with strict
        #    anti-false-merge blocklist for PO Boxes & commercial RA mills)
        # ------------------------------------------------------------------
        r_addr = conn.execute(
            f"""
            WITH eligible AS (
                SELECT e.entity_id, e.entity_name, e.primary_addr_norm, e.primary_zip5, e.parcel_count
                FROM identity.entities AS e
                WHERE e.state_fips = %s
                  AND e.entity_kind IN ('llc', 'corp', 'trust')
                  AND e.primary_addr_norm IS NOT NULL
                  AND length(e.primary_addr_norm) >= 8
                  AND {blocked_sql}
            ),
            addr_groups AS (
                SELECT
                    primary_addr_norm,
                    COALESCE(primary_zip5, '') AS zip5,
                    MIN(entity_id::text)::uuid AS anchor_id,
                    COUNT(*) AS ent_cnt
                FROM eligible
                GROUP BY primary_addr_norm, COALESCE(primary_zip5, '')
                HAVING COUNT(*) BETWEEN 2 AND 25
            )
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, source_id, redistribution_policy, evidence_json
            )
            SELECT
                %s,
                'entity', LEAST(e.entity_id::text, g.anchor_id::text),
                'entity', GREATEST(e.entity_id::text, g.anchor_id::text),
                'SHARED_MAIL_ADDRESS',
                CASE WHEN g.ent_cnt <= 6 THEN 'strong_corroboration' ELSE 'weak_clue' END,
                CASE WHEN g.ent_cnt <= 3 THEN 0.780 WHEN g.ent_cnt <= 6 THEN 0.700 ELSE 0.520 END,
                'nc_onemap_tax_roll', 'public_unrestricted',
                jsonb_build_object(
                    'shared_address', g.primary_addr_norm,
                    'zip5', g.zip5,
                    'entities_at_address', g.ent_cnt
                )
            FROM eligible AS e
            JOIN addr_groups AS g
              ON g.primary_addr_norm = e.primary_addr_norm
             AND g.zip5 = COALESCE(e.primary_zip5, '')
            WHERE e.entity_id <> g.anchor_id
            ON CONFLICT DO NOTHING
            """,
            (st, st),
        )
        stats["edges"]["SHARED_MAIL_ADDRESS"] = r_addr.rowcount or 0
        conn.commit()

        # ------------------------------------------------------------------
        # 4. EDGE TYPE C: DEED_VEIL_PIERCE (70,355+ related-party <= $100 county deeds
        #    where an individual transferred directly into/out of an LLC/corp/trust!)
        # ------------------------------------------------------------------
        deed_rows = conn.execute(
            """
            WITH raw_veil AS (
                SELECT
                    upper(regexp_replace(trim(t.grantee_name), '[^A-Za-z0-9 ]', ' ', 'g')) AS ent_norm,
                    trim(t.grantor_name) AS person_raw,
                    COALESCE(t.sale_date, t.recording_date) AS eff_dt,
                    t.deed_book, t.deed_page, t.instrument_number, t.total_consideration, t.source_id
                FROM core.parcel_transfers AS t
                WHERE t.state_fips = %s
                  AND t.grantor_name IS NOT NULL AND t.grantee_name IS NOT NULL
                  AND COALESCE(t.total_consideration, 0) <= 100
                  AND t.grantee_name ~* '\\y(LLC|LP|INC|TRUST|HOLDINGS|PROPERTIES)\\y'
                  AND t.grantor_name !~* '\\y(LLC|LP|INC|TRUST|HOLDINGS|PROPERTIES|BANK|COUNTY|CITY|STATE|CORP|COMPANY|MORTGAGE|ESTATE|SHERIFF|TRUSTEE|SECRETARY|HUD|FANNIE|FREDDIE)\\y'
                  AND length(trim(t.grantor_name)) BETWEEN 5 AND 55
                UNION ALL
                SELECT
                    upper(regexp_replace(trim(t.grantor_name), '[^A-Za-z0-9 ]', ' ', 'g')) AS ent_norm,
                    trim(t.grantee_name) AS person_raw,
                    COALESCE(t.sale_date, t.recording_date) AS eff_dt,
                    t.deed_book, t.deed_page, t.instrument_number, t.total_consideration, t.source_id
                FROM core.parcel_transfers AS t
                WHERE t.state_fips = %s
                  AND t.grantor_name IS NOT NULL AND t.grantee_name IS NOT NULL
                  AND COALESCE(t.total_consideration, 0) <= 100
                  AND t.grantor_name ~* '\\y(LLC|LP|INC|TRUST|HOLDINGS|PROPERTIES)\\y'
                  AND t.grantee_name !~* '\\y(LLC|LP|INC|TRUST|HOLDINGS|PROPERTIES|BANK|COUNTY|CITY|STATE|CORP|COMPANY|MORTGAGE|ESTATE|SHERIFF|TRUSTEE|SECRETARY|HUD|FANNIE|FREDDIE)\\y'
                  AND length(trim(t.grantee_name)) BETWEEN 5 AND 55
            )
            SELECT DISTINCT ON (e.entity_id, upper(regexp_replace(r.person_raw, '[^A-Za-z0-9 ]', ' ', 'g')))
                e.entity_id::text AS entity_id,
                e.primary_zip5,
                e.primary_city,
                r.person_raw,
                r.eff_dt,
                r.deed_book,
                r.deed_page,
                r.instrument_number,
                r.total_consideration::float8 AS consideration,
                r.source_id
            FROM raw_veil AS r
            JOIN identity.entities AS e
              ON e.state_fips = %s
             AND e.entity_name_norm = regexp_replace(r.ent_norm, '\\s+', ' ', 'g')
            ORDER BY e.entity_id, upper(regexp_replace(r.person_raw, '[^A-Za-z0-9 ]', ' ', 'g')), r.eff_dt DESC NULLS LAST
            """,
            (st, st, st),
        ).fetchall()

        person_batch: list[tuple[Any, ...]] = []
        deed_edge_specs: list[tuple[Any, ...]] = []
        seen_persons: set[tuple[str, str]] = set()
        for row in deed_rows:
            pkey = canonical_person_key(row["person_raw"])
            if not pkey:
                continue
            zip5 = row["primary_zip5"] or ""
            pnorm = re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", row["person_raw"].upper())).strip()
            if (pkey, zip5) not in seen_persons:
                seen_persons.add((pkey, zip5))
                person_batch.append(
                    (
                        st, row["person_raw"], pnorm, pkey,
                        row["primary_city"], "NC", zip5 or None,
                        0.900, row["source_id"] or "nc_county_deeds", "public_unrestricted",
                    )
                )
            deed_edge_specs.append(
                (
                    row["entity_id"], pkey, zip5, row["eff_dt"],
                    row["source_id"] or "nc_county_deeds",
                    json.dumps(
                        {
                            "person_raw": row["person_raw"],
                            "deed_book": row["deed_book"],
                            "deed_page": row["deed_page"],
                            "instrument_number": row["instrument_number"],
                            "consideration": row["consideration"],
                        }
                    ),
                )
            )

        if person_batch:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO identity.persons (
                        state_fips, full_name, full_name_norm, canonical_name_key,
                        primary_city, primary_state, primary_zip5,
                        confidence, source_id, redistribution_policy, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (state_fips, canonical_name_key, COALESCE(primary_zip5, ''))
                    DO UPDATE SET updated_at = now()
                    """,
                    person_batch,
                )
        conn.commit()

        # Resolve person_id map for deed veil-pierce edges
        if deed_edge_specs:
            pmap_rows = conn.execute(
                "SELECT person_id::text AS pid, canonical_name_key, COALESCE(primary_zip5, '') AS zip5 FROM identity.persons WHERE state_fips = %s",
                (st,),
            ).fetchall()
            pmap = {(r["canonical_name_key"], r["zip5"]): r["pid"] for r in pmap_rows}
            edge_tuples = []
            for eid, pkey, zip5, eff_dt, src_id, ev_json in deed_edge_specs:
                pid = pmap.get((pkey, zip5))
                if not pid:
                    continue
                edge_tuples.append((st, "person", pid, "entity", eid, "DEED_VEIL_PIERCE", "proven_record", 0.900, eff_dt, src_id, "public_unrestricted", ev_json))
            if edge_tuples:
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO identity.edges (
                            state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                            evidence_tier, confidence, effective_from, source_id,
                            redistribution_policy, evidence_json
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                        ON CONFLICT DO NOTHING
                        """,
                        edge_tuples,
                    )
                stats["edges"]["DEED_VEIL_PIERCE"] = len(edge_tuples)
        conn.commit()

        # ------------------------------------------------------------------
        # 5. EDGE TYPE D: VOTER_ADDRESS_MATCH (LLCs/corps/trusts -> NC Voter
        #    principals WITH birth_year & voter_status!)
        # ------------------------------------------------------------------
        r_vpers = conn.execute(
            f"""
            WITH single_family_voter_addrs AS (
                SELECT res_addr_norm
                FROM identity.nc_voter_raw
                WHERE res_addr_norm IS NOT NULL
                  AND length(res_addr_norm) >= 8
                  AND res_addr_norm NOT LIKE 'PO BOX%%'
                  AND res_addr_norm NOT LIKE 'P O BOX%%'
                GROUP BY res_addr_norm
                HAVING COUNT(*) BETWEEN 1 AND 3
            ),
            matched AS (
                SELECT DISTINCT ON (v.ncid)
                    v.ncid,
                    concat_ws(' ', v.first_name, v.last_name) AS full_name,
                    v.full_name_norm,
                    upper(regexp_replace(coalesce(v.first_name,''), '[^A-Za-z]', '', 'g')) || '_' ||
                    upper(regexp_replace(coalesce(v.last_name,''), '[^A-Za-z]', '', 'g')) AS ckey,
                    v.birth_year,
                    CASE WHEN v.birth_year BETWEEN 1915 AND 2008 THEN (%s - v.birth_year)::smallint ELSE NULL END AS est_age,
                    v.voter_status_desc,
                    v.res_addr_norm,
                    v.res_city,
                    v.res_state,
                    v.res_zip5,
                    e.entity_id::text AS entity_id
                FROM identity.entities AS e
                JOIN single_family_voter_addrs AS sf ON sf.res_addr_norm = e.primary_addr_norm
                JOIN identity.nc_voter_raw AS v ON v.res_addr_norm = sf.res_addr_norm
                WHERE e.state_fips = %s
                  AND e.entity_kind IN ('llc', 'corp', 'trust')
                  AND {blocked_sql}
                  AND length(coalesce(v.first_name,'')) >= 2
                  AND length(coalesce(v.last_name,'')) >= 2
            ),
            upserted_p AS (
                INSERT INTO identity.persons (
                    state_fips, full_name, full_name_norm, canonical_name_key,
                    ncid, birth_year, estimated_age, voter_status, res_addr_norm,
                    primary_city, primary_state, primary_zip5,
                    confidence, source_id, redistribution_policy, updated_at
                )
                SELECT DISTINCT ON (ckey, COALESCE(res_zip5, ''))
                    %s, full_name, full_name_norm, left(ckey, 80),
                    ncid, birth_year, est_age, voter_status_desc, res_addr_norm,
                    res_city, COALESCE(res_state, 'NC'), res_zip5,
                    0.820, 'nc_sbe_voter_file', 'internal_only_no_resale', now()
                FROM matched
                ORDER BY ckey, COALESCE(res_zip5, ''), (voter_status_desc = 'ACTIVE') DESC, birth_year ASC NULLS LAST
                ON CONFLICT (state_fips, canonical_name_key, COALESCE(primary_zip5, '')) DO UPDATE SET
                    ncid = COALESCE(EXCLUDED.ncid, identity.persons.ncid),
                    birth_year = COALESCE(EXCLUDED.birth_year, identity.persons.birth_year),
                    estimated_age = COALESCE(EXCLUDED.estimated_age, identity.persons.estimated_age),
                    voter_status = COALESCE(EXCLUDED.voter_status, identity.persons.voter_status),
                    res_addr_norm = COALESCE(EXCLUDED.res_addr_norm, identity.persons.res_addr_norm),
                    updated_at = now()
                RETURNING person_id, canonical_name_key, COALESCE(primary_zip5, '') AS zip5
            )
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, source_id, redistribution_policy, evidence_json
            )
            SELECT DISTINCT ON (p.person_id, m.entity_id)
                %s, 'person', p.person_id::text, 'entity', m.entity_id,
                'VOTER_ADDRESS_MATCH', 'strong_corroboration', 0.820,
                'nc_sbe_voter_file', 'internal_only_no_resale',
                jsonb_build_object(
                    'ncid', m.ncid,
                    'matched_address', m.res_addr_norm,
                    'birth_year', m.birth_year,
                    'estimated_age', m.est_age,
                    'voter_status', m.voter_status_desc
                )
            FROM matched AS m
            JOIN upserted_p AS p
              ON p.canonical_name_key = left(m.ckey, 80)
             AND p.zip5 = COALESCE(m.res_zip5, '')
            ORDER BY p.person_id, m.entity_id
            ON CONFLICT DO NOTHING
            """,
            (cur_year, st, st, st),
        )
        stats["edges"]["VOTER_ADDRESS_MATCH"] = r_vpers.rowcount or 0
        conn.commit()

        # ------------------------------------------------------------------
        # 6. EDGE TYPE E: VOTER_OWNER_DIRECT (links individual parcel owners—
        #    including 413 NC car-wash individuals—to exact voter age & status!)
        # ------------------------------------------------------------------
        r_vind = conn.execute(
            """
            WITH ind_entities AS (
                SELECT entity_id, entity_name, entity_name_norm, primary_addr_norm, primary_zip5
                FROM identity.entities
                WHERE state_fips = %s
                  AND entity_kind = 'individual'
                  AND primary_addr_norm IS NOT NULL
                  AND length(primary_addr_norm) >= 8
                  AND primary_addr_norm NOT LIKE 'PO BOX%%'
                  AND primary_addr_norm NOT LIKE 'P O BOX%%'
            ),
            addr_hits AS (
                SELECT
                    e.entity_id::text AS entity_id,
                    v.ncid,
                    concat_ws(' ', v.first_name, v.last_name) AS full_name,
                    v.full_name_norm,
                    upper(regexp_replace(coalesce(v.first_name,''), '[^A-Za-z]', '', 'g')) || '_' ||
                    upper(regexp_replace(coalesce(v.last_name,''), '[^A-Za-z]', '', 'g')) AS ckey,
                    v.birth_year,
                    CASE WHEN v.birth_year BETWEEN 1915 AND 2008 THEN (%s - v.birth_year)::smallint ELSE NULL END AS est_age,
                    v.voter_status_desc,
                    v.res_addr_norm,
                    v.res_city,
                    v.res_state,
                    v.res_zip5,
                    CASE
                        WHEN position(upper(v.last_name) IN e.entity_name_norm) > 0
                         AND position(upper(v.first_name) IN e.entity_name_norm) > 0 THEN 0.930
                        WHEN position(upper(v.last_name) IN e.entity_name_norm) > 0 THEN 0.860
                        ELSE 0.780
                    END AS match_conf
                FROM ind_entities AS e
                JOIN identity.nc_voter_raw AS v
                  ON v.res_addr_norm = e.primary_addr_norm
                WHERE length(coalesce(v.first_name,'')) >= 2
                  AND length(coalesce(v.last_name,'')) >= 2
                  AND position(upper(v.last_name) IN e.entity_name_norm) > 0
            ),
            upserted_p AS (
                INSERT INTO identity.persons (
                    state_fips, full_name, full_name_norm, canonical_name_key,
                    ncid, birth_year, estimated_age, voter_status, res_addr_norm,
                    primary_city, primary_state, primary_zip5,
                    confidence, source_id, redistribution_policy, updated_at
                )
                SELECT DISTINCT ON (ckey, COALESCE(res_zip5, ''))
                    %s, full_name, full_name_norm, left(ckey, 80),
                    ncid, birth_year, est_age, voter_status_desc, res_addr_norm,
                    res_city, COALESCE(res_state, 'NC'), res_zip5,
                    match_conf, 'nc_sbe_voter_file', 'internal_only_no_resale', now()
                FROM addr_hits
                ORDER BY ckey, COALESCE(res_zip5, ''), match_conf DESC, birth_year ASC NULLS LAST
                ON CONFLICT (state_fips, canonical_name_key, COALESCE(primary_zip5, '')) DO UPDATE SET
                    ncid = COALESCE(EXCLUDED.ncid, identity.persons.ncid),
                    birth_year = COALESCE(EXCLUDED.birth_year, identity.persons.birth_year),
                    estimated_age = COALESCE(EXCLUDED.estimated_age, identity.persons.estimated_age),
                    voter_status = COALESCE(EXCLUDED.voter_status, identity.persons.voter_status),
                    updated_at = now()
                RETURNING person_id, canonical_name_key, COALESCE(primary_zip5, '') AS zip5
            )
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, source_id, redistribution_policy, evidence_json
            )
            SELECT DISTINCT ON (p.person_id, h.entity_id)
                %s, 'person', p.person_id::text, 'entity', h.entity_id,
                'VOTER_OWNER_DIRECT', 'strong_corroboration', h.match_conf,
                'nc_sbe_voter_file', 'internal_only_no_resale',
                jsonb_build_object(
                    'ncid', h.ncid,
                    'matched_address', h.res_addr_norm,
                    'birth_year', h.birth_year,
                    'estimated_age', h.est_age,
                    'voter_status', h.voter_status_desc
                )
            FROM addr_hits AS h
            JOIN upserted_p AS p
              ON p.canonical_name_key = left(h.ckey, 80)
             AND p.zip5 = COALESCE(h.res_zip5, '')
            ORDER BY p.person_id, h.entity_id, h.match_conf DESC
            ON CONFLICT DO NOTHING
            """,
            (st, cur_year, st, st),
        )
        stats["edges"]["VOTER_OWNER_DIRECT"] = r_vind.rowcount or 0
        conn.commit()

        # 6b. Second pass for individual owners (e.g. PO Box mailers): unambiguous 1-to-1
        #     match on (first_last + primary_zip5) in NC voter rolls!
        r_vind2 = conn.execute(
            """
            WITH unmatched_ind AS (
                SELECT
                    e.entity_id::text AS entity_id,
                    e.entity_name,
                    e.entity_name_norm,
                    e.primary_zip5,
                    regexp_split_to_array(trim(e.entity_name_norm), '\\s+') AS toks
                FROM identity.entities AS e
                WHERE e.state_fips = %s
                  AND e.entity_kind = 'individual'
                  AND e.primary_zip5 IS NOT NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM identity.edges ed
                      WHERE ed.state_fips = %s AND ed.dst_type = 'entity' AND ed.dst_id = e.entity_id::text
                        AND ed.src_type = 'person'
                  )
            ),
            ind_keys AS (
                SELECT entity_id, primary_zip5, left(toks[2] || '_' || toks[1], 80) AS ckey
                FROM unmatched_ind
                WHERE array_length(toks, 1) BETWEEN 2 AND 4
                UNION ALL
                SELECT entity_id, primary_zip5, left(toks[1] || '_' || toks[array_length(toks, 1)], 80) AS ckey
                FROM unmatched_ind
                WHERE array_length(toks, 1) BETWEEN 2 AND 4
            ),
            unique_voters AS (
                SELECT
                    left(
                        upper(regexp_replace(coalesce(first_name,''), '[^A-Za-z]', '', 'g')) || '_' ||
                        upper(regexp_replace(coalesce(last_name,''), '[^A-Za-z]', '', 'g')),
                        80
                    ) AS ckey,
                    res_zip5,
                    MIN(ncid) AS ncid,
                    MIN(concat_ws(' ', first_name, last_name)) AS full_name,
                    MIN(full_name_norm) AS full_name_norm,
                    MIN(birth_year) AS birth_year,
                    MIN(voter_status_desc) AS voter_status_desc,
                    MIN(res_addr_norm) AS res_addr_norm,
                    MIN(res_city) AS res_city,
                    MIN(res_state) AS res_state
                FROM identity.nc_voter_raw
                WHERE res_zip5 IS NOT NULL AND birth_year IS NOT NULL
                  AND length(coalesce(first_name,'')) >= 2 AND length(coalesce(last_name,'')) >= 2
                GROUP BY 1, 2
                HAVING COUNT(*) = 1
            ),
            hits AS (
                SELECT DISTINCT ON (ik.entity_id, uv.ncid)
                    ik.entity_id, uv.ncid, uv.full_name, uv.full_name_norm, uv.ckey,
                    uv.birth_year,
                    CASE WHEN uv.birth_year BETWEEN 1915 AND 2008 THEN (%s - uv.birth_year)::smallint ELSE NULL END AS est_age,
                    uv.voter_status_desc, uv.res_addr_norm, uv.res_city, uv.res_state, uv.res_zip5
                FROM ind_keys AS ik
                JOIN unique_voters AS uv
                  ON uv.res_zip5 = ik.primary_zip5
                 AND uv.ckey = ik.ckey
            ),
            upserted_p AS (
                INSERT INTO identity.persons (
                    state_fips, full_name, full_name_norm, canonical_name_key,
                    ncid, birth_year, estimated_age, voter_status, res_addr_norm,
                    primary_city, primary_state, primary_zip5,
                    confidence, source_id, redistribution_policy, updated_at
                )
                SELECT DISTINCT ON (ckey, COALESCE(res_zip5, ''))
                    %s, full_name, full_name_norm, ckey,
                    ncid, birth_year, est_age, voter_status_desc, res_addr_norm,
                    res_city, COALESCE(res_state, 'NC'), res_zip5,
                    0.850, 'nc_sbe_voter_file', 'internal_only_no_resale', now()
                FROM hits
                ON CONFLICT (state_fips, canonical_name_key, COALESCE(primary_zip5, '')) DO UPDATE SET
                    ncid = COALESCE(EXCLUDED.ncid, identity.persons.ncid),
                    birth_year = COALESCE(EXCLUDED.birth_year, identity.persons.birth_year),
                    estimated_age = COALESCE(EXCLUDED.estimated_age, identity.persons.estimated_age),
                    voter_status = COALESCE(EXCLUDED.voter_status, identity.persons.voter_status),
                    updated_at = now()
                RETURNING person_id, canonical_name_key, COALESCE(primary_zip5, '') AS zip5
            )
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, source_id, redistribution_policy, evidence_json
            )
            SELECT DISTINCT ON (p.person_id, h.entity_id)
                %s, 'person', p.person_id::text, 'entity', h.entity_id,
                'VOTER_OWNER_DIRECT', 'strong_corroboration', 0.850,
                'nc_sbe_voter_file', 'internal_only_no_resale',
                jsonb_build_object(
                    'ncid', h.ncid,
                    'match_basis', 'unique_name_zip5',
                    'birth_year', h.birth_year,
                    'estimated_age', h.est_age,
                    'voter_status', h.voter_status_desc
                )
            FROM hits AS h
            JOIN upserted_p AS p
              ON p.canonical_name_key = h.ckey
             AND p.zip5 = COALESCE(h.res_zip5, '')
            ORDER BY p.person_id, h.entity_id
            ON CONFLICT DO NOTHING
            """,
            (st, st, cur_year, st, st),
        )
        stats["edges"]["VOTER_OWNER_DIRECT"] = int(stats["edges"]["VOTER_OWNER_DIRECT"]) + (r_vind2.rowcount or 0)
        conn.commit()

        # Enrich deed-discovered persons who don't yet have birth_year using unambiguous NC voter name+zip matches!
        conn.execute(
            """
            WITH voter_by_key_zip AS (
                SELECT
                    left(
                        upper(regexp_replace(coalesce(first_name,''), '[^A-Za-z]', '', 'g')) || '_' ||
                        upper(regexp_replace(coalesce(last_name,''), '[^A-Za-z]', '', 'g')),
                        80
                    ) AS ckey,
                    res_zip5,
                    MIN(ncid) AS ncid,
                    MIN(birth_year) AS birth_year,
                    MIN(voter_status_desc) AS voter_status_desc,
                    MIN(res_addr_norm) AS res_addr_norm,
                    COUNT(*) AS cnt
                FROM identity.nc_voter_raw
                WHERE res_zip5 IS NOT NULL AND birth_year IS NOT NULL
                  AND length(coalesce(first_name,'')) >= 2 AND length(coalesce(last_name,'')) >= 2
                GROUP BY 1, 2
                HAVING COUNT(*) = 1
            )
            UPDATE identity.persons AS p
            SET
                ncid = COALESCE(p.ncid, v.ncid),
                birth_year = v.birth_year,
                estimated_age = CASE WHEN v.birth_year BETWEEN 1915 AND 2008 THEN (%s - v.birth_year)::smallint ELSE NULL END,
                voter_status = COALESCE(p.voter_status, v.voter_status_desc),
                res_addr_norm = COALESCE(p.res_addr_norm, v.res_addr_norm),
                updated_at = now()
            FROM voter_by_key_zip AS v
            WHERE p.state_fips = %s
              AND p.birth_year IS NULL
              AND p.primary_zip5 IS NOT NULL
              AND p.canonical_name_key = v.ckey
              AND p.primary_zip5 = v.res_zip5
            """,
            (cur_year, st),
        )
        conn.commit()

        # ------------------------------------------------------------------
        # 7. EDGE TYPE F: CMBS_SPONSOR (links 3,904 CMBS loans -> parcel entities)
        # ------------------------------------------------------------------
        r_cmbs = conn.execute(
            """
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, effective_from, source_id,
                redistribution_policy, evidence_json
            )
            SELECT DISTINCT ON (e.entity_id, c.cmbs_prop_uid)
                %s, 'loan', 'cmbs:' || c.cmbs_prop_uid, 'entity', e.entity_id::text,
                'CMBS_SPONSOR', 'proven_record', 0.920, c.maturity_date,
                'sec_edgar_cmbs', 'public_unrestricted',
                jsonb_build_object(
                    'deal_name', c.deal_name,
                    'borrower_name', c.borrower_name,
                    'sponsor_name', c.sponsor_name,
                    'loan_balance', c.current_balance,
                    'note_rate', c.note_rate,
                    'maturity_date', c.maturity_date,
                    'is_watchlist', c.is_on_watchlist,
                    'is_specially_serviced', c.is_specially_serviced
                )
            FROM enrichment.cmbs_properties AS c
            JOIN core.parcels AS p ON p.canonical_id = c.canonical_id AND p.state_fips = %s
            JOIN identity.entities AS e ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
            WHERE c.canonical_id IS NOT NULL
            ON CONFLICT DO NOTHING
            """,
            (st, st, st),
        )
        stats["edges"]["CMBS_SPONSOR"] = r_cmbs.rowcount or 0
        conn.commit()

        # ------------------------------------------------------------------
        # 8. EDGE TYPE G: SBA_LOAN_BORROWER (when identity.sba_loans is loaded)
        # ------------------------------------------------------------------
        r_sba = conn.execute(
            """
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, effective_from, source_id,
                redistribution_policy, evidence_json
            )
            SELECT
                %s, 'loan', 'sba:' || s.loan_uid, 'entity', s.matched_entity_id::text,
                'SBA_LOAN_BORROWER',
                CASE WHEN s.match_confidence >= 0.85 THEN 'proven_record' ELSE 'strong_corroboration' END,
                COALESCE(s.match_confidence, 0.850),
                s.approval_date,
                'sba_foia_' || s.program, 'public_unrestricted',
                jsonb_build_object(
                    'program', s.program,
                    'borrower_name', s.borrower_name,
                    'bank_or_cdc', s.bank_or_cdc_name,
                    'gross_approval_usd', s.gross_approval_usd,
                    'term_in_months', s.term_in_months,
                    'loan_status', s.loan_status,
                    'is_chargeoff', s.is_chargeoff,
                    'chargeoff_usd', s.chargeoff_usd,
                    'naics_code', s.naics_code,
                    'naics_description', s.naics_description
                )
            FROM identity.sba_loans AS s
            WHERE s.state_fips = %s AND s.matched_entity_id IS NOT NULL
            ON CONFLICT DO NOTHING
            """,
            (st, st),
        )
        stats["edges"]["SBA_LOAN_BORROWER"] = r_sba.rowcount or 0
        conn.commit()

        # ------------------------------------------------------------------
        # 9. EDGE TYPE H: FORM_D_RELATED_PERSON (when identity.sec_form_d is loaded)
        # ------------------------------------------------------------------
        r_fd = conn.execute(
            """
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, effective_from, source_id,
                redistribution_policy, evidence_json
            )
            SELECT
                %s, 'filing', 'formd:' || f.accession_number, 'entity', f.matched_entity_id::text,
                'FORM_D_RELATED_PERSON', 'proven_record', COALESCE(f.match_confidence, 0.920),
                f.filing_date, 'sec_edgar_form_d', 'public_unrestricted',
                jsonb_build_object(
                    'accession_number', f.accession_number,
                    'entity_name', f.entity_name,
                    'industry_group', f.industry_group,
                    'total_offering_usd', f.total_offering_usd,
                    'total_sold_usd', f.total_sold_usd,
                    'investor_count', f.investor_count,
                    'phone', f.phone,
                    'related_persons', f.related_persons_json
                )
            FROM identity.sec_form_d AS f
            WHERE f.state_fips = %s AND f.matched_entity_id IS NOT NULL
            ON CONFLICT DO NOTHING
            """,
            (st, st),
        )
        stats["edges"]["FORM_D_RELATED_PERSON"] = r_fd.rowcount or 0

        # Also materialize Form D individual sponsor -> entity person edges so clusters link them!
        fd_matched = conn.execute(
            """
            SELECT matched_entity_id::text AS eid, accession_number, filing_date, zip5, city, related_persons_json
            FROM identity.sec_form_d
            WHERE state_fips = %s AND matched_entity_id IS NOT NULL
            """,
            (st,),
        ).fetchall()
        fd_person_edges = 0
        for mr in fd_matched:
            for rp in (mr["related_persons_json"] or []):
                nm = (rp.get("name") or "").strip()
                if not nm or re.search(r"\b(LLC|LP|INC|CORP|FUND|PARTNERS|HOLDINGS|MANAGEMENT|CAPITAL|GROUP)\b", nm, re.I):
                    continue
                pkey = canonical_person_key(nm)
                if not pkey:
                    continue
                pnorm = re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", nm.upper())).strip()
                z5 = rp.get("zip5") or mr["zip5"]
                pid = conn.execute(
                    """
                    INSERT INTO identity.persons (
                        state_fips, full_name, full_name_norm, canonical_name_key,
                        primary_city, primary_state, primary_zip5,
                        confidence, source_id, redistribution_policy, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 0.950, 'sec_edgar_form_d', 'public_unrestricted', now())
                    ON CONFLICT (state_fips, canonical_name_key, COALESCE(primary_zip5, ''))
                    DO UPDATE SET updated_at = now()
                    RETURNING person_id::text AS pid
                    """,
                    (st, nm, pnorm, pkey, rp.get("city") or mr["city"], rp.get("state") or "NC", z5),
                ).fetchone()["pid"]
                r_pe = conn.execute(
                    """
                    INSERT INTO identity.edges (
                        state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                        evidence_tier, confidence, effective_from, source_id,
                        redistribution_policy, evidence_json
                    )
                    VALUES (%s, 'person', %s, 'entity', %s, 'FORM_D_RELATED_PERSON',
                            'proven_record', 0.950, %s, 'sec_edgar_form_d', 'public_unrestricted', %s::jsonb)
                    ON CONFLICT DO NOTHING
                    """,
                    (
                        st, pid, mr["eid"], mr["filing_date"],
                        json.dumps({"accession_number": mr["accession_number"], "roles": rp.get("roles"), "clarification": rp.get("clarification")}),
                    ),
                )
                fd_person_edges += r_pe.rowcount or 0
        stats["edges"]["FORM_D_PERSON_LINKS"] = fd_person_edges
        conn.commit()

        # ------------------------------------------------------------------
        # 10. EDGE TYPE I: PERMIT_DEVELOPER_LINK (applicant/developer tied to owner)
        # ------------------------------------------------------------------
        r_dev = conn.execute(
            """
            WITH dev_links AS (
                SELECT DISTINCT ON (e.entity_id, upper(trim(pp.applicant_or_developer)))
                    e.entity_id::text AS entity_id,
                    trim(pp.applicant_or_developer) AS dev_name,
                    pp.project_name,
                    pp.project_status,
                    COALESCE(pp.submitted_date, pp.status_date) AS eff_dt
                FROM enrichment.planned_projects AS pp
                JOIN core.parcels AS p ON p.canonical_id = pp.canonical_id AND p.state_fips = %s
                JOIN identity.entities AS e ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
                WHERE pp.state_fips = %s
                  AND pp.applicant_or_developer IS NOT NULL
                  AND length(trim(pp.applicant_or_developer)) >= 4
                ORDER BY e.entity_id, upper(trim(pp.applicant_or_developer)), COALESCE(pp.submitted_date, pp.status_date) DESC NULLS LAST
            )
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, effective_from, source_id,
                redistribution_policy, evidence_json
            )
            SELECT
                %s, 'entity', entity_id, 'entity', 'dev:' || left(upper(regexp_replace(dev_name, '[^A-Za-z0-9 ]', '', 'g')), 64),
                'PERMIT_DEVELOPER_LINK', 'strong_corroboration', 0.780, eff_dt,
                'nc_planned_projects', 'public_unrestricted',
                jsonb_build_object('developer_name', dev_name, 'project_name', project_name, 'project_status', project_status)
            FROM dev_links
            ON CONFLICT DO NOTHING
            """,
            (st, st, st, st),
        )
        stats["edges"]["PERMIT_DEVELOPER_LINK"] = r_dev.rowcount or 0

        # 10b. EDGE TYPE J: NC_LICENSE_LINK (when identity.nc_licenses is loaded)
        r_lic = conn.execute(
            """
            INSERT INTO identity.edges (
                state_fips, src_type, src_id, dst_type, dst_id, rel_type,
                evidence_tier, confidence, source_id, redistribution_policy, evidence_json
            )
            SELECT
                %s, 'filing', 'lic:' || l.license_uid, 'entity', l.matched_entity_id::text,
                'NC_LICENSE_LINK',
                CASE WHEN l.match_confidence >= 0.88 THEN 'proven_record' ELSE 'strong_corroboration' END,
                COALESCE(l.match_confidence, 0.850),
                l.source_id, 'public_unrestricted',
                jsonb_build_object(
                    'business_name', l.business_name,
                    'dba_name', l.dba_name,
                    'license_number', l.license_number,
                    'license_type', l.license_type,
                    'status', l.status,
                    'street_address', l.street_address,
                    'city', l.city
                )
            FROM identity.nc_licenses AS l
            WHERE l.state_fips = %s AND l.matched_entity_id IS NOT NULL
            ON CONFLICT DO NOTHING
            """,
            (st, st),
        )
        stats["edges"]["NC_LICENSE_LINK"] = r_lic.rowcount or 0
        conn.commit()

        # ------------------------------------------------------------------
        # 11. Build Reversible Connected-Component Owner Clusters
        #     ONLY cluster on `proven_record` or `strong_corroboration` entity-entity
        #     or shared-person links (NEVER auto-merge `weak_clue`!).
        #     Respect human `identity.cluster_overrides` splits & merges!
        # ------------------------------------------------------------------
        overrides = conn.execute(
            "SELECT action, entity_id::text AS eid, target_entity_id::text AS teid FROM identity.cluster_overrides ORDER BY override_id ASC"
        ).fetchall()
        split_entities: set[str] = set()
        forced_merges: list[tuple[str, str]] = []
        for ov in overrides:
            if ov["action"] == "split_entity" and ov["eid"]:
                split_entities.add(ov["eid"])
            elif ov["action"] == "merge_entities" and ov["eid"] and ov["teid"]:
                forced_merges.append((ov["eid"], ov["teid"]))

        uf = _UnionFind()
        # Entity <-> Entity clustering edges (proven_record + strong_corroboration only!)
        ee_edges = conn.execute(
            """
            SELECT src_id, dst_id, rel_type, evidence_tier, confidence
            FROM identity.edges
            WHERE state_fips = %s
              AND src_type = 'entity' AND dst_type = 'entity'
              AND dst_id NOT LIKE 'dev:%%'
              AND evidence_tier IN ('proven_record', 'strong_corroboration')
              AND contradicted_by IS NULL
            """,
            (st,),
        ).fetchall()

        edge_meta: dict[str, tuple[str, str, float]] = {}
        for ed in ee_edges:
            a, b = ed["src_id"], ed["dst_id"]
            if a in split_entities or b in split_entities:
                continue
            uf.union(a, b)
            for node in (a, b):
                prev = edge_meta.get(node)
                if prev is None or float(ed["confidence"]) > prev[2]:
                    edge_meta[node] = (ed["rel_type"], ed["evidence_tier"], float(ed["confidence"]))

        # Shared proven/corroborated person -> connects sister LLCs controlled by same person
        # (cap at <= 15 entities per person to avoid common-name collisions!)
        person_ent_rows = conn.execute(
            """
            WITH person_groups AS (
                SELECT src_id AS person_id, array_agg(DISTINCT dst_id) AS entity_ids, MAX(rel_type) AS rel_type, MAX(confidence) AS conf
                FROM identity.edges
                WHERE state_fips = %s
                  AND src_type = 'person' AND dst_type = 'entity'
                  AND evidence_tier IN ('proven_record', 'strong_corroboration')
                  AND contradicted_by IS NULL
                GROUP BY src_id
                HAVING COUNT(DISTINCT dst_id) BETWEEN 2 AND 15
            )
            SELECT entity_ids, rel_type, conf FROM person_groups
            """,
            (st,),
        ).fetchall()
        for pg in person_ent_rows:
            eids = [x for x in pg["entity_ids"] if x not in split_entities]
            if len(eids) < 2:
                continue
            anchor = eids[0]
            for other in eids[1:]:
                uf.union(anchor, other)
                for node in (anchor, other):
                    prev = edge_meta.get(node)
                    if prev is None or float(pg["conf"]) > prev[2]:
                        edge_meta[node] = (f"SHARED_PERSON:{pg['rel_type']}", "strong_corroboration", float(pg["conf"]))

        for a, b in forced_merges:
            uf.union(a, b)
            edge_meta[a] = ("MANUAL_MERGE", "proven_record", 1.0)
            edge_meta[b] = ("MANUAL_MERGE", "proven_record", 1.0)

        # Fetch all entities in state to materialize cluster memberships (including single-entity clusters
        # for car-wash owners, linked entities, or multi-parcel owners — fast & compact!)
        all_ents = conn.execute(
            """
            SELECT
                e.entity_id::text AS entity_id,
                e.entity_name,
                e.entity_kind,
                e.parcel_count,
                COALESCE(e.total_assessed_usd, 0)::float8 AS assessed
            FROM identity.entities AS e
            WHERE e.state_fips = %s
            """,
            (st,),
        ).fetchall()

        comp_members: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ent in all_ents:
            root = uf.find(ent["entity_id"])
            comp_members[root].append(ent)

        # Only persist clusters that either have >=2 entities, OR >=2 parcels, OR have any graph edge
        entities_with_edges = {
            r["eid"]
            for r in conn.execute(
                """
                SELECT DISTINCT dst_id AS eid FROM identity.edges WHERE state_fips = %s AND dst_type = 'entity' AND dst_id NOT LIKE 'dev:%%'
                UNION
                SELECT DISTINCT src_id AS eid FROM identity.edges WHERE state_fips = %s AND src_type = 'entity'
                """,
                (st, st),
            ).fetchall()
        }
        cw_entity_ids = {
            r["eid"]
            for r in conn.execute(
                """
                SELECT DISTINCT e.entity_id::text AS eid
                FROM enrichment.car_washes AS cw
                JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id AND p.state_fips = %s
                JOIN identity.entities AS e ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
                WHERE cw.state_fips = %s
                """,
                (st, st, st),
            ).fetchall()
        }

        conn.execute("UPDATE identity.entities SET cluster_id = NULL WHERE state_fips = %s", (st,))
        conn.execute("DELETE FROM identity.owner_clusters WHERE state_fips = %s", (st,))
        conn.commit()

        cluster_rows_to_insert: list[tuple[Any, ...]] = []
        member_specs: list[tuple[str, str, str, str, float, bool]] = []
        multi_clusters = 0

        for root, members in comp_members.items():
            ent_cnt = len(members)
            tot_parcels = sum(int(m["parcel_count"] or 0) for m in members)
            tot_assessed = sum(float(m["assessed"] or 0.0) for m in members)
            has_interest = (
                ent_cnt >= 2
                or tot_parcels >= 2
                or any(m["entity_id"] in entities_with_edges or m["entity_id"] in cw_entity_ids for m in members)
            )
            if not has_interest:
                continue

            if ent_cnt >= 2:
                multi_clusters += 1

            # Pick flagship entity label (highest assessed value, then parcel count)
            flagship = max(members, key=lambda m: (float(m["assessed"] or 0), int(m["parcel_count"] or 0)))
            kinds = {m["entity_kind"] for m in members}
            if tot_parcels >= 25 or tot_assessed >= 25_000_000 or ent_cnt >= 6:
                ckind = "institutional_syndicator"
            elif tot_parcels >= 5 or tot_assessed >= 5_000_000 or ent_cnt >= 2:
                ckind = "regional_operator"
            elif kinds == {"individual"}:
                ckind = "individual"
            else:
                ckind = "mom_and_pop_family"

            ckey = f"{st}:{root}"
            cluster_rows_to_insert.append(
                (st, ckey, flagship["entity_name"], ckind, ent_cnt, tot_parcels, round(tot_assessed, 2))
            )
            for m in members:
                basis, tier, conf = edge_meta.get(m["entity_id"], ("SELF_ENTITY", "proven_record", 1.0))
                is_man = basis == "MANUAL_MERGE"
                member_specs.append((ckey, m["entity_id"], basis, tier, conf, is_man))

        if cluster_rows_to_insert:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO identity.owner_clusters (
                        state_fips, cluster_key, cluster_label, cluster_kind,
                        entity_count, parcel_count, total_assessed_usd, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                    """,
                    cluster_rows_to_insert,
                )
        conn.commit()

        # Map cluster_key -> cluster_id and populate cluster_members + entities.cluster_id
        cmap = {
            r["cluster_key"]: r["cid"]
            for r in conn.execute(
                "SELECT cluster_key, cluster_id::text AS cid FROM identity.owner_clusters WHERE state_fips = %s",
                (st,),
            ).fetchall()
        }
        if member_specs:
            mem_tuples = [
                (cmap[ckey], eid, basis, tier, conf, is_man)
                for ckey, eid, basis, tier, conf, is_man in member_specs
                if ckey in cmap
            ]
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO identity.cluster_members (
                        cluster_id, entity_id, membership_basis, evidence_tier, confidence, is_manual_override
                    )
                    VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    mem_tuples,
                )
            conn.execute(
                """
                UPDATE identity.entities AS e
                SET cluster_id = cm.cluster_id
                FROM identity.cluster_members AS cm
                WHERE cm.entity_id = e.entity_id AND e.state_fips = %s
                """,
                (st,),
            )
        conn.commit()
        for tbl in (
            "identity.entities",
            "identity.owner_clusters",
            "identity.cluster_members",
            "identity.edges",
            "identity.persons",
        ):
            conn.execute(f"ANALYZE {tbl}")
        conn.commit()

        # ------------------------------------------------------------------
        # 12. Compute Rich SQL Cluster Rollups:
        #     - Principal Age & Inactive/Removed Voter Flag
        #     - Car Wash Count & Counties Count
        #     - 24-Month Sales & Acquisitions Velocity across ALL sister LLCs
        #     - Active Sister Listings & Price Cuts
        #     - SBA Loans, CMBS Distress, SEC Form D Raises
        #     - Deterministic Seller Motivation Score (0-100) + Drivers
        # ------------------------------------------------------------------
        # 12a. Principal age, voter status & FEC occupation/employer/giving rollup
        conn.execute(
            """
            WITH p_stats AS (
                SELECT
                    e.cluster_id,
                    COUNT(DISTINCT p.person_id)::int AS person_cnt,
                    MAX(p.estimated_age)::smallint AS max_age,
                    BOOL_OR(p.voter_status IS NOT NULL AND p.voter_status <> 'ACTIVE') AS inactive_flag,
                    MAX(p.occupation) FILTER (WHERE p.occupation IS NOT NULL) AS top_occ,
                    MAX(p.employer) FILTER (WHERE p.employer IS NOT NULL) AS top_emp,
                    COALESCE(SUM(DISTINCT p.political_giving_usd), 0) AS giving_usd
                FROM identity.entities AS e
                JOIN identity.edges AS ed
                  ON ed.state_fips = %s AND ed.dst_type = 'entity' AND ed.dst_id = e.entity_id::text
                 AND ed.src_type = 'person' AND ed.contradicted_by IS NULL
                JOIN identity.persons AS p ON p.person_id::text = ed.src_id
                WHERE e.state_fips = %s AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET
                person_count = ps.person_cnt,
                estimated_principal_age = ps.max_age,
                has_inactive_voter_flag = COALESCE(ps.inactive_flag, FALSE),
                top_principal_occupation = ps.top_occ,
                top_principal_employer = ps.top_emp,
                principal_giving_usd = COALESCE(ps.giving_usd, 0)
            FROM p_stats AS ps
            WHERE c.cluster_id = ps.cluster_id
            """,
            (st, st),
        )

        # 12a2. County Tax Delinquency & Tax Foreclosure rollup across ALL sister parcels in cluster
        conn.execute(
            """
            WITH td_agg AS (
                SELECT
                    e.cluster_id,
                    COUNT(DISTINCT td.canonical_id)::int AS td_cnt,
                    COALESCE(SUM(td.amount_due), 0) AS td_usd,
                    BOOL_OR(td.status = 'tax_foreclosure') AS fc_flag
                FROM core.tax_delinquency AS td
                JOIN core.parcels AS p ON p.canonical_id = td.canonical_id AND p.state_fips = %s
                JOIN identity.entities AS e ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
                WHERE td.state_fips = %s AND td.canonical_id IS NOT NULL AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET
                tax_delinquent_parcel_count = ta.td_cnt,
                tax_delinquent_total_usd = ta.td_usd,
                has_tax_foreclosure_flag = COALESCE(ta.fc_flag, FALSE)
            FROM td_agg AS ta
            WHERE c.cluster_id = ta.cluster_id
            """,
            (st, st, st),
        )

        # 12a3. NC Commercial License rollup across cluster
        conn.execute(
            """
            WITH lic_agg AS (
                SELECT e.cluster_id, COUNT(DISTINCT l.license_uid)::int AS lic_cnt
                FROM identity.nc_licenses AS l
                JOIN identity.entities AS e ON e.entity_id = l.matched_entity_id
                WHERE l.state_fips = %s AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET license_count = la.lic_cnt
            FROM lic_agg AS la
            WHERE c.cluster_id = la.cluster_id
            """,
            (st,),
        )

        # 12b. Car washes, active sister listings & price cuts across cluster
        conn.execute(
            """
            WITH cw_stats AS (
                SELECT e.cluster_id, COUNT(DISTINCT cw.carwash_uid)::int AS cw_cnt
                FROM enrichment.car_washes AS cw
                JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id AND p.state_fips = %s
                JOIN identity.entities AS e ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
                WHERE cw.state_fips = %s AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET carwash_count = cs.cw_cnt
            FROM cw_stats AS cs
            WHERE c.cluster_id = cs.cluster_id
            """,
            (st, st, st),
        )

        conn.execute(
            """
            WITH list_stats AS (
                SELECT
                    e.cluster_id,
                    COUNT(DISTINCT ml.listing_uid) FILTER (WHERE ml.status = 'active')::int AS act_cnt,
                    COUNT(DISTINCT ml.listing_uid) FILTER (
                        WHERE ml.original_price IS NOT NULL AND ml.asking_price IS NOT NULL
                          AND ml.asking_price < ml.original_price
                    )::int AS cut_cnt
                FROM market.listings AS ml
                JOIN core.parcels AS p ON p.canonical_id = ml.canonical_id AND p.state_fips = %s
                JOIN identity.entities AS e ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
                WHERE ml.canonical_id IS NOT NULL AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET active_listings_count = ls.act_cnt, price_cuts_count = ls.cut_cnt
            FROM list_stats AS ls
            WHERE c.cluster_id = ls.cluster_id
            """,
            (st, st),
        )

        # 12c. 24-month buy/sell velocity across ALL sister entities in cluster!
        conn.execute(
            """
            WITH recent_sales AS (
                SELECT
                    e.cluster_id,
                    COUNT(*)::int AS sold_24m
                FROM core.parcel_transfers AS t
                JOIN identity.entities AS e
                  ON e.state_fips = %s
                 AND e.entity_name_norm = regexp_replace(upper(regexp_replace(trim(t.grantor_name), '[^A-Za-z0-9 ]', ' ', 'g')), '\\s+', ' ', 'g')
                WHERE t.state_fips = %s
                  AND t.grantor_name IS NOT NULL
                  AND COALESCE(t.sale_date, t.recording_date) >= (CURRENT_DATE - INTERVAL '24 months')
                  AND COALESCE(t.total_consideration, 0) > 1000
                  AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET sales_last_24m = rs.sold_24m
            FROM recent_sales AS rs
            WHERE c.cluster_id = rs.cluster_id
            """,
            (st, st),
        )

        conn.execute(
            """
            WITH recent_buys AS (
                SELECT
                    e.cluster_id,
                    COUNT(*)::int AS bought_24m
                FROM core.parcel_transfers AS t
                JOIN identity.entities AS e
                  ON e.state_fips = %s
                 AND e.entity_name_norm = regexp_replace(upper(regexp_replace(trim(t.grantee_name), '[^A-Za-z0-9 ]', ' ', 'g')), '\\s+', ' ', 'g')
                WHERE t.state_fips = %s
                  AND t.grantee_name IS NOT NULL
                  AND COALESCE(t.sale_date, t.recording_date) >= (CURRENT_DATE - INTERVAL '24 months')
                  AND COALESCE(t.total_consideration, 0) > 1000
                  AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET acquisitions_last_24m = rb.bought_24m
            FROM recent_buys AS rb
            WHERE c.cluster_id = rb.cluster_id
            """,
            (st, st),
        )

        # 12d. SBA 504/7(a), CMBS, and SEC Form D rollups
        conn.execute(
            """
            WITH sba_agg AS (
                SELECT
                    e.cluster_id,
                    COUNT(DISTINCT s.loan_uid)::int AS cnt,
                    COALESCE(SUM(s.gross_approval_usd), 0) AS tot_usd,
                    BOOL_OR(s.is_chargeoff) AS chgoff
                FROM identity.sba_loans AS s
                JOIN identity.entities AS e ON e.entity_id = s.matched_entity_id
                WHERE s.state_fips = %s AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET sba_loan_count = sa.cnt, sba_total_usd = sa.tot_usd, sba_chargeoff_flag = COALESCE(sa.chgoff, FALSE)
            FROM sba_agg AS sa
            WHERE c.cluster_id = sa.cluster_id
            """,
            (st,),
        )

        conn.execute(
            """
            WITH cmbs_agg AS (
                SELECT
                    e.cluster_id,
                    COUNT(DISTINCT ed.src_id)::int AS cnt,
                    COALESCE(SUM(NULLIF(ed.evidence_json->>'loan_balance', '')::numeric), 0) AS tot_usd,
                    BOOL_OR(
                        COALESCE((ed.evidence_json->>'is_watchlist')::boolean, FALSE)
                        OR COALESCE((ed.evidence_json->>'is_specially_serviced')::boolean, FALSE)
                    ) AS distress
                FROM identity.edges AS ed
                JOIN identity.entities AS e ON e.entity_id::text = ed.dst_id
                WHERE ed.state_fips = %s AND ed.rel_type = 'CMBS_SPONSOR' AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET cmbs_loan_count = ca.cnt, cmbs_total_usd = ca.tot_usd, cmbs_distress_flag = COALESCE(ca.distress, FALSE)
            FROM cmbs_agg AS ca
            WHERE c.cluster_id = ca.cluster_id
            """,
            (st,),
        )

        conn.execute(
            """
            WITH fd_agg AS (
                SELECT
                    e.cluster_id,
                    COUNT(DISTINCT f.accession_number)::int AS cnt,
                    COALESCE(SUM(COALESCE(f.total_sold_usd, f.total_offering_usd, 0)), 0) AS tot_usd
                FROM identity.sec_form_d AS f
                JOIN identity.entities AS e ON e.entity_id = f.matched_entity_id
                WHERE f.state_fips = %s AND e.cluster_id IS NOT NULL
                GROUP BY e.cluster_id
            )
            UPDATE identity.owner_clusters AS c
            SET
                form_d_filing_count = fa.cnt,
                form_d_total_raised_usd = fa.tot_usd,
                cluster_kind = CASE WHEN fa.tot_usd >= 2000000 THEN 'institutional_syndicator' ELSE c.cluster_kind END
            FROM fd_agg AS fa
            WHERE c.cluster_id = fa.cluster_id
            """,
            (st,),
        )

        # 12e. Deterministic Seller Motivation Score (0-100) + Drivers JSON
        conn.execute(
            """
            UPDATE identity.owner_clusters
            SET
                motivation_score = LEAST(100, (
                    CASE WHEN estimated_principal_age >= 75 THEN 28
                         WHEN estimated_principal_age >= 65 THEN 18
                         ELSE 0 END
                    + CASE WHEN has_inactive_voter_flag THEN 15 ELSE 0 END
                    + CASE WHEN sales_last_24m >= 2 AND sales_last_24m > acquisitions_last_24m THEN 22
                           WHEN sales_last_24m >= 1 AND acquisitions_last_24m = 0 THEN 12
                           ELSE 0 END
                    + CASE WHEN price_cuts_count >= 1 THEN 16
                           WHEN active_listings_count >= 1 THEN 8
                           ELSE 0 END
                    + CASE WHEN has_tax_foreclosure_flag THEN 35
                           WHEN tax_delinquent_parcel_count >= 1 THEN 22
                           ELSE 0 END
                    + CASE WHEN sba_chargeoff_flag THEN 25 ELSE 0 END
                    + CASE WHEN cmbs_distress_flag THEN 25 ELSE 0 END
                    + CASE WHEN cluster_kind IN ('individual', 'mom_and_pop_family') THEN 8 ELSE 0 END
                ))::numeric(5,2),
                motivation_drivers = (
                    SELECT COALESCE(jsonb_agg(drv), '[]'::jsonb)
                    FROM (
                        SELECT 'ACTIVE TAX FORECLOSURE filed in owner portfolio ($' || round(tax_delinquent_total_usd, 0) || ' due)' AS drv WHERE has_tax_foreclosure_flag
                        UNION ALL
                        SELECT 'Delinquent property taxes on ' || tax_delinquent_parcel_count || ' parcel(s) ($' || round(tax_delinquent_total_usd, 0) || ' due)' WHERE tax_delinquent_parcel_count >= 1 AND NOT has_tax_foreclosure_flag
                        UNION ALL
                        SELECT 'Principal age ~' || estimated_principal_age || ' (succession window)' WHERE estimated_principal_age >= 65
                        UNION ALL
                        SELECT 'Principal occupation: ' || top_principal_occupation || COALESCE(' @ ' || top_principal_employer, '') || CASE WHEN principal_giving_usd >= 2500 THEN ' ($' || round(principal_giving_usd, 0) || ' FEC giving)' ELSE '' END WHERE top_principal_occupation IS NOT NULL
                        UNION ALL
                        SELECT 'Inactive/removed NC voter record (estate or out-of-state move signal)' WHERE has_inactive_voter_flag
                        UNION ALL
                        SELECT 'Net seller: ' || sales_last_24m || ' sales vs ' || acquisitions_last_24m || ' buys in last 24m' WHERE sales_last_24m >= 1 AND sales_last_24m > acquisitions_last_24m
                        UNION ALL
                        SELECT 'Active sister listing with price cut (' || price_cuts_count || ' cut / ' || active_listings_count || ' active)' WHERE price_cuts_count >= 1
                        UNION ALL
                        SELECT 'SBA loan charge-off recorded in portfolio' WHERE sba_chargeoff_flag
                        UNION ALL
                        SELECT 'CMBS watchlist or specially serviced loan in portfolio' WHERE cmbs_distress_flag
                        UNION ALL
                        SELECT 'SEC Form D syndication ($' || round(form_d_total_raised_usd/1e6, 1) || 'M raised) — sophisticated sponsor' WHERE form_d_filing_count >= 1
                        UNION ALL
                        SELECT 'Hidden multi-entity network: ' || entity_count || ' linked entities / ' || parcel_count || ' parcels' WHERE entity_count >= 2
                    ) sub
                ),
                updated_at = now()
            WHERE state_fips = %s
            """,
            (st,),
        )
        conn.commit()

        stats["persons_upserted"] = int(
            conn.execute("SELECT COUNT(*) AS c FROM identity.persons WHERE state_fips = %s", (st,)).fetchone()["c"]
        )
        stats["clusters_built"] = len(cluster_rows_to_insert)
        stats["multi_entity_clusters"] = multi_clusters

    return stats


def compute_carwash_pilot_metrics(db: Database, *, state_fips: str = "37") -> dict[str, Any]:
    """Computes the exact 5 Go/No-Go Pilot metrics across all NC Car Washes."""
    st = state_fips.zfill(2)
    with db.connection() as conn:
        row = conn.execute(
            """
            WITH cw_base AS (
                SELECT
                    cw.carwash_uid,
                    cw.canonical_id,
                    cw.lifecycle_status,
                    p.owner_name,
                    p.owner_name_norm,
                    p.owner_type,
                    e.entity_id,
                    e.cluster_id,
                    c.cluster_kind,
                    c.entity_count,
                    c.parcel_count AS cluster_parcels,
                    c.person_count,
                    c.estimated_principal_age,
                    c.sales_last_24m,
                    c.acquisitions_last_24m,
                    c.active_listings_count,
                    c.sba_loan_count,
                    c.sba_total_usd,
                    c.sba_chargeoff_flag,
                    c.cmbs_loan_count,
                    c.form_d_filing_count,
                    c.tax_delinquent_parcel_count,
                    c.has_tax_foreclosure_flag,
                    c.top_principal_occupation,
                    c.principal_giving_usd,
                    c.license_count,
                    c.motivation_score,
                    EXISTS (
                        SELECT 1 FROM identity.edges ed
                        WHERE ed.state_fips = %s
                          AND ed.dst_type = 'entity' AND ed.dst_id = e.entity_id::text
                          AND ed.src_type IN ('person', 'filing')
                          AND ed.contradicted_by IS NULL
                    ) AS has_person_or_sponsor,
                    EXISTS (
                        SELECT 1 FROM identity.edges ed
                        WHERE ed.state_fips = %s
                          AND ed.dst_type = 'entity' AND ed.dst_id = e.entity_id::text
                          AND ed.rel_type = 'DEED_VEIL_PIERCE'
                    ) AS has_deed_veil_pierce
                FROM enrichment.car_washes AS cw
                JOIN core.parcels AS p ON p.canonical_id = cw.canonical_id AND p.state_fips = %s
                LEFT JOIN identity.entities AS e ON e.state_fips = %s AND e.entity_name_norm = p.owner_name_norm
                LEFT JOIN identity.owner_clusters AS c ON c.cluster_id = e.cluster_id
                WHERE cw.state_fips = %s
            )
            SELECT
                COUNT(*)::int AS total_carwashes,
                COUNT(*) FILTER (WHERE owner_type IN ('llc', 'corp', 'trust'))::int AS corporate_carwashes,
                COUNT(*) FILTER (WHERE owner_type = 'individual')::int AS individual_carwashes,
                COUNT(*) FILTER (WHERE has_person_or_sponsor OR COALESCE(person_count, 0) >= 1)::int AS person_or_sponsor_identified,
                COUNT(*) FILTER (WHERE has_person_or_sponsor)::int AS direct_person_or_sponsor,
                COUNT(*) FILTER (WHERE has_deed_veil_pierce)::int AS deed_veil_pierced,
                COUNT(*) FILTER (WHERE estimated_principal_age IS NOT NULL)::int AS principal_age_known,
                COUNT(*) FILTER (WHERE estimated_principal_age >= 65)::int AS succession_age_65plus,
                COUNT(*) FILTER (WHERE entity_count >= 2)::int AS multi_entity_portfolio_discovered,
                COUNT(*) FILTER (WHERE owner_type IN ('llc', 'corp', 'trust') AND entity_count >= 2)::int AS corp_hidden_portfolio_discovered,
                COUNT(*) FILTER (WHERE sba_loan_count >= 1)::int AS sba_loan_matched,
                COUNT(*) FILTER (WHERE cmbs_loan_count >= 1)::int AS cmbs_loan_matched,
                COUNT(*) FILTER (WHERE form_d_filing_count >= 1)::int AS form_d_matched,
                COUNT(*) FILTER (WHERE tax_delinquent_parcel_count >= 1)::int AS tax_delinquent_cluster_matched,
                COUNT(*) FILTER (WHERE has_tax_foreclosure_flag)::int AS tax_foreclosure_cluster_matched,
                COUNT(*) FILTER (WHERE top_principal_occupation IS NOT NULL)::int AS principal_occupation_known,
                COUNT(*) FILTER (WHERE principal_giving_usd >= 500)::int AS fec_donor_matched,
                COUNT(*) FILTER (WHERE license_count >= 1)::int AS nc_deq_license_matched,
                COUNT(*) FILTER (WHERE sales_last_24m >= 1)::int AS active_seller_24m,
                COUNT(*) FILTER (WHERE motivation_score >= 25)::int AS high_motivation_owners
            FROM cw_base
            """,
            (st, st, st, st, st),
        ).fetchone()

        top_clusters = conn.execute(
            """
            SELECT
                cluster_id::text AS cluster_id,
                cluster_label, cluster_kind, entity_count, parcel_count, carwash_count,
                total_assessed_usd::float8 AS total_assessed_usd,
                estimated_principal_age, sales_last_24m, acquisitions_last_24m,
                sba_loan_count, sba_total_usd::float8 AS sba_total_usd, sba_chargeoff_flag,
                form_d_filing_count, form_d_total_raised_usd::float8 AS form_d_total_raised_usd,
                motivation_score::float8 AS motivation_score, motivation_drivers
            FROM identity.owner_clusters
            WHERE state_fips = %s AND carwash_count >= 1
            ORDER BY motivation_score DESC, carwash_count DESC, entity_count DESC
            LIMIT 15
            """,
            (st,),
        ).fetchall()

        edge_summary = conn.execute(
            """
            SELECT rel_type, evidence_tier, COUNT(*)::int AS cnt
            FROM identity.edges
            WHERE state_fips = %s
            GROUP BY 1, 2
            ORDER BY 3 DESC
            """,
            (st,),
        ).fetchall()

    total = max(1, int(row["total_carwashes"] or 0))
    corp = max(1, int(row["corporate_carwashes"] or 0))
    id_rate = round(100.0 * int(row["person_or_sponsor_identified"] or 0) / total, 1)
    hidden_rate = round(100.0 * int(row["corp_hidden_portfolio_discovered"] or 0) / corp, 1)

    return {
        "state_fips": st,
        "summary": dict(row),
        "gates": {
            "entity_to_person_id_pct": id_rate,
            "entity_to_person_target_pct": 45.0,
            "hidden_sister_portfolio_pct": hidden_rate,
            "hidden_sister_portfolio_target_pct": 20.0,
            "cost_per_verified_relationship_usd": 0.0,
        },
        "edge_breakdown": [dict(r) for r in edge_summary],
        "top_carwash_owner_clusters": [dict(r) for r in top_clusters],
    }
