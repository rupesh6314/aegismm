import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { solveYtmPctFromPrice } from '../../src/gateway/src/bond_math.js';
import { DEFAULT_INSTRUMENT_REGISTRY, loadGatewayConfig } from '../../src/gateway/src/config.js';
import { ensureSchema, type DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal, TickEnvelope } from '../../src/gateway/src/types.js';
import { SimulatedRedisStream } from '../helpers/sim_redis.js';
import { createTestDb } from '../helpers/test_infra.js';

describe('Phase 2.5: Replay Semantics, DLQ, Migration Idempotency, Yield Verification, and Config Hash', () => {
  let db: DbClient | null = null;
  let gw: AegisGateway | null = null;

  afterEach(async () => {
    if (gw) {
      await gw.close();
      gw = null;
      db = null;
    } else if (db) {
      await db.close();
      db = null;
    }
  });

  it('checks order_id idempotency BEFORE invariant evaluation for an accepted order at inventory cap', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: { maxInventoryBySymbol: { 'GOVT-10Y': 10 } },
    });
    await gw.initializeRun();

    const fill: FillProposal = {
      order_id: `cap-edge-${gw.getRunId()}`,
      trade_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      seq: 1,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 10,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      snipe_score: 0,
      ts_ms: 1000,
    };

    const first = await gw.submitFillAtomic(fill);
    expect(first.accepted).toBe(true);
    expect(first.deduplicated).toBe(false);
    expect(first.inventoryAfter).toBe(10);

    // Replay when inventory is already at cap (10/10): must NOT fail MAX_INVENTORY_PER_ASSET
    const replay = await gw.submitFillAtomic(fill);
    expect(replay.accepted).toBe(true);
    expect(replay.deduplicated).toBe(true);
    expect(replay.inventoryAfter).toBe(10);
    expect(replay.violations.length).toBe(0);

    const violRows = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM invariant_violations WHERE run_id = $1',
      [gw.getRunId()],
    );
    expect(Number(violRows.rows[0]?.cnt)).toBe(0);
  });

  it('persists rejected order verdicts so replay returns original rejection without a second violation and cannot flip to accepted', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db);
    await gw.initializeRun();

    // Activate blackout so order is rejected
    await gw.processTickEnvelope({
      type: 'TICK_BUNDLE',
      seq: 1,
      ts_ms: 1000,
      queue_lag_ms: 0,
      dropped_ticks_delta: 0,
      chaos: {
        latency_ms: 0,
        packet_loss_pct: 0,
        stale_quote_freeze: false,
        vol_multiplier: 1,
        predator_aggression: 1,
        blackout_active: true,
      },
      books: [],
      quotes: [],
      fill_proposals: [],
      mid_prices: { 'GOVT-10Y': 100.0 },
    });

    const rejectedOrder: FillProposal = {
      order_id: `rejected-order-${gw.getRunId()}`,
      trade_id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
      seq: 2,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 10,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      snipe_score: 0,
      ts_ms: 1100,
    };

    const r1 = await gw.submitFillAtomic(rejectedOrder);
    expect(r1.accepted).toBe(false);
    expect(r1.deduplicated).toBe(false);
    expect(r1.violations.map((v) => v.rule_code)).toContain('MARKET_BLACKOUT_WINDOW');

    // Lift blackout, then replay the exact same rejected order_id
    await gw.processTickEnvelope({
      type: 'TICK_BUNDLE',
      seq: 3,
      ts_ms: 1200,
      queue_lag_ms: 0,
      dropped_ticks_delta: 0,
      chaos: {
        latency_ms: 0,
        packet_loss_pct: 0,
        stale_quote_freeze: false,
        vol_multiplier: 1,
        predator_aggression: 1,
        blackout_active: false,
      },
      books: [],
      quotes: [],
      fill_proposals: [],
      mid_prices: { 'GOVT-10Y': 100.0 },
    });

    const r2 = await gw.submitFillAtomic(rejectedOrder);
    expect(r2.accepted).toBe(false);
    expect(r2.deduplicated).toBe(true);
    expect(r2.violations.map((v) => v.rule_code)).toContain('MARKET_BLACKOUT_WINDOW');

    const violRows = await db.query<{ cnt: string | number }>(
      'SELECT COUNT(*) AS cnt FROM invariant_violations WHERE run_id = $1',
      [gw.getRunId()],
    );
    expect(Number(violRows.rows[0]?.cnt)).toBe(1);
  });

  it('routes poison stream messages exceeding maxDeliveries into dead-letter stream and XACKs them', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, {
      streamMaxDeliveries: 2,
      streamDeadLetterKey: 'aegis:stream:ticks:dlq',
    });
    await gw.initializeRun();

    const redis = new SimulatedRedisStream();
    const poisonId = '1700000099999-0';
    const poisonPayload = '{"broken_json_poison":';
    redis.addEntry(poisonId, 'c1', poisonPayload);

    // Attempt 1 fails and leaves pending
    await expect(
      gw.processStreamMessages(redis, 'aegis:stream:ticks', 'gateway-ticks-group', [
        [poisonId, ['payload', poisonPayload]],
      ]),
    ).rejects.toThrow();
    expect(redis.dlqEntries.length).toBe(0);

    // Attempt 2 hits maxDeliveries=2 -> moved to DLQ and XACKed
    const acked = await gw.reclaimPendingEntries(
      redis,
      'aegis:stream:ticks',
      'gateway-ticks-group',
      'c2',
      100,
    );
    expect(acked).toBe(1);
    expect(redis.dlqEntries.length).toBe(1);
    expect(redis.dlqEntries[0]?.fields).toContain(poisonId);
    expect(redis.ackCalls).toEqual([poisonId]);
  });

  it('persists XAUTOCLAIM cursor pagination across sweeps before wrapping back to 0-0', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, { streamClaimMinIdleMs: 50 });
    await gw.initializeRun();

    const validEnv = JSON.stringify({
      type: 'TICK_BUNDLE',
      seq: 1,
      ts_ms: Date.now(),
      queue_lag_ms: 0,
      dropped_ticks_delta: 0,
      chaos: { latency_ms: 0, packet_loss_pct: 0, stale_quote_freeze: false, vol_multiplier: 1, predator_aggression: 1, blackout_active: false },
      books: [],
      quotes: [],
      fill_proposals: [],
      mid_prices: { 'GOVT-10Y': 100.0 },
    });
    const pagedStartIds: string[] = [];
    const ackedIds = new Set<string>();
    const pagedClient = {
      xautoclaim: async (
        _k: string,
        _g: string,
        _c: string,
        _m: number,
        startId: string,
      ): Promise<[string, Array<[string, string[]]>]> => {
        pagedStartIds.push(startId);
        if (startId === '0-0' && !ackedIds.has('1700000000001-0')) {
          return ['1700000000020-0', [['1700000000001-0', ['payload', validEnv]]]];
        }
        if (startId === '1700000000020-0' && !ackedIds.has('1700000000021-0')) {
          return ['0-0', [['1700000000021-0', ['payload', validEnv]]]];
        }
        return ['0-0', []];
      },
      xack: async (_k: string, _g: string, ...ids: string[]) => {
        for (const id of ids) ackedIds.add(id);
        return ids.length;
      },
      xadd: async () => '0-1',
      xpending: async () => [],
    };

    const ack1 = await gw.reclaimPendingEntries(pagedClient, 'aegis:stream:ticks', 'g1', 'c1', 50, 1);
    const ack2 = await gw.reclaimPendingEntries(pagedClient, 'aegis:stream:ticks', 'g1', 'c1', 50, 1);
    const ack3 = await gw.reclaimPendingEntries(pagedClient, 'aegis:stream:ticks', 'g1', 'c1', 50, 1);
    expect(ack1).toBe(1);
    expect(ack2).toBe(1);
    expect(ack3).toBe(0);
    expect(pagedStartIds).toEqual(['0-0', '1700000000020-0', '0-0']);
  });

  it('runs schema_migrations exactly once even when ensureSchema() is called twice', async () => {
    db = await createTestDb();
    await ensureSchema(db);
    await ensureSchema(db);

    const migRows = await db.query<{ filename: string }>(
      'SELECT filename FROM schema_migrations ORDER BY filename ASC',
    );
    expect(migRows.rows.length).toBe(5);
    expect(migRows.rows.map((r) => r.filename)).toEqual([
      '001_add_order_id_idempotency.sql',
      '002_order_verdicts_and_migrations.sql',
      '003_instrument_registry_terms.sql',
      '004_policy_outbox.sql',
      '005_perf_indexes_and_run_aggregates.sql',
    ]);
  });

  it('ignores falsified producer-supplied yields and computes authoritative yields in Gateway', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: {
        fatFingerMode: 'yield_bps',
        maxYieldBandBps: 50,
      },
    });
    await gw.initializeRun();

    // Verify Gateway Newton-Raphson solver matches par yield (~7.18%)
    const parYtm = solveYtmPctFromPrice(100.0, DEFAULT_INSTRUMENT_REGISTRY['GOVT-10Y']!);
    expect(Math.abs(parYtm - 7.18)).toBeLessThan(0.01);

    // Price dropped 8% (100 -> 92 => ~115 bps yield jump > 50 bps), but producer lies with identical yields
    const spoofedFill: FillProposal = {
      order_id: 'spoofed-yield-001',
      trade_id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
      seq: 5,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 92.0,
      quantity: 5,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      fill_ytm_pct: 7.18, // falsified!
      mid_ytm_pct: 7.18, // falsified!
      counterparty_type: 'PREDATOR',
      quote_age_ms: 10,
      snipe_score: 0.9,
      ts_ms: 2000,
    };

    const res = await gw.submitFillAtomic(spoofedFill);
    expect(res.accepted).toBe(false);
    expect(res.violations.map((v) => v.rule_code)).toContain('FAT_FINGER_PRICE_BAND');

    // Also verify default price_pct mode cannot be bypassed by falsified yields
    gw.validator.updateConfig({ fatFingerMode: 'price_pct', maxPriceBandPct: 0.05 });
    const resPriceMode = await gw.submitFillAtomic({
      ...spoofedFill,
      order_id: 'spoofed-yield-price-mode-002',
      trade_id: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd',
    });
    expect(resPriceMode.accepted).toBe(false);
    expect(resPriceMode.violations.map((v) => v.rule_code)).toContain('FAT_FINGER_PRICE_BAND');
  });

  it('matches Python and Node shared config hashes identically and fails closed on config hash mismatch', async () => {
    const nodeCfg = loadGatewayConfig({});
    const pythonCandidates = [
      path.resolve(process.cwd(), '../quant-engine/.venv/Scripts/python.exe'),
      path.resolve(process.cwd(), 'src/quant-engine/.venv/Scripts/python.exe'),
      'python',
    ];
    const pyExe = pythonCandidates.find((p) => p === 'python' || fs.existsSync(p)) ?? 'python';
    const quantCwd = path.resolve(process.cwd(), '../quant-engine');
    const pyHash = execFileSync(
      pyExe,
      ['-c', 'from app.config import load_quant_config; print(load_quant_config().config_hash)'],
      { cwd: fs.existsSync(quantCwd) ? quantCwd : process.cwd(), encoding: 'utf-8' },
    ).trim();

    expect(pyHash).toBe(nodeCfg.configHash);

    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: nodeCfg.policy,
      configHash: nodeCfg.configHash,
    });
    await gw.initializeRun();

    const mismatchedTick: TickEnvelope = {
      type: 'TICK_BUNDLE',
      config_hash: 'deadbeef00000000000000000000000000000000000000000000000000000000',
      seq: 1,
      ts_ms: 1000,
      queue_lag_ms: 0,
      dropped_ticks_delta: 0,
      chaos: {
        latency_ms: 0,
        packet_loss_pct: 0,
        stale_quote_freeze: false,
        vol_multiplier: 1,
        predator_aggression: 1,
        blackout_active: false,
      },
      books: [],
      quotes: [],
      fill_proposals: [
        {
          order_id: 'mismatch-order-001',
          trade_id: 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee',
          seq: 1,
          symbol: 'GOVT-10Y',
          side: 'BUY',
          fill_price: 100.0,
          quantity: 10,
          mid_price_at_fill: 100.0,
          fair_value_at_fill: 100.0,
          counterparty_type: 'NOISE_FLOW',
          quote_age_ms: 5,
          snipe_score: 0,
          ts_ms: 1000,
        },
      ],
      mid_prices: { 'GOVT-10Y': 100.0 },
    };

    const tickOut = await gw.processTickEnvelope(mismatchedTick);
    expect(tickOut.acceptedIds).toEqual([]);
    expect(tickOut.rejectedIds).toEqual(['eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee']);
    expect(tickOut.violations.map((v) => v.rule_code)).toContain('CONFIG_HASH_MISMATCH');
  });
});
