import { randomUUID } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { createDbClient, ensureSchema } from '../src/gateway/dist/db/client.js';
import { AegisGateway, createRawRedisClient } from '../src/gateway/dist/gateway.js';

function percentile(sortedAsc, p) {
  if (sortedAsc.length === 0) return 0;
  const idx = Math.min(
    sortedAsc.length - 1,
    Math.max(0, Math.ceil((p / 100) * sortedAsc.length) - 1),
  );
  return sortedAsc[idx];
}

async function samplePgWaitEvents(samplerDb, waitCounts, stopFlag) {
  while (!stopFlag.done) {
    try {
      const res = await samplerDb.query(
        `SELECT COALESCE(wait_event_type, 'CPU') AS wtype,
                COALESCE(wait_event, 'Running') AS wevent
         FROM pg_stat_activity
         WHERE pid <> pg_backend_pid()
           AND datname = current_database()
           AND state = 'active'`,
      );
      for (const row of res.rows) {
        const key = `${row.wtype}:${row.wevent}`;
        waitCounts[key] = (waitCounts[key] ?? 0) + 1;
      }
      waitCounts.__polls = (waitCounts.__polls ?? 0) + 1;
    } catch {
      // ignore transient sampling error
    }
    await new Promise((r) => setTimeout(r, 20));
  }
}

async function runConcurrencyLevel({
  databaseUrl,
  samplerDb,
  label,
  concurrency,
  symbols,
  warmupCount,
  sampleCount,
  sampleWaits = false,
}) {
  const db = await createDbClient({ databaseUrl });
  await ensureSchema(db);

  const capMap = {};
  for (const sym of symbols) {
    capMap[sym] = 10_000_000;
  }

  const gw = new AegisGateway(db, {
    policyConfig: {
      maxInventoryBySymbol: capMap,
      defaultMaxInventory: 10_000_000,
      maxNotionalExposure: 1_000_000_000,
      maxDrawdownPct: 0.99,
      maxToxicFillRate: 1.0,
      warnToxicFillRate: 1.0,
    },
  });
  await gw.initializeRun();

  const warmPoolCount = Math.min(concurrency, 55);
  await Promise.all(
    Array.from({ length: warmPoolCount }, () =>
      db.withTransaction(async (tx) => {
        await tx.query('SELECT 1');
      }),
    ),
  );

  const runPrefix = randomUUID().slice(0, 8);

  const submitOne = async (idx) => {
    const sym = symbols[idx % symbols.length];
    const side = idx % 2 === 0 ? 'BUY' : 'SELL';
    const nowMs = Date.now();
    const t0 = process.hrtime.bigint();
    const res = await gw.submitFillAtomic({
      order_id: `bench-${runPrefix}-${idx}`,
      trade_id: randomUUID(),
      seq: idx + 1,
      symbol: sym,
      side,
      fill_price: 100.0,
      quantity: 1,
      mid_price_at_fill: 100.0,
      fair_value_at_fill: 100.0,
      counterparty_type: 'NOISE_FLOW',
      quote_age_ms: 5,
      quote_issued_ts_ms: nowMs - 5,
      snipe_score: 0,
      ts_ms: nowMs,
    });
    const t1 = process.hrtime.bigint();
    return {
      latencyMs: Number(t1 - t0) / 1e6,
      accepted: res.accepted,
    };
  };

  let warmNext = 0;
  await Promise.all(
    Array.from({ length: concurrency }, async () => {
      while (true) {
        const idx = warmNext++;
        if (idx >= warmupCount) break;
        await submitOne(idx);
      }
    }),
  );

  const waitCounts = {};
  const stopFlag = { done: false };
  const waitSamplerPromise =
    sampleWaits && samplerDb ? samplePgWaitEvents(samplerDb, waitCounts, stopFlag) : Promise.resolve();

  const latencies = new Array(sampleCount);
  let acceptedCount = 0;
  let rejectedCount = 0;
  let seqCounter = warmupCount;
  const maxIdx = warmupCount + sampleCount;

  const benchStartNs = process.hrtime.bigint();
  await Promise.all(
    Array.from({ length: concurrency }, async () => {
      while (true) {
        const idx = seqCounter++;
        if (idx >= maxIdx) break;
        const out = await submitOne(idx);
        latencies[idx - warmupCount] = out.latencyMs;
        if (out.accepted) acceptedCount += 1;
        else rejectedCount += 1;
      }
    }),
  );
  const benchEndNs = process.hrtime.bigint();

  stopFlag.done = true;
  await waitSamplerPromise;
  await gw.close();

  const totalElapsedSec = Math.max(1e-9, Number(benchEndNs - benchStartNs) / 1e9);
  latencies.sort((a, b) => a - b);
  const sum = latencies.reduce((acc, v) => acc + v, 0);

  return {
    label,
    concurrency,
    symbolsCount: symbols.length,
    warmupDiscarded: warmupCount,
    samples: sampleCount,
    acceptedVerdicts: acceptedCount,
    rejectedVerdicts: rejectedCount,
    totalElapsedSec: Number(totalElapsedSec.toFixed(4)),
    throughputVerdictsPerSec: Number((sampleCount / totalElapsedSec).toFixed(2)),
    meanMs: Number((sum / sampleCount).toFixed(4)),
    p50Ms: Number(percentile(latencies, 50).toFixed(4)),
    p95Ms: Number(percentile(latencies, 95).toFixed(4)),
    p99Ms: Number(percentile(latencies, 99).toFixed(4)),
    maxMs: Number((latencies[latencies.length - 1] ?? 0).toFixed(4)),
    waitEvents: sampleWaits ? waitCounts : undefined,
  };
}

async function runRedisInclusiveBenchmark({ databaseUrl, redisUrl, quick }) {
  const db = await createDbClient({ databaseUrl });
  await ensureSchema(db);
  const gw = new AegisGateway(db, {
    policyConfig: {
      maxInventoryBySymbol: { 'GOVT-10Y': 10_000_000 },
      maxNotionalExposure: 1_000_000_000,
      maxDrawdownPct: 0.99,
      maxToxicFillRate: 1.0,
      warnToxicFillRate: 1.0,
    },
  });
  await gw.initializeRun();

  const rawRedis = createRawRedisClient(redisUrl);
  const streamKey = `aegis:bench:stream:${randomUUID().slice(0, 8)}`;
  const groupName = 'bench-group';
  await rawRedis.xgroup('CREATE', streamKey, groupName, '0', 'MKSTREAM').catch(() => {});

  const warmupCount = quick ? 20 : 100;
  const sampleCount = quick ? 200 : 500;
  const latencies = [];

  for (let i = 0; i < warmupCount + sampleCount; i += 1) {
    const nowMs = Date.now();
    const env = {
      type: 'TICK_BUNDLE',
      seq: i + 1,
      ts_ms: nowMs,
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
          order_id: `redis-bench-${i}-${randomUUID()}`,
          trade_id: randomUUID(),
          seq: i + 1,
          symbol: 'GOVT-10Y',
          side: i % 2 === 0 ? 'BUY' : 'SELL',
          fill_price: 100.0,
          quantity: 1,
          mid_price_at_fill: 100.0,
          fair_value_at_fill: 100.0,
          counterparty_type: 'NOISE_FLOW',
          quote_age_ms: 5,
          quote_issued_ts_ms: nowMs - 5,
          snipe_score: 0,
          ts_ms: nowMs,
        },
      ],
      mid_prices: { 'GOVT-10Y': 100.0 },
    };

    const t0 = process.hrtime.bigint();
    await rawRedis.xadd(streamKey, '*', 'payload', JSON.stringify(env));
    const readRes = await rawRedis.xreadgroup('GROUP', groupName, 'bench-c1', 'COUNT', 1, 'STREAMS', streamKey, '>');
    const msgList = readRes?.[0]?.[1] ?? [];
    await gw.processStreamMessages(rawRedis, streamKey, groupName, msgList);
    const t1 = process.hrtime.bigint();
    if (i >= warmupCount) {
      latencies.push(Number(t1 - t0) / 1e6);
    }
  }

  await rawRedis.del(streamKey).catch(() => {});
  await rawRedis.quit();
  await gw.close();

  latencies.sort((a, b) => a - b);
  const sum = latencies.reduce((acc, v) => acc + v, 0);
  const totalSec = Math.max(1e-9, sum / 1000.0);
  return {
    label: 'redis_plus_postgres_e2e_c1',
    samples: sampleCount,
    warmupDiscarded: warmupCount,
    throughputVerdictsPerSec: Number((sampleCount / totalSec).toFixed(2)),
    p50Ms: Number(percentile(latencies, 50).toFixed(4)),
    p95Ms: Number(percentile(latencies, 95).toFixed(4)),
    p99Ms: Number(percentile(latencies, 99).toFixed(4)),
    maxMs: Number((latencies[latencies.length - 1] ?? 0).toFixed(4)),
  };
}

export async function runPipelineBenchmark({ quick = false, narrowOnly = false, includeRedisCi = false } = {}) {
  const databaseUrl = process.env.DATABASE_URL;
  if (!databaseUrl) {
    throw new Error(
      'DATABASE_URL must be set for live PostgreSQL pipeline benchmark (no simulator shortcuts)',
    );
  }

  const warmupCount = quick ? 50 : 200;
  const sampleCount = quick ? 400 : 2000;
  const allSymbols = ['GOVT-2Y', 'NBFC-AA-3Y', 'CORP-AAA-5Y', 'PSU-AAA-7Y', 'GOVT-10Y', 'INFRA-15Y'];

  const samplerDb = await createDbClient({ databaseUrl });
  await ensureSchema(samplerDb);
  const verRes = await samplerDb.query('SELECT version() AS ver');
  const pgVersion = String(verRes.rows[0]?.ver ?? 'unknown');

  const specs = narrowOnly
    ? [
        { label: 'same_asset_50way_narrow', concurrency: 50, symbols: ['GOVT-10Y'], sampleWaits: true },
        { label: 'diff_asset_50way_narrow', concurrency: 50, symbols: allSymbols, sampleWaits: true },
      ]
    : [
        { label: 'concurrency_1', concurrency: 1, symbols: ['GOVT-10Y'], sampleWaits: false },
        { label: 'concurrency_10', concurrency: 10, symbols: ['GOVT-10Y'], sampleWaits: false },
        { label: 'same_asset_50way', concurrency: 50, symbols: ['GOVT-10Y'], sampleWaits: true },
        { label: 'diff_asset_50way', concurrency: 50, symbols: allSymbols, sampleWaits: true },
      ];

  const tStart = process.hrtime.bigint();
  const levels = [];
  for (const spec of specs) {
    const res = await runConcurrencyLevel({
      databaseUrl,
      samplerDb,
      label: spec.label,
      concurrency: spec.concurrency,
      symbols: spec.symbols,
      warmupCount,
      sampleCount,
      sampleWaits: spec.sampleWaits,
    });
    console.error(
      `[bench_pipeline] ${res.label}: ${res.throughputVerdictsPerSec} verdicts/s p50=${res.p50Ms}ms p99=${res.p99Ms}ms (${res.totalElapsedSec}s)`,
    );
    levels.push(res);
  }

  let redisCiResult = null;
  if (includeRedisCi && process.env.REDIS_URL) {
    redisCiResult = await runRedisInclusiveBenchmark({
      databaseUrl,
      redisUrl: process.env.REDIS_URL,
      quick,
    });
  }

  await samplerDb.close();
  const totalElapsedSec = Number((Number(process.hrtime.bigint() - tStart) / 1e9).toFixed(3));

  return {
    mode: quick ? 'quick' : 'full',
    pgPoolMax: 60,
    pgVersion,
    elapsedSec: totalElapsedSec,
    levels,
    redisCiResult,
  };
}

if (
  import.meta.url === `file:///${process.argv[1].replace(/\\/g, '/')}` ||
  process.argv[1]?.endsWith('bench_pipeline.mjs')
) {
  const quick = process.argv.includes('--quick');
  const narrowOnly = process.argv.includes('--narrow-only');
  const includeRedisCi = process.argv.includes('--ci') && Boolean(process.env.REDIS_URL);
  const outIdx = process.argv.indexOf('--out');
  const outPath = outIdx >= 0 ? process.argv[outIdx + 1] : '';

  runPipelineBenchmark({ quick, narrowOnly, includeRedisCi })
    .then((payload) => {
      const rendered = JSON.stringify(payload, null, 2);
      if (outPath) {
        fs.mkdirSync(path.dirname(outPath), { recursive: true });
        fs.writeFileSync(outPath, rendered, 'utf-8');
      } else {
        console.log(rendered);
      }
    })
    .catch((err) => {
      console.error(err);
      process.exit(1);
    });
}
