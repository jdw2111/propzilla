-- Schema 33: NC Rental Listings Ledger, Price/Lease-Up History & Self-Calibrating Rent AVM Engine

CREATE TABLE IF NOT EXISTS market.rental_listings (
    rental_uid             TEXT PRIMARY KEY,
    source_id              TEXT NOT NULL DEFAULT 'redfin_rentals',
    external_id            TEXT NOT NULL,
    feed_source            TEXT,
    state_fips             CHAR(2) NOT NULL DEFAULT '37',
    county_fips            CHAR(3),
    zip5                   CHAR(5),
    census_tract_geoid     VARCHAR(11),
    canonical_id           UUID,
    property_type          TEXT NOT NULL DEFAULT 'sfr'
                           CHECK (property_type IN ('sfr', 'townhouse', 'condo', 'duplex_mf', 'apartment', 'other')),
    property_name          TEXT,
    address                TEXT,
    city                   TEXT,
    latitude               DOUBLE PRECISION,
    longitude              DOUBLE PRECISION,
    geom                   GEOMETRY(Point, 4326),

    rent_min               NUMERIC(10, 2),
    rent_max               NUMERIC(10, 2),
    rent_mid               NUMERIC(10, 2),
    initial_rent_mid       NUMERIC(10, 2),
    beds_min               NUMERIC(4, 1),
    beds_max               NUMERIC(4, 1),
    baths_min              NUMERIC(4, 1),
    baths_max              NUMERIC(4, 1),
    sqft_min               INTEGER,
    sqft_max               INTEGER,
    rent_psf_monthly       NUMERIC(8, 3),
    available_units        INTEGER NOT NULL DEFAULT 1,
    is_income_restricted   BOOLEAN NOT NULL DEFAULT FALSE,
    is_senior_living       BOOLEAN NOT NULL DEFAULT FALSE,
    is_student_housing     BOOLEAN NOT NULL DEFAULT FALSE,

    listing_url            TEXT,
    status                 TEXT NOT NULL DEFAULT 'active'
                           CHECK (status IN ('active', 'leased_or_delisted')),
    first_seen_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    delisted_at            TIMESTAMPTZ,
    days_on_market         INTEGER NOT NULL DEFAULT 0,
    price_cut_count        SMALLINT NOT NULL DEFAULT 0,
    price_change_pct       NUMERIC(6, 2) NOT NULL DEFAULT 0.0,
    raw_json               JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_rental_listings_geom
    ON market.rental_listings USING GIST (geom) WHERE geom IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_rental_listings_state_status_type
    ON market.rental_listings (state_fips, status, property_type);
CREATE INDEX IF NOT EXISTS idx_rental_listings_zip_type_status
    ON market.rental_listings (zip5, property_type, status) WHERE zip5 IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_rental_listings_tract
    ON market.rental_listings (census_tract_geoid, property_type, status) WHERE census_tract_geoid IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_rental_listings_canonical
    ON market.rental_listings (canonical_id) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_rental_listings_last_seen
    ON market.rental_listings (state_fips, last_seen_at DESC);

CREATE TABLE IF NOT EXISTS market.rental_listing_snapshots (
    id                     BIGSERIAL PRIMARY KEY,
    rental_uid             TEXT NOT NULL REFERENCES market.rental_listings(rental_uid) ON DELETE CASCADE,
    snapshot_date          DATE NOT NULL DEFAULT CURRENT_DATE,
    rent_min               NUMERIC(10, 2),
    rent_max               NUMERIC(10, 2),
    rent_mid               NUMERIC(10, 2),
    available_units        INTEGER NOT NULL DEFAULT 1,
    status                 TEXT NOT NULL DEFAULT 'active',
    captured_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (rental_uid, snapshot_date)
);

CREATE INDEX IF NOT EXISTS idx_rental_snapshots_uid_date
    ON market.rental_listing_snapshots (rental_uid, snapshot_date DESC);

CREATE TABLE IF NOT EXISTS enrichment.rental_market_stats (
    scope_type             TEXT NOT NULL CHECK (scope_type IN ('zip', 'tract', 'county')),
    scope_key              TEXT NOT NULL,
    state_fips             CHAR(2) NOT NULL DEFAULT '37',
    property_type          TEXT NOT NULL,
    beds_bucket            SMALLINT NOT NULL DEFAULT -1, -- -1 = all beds, 0..5 = bedroom bucket
    active_count           INTEGER NOT NULL DEFAULT 0,
    leased_90d_count       INTEGER NOT NULL DEFAULT 0,
    median_rent            NUMERIC(10, 2),
    p25_rent               NUMERIC(10, 2),
    p75_rent               NUMERIC(10, 2),
    median_rent_psf        NUMERIC(8, 3),
    median_dom             NUMERIC(6, 1),
    price_cut_share_pct    NUMERIC(6, 2),
    zori_latest            NUMERIC(10, 2),
    zori_1y_pct            NUMERIC(6, 2),
    hud_safmr_rent         NUMERIC(10, 2),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scope_type, scope_key, property_type, beds_bucket)
);

CREATE INDEX IF NOT EXISTS idx_rental_stats_state_scope
    ON enrichment.rental_market_stats (state_fips, scope_type, scope_key);

CREATE TABLE IF NOT EXISTS enrichment.rental_zip_calibration (
    zip5                   CHAR(5) NOT NULL,
    property_type          TEXT NOT NULL,
    sample_size            INTEGER NOT NULL DEFAULT 0,
    learned_multiplier     NUMERIC(6, 4) NOT NULL DEFAULT 1.0000,
    raw_mape_pct           NUMERIC(6, 2),
    calibrated_mape_pct    NUMERIC(6, 2),
    median_abs_error_usd   NUMERIC(10, 2),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (zip5, property_type)
);

CREATE TABLE IF NOT EXISTS enrichment.rental_model_calibration (
    id                     BIGSERIAL PRIMARY KEY,
    state_fips             CHAR(2) NOT NULL DEFAULT '37',
    run_at                 TIMESTAMPTZ NOT NULL DEFAULT now(),
    active_listings_count  INTEGER NOT NULL DEFAULT 0,
    leased_history_count   INTEGER NOT NULL DEFAULT 0,
    snapshot_rows_count    INTEGER NOT NULL DEFAULT 0,
    sample_size            INTEGER NOT NULL DEFAULT 0,
    raw_mape_pct           NUMERIC(6, 2),
    calibrated_mape_pct    NUMERIC(6, 2),
    sfr_mape_pct           NUMERIC(6, 2),
    apt_mape_pct           NUMERIC(6, 2),
    median_abs_error_usd   NUMERIC(10, 2),
    within_10pct_rate      NUMERIC(6, 2),
    within_15pct_rate      NUMERIC(6, 2),
    weights_json           JSONB NOT NULL DEFAULT '{}'::jsonb,
    notes                  TEXT
);

CREATE INDEX IF NOT EXISTS idx_rental_cal_state_run
    ON enrichment.rental_model_calibration (state_fips, run_at DESC);

GRANT SELECT ON market.rental_listings, market.rental_listing_snapshots TO pzil_app;
GRANT ALL PRIVILEGES ON market.rental_listings, market.rental_listing_snapshots TO pzil_etl;
GRANT USAGE, SELECT ON SEQUENCE market.rental_listing_snapshots_id_seq TO pzil_etl;

GRANT SELECT ON enrichment.rental_market_stats, enrichment.rental_zip_calibration, enrichment.rental_model_calibration TO pzil_app;
GRANT ALL PRIVILEGES ON enrichment.rental_market_stats, enrichment.rental_zip_calibration, enrichment.rental_model_calibration TO pzil_etl;
GRANT USAGE, SELECT ON SEQUENCE enrichment.rental_model_calibration_id_seq TO pzil_etl;
