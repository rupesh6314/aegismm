-- Phase 2C: Aggregate gross_notional on engine_runs, sharded per-symbol notional/loss budgets on positions, and run-scoped outbox index
ALTER TABLE engine_runs
    ADD COLUMN IF NOT EXISTS gross_notional NUMERIC(18, 4) NOT NULL DEFAULT 0.0;

ALTER TABLE positions
    ADD COLUMN IF NOT EXISTS allocated_notional NUMERIC(18, 4) NOT NULL DEFAULT 0.0,
    ADD COLUMN IF NOT EXISTS allocated_loss_budget NUMERIC(18, 4) NOT NULL DEFAULT 0.0,
    ADD COLUMN IF NOT EXISTS peak_sym_pnl NUMERIC(18, 6) NOT NULL DEFAULT 0.0;

CREATE INDEX IF NOT EXISTS idx_policy_outbox_run_status_created
    ON policy_outbox(run_id, status, created_at ASC);
