-- =============================================================================
-- Schema 14: pzil Autonomous Dual-Graph Property Intelligence Engine (ai.*)
-- Clean-room adaptation of the ARTEX / Bud Fox Capital Dual-Graph pattern
-- for North Carolina Real Estate (5.83M parcels, 15.5k+ listings, 2.42M deeds,
-- 1.15M permits, 24.8k planned projects, 609k tenants, 1,780 car washes).
--
-- Graph A (Shared Property Master) = existing core.* + market.* + enrichment.*
--                                    + ai.parcel_relations + ai.market_events
--                                    + ai.evidence_snapshots
-- Graph B (Deal Conviction Graph)  = ai.mandates + ai.desk_registry
--                                    + ai.explorations + ai.exploration_nodes
--                                    + ai.exploration_edges + ai.exploration_anchors
--                                    + ai.desk_verdicts + ai.deal_approvals
--                                    + ai.morning_briefings + ai.activity_log
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS ai;

-- -----------------------------------------------------------------------------
-- GRAPH A EXTENSIONS: Spatial Relations, Continuous Market Events & Receipts
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ai.parcel_relations (
    src_canonical_id UUID NOT NULL,
    dst_canonical_id UUID NOT NULL,
    rel              TEXT NOT NULL CHECK (rel IN (
                         'comp_sale', 'competing_carwash', 'planned_carwash_threat',
                         'adjacent_assemblage', 'same_owner_portfolio', 'same_corridor'
                     )),
    distance_mi      NUMERIC(7,3),
    confidence       NUMERIC(4,3) NOT NULL DEFAULT 0.900,
    metadata         JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (src_canonical_id, rel, dst_canonical_id),
    CONSTRAINT ck_parcel_rel_noself CHECK (src_canonical_id <> dst_canonical_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_parcel_rel_src ON ai.parcel_relations(src_canonical_id, rel);
CREATE INDEX IF NOT EXISTS idx_ai_parcel_rel_dst ON ai.parcel_relations(dst_canonical_id, rel);

CREATE TABLE IF NOT EXISTS ai.market_events (
    id               BIGSERIAL PRIMARY KEY,
    event_uid        TEXT NOT NULL UNIQUE,
    canonical_id     UUID,
    state_fips       CHAR(2) NOT NULL DEFAULT '37',
    county_fips      CHAR(3),
    mandate_code     TEXT NOT NULL,
    event_type       TEXT NOT NULL CHECK (event_type IN (
                         'dark_carwash_high_vpd',
                         'planned_carwash_permit',
                         'active_carwash_listed',
                         'active_carwash_long_hold',
                         'carwash_pad_listed',
                         'qsr_nnn_opportunity',
                         'infill_value_add',
                         'listing_price_drop',
                         'new_listing_below_avm',
                         'rezoning_catalyst',
                         'cmbs_distress',
                         'manual_review'
                     )),
    severity         SMALLINT NOT NULL DEFAULT 50 CHECK (severity BETWEEN 1 AND 100),
    title            TEXT NOT NULL,
    summary          TEXT,
    payload          JSONB NOT NULL DEFAULT '{}'::jsonb,
    detected_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_ai_events_mandate ON ai.market_events(mandate_code, severity DESC, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_events_parcel  ON ai.market_events(canonical_id, detected_at DESC) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ai_events_unproc  ON ai.market_events(mandate_code, severity DESC) WHERE processed_at IS NULL;

-- Immutable point-in-time evidence snapshots (anti-hallucination provenance receipts)
CREATE TABLE IF NOT EXISTS ai.evidence_snapshots (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    canonical_id     UUID,
    snapshot_kind    TEXT NOT NULL,     -- 'parcel_packet', 'comps_grid', 'carwash_trade_area', 'zoning_codes', 'copilot_tool'
    as_of_ts         TIMESTAMPTZ NOT NULL DEFAULT now(),
    sha256           TEXT NOT NULL,
    payload          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_evsnap_parcel ON ai.evidence_snapshots(canonical_id, as_of_ts DESC) WHERE canonical_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ai_evsnap_sha    ON ai.evidence_snapshots(sha256);

-- -----------------------------------------------------------------------------
-- GRAPH B: BUY-BOX MANDATES, SPECIALIST DESKS & CONVICTION GRAPH
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ai.mandates (
    code                  TEXT PRIMARY KEY,
    name                  TEXT NOT NULL,
    description           TEXT NOT NULL,
    state_fips            CHAR(2) NOT NULL DEFAULT '37',
    enabled               BOOLEAN NOT NULL DEFAULT false,
    daily_trigger_cap     INT NOT NULL DEFAULT 12,
    min_consensus_score   NUMERIC(4,3) NOT NULL DEFAULT 0.450,
    min_desks_reporting   INT NOT NULL DEFAULT 5,
    require_bear_critic   BOOLEAN NOT NULL DEFAULT true,
    criteria              JSONB NOT NULL DEFAULT '{}'::jsonb,
    desk_weights          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ai.desk_registry (
    code             TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    category         TEXT NOT NULL CHECK (category IN (
                         'valuation', 'location', 'entitlements', 'ownership',
                         'pipeline', 'financial', 'risk_critic', 'structuring'
                     )),
    model_tier       TEXT NOT NULL DEFAULT 'fast' CHECK (model_tier IN ('fast', 'reasoning')),
    lab_family       TEXT NOT NULL DEFAULT 'google' CHECK (lab_family IN ('anthropic', 'openai', 'google')),
    default_weight   NUMERIC(5,2) NOT NULL DEFAULT 1.00,
    default_ttl_hrs  INT NOT NULL DEFAULT 336,       -- 14 days default
    is_mandatory     BOOLEAN NOT NULL DEFAULT false,
    can_fatal_veto   BOOLEAN NOT NULL DEFAULT false,
    enabled          BOOLEAN NOT NULL DEFAULT true,
    system_prompt    TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ai.explorations (
    id               BIGSERIAL PRIMARY KEY,
    canonical_id     UUID NOT NULL,
    mandate_code     TEXT NOT NULL REFERENCES ai.mandates(code) ON DELETE CASCADE,
    title            TEXT NOT NULL,
    trigger_source   TEXT NOT NULL DEFAULT 'tier1_radar',
    trigger_event_id BIGINT REFERENCES ai.market_events(id) ON DELETE SET NULL,
    status           TEXT NOT NULL DEFAULT 'open'
                     CHECK (status IN ('open', 'running', 'paused', 'settled', 'archived')),
    priority         INT NOT NULL DEFAULT 50,
    round_no         BIGINT NOT NULL DEFAULT 0,
    token_budget     BIGINT NOT NULL DEFAULT 120000,
    tokens_used      BIGINT NOT NULL DEFAULT 0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_exp_parcel_mandate ON ai.explorations(canonical_id, mandate_code, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_exp_status         ON ai.explorations(status, priority DESC, id ASC);

CREATE TABLE IF NOT EXISTS ai.exploration_nodes (
    id                   BIGSERIAL PRIMARY KEY,
    exploration_id       BIGINT NOT NULL REFERENCES ai.explorations(id) ON DELETE CASCADE,
    kind                 TEXT NOT NULL CHECK (kind IN (
                             'begin', 'mandate', 'intent', 'fact', 'hypothesis', 'deal_idea', 'hint', 'digest'
                         )),
    desk_code            TEXT REFERENCES ai.desk_registry(code),
    state                TEXT NOT NULL DEFAULT 'open',
    priority             INT NOT NULL DEFAULT 0,
    payload              JSONB NOT NULL DEFAULT '{}'::jsonb,
    origin               TEXT,
    owner                TEXT,
    as_of_ts             TIMESTAMPTZ NOT NULL DEFAULT now(),
    valid_until          TIMESTAMPTZ,
    is_stale             BOOLEAN NOT NULL DEFAULT false,
    stale_reason         TEXT,
    evidence_snapshot_id UUID REFERENCES ai.evidence_snapshots(id) ON DELETE SET NULL,
    verified_provenance  BOOLEAN NOT NULL DEFAULT false,
    content_version      INT NOT NULL DEFAULT 0,
    cold_since_round     BIGINT,
    last_heartbeat_at    TIMESTAMPTZ,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at         TIMESTAMPTZ,
    CONSTRAINT ck_pzil_ai_node_state CHECK (
        (kind = 'begin'      AND state IN ('open')) OR
        (kind = 'mandate'    AND state IN ('open', 'met', 'abandoned')) OR
        (kind = 'intent'     AND state IN ('open', 'running', 'paused', 'done', 'blocked', 'exhausted', 'stopped', 'deleted')) OR
        (kind = 'fact'       AND state IN ('confirmed', 'unverified', 'stale', 'dismissed')) OR
        (kind = 'hypothesis' AND state IN ('open', 'closed', 'reopened')) OR
        (kind = 'deal_idea'  AND state IN ('proposed', 'approved', 'watching', 'passed', 'expired')) OR
        (kind = 'hint'       AND state IN ('active', 'consumed')) OR
        (kind = 'digest'     AND state IN ('active', 'superseded'))
    )
);
CREATE INDEX IF NOT EXISTS idx_ai_nodes_frontier ON ai.exploration_nodes(desk_code, priority DESC, id ASC)
    WHERE kind = 'intent' AND state = 'open';
CREATE INDEX IF NOT EXISTS idx_ai_nodes_exp      ON ai.exploration_nodes(exploration_id, kind);
CREATE INDEX IF NOT EXISTS idx_ai_nodes_fresh    ON ai.exploration_nodes(kind, valid_until) WHERE NOT is_stale;

CREATE TABLE IF NOT EXISTS ai.exploration_edges (
    exploration_id   BIGINT NOT NULL REFERENCES ai.explorations(id) ON DELETE CASCADE,
    src_id           BIGINT NOT NULL REFERENCES ai.exploration_nodes(id) ON DELETE CASCADE,
    dst_id           BIGINT NOT NULL REFERENCES ai.exploration_nodes(id) ON DELETE CASCADE,
    rel              TEXT NOT NULL CHECK (rel IN ('spawns', 'derived_from', 'yields', 'proves', 'challenges', 'covers')),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (exploration_id, src_id, rel, dst_id),
    CONSTRAINT ck_ai_edge_noself CHECK (src_id <> dst_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_edges_src ON ai.exploration_edges(src_id, rel);
CREATE INDEX IF NOT EXISTS idx_ai_edges_dst ON ai.exploration_edges(dst_id, rel);

CREATE TABLE IF NOT EXISTS ai.exploration_anchors (
    node_id          BIGINT NOT NULL REFERENCES ai.exploration_nodes(id) ON DELETE CASCADE,
    canonical_id     UUID NOT NULL,
    listing_uid      TEXT,
    carwash_uid      TEXT,
    project_uid      TEXT,
    PRIMARY KEY (node_id, canonical_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_anchors_parcel ON ai.exploration_anchors(canonical_id);

-- Materialized specialist desk verdicts for <5ms deterministic SQL consensus
CREATE TABLE IF NOT EXISTS ai.desk_verdicts (
    id                   BIGSERIAL PRIMARY KEY,
    exploration_id       BIGINT NOT NULL REFERENCES ai.explorations(id) ON DELETE CASCADE,
    node_id              BIGINT NOT NULL UNIQUE REFERENCES ai.exploration_nodes(id) ON DELETE CASCADE,
    canonical_id         UUID NOT NULL,
    mandate_code         TEXT NOT NULL REFERENCES ai.mandates(code) ON DELETE CASCADE,
    desk_code            TEXT NOT NULL REFERENCES ai.desk_registry(code),
    stance               SMALLINT NOT NULL CHECK (stance BETWEEN -2 AND 2),
    confidence           NUMERIC(4,3) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    fatal_veto           BOOLEAN NOT NULL DEFAULT false,
    invalidation_rule    TEXT,
    key_metrics          JSONB NOT NULL DEFAULT '{}'::jsonb,
    summary              TEXT NOT NULL,
    evidence_snapshot_id UUID REFERENCES ai.evidence_snapshots(id) ON DELETE SET NULL,
    verified_provenance  BOOLEAN NOT NULL DEFAULT false,
    as_of_ts             TIMESTAMPTZ NOT NULL DEFAULT now(),
    valid_until          TIMESTAMPTZ NOT NULL,
    is_stale             BOOLEAN NOT NULL DEFAULT false,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_verdicts_parcel_desk
    ON ai.desk_verdicts(canonical_id, mandate_code, desk_code, as_of_ts DESC)
    WHERE NOT is_stale;

-- Human Approval Gate / AI Deal Inbox (with Hypothesis Ledger feedback on Pass/Watch/Approve)
CREATE TABLE IF NOT EXISTS ai.deal_approvals (
    id                   BIGSERIAL PRIMARY KEY,
    exploration_id       BIGINT NOT NULL REFERENCES ai.explorations(id) ON DELETE CASCADE,
    canonical_id         UUID NOT NULL,
    mandate_code         TEXT NOT NULL REFERENCES ai.mandates(code) ON DELETE CASCADE,
    deal_idea_node_id    BIGINT REFERENCES ai.exploration_nodes(id) ON DELETE SET NULL,
    action_type          TEXT NOT NULL CHECK (action_type IN (
                             'acquire_turnaround', 'acquire_operating', 'acquire_pad',
                             'competitive_threat_alert', 'off_market_outreach', 'watch_catalyst'
                         )),
    headline             TEXT NOT NULL,
    consensus_score      NUMERIC(5,3) NOT NULL,
    desks_aligned        TEXT NOT NULL,
    bullish_desks        INT NOT NULL DEFAULT 0,
    bearish_desks        INT NOT NULL DEFAULT 0,
    desks_reporting      INT NOT NULL DEFAULT 0,
    bear_summary         TEXT,
    offer_guidance       TEXT,
    proposal             JSONB NOT NULL DEFAULT '{}'::jsonb,
    decision             TEXT NOT NULL DEFAULT 'pending'
                         CHECK (decision IN ('pending', 'approved', 'watching', 'passed', 'expired')),
    decision_reason      TEXT,
    decided_via          TEXT,
    decided_at           TIMESTAMPTZ,
    telegram_sent_at     TIMESTAMPTZ,
    expires_at           TIMESTAMPTZ NOT NULL DEFAULT (now() + INTERVAL '21 days'),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_approvals_pending ON ai.deal_approvals(decision, consensus_score DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_approvals_parcel  ON ai.deal_approvals(canonical_id, mandate_code);

CREATE TABLE IF NOT EXISTS ai.morning_briefings (
    briefing_date    DATE NOT NULL,
    mandate_code     TEXT NOT NULL DEFAULT 'all',
    headline         TEXT NOT NULL,
    summary_md       TEXT NOT NULL,
    stats            JSONB NOT NULL DEFAULT '{}'::jsonb,
    top_deals        JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (briefing_date, mandate_code)
);

CREATE TABLE IF NOT EXISTS ai.activity_log (
    id                 BIGSERIAL PRIMARY KEY,
    exploration_id     BIGINT REFERENCES ai.explorations(id) ON DELETE CASCADE,
    node_id            BIGINT REFERENCES ai.exploration_nodes(id) ON DELETE SET NULL,
    desk_code          TEXT,
    kind               TEXT NOT NULL,       -- 'tool_snapshot','model_turn','provenance_check','compaction','system','error'
    provider           TEXT,
    model              TEXT,
    summary            TEXT,
    input_tokens       INT NOT NULL DEFAULT 0,
    output_tokens      INT NOT NULL DEFAULT 0,
    cache_read_tokens  INT NOT NULL DEFAULT 0,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_activity_exp ON ai.activity_log(exploration_id, id DESC);

-- -----------------------------------------------------------------------------
-- DETERMINISTIC SQL CONSENSUS VIEW (Zero LLM Counting Errors!)
-- -----------------------------------------------------------------------------
CREATE OR REPLACE VIEW ai.v_deal_consensus AS
WITH latest_verdicts AS (
    SELECT DISTINCT ON (v.exploration_id, v.desk_code)
        v.*,
        d.default_weight,
        d.category
    FROM ai.desk_verdicts AS v
    JOIN ai.desk_registry AS d ON d.code = v.desk_code
    WHERE NOT v.is_stale
      AND v.valid_until > now()
      AND d.enabled
      AND d.category <> 'structuring'
    ORDER BY v.exploration_id, v.desk_code, v.as_of_ts DESC
)
SELECT
    e.id AS exploration_id,
    e.canonical_id,
    e.mandate_code,
    e.title,
    e.status AS exploration_status,
    COUNT(lv.id)::int AS desks_reporting,
    COUNT(lv.id) FILTER (WHERE lv.stance > 0)::int AS bullish_desks,
    COUNT(lv.id) FILTER (WHERE lv.stance < 0)::int AS bearish_desks,
    COUNT(lv.id) FILTER (WHERE lv.stance = 0)::int AS neutral_desks,
    COUNT(lv.id) FILTER (WHERE lv.fatal_veto)::int AS fatal_vetoes,
    BOOL_OR(lv.desk_code = 'adversarial_bear') AS bear_critic_reported,
    MAX(lv.stance) FILTER (WHERE lv.desk_code = 'adversarial_bear') AS bear_stance,
    MAX(lv.summary) FILTER (WHERE lv.desk_code = 'adversarial_bear') AS bear_summary,
    ROUND(
        (
            SUM(
                (lv.stance::numeric / 2.0)
                * lv.confidence
                * COALESCE((m.desk_weights ->> lv.desk_code)::numeric, lv.default_weight)
            )
            / NULLIF(
                SUM(COALESCE((m.desk_weights ->> lv.desk_code)::numeric, lv.default_weight)),
                0
            )
        )::numeric,
        3
    ) AS consensus_score,
    COUNT(lv.id) FILTER (WHERE lv.verified_provenance)::int AS verified_desks,
    MAX(lv.as_of_ts) AS latest_verdict_at
FROM ai.explorations AS e
JOIN ai.mandates AS m ON m.code = e.mandate_code
LEFT JOIN latest_verdicts AS lv ON lv.exploration_id = e.id
GROUP BY e.id, e.canonical_id, e.mandate_code, e.title, e.status;

-- -----------------------------------------------------------------------------
-- SEED DEFAULT MANDATES (NC Car Wash Ops ACTIVE on Day 1; others ready to toggle)
-- -----------------------------------------------------------------------------
INSERT INTO ai.mandates (code, name, description, state_fips, enabled, daily_trigger_cap, min_consensus_score, min_desks_reporting, require_bear_critic, criteria, desk_weights)
VALUES
(
    'nc_carwash_ops',
    'NC Car Wash Opportunities & Threat Radar',
    'Monitors all 1,780+ NC car washes (active, non-operating/dark turnarounds, future/planned permits) plus high-VPD commercial pads (0.7-3.5 ac, >=18k VPD) in underserved NC trade areas.',
    '37', true, 12, 0.350, 5, true,
    '{"min_vpd_dark": 12000, "min_vpd_pad": 18000, "min_vpd_active": 15000, "pad_min_acres": 0.7, "pad_max_acres": 3.5, "pad_max_price": 3500000, "competition_radius_mi": 3.0, "max_nearby_washes_for_pad": 1}'::jsonb,
    '{"location_traffic": 1.6, "zoning_codes": 1.4, "development_pipeline": 1.4, "comps_valuation": 1.2, "ownership_motivation": 1.2, "financial_underwriting": 1.1, "adversarial_bear": 1.5}'::jsonb
),
(
    'nc_qsr_nnn',
    'NC QSR & NNN Tenant-Backed Retail',
    'Tracks NC parcels occupied by national QSR/retail tenants (McDonald''s, Burger King, Chick-fil-A, Starbucks, Bojangles, Wawa, Sheetz) with individual/non-REIT landlords, active listings, or AVM mispricing.',
    '37', false, 10, 0.400, 5, true,
    '{"min_vpd": 15000, "brands": ["MCDONALD", "BURGER KING", "CHICK FIL A", "STARBUCKS", "BOJANGLES", "WAWA", "SHEETZ"]}'::jsonb,
    '{"location_traffic": 1.4, "ownership_motivation": 1.4, "financial_underwriting": 1.3, "comps_valuation": 1.2, "adversarial_bear": 1.4}'::jsonb
),
(
    'nc_value_add_infill',
    'NC Zoning x Building Code Value-Add & Infill',
    'Identifies listed NC properties priced >=15% below AVM/comp median or under-improved urban infill lots (OZ/QCT/high land ratio) where UDO + NC Building Code supports ADU/multifamily/redevelopment.',
    '37', false, 10, 0.400, 5, true,
    '{"min_discount_vs_avm_pct": 15, "min_price": 150000, "max_price": 4000000}'::jsonb,
    '{"zoning_codes": 1.7, "comps_valuation": 1.5, "financial_underwriting": 1.3, "adversarial_bear": 1.4}'::jsonb
),
(
    'nc_distress_catalysts',
    'NC Price Drops, CMBS Stress & Rezoning Catalysts',
    'Monitors active NC listings with >=10% price cuts or >=90 DOM, CMBS watchlist/specially serviced loans, and long-hold absentee commercial parcels adjacent to newly filed rezonings.',
    '37', false, 10, 0.400, 5, true,
    '{"min_price_drop_pct": 10, "min_dom": 90}'::jsonb,
    '{"ownership_motivation": 1.6, "comps_valuation": 1.4, "development_pipeline": 1.3, "adversarial_bear": 1.4}'::jsonb
)
ON CONFLICT (code) DO NOTHING;

-- -----------------------------------------------------------------------------
-- SEED 8 SPECIALIST REAL ESTATE DESKS (Tri-Lab Diversity: Anthropic / OpenAI / Google)
-- -----------------------------------------------------------------------------
INSERT INTO ai.desk_registry (code, name, category, model_tier, lab_family, default_weight, default_ttl_hrs, is_mandatory, can_fatal_veto, enabled)
VALUES
('comps_valuation',      'Comps & Valuation Desk',               'valuation',    'fast',      'openai',    1.20, 720,  true,  false, true),
('location_traffic',     'Location, Traffic & Trade Area Desk',  'location',     'fast',      'google',    1.40, 720,  true,  false, true),
('zoning_codes',         'Zoning, UDO & NC Building Codes Desk', 'entitlements', 'reasoning', 'anthropic', 1.40, 1440, true,  true,  true),
('ownership_motivation', 'Owner, Deeds & Off-Market Desk',       'ownership',    'fast',      'openai',    1.20, 720,  true,  false, true),
('development_pipeline', 'Catalysts & Competing Supply Desk',    'pipeline',     'fast',      'google',    1.30, 336,  true,  false, true),
('financial_underwriting','Financial Yield & Basis Desk',        'financial',    'fast',      'openai',    1.10, 336,  true,  false, true),
('adversarial_bear',     'Adversarial Bear Critic',              'risk_critic',  'reasoning', 'anthropic', 1.50, 336,  true,  true,  true),
('deal_structurer',      'Tier-3 Deal Structurer & Action Plan', 'structuring',  'reasoning', 'anthropic', 1.00, 336,  false, false, true)
ON CONFLICT (code) DO NOTHING;

-- Grants for pzil_app & pzil_etl roles on ai.*
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pzil_app') THEN
        GRANT USAGE ON SCHEMA ai TO pzil_app;
        GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA ai TO pzil_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ai TO pzil_app;
        GRANT SELECT ON ai.v_deal_consensus TO pzil_app;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pzil_etl') THEN
        GRANT USAGE, CREATE ON SCHEMA ai TO pzil_etl;
        GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA ai TO pzil_etl;
        GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA ai TO pzil_etl;
        GRANT SELECT ON ai.v_deal_consensus TO pzil_etl;
    END IF;
END $$;
