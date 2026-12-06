import { v4 as uuidv4 } from 'uuid';
import { afterEach, describe, expect, it } from 'vitest';
import type { DbClient } from '../../src/gateway/src/db/client.js';
import { AegisGateway } from '../../src/gateway/src/gateway.js';
import type { FillProposal } from '../../src/gateway/src/types.js';
import { createTestDb } from '../helpers/test_infra.js';

describe('Phase 3: Single Clock Skew Guard & Authoritative Quote Age', () => {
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

  it('passes fills within +/- maxClockSkewMs tolerance and rejects +/- skew beyond tolerance with CLOCK_SKEW_EXCEEDED before STALE_QUOTE_TTL', async () => {
    db = await createTestDb();
    let simulatedGatewayNowMs = 1_700_000_000_000;
    gw = new AegisGateway(db, {
      policyConfig: {
        maxClockSkewMs: 250,
        maxQuoteAgeMs: 500,
      },
      nowMsFn: () => simulatedGatewayNowMs,
    });
    await gw.initializeRun();

    const makeFill = (
      quoteIssuedTsMs: number,
      quoteAgeMs: number,
      seq: number,
    ): FillProposal => ({
      order_id: `skew-${seq}-${uuidv4()}`,
      trade_id: uuidv4(),
      seq,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 5,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: quoteAgeMs,
      quote_issued_ts_ms: quoteIssuedTsMs,
      snipe_score: 0,
      ts_ms: simulatedGatewayNowMs,
    });

    // 1. +150ms skew within +/- 250ms tolerance (gateway is 150ms ahead of producer wall clock) -> PASS
    const posSkewWithin = await gw.submitFillAtomic(
      makeFill(simulatedGatewayNowMs - 100 - 150, 100, 1),
    );
    expect(posSkewWithin.accepted).toBe(true);
    expect(posSkewWithin.violations.length).toBe(0);

    // 2. -150ms skew within +/- 250ms tolerance (producer clock is 150ms ahead of gateway) -> PASS
    const negSkewWithin = await gw.submitFillAtomic(
      makeFill(simulatedGatewayNowMs - 100 + 150, 100, 2),
    );
    expect(negSkewWithin.accepted).toBe(true);
    expect(negSkewWithin.violations.length).toBe(0);

    // 3. Stale quote (> 500ms TTL) WITH negative skew (-150ms, within tolerance) -> MUST REJECT with STALE_QUOTE_TTL
    //    Case A: quote_age_ms=600, producer ahead by 150ms (gateway - issued = 450, observedSkew = -150ms)
    const staleWithNegSkewA = await gw.submitFillAtomic(
      makeFill(simulatedGatewayNowMs - 600 + 150, 600, 3),
    );
    expect(staleWithNegSkewA.accepted).toBe(false);
    expect(staleWithNegSkewA.violations.map((v) => v.rule_code)).toEqual(['STALE_QUOTE_TTL']);

    //    Case B: producer reports 450ms quote_age_ms, gateway - issued = 600ms (observedSkew = +150ms)
    const staleWithNegSkewB = await gw.submitFillAtomic(
      makeFill(simulatedGatewayNowMs - 600, 450, 4),
    );
    expect(staleWithNegSkewB.accepted).toBe(false);
    expect(staleWithNegSkewB.violations.map((v) => v.rule_code)).toEqual(['STALE_QUOTE_TTL']);

    // 4. +400ms skew beyond +/- 250ms tolerance (gateway - issued = 650ms, quote_age_ms = 250ms):
    //    CLOCK_SKEW_EXCEEDED MUST evaluate and record BEFORE STALE_QUOTE_TTL
    const posSkewExceeded = await gw.submitFillAtomic(
      makeFill(simulatedGatewayNowMs - 250 - 400, 250, 5),
    );
    expect(posSkewExceeded.accepted).toBe(false);
    expect(posSkewExceeded.violations[0]?.rule_code).toBe('CLOCK_SKEW_EXCEEDED');

    // 5. -400ms skew beyond +/- 250ms tolerance (producer clock 400ms in future relative to gateway) -> REJECT CLOCK_SKEW_EXCEEDED
    const negSkewExceeded = await gw.submitFillAtomic(
      makeFill(simulatedGatewayNowMs - 50 + 400, 50, 6),
    );
    expect(negSkewExceeded.accepted).toBe(false);
    expect(negSkewExceeded.violations[0]?.rule_code).toBe('CLOCK_SKEW_EXCEEDED');

    const violRows = await db.query<{ rule_code: string }>(
      'SELECT rule_code FROM invariant_violations WHERE run_id = $1 ORDER BY created_at ASC',
      [gw.getRunId()],
    );
    expect(violRows.rows.map((r) => r.rule_code)).toContain('CLOCK_SKEW_EXCEEDED');
    expect(violRows.rows.map((r) => r.rule_code)).toContain('STALE_QUOTE_TTL');
  });

  it('separates genuine ingress clock skew from internal PostgreSQL/queue lock wait latency', async () => {
    db = await createTestDb();
    let clockMs = 1_700_000_000_000;
    let calls = 0;
    gw = new AegisGateway(db, {
      policyConfig: {
        maxClockSkewMs: 250,
        maxQuoteAgeMs: 500,
      },
      nowMsFn: () => {
        calls += 1;
        // First read (ingress) returns clockMs; subsequent reads inside lock/eval simulate 650ms DB queue wait
        return calls === 1 ? clockMs : clockMs + 650;
      },
    });
    await gw.initializeRun();

    const freshIngressFill: FillProposal = {
      order_id: `queue-sep-${uuidv4()}`,
      trade_id: uuidv4(),
      seq: 10,
      symbol: 'GOVT-10Y',
      side: 'BUY',
      fill_price: 100.0,
      quantity: 5,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 10,
      quote_issued_ts_ms: clockMs - 10,
      snipe_score: 0,
      ts_ms: clockMs,
    };

    const acceptedUnderQueueWait = await gw.submitFillAtomic(freshIngressFill);
    expect(acceptedUnderQueueWait.accepted).toBe(true);
    expect(acceptedUnderQueueWait.violations.length).toBe(0);
    expect(acceptedUnderQueueWait.internalQueueDelayMs).toBeGreaterThanOrEqual(650);

    // Reset simulated lock clock to verify genuine +400ms ingress skew STILL rejects alongside queue wait details
    calls = 0;
    clockMs += 2_000;
    const skewedFill: FillProposal = {
      ...freshIngressFill,
      order_id: `skew-sep-${uuidv4()}`,
      trade_id: uuidv4(),
      seq: 11,
      quote_age_ms: 10,
      quote_issued_ts_ms: clockMs - 10 - 400,
      ts_ms: clockMs,
    };
    const rejectedSkew = await gw.submitFillAtomic(skewedFill);
    expect(rejectedSkew.accepted).toBe(false);
    expect(rejectedSkew.violations[0]?.rule_code).toBe('CLOCK_SKEW_EXCEEDED');
    expect(rejectedSkew.violations[0]?.details.observed_skew_ms).toBe(400);
    expect(Number(rejectedSkew.violations[0]?.details.internal_queue_delay_ms ?? 0)).toBeGreaterThanOrEqual(650);
  });
});
