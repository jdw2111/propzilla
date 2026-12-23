-- =============================================================================
-- Schema 15: Phase 4 Closed-Loop Learning, Event Invalidation & Desk Calibration
-- Completes the 4-Phase pzil Autonomous Dual-Graph Property Intelligence Blueprint
-- =============================================================================

CREATE TABLE IF NOT EXISTS ai.deal_outcomes (
    id                 BIGSERIAL PRIMARY KEY,
    exploration_id     BIGINT NOT NULL REFERENCES ai.explorations(id) ON DELETE CASCADE,
    approval_id        BIGINT REFERENCES ai.deal_approvals(id) ON DELETE SET NULL,
    canonical_id       UUID NOT NULL,
    mandate_code       TEXT NOT NULL REFERENCES ai.mandates(code) ON DELETE CASCADE,
    initial_consensus  NUMERIC(5,3),
    initial_ask_price  NUMERIC(14,2),
    initial_avm_value  NUMERIC(14,2),
    user_decision      TEXT,               -- approved | watching | passed | none
    outcome_kind       TEXT NOT NULL CHECK (outcome_kind IN (
                           'sold_below_ask', 'sold_above_ask', 'price_dropped',
                           'went_off_market', 'competing_wash_filed', 'wash_opened',
                           'user_approved_signal', 'user_passed_signal', 'pending_observation'
                       )),
    observed_price     NUMERIC(14,2),
    price_delta_pct    NUMERIC(7,2),
    outcome_score      NUMERIC(5,3),       -- -1.0 (thesis wrong) .. +1.0 (thesis confirmed)
    notes              TEXT,
    observed_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (exploration_id, outcome_kind)
);
CREATE INDEX IF NOT EXISTS idx_ai_outcomes_mandate ON ai.deal_outcomes(mandate_code, observed_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_outcomes_parcel  ON ai.deal_outcomes(canonical_id);

CREATE TABLE IF NOT EXISTS ai.desk_calibration (
    desk_code           TEXT PRIMARY KEY REFERENCES ai.desk_registry(code) ON DELETE CASCADE,
    total_verdicts      INT NOT NULL DEFAULT 0,
    verified_verdicts   INT NOT NULL DEFAULT 0,
    provenance_rate_pct NUMERIC(5,2) NOT NULL DEFAULT 100.00,
    scored_outcomes     INT NOT NULL DEFAULT 0,
    directional_hits    INT NOT NULL DEFAULT 0,
    hit_rate_pct        NUMERIC(5,2),
    avg_confidence      NUMERIC(4,3),
    avg_abs_stance      NUMERIC(4,3),
    suggested_weight    NUMERIC(5,2) NOT NULL DEFAULT 1.00,
    calibrated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Event-invalidation audit log (tracks whenever live market changes stale out cached verdicts)
CREATE TABLE IF NOT EXISTS ai.invalidation_log (
    id                  BIGSERIAL PRIMARY KEY,
    exploration_id      BIGINT NOT NULL REFERENCES ai.explorations(id) ON DELETE CASCADE,
    canonical_id        UUID NOT NULL,
    trigger_reason      TEXT NOT NULL,     -- 'price_drop', 'new_comp_sale', 'new_planned_carwash_3mi', 'deed_recorded', 'ttl_expired'
    verdicts_invalidated INT NOT NULL DEFAULT 0,
    reopened_exploration BOOLEAN NOT NULL DEFAULT false,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_ai_inval_exp ON ai.invalidation_log(exploration_id, created_at DESC);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pzil_app') THEN
        GRANT SELECT, INSERT, UPDATE ON ai.deal_outcomes, ai.desk_calibration, ai.invalidation_log TO pzil_app;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA ai TO pzil_app;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pzil_etl') THEN
        GRANT ALL PRIVILEGES ON ai.deal_outcomes, ai.desk_calibration, ai.invalidation_log TO pzil_etl;
        GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA ai TO pzil_etl;
    END IF;
END $$;
