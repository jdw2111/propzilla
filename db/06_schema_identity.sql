-- =============================================================================
-- pzil — Schema 06: NC Identity Graph (Owner Entities -> People + Evidence)
-- =============================================================================
-- Works Day 1 with free public data (NC SBE Voter File + Parcel Mailing Addresses +
-- Deed Grantor/Grantee Signatories) and plugs directly into NC SOS Master Files
-- if/when purchased (no fragile scraping against bot-protected SOS sites).

CREATE SCHEMA IF NOT EXISTS identity;

-- Raw NC State Board of Elections public voter registration rows (free statewide bulk download)
CREATE TABLE IF NOT EXISTS identity.nc_voter_raw (
    ncid                TEXT PRIMARY KEY,
    county_desc         TEXT,
    county_fips         CHAR(3),
    first_name          TEXT,
    middle_name         TEXT,
    last_name           TEXT,
    full_name_norm      TEXT,
    res_street_address  TEXT,
    res_city            TEXT,
    res_state           CHAR(2),
    res_zip5            CHAR(5),
    res_addr_norm       TEXT,
    mail_addr_norm      TEXT,
    voter_status_desc   TEXT,
    registr_dt          DATE,
    birth_year          SMALLINT,
    retrieved_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_voter_res_addr ON identity.nc_voter_raw (res_addr_norm) WHERE res_addr_norm IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_voter_mail_addr ON identity.nc_voter_raw (mail_addr_norm) WHERE mail_addr_norm IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_nc_voter_name_trgm ON identity.nc_voter_raw USING GIN (full_name_norm gin_trgm_ops) WHERE full_name_norm IS NOT NULL;

-- Drop-in staging table for NC Secretary of State Business Registration Master File
CREATE TABLE IF NOT EXISTS identity.nc_sos_entities (
    sos_id              TEXT PRIMARY KEY,
    entity_name         TEXT NOT NULL,
    entity_name_norm    TEXT NOT NULL,
    entity_type         TEXT,
    status              TEXT,
    formed_date         DATE,
    reg_agent_name      TEXT,
    reg_agent_addr_norm TEXT,
    principal_addr_norm TEXT,
    mailing_addr_norm   TEXT,
    officers_json       JSONB NOT NULL DEFAULT '[]',
    retrieved_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_nc_sos_name_trgm ON identity.nc_sos_entities USING GIN (entity_name_norm gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_nc_sos_prin_addr ON identity.nc_sos_entities (principal_addr_norm) WHERE principal_addr_norm IS NOT NULL;

-- Resolved ownership entities (LLCs, trusts, corps, portfolio clusters)
CREATE TABLE IF NOT EXISTS identity.entities (
    entity_id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    state_fips          CHAR(2) NOT NULL DEFAULT '37',
    entity_name         TEXT NOT NULL,
    entity_name_norm    TEXT NOT NULL,
    entity_kind         TEXT NOT NULL DEFAULT 'llc',
    primary_addr_norm   TEXT,
    sos_id              TEXT REFERENCES identity.nc_sos_entities(sos_id),
    parcel_count        INT NOT NULL DEFAULT 0,
    total_assessed_usd  NUMERIC(16, 2),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_identity_entities_unique ON identity.entities (state_fips, entity_name_norm);

-- Evidence-backed resolution links (entity -> person or entity -> parcel cluster)
CREATE TABLE IF NOT EXISTS identity.links (
    link_id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id           UUID NOT NULL REFERENCES identity.entities(entity_id) ON DELETE CASCADE,
    person_name         TEXT NOT NULL,
    person_name_norm    TEXT NOT NULL,
    link_kind           TEXT NOT NULL CHECK (link_kind IN (
        'sos_officer', 'sos_registered_agent', 'voter_address_match',
        'deed_signatory', 'shared_mailing_address'
    )),
    confidence          NUMERIC(4, 3) NOT NULL,
    evidence_source     TEXT NOT NULL,
    evidence_detail     JSONB NOT NULL DEFAULT '{}',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_identity_links_entity ON identity.links (entity_id);
CREATE INDEX IF NOT EXISTS idx_identity_links_person ON identity.links USING GIN (person_name_norm gin_trgm_ops);

-- Role grants across all schemas (least-privilege pzil_app vs pzil_etl)
DO $$
DECLARE
    s TEXT;
BEGIN
    FOREACH s IN ARRAY ARRAY['ops', 'core', 'zoning', 'rule_atlas', 'enrichment', 'identity'] LOOP
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO pzil_app, pzil_etl', s);
        EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO pzil_app', s);
        EXECUTE format('GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA %I TO pzil_etl', s);
        EXECUTE format('GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA %I TO pzil_etl', s);
        EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT SELECT ON TABLES TO pzil_app', s);
        EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT ALL ON TABLES TO pzil_etl', s);
        EXECUTE format('ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT ALL ON SEQUENCES TO pzil_etl', s);
    END LOOP;
    -- Narrow write permissions for pzil_app (audit log + deterministic Rule Atlas evaluation receipts)
    GRANT INSERT ON ops.mcp_audit_log TO pzil_app;
    GRANT USAGE, SELECT ON SEQUENCE ops.mcp_audit_log_id_seq TO pzil_app;
    GRANT INSERT ON rule_atlas.evaluations TO pzil_app;
END
$$;
