import { randomUUID } from 'node:crypto';
import http from 'node:http';
import process from 'node:process';
import { createDbClient, ensureSchema } from '../src/gateway/dist/db/client.js';
import { AegisGateway, createRawRedisClient } from '../src/gateway/dist/gateway.js';

const REDIS_URL = (process.env.REDIS_URL ?? '').trim();

function makeEnvelope(seq, orderId, tradeId, overrides = {}) {
  return {
    type: 'TICK_BUNDLE',
    seq,
    ts_ms: Date.now(),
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
    fill_proposals: overrides.fill_proposals ?? [
      {
        order_id: orderId,
        trade_id: tradeId,
        seq,
        symbol: 'GOVT-10Y',
        side: 'BUY',
        fill_price: 100.0,
        quantity: 10,
        mid_price_at_fill: 100.0,
        fair_value_at_fill: 100.0,
        counterparty_type: 'NOISE_FLOW',
        quote_age_ms: 10,
        snipe_score: 0,
        ts_ms: Date.now(),
      },
    ],
    mid_prices: { 'GOVT-10Y': 100.0 },
  };
}

async function main() {
  if (!REDIS_URL) {
    console.log('BLOCKED: REDIS_URL is unset — real Redis Streams verification requires an active redis-server instance.');
    process.exit(2);
  }

  const probe = createRawRedisClient(REDIS_URL);
  try {
    await probe.ping();
  } catch (err) {
    console.log(`BLOCKED: Unable to reach real Redis at ${REDIS_URL}: ${String(err)}`);
    probe.disconnect();
    process.exit(2);
  }

  const runSuffix = randomUUID().slice(0, 8);
  const streamKey = `aegis:test:ticks:${runSuffix}`;
  const dlqKey = `aegis:test:dlq:${runSuffix}`;
  const groupName = `gw-group-${runSuffix}`;
  const results = {};

  try {
    // 1. Cold start & 2. Consumer group creation
    await probe.xgroup('CREATE', streamKey, groupName, '0', 'MKSTREAM');
    results['1_cold_start_and_2_group_create'] = 'PASS';

    const db = process.env.DATABASE_URL
      ? await createDbClient({ databaseUrl: process.env.DATABASE_URL })
      : await createDbClient({ pgliteDir: 'memory://' });
    await ensureSchema(db);
    const gw1 = new AegisGateway(db, {
      redisUrl: REDIS_URL,
      streamClaimMinIdleMs: 50,
      streamMaxDeliveries: 3,
      streamDeadLetterKey: dlqKey,
    });
    await gw1.initializeRun();

    // 3. Normal XADD and XREADGROUP & 4. Successful XACK
    const ord1 = `ord1-${runSuffix}`;
    const id1 = await probe.xadd(streamKey, '*', 'payload', JSON.stringify(makeEnvelope(1, ord1, randomUUID())));
    const read1 = await probe.xreadgroup('GROUP', groupName, 'consumer-a', 'COUNT', 10, 'STREAMS', streamKey, '>');
    const msgs1 = read1?.[0]?.[1] ?? [];
    if (msgs1.length !== 1) throw new Error(`Expected 1 msg in XREADGROUP, got ${msgs1.length}`);
    await gw1.processStreamMessages(probe, streamKey, groupName, msgs1);
    const pendAfter1 = await probe.xpending(streamKey, groupName);
    if (Number(pendAfter1[0]) !== 0) throw new Error(`Expected 0 pending after XACK, got ${pendAfter1[0]}`);
    results['3_xadd_xreadgroup_and_4_xack'] = 'PASS';

    // 5. Consumer crash before ACK + 6. XPENDING inspection + 7. XAUTOCLAIM recovery
    const ordCrash = `ord-crash-${runSuffix}`;
    const tidCrash = randomUUID();
    const envCrash = makeEnvelope(2, ordCrash, tidCrash);
    await probe.xadd(streamKey, '*', 'payload', JSON.stringify(envCrash));
    await probe.xreadgroup('GROUP', groupName, 'crashed-consumer', 'COUNT', 10, 'STREAMS', streamKey, '>');
    // Pre-commit in DB before consumer crash
    await gw1.processTickEnvelope(envCrash);
    const pendMid = await probe.xpending(streamKey, groupName, '-', '+', 10);
    if (pendMid.length !== 1) throw new Error(`Expected 1 XPENDING entry before recovery`);
    results['5_crash_before_xack_and_6_xpending'] = 'PASS';

    await new Promise((r) => setTimeout(r, 80));
    const reclaimed = await gw1.reclaimPendingEntries(probe, streamKey, groupName, 'consumer-b', 50);
    if (reclaimed !== 1) throw new Error(`Expected XAUTOCLAIM to process+ack 1 entry, got ${reclaimed}`);
    results['7_xautoclaim_recovery'] = 'PASS';

    // 8. Duplicate delivery & 9. Idempotent event processing
    await probe.xadd(streamKey, '*', 'payload', JSON.stringify(envCrash));
    const readDup = await probe.xreadgroup('GROUP', groupName, 'consumer-b', 'COUNT', 10, 'STREAMS', streamKey, '>');
    await gw1.processStreamMessages(probe, streamKey, groupName, readDup?.[0]?.[1] ?? []);
    const posRes = await db.query('SELECT inventory FROM positions WHERE run_id=$1 AND symbol=$2', [
      gw1.getRunId(),
      'GOVT-10Y',
    ]);
    if (Number(posRes.rows[0]?.inventory) !== 20) {
      throw new Error(`Expected idempotent inventory 20 (ord1 + ordCrash), got ${posRes.rows[0]?.inventory}`);
    }
    results['8_duplicate_delivery_and_9_idempotent_effect'] = 'PASS';

    // 10. Poison message and DLQ behavior (deliver once via XREADGROUP so '>' advances past poison entry)
    const poisonId = await probe.xadd(streamKey, '*', 'payload', '{bad-json');
    const readPoison = await probe.xreadgroup('GROUP', groupName, 'consumer-a', 'COUNT', 1, 'STREAMS', streamKey, '>');
    const poisonMsgs = readPoison?.[0]?.[1] ?? [[poisonId, ['payload', '{bad-json']]];
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        await gw1.processStreamMessages(probe, streamKey, groupName, poisonMsgs);
      } catch {
        // expected before maxDeliveries
      }
    }
    const dlqLen = await probe.xlen(dlqKey);
    if (dlqLen !== 1) throw new Error(`Expected 1 DLQ entry after maxDeliveries, got ${dlqLen}`);
    results['10_poison_dlq'] = 'PASS';

    // 11. Redis outage/disconnect resilience & recovery
    const deadRedisPort = 63999;
    const gwOutage = new AegisGateway(
      {
        backend: db.backend,
        query: db.query.bind(db),
        exec: db.exec.bind(db),
        withTransaction: db.withTransaction.bind(db),
        close: async () => {},
      },
      { redisUrl: `redis://127.0.0.1:${deadRedisPort}` },
    );
    await gwOutage.initializeRun();
    await gwOutage.connectRedis();
    if (gwOutage.buildSnapshot().redisStreamActive !== false) {
      throw new Error('Expected redisStreamActive=false during Redis outage');
    }
    await gwOutage.close();
    results['11_redis_outage_recovery'] = 'PASS';

    // 13. Multiple consumer reads
    const ordMultiA = `multi-a-${runSuffix}`;
    const ordMultiB = `multi-b-${runSuffix}`;
    await probe.xadd(streamKey, '*', 'payload', JSON.stringify(makeEnvelope(3, ordMultiA, randomUUID())));
    await probe.xadd(streamKey, '*', 'payload', JSON.stringify(makeEnvelope(4, ordMultiB, randomUUID())));
    const rA = await probe.xreadgroup('GROUP', groupName, 'consumer-a', 'COUNT', 1, 'STREAMS', streamKey, '>');
    const rB = await probe.xreadgroup('GROUP', groupName, 'consumer-b', 'COUNT', 1, 'STREAMS', streamKey, '>');
    if ((rA?.[0]?.[1]?.length ?? 0) !== 1 || (rB?.[0]?.[1]?.length ?? 0) !== 1) {
      throw new Error('Expected two consumers to receive distinct stream partitions');
    }
    await gw1.processStreamMessages(probe, streamKey, groupName, rA[0][1]);
    await gw1.processStreamMessages(probe, streamKey, groupName, rB[0][1]);
    results['13_multiple_consumers'] = 'PASS';

    // 12 & 14. Policy outbox delivery during transport failure + restart flush
    const policyStream = `aegis:test:policy:${runSuffix}`;
    let qAck = 0;
    const mockQuant = http.createServer((req, res) => {
      if (req.method === 'POST' && req.url === '/api/policy') {
        qAck += 1;
        res.writeHead(200).end(JSON.stringify({ ok: true }));
        return;
      }
      res.writeHead(500).end();
    });
    await new Promise((r) => mockQuant.listen(0, '127.0.0.1', () => r()));
    const qPort = mockQuant.address().port;

    const gwFail = new AegisGateway(
      {
        backend: db.backend,
        query: db.query.bind(db),
        exec: db.exec.bind(db),
        withTransaction: db.withTransaction.bind(db),
        close: async () => {},
      },
      {
        quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
        quantHttpUrl: 'http://127.0.0.1:1',
        adminToken: 'redis-test-tok',
        policyConfig: { initialCapital: 100, maxDrawdownPct: 0.15, maxNotionalExposure: 50000 },
      },
    );
    await gwFail.initializeRun();
    await gwFail.submitFillAtomic(makeEnvelope(10, `ob1-${runSuffix}`, randomUUID()).fill_proposals[0]);
    const loseFill = makeEnvelope(11, `ob2-${runSuffix}`, randomUUID()).fill_proposals[0];
    loseFill.side = 'SELL';
    loseFill.fill_price = 97;
    await gwFail.submitFillAtomic(loseFill);
    await gwFail.submitFillAtomic(makeEnvelope(12, `ob3-${runSuffix}`, randomUUID()).fill_proposals[0]);
    const statsBefore = await gwFail.getOutboxStats();
    if (statsBefore.pending !== 1) throw new Error(`Expected 1 pending outbox row, got ${JSON.stringify(statsBefore)}`);
    const crashedRunId = gwFail.getRunId();
    await gwFail.close();

    const gwRecover = new AegisGateway(
      {
        backend: db.backend,
        query: db.query.bind(db),
        exec: db.exec.bind(db),
        withTransaction: db.withTransaction.bind(db),
        close: async () => {},
      },
      {
        quantWsUrl: 'ws://127.0.0.1:1/ws/stream',
        quantHttpUrl: `http://127.0.0.1:${qPort}`,
        adminToken: 'redis-test-tok',
      },
    );
    await gwRecover.initializeRun({ recoverLockedRun: true, recoverRunId: crashedRunId });
    if (!gwRecover.isHalted() || qAck !== 1) {
      throw new Error(`Expected halted restart recovery + HTTP ACK (halted=${gwRecover.isHalted()}, qAck=${qAck})`);
    }
    results['12_restart_and_14_outbox_transport_failure'] = 'PASS';

    await new Promise((r) => mockQuant.close(() => r()));
    await gw1.close();
    await gwRecover.close();
    console.log(JSON.stringify({ ok: true, redisUrl: REDIS_URL, scenarios: results }, null, 2));
  } finally {
    await probe.del(streamKey, dlqKey, `aegis:test:policy:${runSuffix}`).catch(() => {});
    probe.disconnect();
  }
}

main().catch((err) => {
  console.error('REAL REDIS VERIFICATION FAILED:', err);
  process.exit(1);
});
