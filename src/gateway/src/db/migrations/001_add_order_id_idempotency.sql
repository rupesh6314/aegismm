-- Migration 001: Deterministic order_id idempotency guard on trades
ALTER TABLE trades
    ADD COLUMN IF NOT EXISTS order_id VARCHAR(128);

UPDATE trades
SET order_id = trade_id::text
WHERE order_id IS NULL;

ALTER TABLE trades
    ALTER COLUMN order_id SET NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_trades_order_id ON trades(order_id);
