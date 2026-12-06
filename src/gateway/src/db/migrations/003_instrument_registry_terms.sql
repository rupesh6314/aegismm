-- Migration 003: Add frequency, day_count, face_value and seed full 6-tenor bond registry
ALTER TABLE instruments
    ADD COLUMN IF NOT EXISTS frequency INTEGER NOT NULL DEFAULT 2,
    ADD COLUMN IF NOT EXISTS day_count VARCHAR(16) NOT NULL DEFAULT 'ACT/ACT',
    ADD COLUMN IF NOT EXISTS face_value NUMERIC(18, 6) NOT NULL DEFAULT 100.000000;

INSERT INTO instruments (symbol, name, sector, coupon_bps, maturity_years, frequency, day_count, face_value, tick_size, lot_size, max_inventory, ref_price)
VALUES
    ('GOVT-2Y', '2Y Sovereign Treasury Note', 'SOVEREIGN', 680, 2.00, 2, 'ACT/ACT', 100.000000, 0.005000, 10, 250, 100.000000),
    ('NBFC-AA-3Y', '3Y AA NBFC Structured NCD', 'NBFC_CREDIT', 915, 3.00, 2, 'ACT/365', 100.000000, 0.010000, 5, 100, 99.600000),
    ('CORP-AAA-5Y', '5Y AAA Corporate Senior Bond', 'CORPORATE_AAA', 785, 5.00, 2, '30/360', 100.000000, 0.005000, 10, 150, 101.250000),
    ('PSU-AAA-7Y', '7Y PSU Infrastructure Bond', 'PSU_INFRA', 760, 7.00, 2, 'ACT/ACT', 100.000000, 0.005000, 10, 150, 100.500000),
    ('GOVT-10Y', '10Y Sovereign Benchmark Bond', 'SOVEREIGN', 718, 10.00, 2, 'ACT/ACT', 100.000000, 0.005000, 10, 200, 100.000000),
    ('INFRA-15Y', '15Y Long-Dated Green Infra Bond', 'INFRA_LONG', 745, 15.00, 2, 'ACT/ACT', 100.000000, 0.005000, 5, 120, 100.000000)
ON CONFLICT (symbol) DO UPDATE SET
    frequency = EXCLUDED.frequency,
    day_count = EXCLUDED.day_count,
    face_value = EXCLUDED.face_value;
