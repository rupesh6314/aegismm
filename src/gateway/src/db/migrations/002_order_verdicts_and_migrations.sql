-- Migration 002: Order verdicts idempotency store for both accepted and rejected orders
CREATE TABLE IF NOT EXISTS order_verdicts (
    order_id VARCHAR(128) PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    accepted BOOLEAN NOT NULL,
    trade_id UUID NOT NULL,
    inventory_after INTEGER NOT NULL,
    violations_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
