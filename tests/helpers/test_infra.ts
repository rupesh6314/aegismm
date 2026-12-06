import { createDbClient, ensureSchema, type DbClient } from '../../src/gateway/src/db/client.js';

export function isRealInfraMode(): boolean {
  return process.env.AEGIS_TEST_INFRA === 'real';
}

export async function createTestDb(): Promise<DbClient> {
  if (isRealInfraMode()) {
    const databaseUrl = process.env.DATABASE_URL;
    if (!databaseUrl) {
      throw new Error('AEGIS_TEST_INFRA=real requires DATABASE_URL to be set');
    }
    const db = await createDbClient({ databaseUrl });
    await ensureSchema(db);
    return db;
  }

  const db = await createDbClient({ pgliteDir: 'memory://' });
  await ensureSchema(db);
  return db;
}
