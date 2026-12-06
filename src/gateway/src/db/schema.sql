-- Yubi Problem #3: ACID PostgreSQL Schema with Row-Level Locking Support

CREATE TABLE IF NOT EXISTS schema_migrations (
    filename VARCHAR(255) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS instruments (
    symbol VARCHAR(32) PRIMARY KEY,
    name VARCHAR(128) NOT NULL,
    sector VARCHAR(64) NOT NULL,
    coupon_bps INTEGER NOT NULL,
    maturity_years NUMERIC(5, 2) NOT NULL,
    frequency INTEGER NOT NULL DEFAULT 2,
    day_count VARCHAR(16) NOT NULL DEFAULT 'ACT/ACT',
    face_value NUMERIC(18, 6) NOT NULL DEFAULT 100.000000,
    tick_size NUMERIC(12, 6) NOT NULL,
    lot_size INTEGER NOT NULL,
    max_inventory INTEGER NOT NULL,
    ref_price NUMERIC(18, 6) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS engine_runs (
    run_id UUID PRIMARY KEY,
    status VARCHAR(24) NOT NULL CHECK (status IN ('RUNNING', 'LOCKED', 'STOPPED')),
    halted BOOLEAN NOT NULL DEFAULT FALSE,
    halt_reason TEXT,
    locked_at TIMESTAMPTZ,
    gamma_risk_aversion NUMERIC(10, 6) NOT NULL,
    kappa_order_intensity NUMERIC(10, 4) NOT NULL,
    initial_capital NUMERIC(18, 4) NOT NULL DEFAULT 10000.0,
    peak_equity NUMERIC(18, 4) NOT NULL DEFAULT 10000.0,
    current_equity NUMERIC(18, 4) NOT NULL DEFAULT 10000.0,
    gross_notional NUMERIC(18, 4) NOT NULL DEFAULT 0.0,
    max_notional_exposure NUMERIC(18, 2) NOT NULL,
    max_drawdown_pct NUMERIC(8, 4) NOT NULL,
    max_toxic_fill_rate NUMERIC(8, 4) NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS positions (
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    symbol VARCHAR(32) NOT NULL REFERENCES instruments(symbol),
    inventory INTEGER NOT NULL DEFAULT 0,
    avg_cost NUMERIC(18, 6) NOT NULL DEFAULT 0,
    realized_pnl NUMERIC(18, 6) NOT NULL DEFAULT 0,
    mtm_pnl NUMERIC(18, 6) NOT NULL DEFAULT 0,
    last_mid NUMERIC(18, 6) NOT NULL DEFAULT 100,
    allocated_notional NUMERIC(18, 4) NOT NULL DEFAULT 0,
    allocated_loss_budget NUMERIC(18, 4) NOT NULL DEFAULT 0,
    peak_sym_pnl NUMERIC(18, 6) NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, symbol)
);

CREATE TABLE IF NOT EXISTS quotes (
    quote_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    seq BIGINT NOT NULL,
    symbol VARCHAR(32) NOT NULL REFERENCES instruments(symbol),
    bid_price NUMERIC(18, 6) NOT NULL,
    ask_price NUMERIC(18, 6) NOT NULL,
    bid_size INTEGER NOT NULL,
    ask_size INTEGER NOT NULL,
    reservation_price NUMERIC(18, 6) NOT NULL,
    fair_value NUMERIC(18, 6) NOT NULL,
    spread_bps NUMERIC(12, 4) NOT NULL,
    inventory INTEGER NOT NULL,
    volatility_annual NUMERIC(12, 6) NOT NULL,
    quote_age_ms NUMERIC(12, 3) NOT NULL DEFAULT 0,
    status VARCHAR(24) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_quotes_symbol_created ON quotes(symbol, created_at DESC);

CREATE TABLE IF NOT EXISTS trades (
    trade_id UUID PRIMARY KEY,
    order_id VARCHAR(128) NOT NULL UNIQUE,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    quote_id UUID,
    seq BIGINT NOT NULL,
    symbol VARCHAR(32) NOT NULL REFERENCES instruments(symbol),
    side VARCHAR(8) NOT NULL CHECK (side IN ('BUY', 'SELL')),
    fill_price NUMERIC(18, 6) NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    notional NUMERIC(18, 4) NOT NULL,
    mid_price_at_fill NUMERIC(18, 6) NOT NULL,
    counterparty_type VARCHAR(24) NOT NULL CHECK (counterparty_type IN ('PREDATOR', 'NOISE_FLOW')),
    quote_age_ms NUMERIC(12, 3) NOT NULL,
    inventory_after INTEGER NOT NULL,
    realized_pnl NUMERIC(18, 6) NOT NULL DEFAULT 0,
    fill_time TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_trades_run_symbol_time ON trades(run_id, symbol, fill_time DESC);

CREATE TABLE IF NOT EXISTS order_verdicts (
    order_id VARCHAR(128) PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    accepted BOOLEAN NOT NULL,
    trade_id UUID NOT NULL,
    inventory_after INTEGER NOT NULL,
    violations_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS regret_observations (
    trade_id UUID PRIMARY KEY REFERENCES trades(trade_id) ON DELETE CASCADE,
    symbol VARCHAR(32) NOT NULL REFERENCES instruments(symbol),
    side VARCHAR(8) NOT NULL CHECK (side IN ('BUY', 'SELL')),
    fill_price NUMERIC(18, 6) NOT NULL,
    quantity INTEGER NOT NULL,
    mid_100ms NUMERIC(18, 6),
    mid_500ms NUMERIC(18, 6),
    mid_1000ms NUMERIC(18, 6),
    markout_100ms_bps NUMERIC(12, 4),
    markout_500ms_bps NUMERIC(12, 4),
    markout_1000ms_bps NUMERIC(12, 4),
    regret_pnl_500ms NUMERIC(18, 6),
    is_toxic_fill BOOLEAN NOT NULL DEFAULT FALSE,
    status VARCHAR(16) NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'PARTIAL', 'SETTLED')),
    fill_time TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_regret_symbol_time ON regret_observations(symbol, fill_time DESC);

CREATE TABLE IF NOT EXISTS invariant_violations (
    violation_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    rule_code VARCHAR(48) NOT NULL,
    severity VARCHAR(16) NOT NULL CHECK (severity IN ('WARN', 'BREACH', 'CRITICAL')),
    symbol VARCHAR(32) NOT NULL,
    proposed_side VARCHAR(8),
    proposed_qty INTEGER,
    proposed_price NUMERIC(18, 6),
    metric_value NUMERIC(18, 6) NOT NULL,
    threshold_value NUMERIC(18, 6) NOT NULL,
    action_taken VARCHAR(32) NOT NULL CHECK (action_taken IN ('REJECT_TRADE', 'REJECT_QUOTE', 'THROTTLE', 'KILL_SWITCH')),
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_violations_run_created ON invariant_violations(run_id, created_at DESC);

CREATE TABLE IF NOT EXISTS chaos_events (
    event_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    packet_loss_pct NUMERIC(6, 2) NOT NULL DEFAULT 0,
    stale_quote_freeze BOOLEAN NOT NULL DEFAULT FALSE,
    vol_multiplier NUMERIC(6, 2) NOT NULL DEFAULT 1.0,
    predator_aggression NUMERIC(6, 2) NOT NULL DEFAULT 1.0,
    blackout_active BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS telemetry_snapshots (
    snapshot_id UUID PRIMARY KEY,
    run_id UUID NOT NULL REFERENCES engine_runs(run_id) ON DELETE CASCADE,
    total_realized_pnl NUMERIC(18, 6) NOT NULL,
    total_mtm_pnl NUMERIC(18, 6) NOT NULL,
    cumulative_regret NUMERIC(18, 6) NOT NULL,
    gross_notional NUMERIC(18, 4) NOT NULL,
    toxic_fill_rate NUMERIC(8, 4) NOT NULL,
    avg_markout_500ms_bps NUMERIC(12, 4) NOT NULL,
    queue_lag_ms NUMERIC(12, 3) NOT NULL,
    dropped_ticks INTEGER NOT NULL DEFAULT 0,
    engine_halted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO instruments (symbol, name, sector, coupon_bps, maturity_years, frequency, day_count, face_value, tick_size, lot_size, max_inventory, ref_price)
VALUES
    ('GOVT-2Y', '2Y Sovereign Treasury Note', 'SOVEREIGN', 680, 2.00, 2, 'ACT/ACT', 100.000000, 0.005000, 10, 250, 100.000000),
    ('NBFC-AA-3Y', '3Y AA NBFC Structured NCD', 'NBFC_CREDIT', 915, 3.00, 2, 'ACT/365', 100.000000, 0.010000, 5, 100, 99.600000),
    ('CORP-AAA-5Y', '5Y AAA Corporate Senior Bond', 'CORPORATE_AAA', 785, 5.00, 2, '30/360', 100.000000, 0.005000, 10, 150, 101.250000),
    ('PSU-AAA-7Y', '7Y PSU Infrastructure Bond', 'PSU_INFRA', 760, 7.00, 2, 'ACT/ACT', 100.000000, 0.005000, 10, 150, 100.500000),
    ('GOVT-10Y', '10Y Sovereign Benchmark Bond', 'SOVEREIGN', 718, 10.00, 2, 'ACT/ACT', 100.000000, 0.005000, 10, 200, 100.000000),
    ('INFRA-15Y', '15Y Long-Dated Green Infra Bond', 'INFRA_LONG', 745, 15.00, 2, 'ACT/ACT', 100.000000, 0.005000, 5, 120, 100.000000)
ON CONFLICT (symbol) DO NOTHING;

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
CREATE INDEX IF NOT EXISTS idx_policy_outbox_run_status_created ON policy_outbox(run_id, status, created_at ASC);
