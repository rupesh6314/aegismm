import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { PGlite } from '@electric-sql/pglite';
import pg from 'pg';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

export type SqlParam = string | number | boolean | null;

export interface QueryResult<T extends Record<string, unknown>> {
  rows: T[];
  rowCount: number;
}

export interface DbExecutor {
  query<T extends Record<string, unknown>>(sql: string, params?: SqlParam[]): Promise<QueryResult<T>>;
}

export interface DbClient extends DbExecutor {
  backend: 'postgres' | 'pglite';
  exec(sql: string): Promise<void>;
  withTransaction<T>(fn: (tx: DbExecutor) => Promise<T>): Promise<T>;
  close(): Promise<void>;
}

export async function createDbClient(options?: {
  databaseUrl?: string;
  pgliteDir?: string;
}): Promise<DbClient> {
  const databaseUrl = options?.databaseUrl ?? process.env.DATABASE_URL;

  if (databaseUrl) {
    const rawPoolMax = Number(process.env.PG_POOL_MAX ?? '100');
    const poolMax = Number.isFinite(rawPoolMax) && rawPoolMax >= 1 ? Math.floor(rawPoolMax) : 100;
    const pool = new pg.Pool({
      connectionString: databaseUrl,
      max: poolMax,
      idleTimeoutMillis: 30000,
    });
    return {
      backend: 'postgres',
      async query<T extends Record<string, unknown>>(sql: string, params: SqlParam[] = []) {
        const res = await pool.query<T>(sql, params);
        const rows = Array.isArray(res) ? ([] as T[]) : (res.rows ?? ([] as T[]));
        const rowCount = Array.isArray(res) ? res.length : (res.rowCount ?? rows.length);
        return { rows, rowCount };
      },
      async exec(sql: string) {
        await pool.query(sql);
      },
      async withTransaction<T>(fn: (tx: DbExecutor) => Promise<T>): Promise<T> {
        const client = await pool.connect();
        try {
          await client.query('BEGIN ISOLATION LEVEL READ COMMITTED');
          const tx: DbExecutor = {
            async query<R extends Record<string, unknown>>(sql: string, params: SqlParam[] = []) {
              const res = await client.query<R>(sql, params);
              const rows = Array.isArray(res) ? ([] as R[]) : (res.rows ?? ([] as R[]));
              const rowCount = Array.isArray(res) ? res.length : (res.rowCount ?? rows.length);
              return { rows, rowCount };
            },
          };
          const out = await fn(tx);
          await client.query('COMMIT');
          return out;
        } catch (err) {
          await client.query('ROLLBACK');
          throw err;
        } finally {
          client.release();
        }
      },
      async close() {
        await pool.end();
      },
    };
  }

  const pgliteDir =
    options?.pgliteDir ?? process.env.PGLITE_DIR ?? path.resolve(__dirname, '../../.data/pglite');
  if (pgliteDir !== 'memory://') {
    fs.mkdirSync(path.dirname(pgliteDir), { recursive: true });
  }
  const pglite = pgliteDir === 'memory://' ? new PGlite() : new PGlite(pgliteDir);
  await pglite.waitReady;

  // Serialize single-connection WASM PGlite transactions cleanly under concurrent load
  let txQueue: Promise<void> = Promise.resolve();

  return {
    backend: 'pglite',
    async query<T extends Record<string, unknown>>(sql: string, params: SqlParam[] = []) {
      const res = await pglite.query<T>(sql, params);
      return { rows: res.rows, rowCount: res.affectedRows ?? res.rows.length };
    },
    async exec(sql: string) {
      await pglite.exec(sql);
    },
    async withTransaction<T>(fn: (tx: DbExecutor) => Promise<T>): Promise<T> {
      let releaseLock!: () => void;
      const prev = txQueue;
      txQueue = new Promise<void>((resolve) => {
        releaseLock = resolve;
      });
      await prev;
      try {
        return await pglite.transaction(async (pgTx) => {
          const tx: DbExecutor = {
            async query<R extends Record<string, unknown>>(sql: string, params: SqlParam[] = []) {
              const res = await pgTx.query<R>(sql, params);
              return { rows: res.rows, rowCount: res.affectedRows ?? res.rows.length };
            },
          };
          return fn(tx);
        });
      } finally {
        releaseLock();
      }
    },
    async close() {
      await pglite.close();
    },
  };
}

export async function ensureSchema(db: DbClient): Promise<void> {
  const candidates = [
    path.resolve(__dirname, './schema.sql'),
    path.resolve(process.cwd(), 'src/db/schema.sql'),
    path.resolve(process.cwd(), 'src/gateway/src/db/schema.sql'),
  ];
  const schemaPath = candidates.find((p) => fs.existsSync(p));
  if (!schemaPath) {
    throw new Error(`Could not locate schema.sql in: ${candidates.join(', ')}`);
  }
  const sql = fs.readFileSync(schemaPath, 'utf-8');

  const applyAll = async (): Promise<void> => {
    await db.exec(sql);
    await db.exec(
      `CREATE TABLE IF NOT EXISTS schema_migrations (
         filename VARCHAR(255) PRIMARY KEY,
         applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
       );`,
    );

    const migrationsDir = path.join(path.dirname(schemaPath), 'migrations');
    if (fs.existsSync(migrationsDir)) {
      const files = fs
        .readdirSync(migrationsDir)
        .filter((f) => f.endsWith('.sql'))
        .sort();
      for (const file of files) {
        const existing = await db.query<{ filename: string }>(
          'SELECT filename FROM schema_migrations WHERE filename = $1',
          [file],
        );
        if (existing.rows.length > 0) continue;

        const migSql = fs.readFileSync(path.join(migrationsDir, file), 'utf-8');
        await db.exec(migSql);
        await db.query(
          'INSERT INTO schema_migrations (filename) VALUES ($1) ON CONFLICT (filename) DO NOTHING',
          [file],
        );
      }
    }
  };

  if (db.backend === 'postgres') {
    await db.withTransaction(async (tx) => {
      await tx.query('SELECT pg_advisory_xact_lock(72839104)');
      const txClient: DbClient = {
        backend: 'postgres',
        query: tx.query.bind(tx),
        exec: async (s: string) => {
          await tx.query(s);
        },
        withTransaction: async <T>(fn: (inner: DbExecutor) => Promise<T>) => fn(tx),
        close: async () => {},
      };
      await (async () => {
        await txClient.exec(sql);
        await txClient.exec(
          `CREATE TABLE IF NOT EXISTS schema_migrations (
             filename VARCHAR(255) PRIMARY KEY,
             applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
           );`,
        );
        const migrationsDir = path.join(path.dirname(schemaPath), 'migrations');
        if (fs.existsSync(migrationsDir)) {
          const files = fs
            .readdirSync(migrationsDir)
            .filter((f) => f.endsWith('.sql'))
            .sort();
          for (const file of files) {
            const existing = await txClient.query<{ filename: string }>(
              'SELECT filename FROM schema_migrations WHERE filename = $1',
              [file],
            );
            if (existing.rows.length > 0) continue;
            const migSql = fs.readFileSync(path.join(migrationsDir, file), 'utf-8');
            await txClient.exec(migSql);
            await txClient.query(
              'INSERT INTO schema_migrations (filename) VALUES ($1) ON CONFLICT (filename) DO NOTHING',
              [file],
            );
          }
        }
      })();
    });
    return;
  }

  await applyAll();
}
