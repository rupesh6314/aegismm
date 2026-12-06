import WebSocket from 'ws';
import { afterEach, describe, expect, it } from 'vitest';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal, TickEnvelope } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

describe('Scenario A: Flash Crash (10% Drop in 100ms)', () => {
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

  it('triggers MAX_DRAWDOWN_KILL_SWITCH, locks engine_runs in PostgreSQL, broadcasts kill event over WS, and rejects subsequent trades', async () => {
    db = await createTestDb();
    gw = new AegisGateway(db, {
      policyConfig: {
        initialCapital: 10000,
        maxDrawdownPct: 0.15,
        maxInventoryBySymbol: { 'GOVT-10Y': 200 },
      },
    });
    await gw.initializeRun();
    await gw.listen(0);

    const address = gw.server.address();
    if (!address || typeof address === 'string') {
      throw new Error('Failed to bind ephemeral gateway test port');
    }

    const wsMessages: Array<{ type: string; payload?: { halted?: boolean; haltReason?: string | null; dbLocked?: boolean } }> = [];
    const ws = new WebSocket(`ws://127.0.0.1:${address.port}/ws/mission-control`);
    await new Promise<void>((resolve, reject) => {
      ws.on('open', () => resolve());
      ws.on('error', (err) => reject(err));
    });
    ws.on('message', (raw) => {
      wsMessages.push(
        JSON.parse(raw.toString()) as {
          type: string;
          payload?: { halted?: boolean; haltReason?: string | null; dbLocked?: boolean };
        },
      );
    });

    const initialFill: FillProposal = {
      order_id: 'flash-crash-init-001',
      trade_id: '11111111-1111-4111-8111-111111111111',
      seq: 1,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 160,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      snipe_score: 0,
      ts_ms: 1000,
    };
    const commitRes = await gw.submitFillAtomic(initialFill);
    expect(commitRes.accepted).toBe(true);
    expect(commitRes.inventoryAfter).toBe(160);

    const crashTick: TickEnvelope = {
      type: 'TICK_BUNDLE',
      seq: 2,
      ts_ms: 1100,
      queue_lag_ms: 0,
      dropped_ticks_delta: 0,
      chaos: {
        latency_ms: 0,
        packet_loss_pct: 0,
        stale_quote_freeze: false,
        vol_multiplier: 4.0,
        predator_aggression: 1.0,
        blackout_active: false,
      },
      books: [
        {
          symbol: 'GOVT-10Y',
          fair_value: 90.0,
          mid_price: 90.0,
          bids: [{ price: 89.95, size: 10, is_mm_quote: true }],
          asks: [{ price: 90.05, size: 10, is_mm_quote: true }],
          imbalance: -0.5,
          timestamp_ms: 1100,
        },
      ],
      quotes: [],
      fill_proposals: [],
      mid_prices: { 'GOVT-10Y': 90.0 },
    };

    await gw.processTickEnvelope(crashTick);
    await new Promise((r) => setTimeout(r, 80));

    expect(gw.isHalted()).toBe(true);
    expect(gw.isDbLocked()).toBe(true);

    const runRows = await db.query<{ status: string; halted: boolean; halt_reason: string }>(
      'SELECT status, halted, halt_reason FROM engine_runs WHERE run_id = $1',
      [gw.getRunId()],
    );
    expect(runRows.rows[0]?.status).toBe('LOCKED');
    expect(runRows.rows[0]?.halted).toBe(true);
    expect(runRows.rows[0]?.halt_reason).toBe('MAX_DRAWDOWN_KILL_SWITCH');

    const killBroadcast = wsMessages.find(
      (m) => m.type === 'TICK_UPDATE' && m.payload?.halted === true && m.payload?.dbLocked === true,
    );
    expect(killBroadcast).toBeDefined();
    expect(killBroadcast?.payload?.haltReason).toBe('MAX_DRAWDOWN_KILL_SWITCH');

    const postCrashTrade: FillProposal = {
      order_id: 'flash-crash-post-002',
      trade_id: '22222222-2222-4222-8222-222222222222',
      seq: 3,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 90.0,
      quantity: 10,
      mid_price_at_fill: 90.0,
      fair_value_at_fill: 90.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 5,
      snipe_score: 0,
      ts_ms: 1200,
    };
    const postRes = await gw.submitFillAtomic(postCrashTrade);
    expect(postRes.accepted).toBe(false);
    expect(postRes.violations.map((v) => v.rule_code)).toContain('KILL_SWITCH_ACTIVE');

    ws.close();
  });
});
