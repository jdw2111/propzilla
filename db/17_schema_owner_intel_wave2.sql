-- =============================================================================
-- pzil — Schema 17: Owner Intelligence Wave 2 ($0 Public Signals)
-- =============================================================================
-- Adds free, lawful NC public-record enrichment layers directly onto Graph A:
--   1. FEC Bulk Individual Contributions (2025-2026) -> exact Employer,
--      Occupation, and Political Giving ($) wealth proxy on `identity.persons`.
--   2. NC ABC Commission Commercial Permits (`identity.nc_licenses`) -> links
--      operating LLC / DBA / Licensee Name <-> Physical Street Address <-> Parcel.
--   3. NC County Tax Delinquency & Foreclosures -> populates existing
--      `core.tax_delinquency` (Wake daily delinquent file, Mecklenburg active
--      tax foreclosures, Chatham tax foreclosures) + flags `core.parcels` &
--      `identity.owner_clusters` motivation scores!
-- =============================================================================

-- 1. Enrich `identity.persons` with FEC Occupation, Employer & Political Giving ($)
ALTER TABLE identity.persons
    ADD COLUMN IF NOT EXISTS occupation TEXT,
    ADD COLUMN IF NOT EXISTS employer TEXT,
    ADD COLUMN IF NOT EXISTS political_giving_usd NUMERIC(14, 2) DEFAULT 0,
    ADD COLUMN IF NOT EXISTS political_donation_count INT DEFAULT 0,
    ADD COLUMN IF NOT EXISTS donor_wealth_tier TEXT;

CREATE INDEX IF NOT EXISTS idx_identity_persons_donor
    ON identity.persons (state_fips, political_giving_usd DESC)
    WHERE political_giving_usd > 0;

-- 2. Staging table for NC FEC Individual Donors (aggregated per person + zip5)
CREATE TABLE IF NOT EXISTS identity.fec_donors (
    donor_key             TEXT PRIMARY KEY,
    state_fips            CHAR(2) NOT NULL DEFAULT '37',
    full_name_raw         TEXT NOT NULL,
    canonical_name_key    TEXT NOT NULL,
    city                  TEXT,
    state                 CHAR(2),
    zip5                  CHAR(5),
    employer              TEXT,
    occupation            TEXT,
    total_amount_usd      NUMERIC(14, 2) NOT NULL DEFAULT 0,
    contribution_count    INT NOT NULL DEFAULT 0,
    latest_date           DATE,
    cycle                 TEXT NOT NULL DEFAULT '2026',
    matched_person_id     UUID REFERENCES identity.persons(person_id) ON DELETE SET NULL,
    retrieved_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_identity_fec_ckey_zip
    ON identity.fec_donors (canonical_name_key, zip5);

CREATE INDEX IF NOT EXISTS idx_identity_fec_person
    ON identity.fec_donors (matched_person_id) WHERE matched_person_id IS NOT NULL;

-- 3. Free NC State Commercial Licenses & Permits (NC ABC Commission + extensible)
CREATE TABLE IF NOT EXISTS identity.nc_licenses (
    license_uid           TEXT PRIMARY KEY,
    source_id             TEXT NOT NULL,
    state_fips            CHAR(2) NOT NULL DEFAULT '37',
    license_number        TEXT,
    business_name         TEXT NOT NULL,
    business_name_norm    TEXT NOT NULL,
    canonical_key         TEXT,
    dba_name              TEXT,
    license_type          TEXT,
    status                TEXT,
    street_address        TEXT,
    street_addr_norm      TEXT,
    city                  TEXT,
    county_name           TEXT,
    zip5                  CHAR(5),
    matched_entity_id     UUID REFERENCES identity.entities(entity_id) ON DELETE SET NULL,
    matched_canonical_id  UUID,
    match_method          TEXT,
    match_confidence      NUMERIC(4, 3),
    raw_attributes        JSONB NOT NULL DEFAULT '{}'::jsonb,
    retrieved_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_identity_licenses_ckey
    ON identity.nc_licenses (canonical_key) WHERE canonical_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_identity_licenses_addr
    ON identity.nc_licenses (street_addr_norm, zip5) WHERE street_addr_norm IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_identity_licenses_entity
    ON identity.nc_licenses (matched_entity_id) WHERE matched_entity_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_identity_licenses_parcel
    ON identity.nc_licenses (matched_canonical_id) WHERE matched_canonical_id IS NOT NULL;

-- 4. Add Wave-2 Owner Intelligence rollups to `identity.owner_clusters`
ALTER TABLE identity.owner_clusters
    ADD COLUMN IF NOT EXISTS tax_delinquent_parcel_count INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS tax_delinquent_total_usd NUMERIC(14, 2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS has_tax_foreclosure_flag BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS top_principal_occupation TEXT,
    ADD COLUMN IF NOT EXISTS top_principal_employer TEXT,
    ADD COLUMN IF NOT EXISTS principal_giving_usd NUMERIC(14, 2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS license_count INT NOT NULL DEFAULT 0;

-- Allow new edge types in identity.edges (`NC_LICENSE_LINK`, `TAX_DELINQUENCY_FLAG`)
ALTER TABLE identity.edges DROP CONSTRAINT IF EXISTS edges_rel_type_check;
ALTER TABLE identity.edges ADD CONSTRAINT edges_rel_type_check CHECK (rel_type IN (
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
    'NC_LICENSE_LINK',
    'MANUAL_LINK'
));

-- Grants
GRANT SELECT ON ALL TABLES IN SCHEMA identity TO pzil_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA identity TO pzil_etl;
