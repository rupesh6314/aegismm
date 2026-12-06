import fs from 'node:fs';
import process from 'node:process';
import { loadGatewayConfig } from '../src/gateway/dist/config.js';
import { createDbClient, ensureSchema } from '../src/gateway/dist/db/client.js';
import { AegisGateway } from '../src/gateway/dist/gateway.js';

async function main() {
  const inputPath = process.argv[2];
  if (!inputPath) {
    throw new Error('Usage: node scripts/verify_parity_e2e.mjs <traces.json>');
  }
  const traces = JSON.parse(fs.readFileSync(inputPath, 'utf-8'));
  const cfg = loadGatewayConfig();
  const mismatches = [];
  let checkedOrders = 0;

  for (const episode of traces.episodes) {
    const db = await createDbClient({ pgliteDir: 'memory://' });
    await ensureSchema(db);
    let currentNow = 0;
    const realGw = new AegisGateway(db, {
      policyConfig: {
        ...cfg.policy,
        // Benchmark episode runs markout tracking separately; test core lock/invariant parity deterministically
        toxicMinSamples: 1000000,
      },
      nowMsFn: () => currentNow,
    });
    await realGw.initializeRun();

    // Run realGw with live mid updates per step before each fill
    for (const ev of episode.events) {
      currentNow = ev.now_ms;
      // Inject authoritative mid prices & books into gateway state via processTickEnvelope with no fills
      await realGw.processTickEnvelope({
        type: 'TICK_BUNDLE',
        seq: ev.seq,
        ts_ms: ev.now_ms,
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
        books: Object.entries(ev.mids).map(([sym, mid]) => ({
          symbol: sym,
          fair_value: mid,
          mid_price: mid,
          bids: [{ price: mid - 0.01, size: 10, is_mm_quote: false }],
          asks: [{ price: mid + 0.01, size: 10, is_mm_quote: false }],
          imbalance: 0,
          timestamp_ms: ev.now_ms,
        })),
        quotes: [],
        fill_proposals: [],
        mid_prices: ev.mids,
      });

      const res = await realGw.submitFillAtomic(ev.fill);
      checkedOrders += 1;
      const gwCodes = res.violations.map((v) => v.rule_code);
      const portAllowed = ev.port_allowed;
      const portCodes = ev.port_rule_codes;

      if (res.accepted !== portAllowed || JSON.stringify(gwCodes) !== JSON.stringify(portCodes)) {
        mismatches.push({
          regime: episode.regime,
          seed: episode.seed,
          seq: ev.seq,
          orderId: ev.fill.order_id,
          gwAccepted: res.accepted,
          portAllowed,
          gwCodes,
          portCodes,
        });
      }
    }

    await realGw.close();
  }

  console.log(JSON.stringify({ checkedOrders, mismatches }, null, 2));
  if (mismatches.length > 0) {
    process.exit(1);
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
