-- =============================================================================
-- pzil — Schema 08: Active & Historical Listings (Residential + Commercial)
-- =============================================================================
-- Unrestricted internal storage of active, pending, and historical listings
-- across residential, commercial, industrial, retail, office, multifamily,
-- and land — with asking price, listing agent/brokerage, address, full price
-- change history, and automatic matching onto core.parcels.

CREATE SCHEMA IF NOT EXISTS market;

CREATE TABLE IF NOT EXISTS market.listings (
    listing_uid        TEXT PRIMARY KEY,
    source_name        TEXT NOT NULL,
    source_listing_id  TEXT NOT NULL,
    mls_number         TEXT,
    asset_class        TEXT NOT NULL CHECK (asset_class IN (
        'residential', 'commercial', 'multifamily', 'land',
        'industrial', 'retail', 'office', 'mixed_use',
        'special_purpose', 'other'
    )),
    property_type      TEXT,
    listing_type       TEXT NOT NULL DEFAULT 'for_sale' CHECK (listing_type IN (
        'for_sale', 'for_lease', 'for_sale_or_lease', 'auction', 'sublease'
    )),
    status             TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
        'active', 'pending', 'under_contract', 'sold', 'leased',
        'expired', 'withdrawn', 'off_market'
    )),

    -- Pricing & Commercial Underwriting Metrics
    asking_price       NUMERIC(14,2),
    original_price     NUMERIC(14,2),
    price_per_sqft     NUMERIC(12,2),
    lease_rate_psf     NUMERIC(10,2),
    lease_type         TEXT,
    cap_rate           NUMERIC(6,3),
    noi                NUMERIC(14,2),

    -- Address & Spatial Link to core.parcels
    address_raw        TEXT NOT NULL,
    address_norm       TEXT,
    unit               TEXT,
    city               TEXT,
    state_fips         CHAR(2) NOT NULL DEFAULT '37',
    county_fips        CHAR(3),
    zip5               CHAR(5),
    lat                DOUBLE PRECISION,
    lon                DOUBLE PRECISION,
    geom               geometry(Point, 4326),
    canonical_id       UUID,
    match_method       TEXT,
    match_confidence   NUMERIC(4,3),

    -- Physical Specs
    building_sqft      NUMERIC(14,2),
    lot_sqft           NUMERIC(14,2),
    bedrooms           NUMERIC(5,2),
    bathrooms          NUMERIC(5,2),
    units              INT,
    year_built         INT,
    zoning_raw         TEXT,

    -- Listing Agent & Brokerage
    agent_name         TEXT,
    agent_email        TEXT,
    agent_phone        TEXT,
    agent_license_no   TEXT,
    brokerage_name     TEXT,
    brokerage_phone    TEXT,
    co_agent_name      TEXT,

    -- Provenance & Freshness
    listing_url        TEXT,
    headline           TEXT,
    description        TEXT,
    listed_date        DATE,
    days_on_market     INT,
    first_seen_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_updated_at  TIMESTAMPTZ,
    raw_json           JSONB,

    UNIQUE (source_name, source_listing_id)
);

CREATE INDEX IF NOT EXISTS idx_market_listings_state_status
    ON market.listings (state_fips, status, asset_class);
CREATE INDEX IF NOT EXISTS idx_market_listings_canonical
    ON market.listings (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_market_listings_geom
    ON market.listings USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_market_listings_addr_trgm
    ON market.listings USING GIN (address_norm gin_trgm_ops) WHERE address_norm IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_market_listings_agent_trgm
    ON market.listings USING GIN (agent_name gin_trgm_ops) WHERE agent_name IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_market_listings_price
    ON market.listings (state_fips, asking_price) WHERE asking_price IS NOT NULL;

CREATE TABLE IF NOT EXISTS market.listing_events (
    event_id           BIGSERIAL PRIMARY KEY,
    listing_uid        TEXT NOT NULL REFERENCES market.listings(listing_uid) ON DELETE CASCADE,
    event_type         TEXT NOT NULL CHECK (event_type IN (
        'first_seen', 'price_change', 'status_change', 'relisted'
    )),
    event_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    old_price          NUMERIC(14,2),
    new_price          NUMERIC(14,2),
    old_status         TEXT,
    new_status         TEXT,
    details            JSONB
);

CREATE INDEX IF NOT EXISTS idx_market_listing_events_uid
    ON market.listing_events (listing_uid, event_at DESC);

GRANT USAGE ON SCHEMA market TO pzil_app, pzil_etl;
GRANT SELECT ON ALL TABLES IN SCHEMA market TO pzil_app;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA market TO pzil_etl;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA market TO pzil_etl;
ALTER DEFAULT PRIVILEGES IN SCHEMA market GRANT SELECT ON TABLES TO pzil_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA market GRANT ALL ON TABLES TO pzil_etl;
ALTER DEFAULT PRIVILEGES IN SCHEMA market GRANT USAGE, SELECT ON SEQUENCES TO pzil_etl;
