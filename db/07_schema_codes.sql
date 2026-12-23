-- =============================================================================
-- pzil — Schema 07: State Building Codes & Statutory Provisions (NC-first)
-- =============================================================================
-- Primary public sources only (NC OSFM / Building Code Council PDFs + ncleg.gov
-- General Statutes). Zero ICC/Municode scraping. Every section carries exact
-- source URL, page number, and SHA-256 of the immutable downloaded bytes.

CREATE SCHEMA IF NOT EXISTS codes;

CREATE TABLE IF NOT EXISTS codes.documents (
    doc_id             TEXT PRIMARY KEY,           -- e.g. 'nc_osfm_2018_residential_amendments'
    state_fips         CHAR(2) NOT NULL DEFAULT '37',
    code_family        TEXT NOT NULL CHECK (code_family IN (
        'administrative', 'building', 'residential', 'existing_building',
        'energy', 'fire', 'fuel_gas', 'mechanical', 'plumbing',
        'electrical', 'statute', 'zoning_ordinance', 'other'
    )),
    edition            TEXT NOT NULL,              -- e.g. '2018 (amended thru 2023)', '2024', 'G.S. Current'
    title              TEXT NOT NULL,
    authority          TEXT NOT NULL,              -- e.g. 'NC OSFM / Building Code Council'
    source_url         TEXT NOT NULL,
    content_type       TEXT NOT NULL,              -- application/pdf | text/html
    sha256             TEXT NOT NULL,
    byte_size          BIGINT NOT NULL,
    page_count         INT,
    section_count      INT NOT NULL DEFAULT 0,
    effective_date     DATE,
    retrieved_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    local_path         TEXT
);

CREATE INDEX IF NOT EXISTS idx_codes_docs_state_family ON codes.documents (state_fips, code_family);

CREATE TABLE IF NOT EXISTS codes.sections (
    section_uid        TEXT PRIMARY KEY,           -- deterministic hash(doc_id, ordinal)
    doc_id             TEXT NOT NULL REFERENCES codes.documents(doc_id) ON DELETE CASCADE,
    state_fips         CHAR(2) NOT NULL DEFAULT '37',
    code_family        TEXT NOT NULL,
    ordinal            INT NOT NULL,
    section_ref        TEXT,                       -- e.g. 'R302.1', 'G.S. 143-138', '160D-702'
    heading            TEXT,
    body_text          TEXT NOT NULL,
    page_start         INT,
    page_end           INT,
    tsv                TSVECTOR GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(section_ref, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(heading, '')), 'A') ||
        setweight(to_tsvector('english', coalesce(body_text, '')), 'B')
    ) STORED
);

CREATE INDEX IF NOT EXISTS idx_codes_sections_tsv ON codes.sections USING GIN (tsv);
CREATE INDEX IF NOT EXISTS idx_codes_sections_state_fam ON codes.sections (state_fips, code_family);
CREATE INDEX IF NOT EXISTS idx_codes_sections_ref_trgm ON codes.sections USING GIN (section_ref gin_trgm_ops) WHERE section_ref IS NOT NULL;

GRANT USAGE ON SCHEMA codes TO pzil_app, pzil_etl;
GRANT SELECT ON ALL TABLES IN SCHEMA codes TO pzil_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA codes TO pzil_etl;
ALTER DEFAULT PRIVILEGES IN SCHEMA codes GRANT SELECT ON TABLES TO pzil_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA codes GRANT ALL ON TABLES TO pzil_etl;
