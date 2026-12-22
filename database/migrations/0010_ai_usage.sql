-- ============================================================================
-- Migration 0010: AI usage
--
-- One row per request to the AI provider: what it was for, its tokens, time and
-- estimated cost (issue #86). The monthly budget is checked against it. It holds
-- no text and nothing about a person. cost_usd is empty when the model's price
-- is not known.
--
-- The release before this one never reads or writes the table.
-- ============================================================================

CREATE TABLE ai_usage (
    id SERIAL PRIMARY KEY,
    task TEXT NOT NULL,
    model TEXT NOT NULL,
    outcome TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    cost_usd NUMERIC(12, 6),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ai_usage_outcome_check CHECK (outcome IN ('ok', 'unusable', 'failed'))
);

CREATE INDEX idx_ai_usage_created_at ON ai_usage(created_at);
