import { loadGatewayConfig } from './config.js';
import { createDbClient, ensureSchema } from './db/client.js';
import { AegisGateway } from './gateway.js';

async function main(): Promise<void> {
  const runtimeCfg = loadGatewayConfig(process.env);
  const db = await createDbClient();
  await ensureSchema(db);

  const gateway = new AegisGateway(db, {
    policyConfig: runtimeCfg.policy,
    gammaRiskAversion: runtimeCfg.gammaRiskAversion,
    kappaOrderIntensity: runtimeCfg.kappaOrderIntensity,
    configHash: runtimeCfg.configHash,
    streamClaimMinIdleMs: runtimeCfg.streamClaimMinIdleMs,
    streamMaxDeliveries: runtimeCfg.streamMaxDeliveries,
    streamDeadLetterKey: runtimeCfg.streamDeadLetterKey,
    instruments: runtimeCfg.instruments,
    recoverLockedRun: true,
  });
  await gateway.initializeRun();
  await gateway.connectRedis();
  gateway.connectToQuantCore();
  await gateway.listen(runtimeCfg.port);

  console.log(
    `[Yubi Gateway] ConfigHash sha256=${runtimeCfg.configHash} | Listening on http://127.0.0.1:${runtimeCfg.port} (DB=${db.backend}, fatFingerMode=${runtimeCfg.policy.fatFingerMode}, maxQuoteAgeMs=${runtimeCfg.policy.maxQuoteAgeMs})`,
  );

  const shutdown = async (): Promise<void> => {
    await gateway.close();
    process.exit(0);
  };
  process.on('SIGINT', () => {
    void shutdown();
  });
  process.on('SIGTERM', () => {
    void shutdown();
  });
}

main().catch((err: unknown) => {
  console.error('[Yubi Gateway] Fatal startup error:', err);
  process.exit(1);
});
