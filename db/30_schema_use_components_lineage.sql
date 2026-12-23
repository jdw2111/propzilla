-- =============================================================================
-- Schema 30: Multi-Use Parcel Components, Parcel Lineage & Mixed-Use Rollup
-- Separates the legal land polygon (`core.parcels`) from its existing & planned
-- physical use slices (`core.parcel_use_components`) and tracks parcel
-- assemblies, vertical condo splits, and redevelopment transitions
-- (`core.parcel_lineage`).
-- =============================================================================

SET statement_timeout = 0;

-- ---------------------------------------------------------------------------
-- 1. Structured Parcel Use Components (`core.parcel_use_components`)
--    1 row per distinct use slice (existing, planned, or archived) on a parcel
--    or multi-parcel planned project (e.g. 200u MF + 18k sf Retail + 260
--    Parking Spaces + 12k sf Public Plaza).
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.parcel_use_components (
    component_id        TEXT PRIMARY KEY,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3),
    canonical_id        UUID,
    project_uid         TEXT,

    horizon             TEXT NOT NULL CHECK (horizon IN ('existing', 'planned', 'archived')),
    lifecycle_stage     TEXT,                           -- 'stabilized', 'active_tenant', 'proposed', 'entitled', 'under_construction', 'redeveloping'
    component_use       TEXT NOT NULL CHECK (component_use IN (
                            'multifamily',
                            'residential',
                            'retail',
                            'office',
                            'medical',
                            'industrial',
                            'hospitality',
                            'parking',
                            'public_space',
                            'civic_institutional',
                            'car_wash',
                            'self_storage',
                            'land_vacant',
                            'other'
                        )),
    sub_use             TEXT,                           -- e.g. 'ground_floor_retail', 'structured_podium', 'privately_owned_plaza', 'midrise_apartments'

    units_or_spaces     INT,
    unit_label          TEXT,                           -- 'units', 'spaces', 'keys', 'suites', 'lots', 'tenants', 'buildings'
    area_sqft           NUMERIC(14, 2),
    area_acres          NUMERIC(10, 3),
    floor_range         TEXT,                           -- e.g. '1', 'B1-2', '3-12', 'ground'
    access_type         TEXT,                           -- 'private', 'public', 'shared_public_private', 'easement'
    affordability_notes TEXT,
    delivery_window     TEXT,                           -- e.g. '2027-2028'

    effective_from      DATE,
    effective_to        DATE,
    source_kind         TEXT NOT NULL,                  -- 'planned_project', 'permit_cluster', 'occupant_rollup', 'assessor_base', 'manual'
    source_ref          TEXT,
    evidence_text       TEXT,
    confidence          NUMERIC(4, 2) NOT NULL DEFAULT 0.85,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_puc_canonical_horizon
    ON core.parcel_use_components (canonical_id, horizon)
    WHERE canonical_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_puc_project_uid
    ON core.parcel_use_components (project_uid)
    WHERE project_uid IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_puc_state_use_horizon
    ON core.parcel_use_components (state_fips, component_use, horizon);

CREATE INDEX IF NOT EXISTS idx_puc_state_county
    ON core.parcel_use_components (state_fips, county_fips, horizon);

-- ---------------------------------------------------------------------------
-- 2. Parcel Lineage (`core.parcel_lineage`)
--    Tracks multi-parcel assemblies, vertical condo / air-rights splits,
--    subdivisions, and same-parcel redevelopment transitions.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.parcel_lineage (
    lineage_id          TEXT PRIMARY KEY,
    state_fips          CHAR(2) NOT NULL,
    county_fips         CHAR(3),
    parent_canonical_id UUID NOT NULL,
    child_canonical_id  UUID,
    project_uid         TEXT,

    event_type          TEXT NOT NULL CHECK (event_type IN (
                            'assembly',
                            'subdivision',
                            'vertical_condo_split',
                            'redevelopment_transition'
                        )),
    event_date          DATE,
    group_key           TEXT,                           -- shared assembly / condo-stack key
    from_use            TEXT,
    to_use              TEXT,
    summary             TEXT,
    source_ref          TEXT,
    confidence          NUMERIC(4, 2) NOT NULL DEFAULT 0.85,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_lineage_parent
    ON core.parcel_lineage (parent_canonical_id);

CREATE INDEX IF NOT EXISTS idx_lineage_child
    ON core.parcel_lineage (child_canonical_id)
    WHERE child_canonical_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_lineage_group
    ON core.parcel_lineage (group_key)
    WHERE group_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_lineage_state_event
    ON core.parcel_lineage (state_fips, event_type);

-- ---------------------------------------------------------------------------
-- 3. Extend `core.parcels` with `mixed_use` category & fast rollup summaries
-- ---------------------------------------------------------------------------
ALTER TABLE core.parcels
    ADD COLUMN IF NOT EXISTS is_mixed_use            BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS use_mix_summary         TEXT,
    ADD COLUMN IF NOT EXISTS planned_use_mix_summary TEXT,
    ADD COLUMN IF NOT EXISTS component_count         SMALLINT NOT NULL DEFAULT 0;

ALTER TABLE core.parcels
    DROP CONSTRAINT IF EXISTS parcels_use_category_check;

ALTER TABLE core.parcels
    ADD CONSTRAINT parcels_use_category_check CHECK (
        use_category IS NULL OR use_category IN (
            'residential',
            'multifamily',
            'mixed_use',
            'commercial',
            'industrial',
            'government',
            'school_civic',
            'agricultural',
            'vacant',
            'other'
        )
    ) NOT VALID;

CREATE INDEX IF NOT EXISTS idx_parcels_37_mixed_use
    ON core.parcels_37 (county_fips, use_category)
    WHERE is_mixed_use = TRUE;

CREATE INDEX IF NOT EXISTS idx_parcels_37_planned_mix
    ON core.parcels_37 (county_fips)
    WHERE planned_use_mix_summary IS NOT NULL;

-- Read grants for web/API role
GRANT SELECT ON core.parcel_use_components TO pzil_app;
GRANT SELECT ON core.parcel_lineage TO pzil_app;
