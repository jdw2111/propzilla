-- =============================================================================
-- pzil — Schema 16: NC Owner Identity & Knowledge Graph (Graph A Extension)
-- =============================================================================
-- Extends `identity.*` into a full evidence-backed, temporal, reversible
-- Owner Knowledge Graph on PostgreSQL (zero dedicated graph DB overhead):
--   - identity.persons           : canonical real-world principals (+ voter age/status)
--   - identity.owner_clusters    : reversible beneficial-network portfolio rollups
--   - identity.cluster_members   : entity -> cluster memberships with evidence tier
--   - identity.edges             : typed, temporal, provenance-preserving graph edges
--   - identity.cluster_overrides : human-in-the-loop confirm / split / merge audit log
--   - identity.sba_loans         : free SBA 504 + 7(a) NC commercial loans ($0 FOIA)
--   - identity.sec_form_d        : free SEC EDGAR Form D NC real estate syndications ($0)
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS identity;

-- 1. Extend identity.entities with canonical_key (fixes "D R HORTON" vs "DR HORTON" splits)
--    and cluster_id pointer for fast 1-hop parcel -> owner cluster lookups.
ALTER TABLE identity.entities
    ADD COLUMN IF NOT EXISTS canonical_key TEXT,
    ADD COLUMN IF NOT EXISTS primary_city TEXT,
    ADD COLUMN IF NOT EXISTS primary_state CHAR(2),
    ADD COLUMN IF NOT EXISTS primary_zip5 CHAR(5),
    ADD COLUMN IF NOT EXISTS cluster_id UUID;

CREATE INDEX IF NOT EXISTS idx_identity_entities_canonical_key
    ON identity.entities (state_fips, canonical_key)
    WHERE canonical_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_identity_entities_primary_addr
    ON identity.entities (state_fips, primary_addr_norm)
    WHERE primary_addr_norm IS NOT NULL AND length(primary_addr_norm) >= 8;

CREATE INDEX IF NOT EXISTS idx_identity_entities_cluster
    ON identity.entities (cluster_id)
    WHERE cluster_id IS NOT NULL;

-- Fast B-tree index on NC parcel owner_name_norm so 1-hop sister-parcel lookups run in <15ms
CREATE INDEX IF NOT EXISTS idx_parcels_37_owner_norm_btree
    ON core.parcels_37 (owner_name_norm)
    WHERE owner_name_norm IS NOT NULL;

-- 2. Canonical real-world principals (people resolved from deeds, voters, Form D, SOS)
CREATE TABLE IF NOT EXISTS identity.persons (
    person_id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    full_name           TEXT NOT NULL,
    full_name_norm      TEXT NOT NULL,
    canonical_name_key  TEXT NOT NULL,
    ncid                TEXT,
    birth_year          SMALLINT,
    estimated_age       SMALLINT,
    voter_status        TEXT,
    res_addr_norm       TEXT,
    primary_city        TEXT,
    primary_state       CHAR(2),
    primary_zip5        CHAR(5),
    confidence          NUMERIC(4, 3) NOT NULL DEFAULT 0.800,
    source_id           TEXT NOT NULL,
    redistribution_policy TEXT NOT NULL DEFAULT 'public_unrestricted'
        CHECK (redistribution_policy IN ('public_unrestricted', 'internal_only_no_resale')),
    metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_identity_persons_unique
    ON identity.persons (state_fips, canonical_name_key, COALESCE(primary_zip5, ''));

CREATE INDEX IF NOT EXISTS idx_identity_persons_name_trgm
    ON identity.persons USING GIN (full_name_norm gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_identity_persons_ncid
    ON identity.persons (ncid) WHERE ncid IS NOT NULL;

-- 3. Reversible Owner Portfolio Clusters (connects SPE LLCs, sister entities, and principals)
CREATE TABLE IF NOT EXISTS identity.owner_clusters (
    cluster_id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    state_fips                CHAR(2) NOT NULL DEFAULT '37',
    cluster_key               TEXT NOT NULL,
    cluster_label             TEXT NOT NULL,
    cluster_kind              TEXT NOT NULL DEFAULT 'individual'
        CHECK (cluster_kind IN (
            'individual', 'mom_and_pop_family', 'regional_operator',
            'institutional_syndicator', 'government_or_hoa'
        )),
    entity_count              INT NOT NULL DEFAULT 1,
    person_count              INT NOT NULL DEFAULT 0,
    parcel_count              INT NOT NULL DEFAULT 0,
    carwash_count             INT NOT NULL DEFAULT 0,
    counties_count            SMALLINT NOT NULL DEFAULT 0,
    total_assessed_usd        NUMERIC(16, 2) DEFAULT 0,
    total_acres               NUMERIC(14, 2) DEFAULT 0,
    active_listings_count     INT NOT NULL DEFAULT 0,
    price_cuts_count          INT NOT NULL DEFAULT 0,
    sales_last_24m            INT NOT NULL DEFAULT 0,
    acquisitions_last_24m     INT NOT NULL DEFAULT 0,
    avg_hold_years            NUMERIC(5, 1),
    estimated_principal_age   SMALLINT,
    has_inactive_voter_flag   BOOLEAN NOT NULL DEFAULT FALSE,
    sba_loan_count            INT NOT NULL DEFAULT 0,
    sba_total_usd             NUMERIC(16, 2) DEFAULT 0,
    sba_chargeoff_flag        BOOLEAN NOT NULL DEFAULT FALSE,
    cmbs_loan_count           INT NOT NULL DEFAULT 0,
    cmbs_total_usd            NUMERIC(16, 2) DEFAULT 0,
    cmbs_distress_flag        BOOLEAN NOT NULL DEFAULT FALSE,
    form_d_filing_count       INT NOT NULL DEFAULT 0,
    form_d_total_raised_usd   NUMERIC(16, 2) DEFAULT 0,
    motivation_score          NUMERIC(5, 2) NOT NULL DEFAULT 0,
    motivation_drivers        JSONB NOT NULL DEFAULT '[]'::jsonb,
    summary_json              JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_identity_owner_clusters_key
    ON identity.owner_clusters (state_fips, cluster_key);

CREATE INDEX IF NOT EXISTS idx_identity_owner_clusters_motivation
    ON identity.owner_clusters (state_fips, motivation_score DESC, parcel_count DESC);

-- 4. Cluster Membership table (entity -> cluster, with explicit evidence tier & reversibility)
CREATE TABLE IF NOT EXISTS identity.cluster_members (
    cluster_id          UUID NOT NULL REFERENCES identity.owner_clusters(cluster_id) ON DELETE CASCADE,
    entity_id           UUID NOT NULL REFERENCES identity.entities(entity_id) ON DELETE CASCADE,
    membership_basis    TEXT NOT NULL,
    evidence_tier       TEXT NOT NULL CHECK (evidence_tier IN ('proven_record', 'strong_corroboration', 'weak_clue')),
    confidence          NUMERIC(4, 3) NOT NULL,
    is_manual_override  BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (cluster_id, entity_id)
);

CREATE INDEX IF NOT EXISTS idx_identity_cluster_members_entity
    ON identity.cluster_members (entity_id);

-- 5. Generalized Temporal Evidence-Backed Knowledge Graph Edges
--    Models every relationship explicitly with evidence_tier, provenance, effective dates,
--    redistribution policy, and contradiction tracking.
CREATE TABLE IF NOT EXISTS identity.edges (
    edge_id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    state_fips            CHAR(2) NOT NULL DEFAULT '37',
    src_type              TEXT NOT NULL CHECK (src_type IN ('entity', 'person', 'parcel', 'cluster', 'loan', 'filing')),
    src_id                TEXT NOT NULL,
    dst_type              TEXT NOT NULL CHECK (dst_type IN ('entity', 'person', 'parcel', 'cluster', 'loan', 'filing')),
    dst_id                TEXT NOT NULL,
    rel_type              TEXT NOT NULL CHECK (rel_type IN (
        'OWNS_PARCEL',
        'DEED_VEIL_PIERCE',
        'VOTER_ADDRESS_MATCH',
        'VOTER_OWNER_DIRECT',
        'SHARED_MAIL_ADDRESS',
        'CANONICAL_NAME_ALIAS',
        'SBA_LOAN_BORROWER',
        'CMBS_SPONSOR',
        'FORM_D_RELATED_PERSON',
        'PERMIT_DEVELOPER_LINK',
        'SOS_OFFICER',
        'SOS_REGISTERED_AGENT',
        'MANUAL_LINK'
    )),
    evidence_tier         TEXT NOT NULL CHECK (evidence_tier IN ('proven_record', 'strong_corroboration', 'weak_clue')),
    confidence            NUMERIC(4, 3) NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    effective_from        DATE,
    effective_to          DATE,
    observed_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_id             TEXT NOT NULL,
    redistribution_policy TEXT NOT NULL DEFAULT 'public_unrestricted'
        CHECK (redistribution_policy IN ('public_unrestricted', 'internal_only_no_resale')),
    evidence_json         JSONB NOT NULL DEFAULT '{}'::jsonb,
    contradicted_by       UUID REFERENCES identity.edges(edge_id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_identity_edges_unique
    ON identity.edges (state_fips, src_type, src_id, rel_type, dst_type, dst_id);

CREATE INDEX IF NOT EXISTS idx_identity_edges_src
    ON identity.edges (src_type, src_id);

CREATE INDEX IF NOT EXISTS idx_identity_edges_dst
    ON identity.edges (dst_type, dst_id);

CREATE INDEX IF NOT EXISTS idx_identity_edges_rel
    ON identity.edges (state_fips, rel_type, evidence_tier);

-- 6. Human-in-the-loop Reversible Merge / Split / Confirm Audit Log
CREATE TABLE IF NOT EXISTS identity.cluster_overrides (
    override_id         BIGSERIAL PRIMARY KEY,
    action              TEXT NOT NULL CHECK (action IN ('confirm_edge', 'split_entity', 'merge_entities', 'reject_edge')),
    entity_id           UUID REFERENCES identity.entities(entity_id) ON DELETE CASCADE,
    target_entity_id    UUID REFERENCES identity.entities(entity_id) ON DELETE CASCADE,
    edge_id             UUID REFERENCES identity.edges(edge_id) ON DELETE SET NULL,
    actor               TEXT NOT NULL DEFAULT 'user',
    reason              TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_identity_overrides_entity
    ON identity.cluster_overrides (entity_id, created_at DESC);

-- 7. Free Federal Commercial Debt: SBA 504 & 7(a) NC Loans (data.sba.gov FOIA bulk CSVs)
CREATE TABLE IF NOT EXISTS identity.sba_loans (
    loan_uid            TEXT PRIMARY KEY,
    program             TEXT NOT NULL CHECK (program IN ('504', '7a')),
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    borrower_name       TEXT NOT NULL,
    borrower_name_norm  TEXT NOT NULL,
    canonical_key       TEXT,
    borrower_street     TEXT,
    street_addr_norm    TEXT,
    borrower_city       TEXT,
    borrower_state      CHAR(2),
    borrower_zip5       CHAR(5),
    bank_or_cdc_name    TEXT,
    gross_approval_usd  NUMERIC(14, 2),
    approval_date       DATE,
    term_in_months      INT,
    naics_code          TEXT,
    naics_description   TEXT,
    business_type       TEXT,
    loan_status         TEXT,
    paid_in_full_date   DATE,
    chargeoff_date      DATE,
    chargeoff_usd       NUMERIC(14, 2),
    is_chargeoff        BOOLEAN NOT NULL DEFAULT FALSE,
    jobs_supported      INT,
    matched_entity_id   UUID REFERENCES identity.entities(entity_id) ON DELETE SET NULL,
    matched_canonical_id UUID,
    match_method        TEXT,
    match_confidence    NUMERIC(4, 3),
    source_file         TEXT,
    retrieved_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_identity_sba_name ON identity.sba_loans (borrower_name_norm);
CREATE INDEX IF NOT EXISTS idx_identity_sba_ckey ON identity.sba_loans (canonical_key) WHERE canonical_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_identity_sba_addr ON identity.sba_loans (street_addr_norm, borrower_zip5) WHERE street_addr_norm IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_identity_sba_entity ON identity.sba_loans (matched_entity_id) WHERE matched_entity_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_identity_sba_parcel ON identity.sba_loans (matched_canonical_id) WHERE matched_canonical_id IS NOT NULL;

-- 8. Free Federal Syndications: SEC EDGAR Form D Filings (sec.gov DERA quarterly ZIPs)
CREATE TABLE IF NOT EXISTS identity.sec_form_d (
    accession_number      TEXT PRIMARY KEY,
    state_fips            CHAR(2) NOT NULL DEFAULT '37',
    cik                   TEXT,
    entity_name           TEXT NOT NULL,
    entity_name_norm      TEXT NOT NULL,
    canonical_key         TEXT,
    entity_type           TEXT,
    jurisdiction_of_inc   TEXT,
    filing_date           DATE,
    is_amendment          BOOLEAN NOT NULL DEFAULT FALSE,
    industry_group        TEXT,
    total_offering_usd    NUMERIC(16, 2),
    total_sold_usd        NUMERIC(16, 2),
    minimum_investment    NUMERIC(14, 2),
    investor_count        INT,
    street_addr_norm      TEXT,
    city                  TEXT,
    state                 CHAR(2),
    zip5                  CHAR(5),
    phone                 TEXT,
    related_persons_json  JSONB NOT NULL DEFAULT '[]'::jsonb,
    matched_entity_id     UUID REFERENCES identity.entities(entity_id) ON DELETE SET NULL,
    match_method          TEXT,
    match_confidence      NUMERIC(4, 3),
    source_quarter        TEXT,
    retrieved_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_identity_formd_name ON identity.sec_form_d (entity_name_norm);
CREATE INDEX IF NOT EXISTS idx_identity_formd_ckey ON identity.sec_form_d (canonical_key) WHERE canonical_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_identity_formd_addr ON identity.sec_form_d (street_addr_norm, zip5) WHERE street_addr_norm IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_identity_formd_entity ON identity.sec_form_d (matched_entity_id) WHERE matched_entity_id IS NOT NULL;

-- 9. Least-privilege role grants
GRANT USAGE ON SCHEMA identity TO pzil_app, pzil_etl;
GRANT SELECT ON ALL TABLES IN SCHEMA identity TO pzil_app;
GRANT INSERT ON identity.cluster_overrides TO pzil_app;
GRANT USAGE, SELECT ON SEQUENCE identity.cluster_overrides_override_id_seq TO pzil_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA identity TO pzil_etl;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA identity TO pzil_etl;
