-- Migration 004: Crash-durable PostgreSQL transactional outbox for POLICY_FEEDBACK events
CREATE TABLE IF NOT EXISTS policy_outbox (
    event_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    event_type VARCHAR(32) NOT NULL DEFAULT 'POLICY_FEEDBACK',
    payload_json JSONB NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'DELIVERED', 'FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    locked_by VARCHAR(128),
    locked_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_policy_outbox_status_created ON policy_outbox(status, created_at ASC);
