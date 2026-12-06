import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import express, { type Express } from 'express';
import cors from 'cors';
import { Redis } from 'ioredis';
import { v4 as uuidv4 } from 'uuid';
import WebSocket, { WebSocketServer } from 'ws';
import type { DbClient, DbExecutor } from './db/client.js';
import { DEFAULT_INSTRUMENT_REGISTRY } from './config.js';
import { InvariantValidator } from './invariants.js';
import { RegretTracker } from './regret.js';
import type {
  ChaosConfig,
  CommitFillResult,
  FillProposal,
  HeatmapCell,
  InstrumentRegistryEntry,
  InvariantPolicyConfig,
  OrderBookSnapshot,
  Phase3TelemetrySnapshot,
  PnlHistoryPoint,
  PortfolioDv01Summary,
  PositionState,
  QuoteEvent,
  RegretObservation,
  StrategyProfile,
  TickEnvelope,
  ViolationRecord,
} from './types.js';

interface HeatmapBucketEntry {
  totalFills: number;
  toxicFills: number;
  sumMarkoutBps: number;
  markoutCount: number;
}

interface DbRunRow extends Record<string, unknown> {
  status: string;
  halted: boolean;
  halt_reason: string | null;
  initial_capital: string | number;
  peak_equity: string | number;
  current_equity: string | number;
  gross_notional?: string | number;
}

interface DbPositionRow extends Record<string, unknown> {
  symbol: string;
  inventory: string | number;
  avg_cost: string | number;
  realized_pnl: string | number;
  mtm_pnl: string | number;
  last_mid: string | number;
  allocated_notional?: string | number;
  allocated_loss_budget?: string | number;
  peak_sym_pnl?: string | number;
}

interface DbVerdictRow extends Record<string, unknown> {
  accepted: boolean;
  trade_id: string;
  inventory_after: string | number;
  violations_json: ViolationRecord[] | string;
}

export function createRawRedisClient(redisUrl: string): Redis {
  return new Redis(redisUrl, { maxRetriesPerRequest: 2 });
}

export interface RedisStreamClient {
  xautoclaim(
    key: string,
    group: string,
    consumer: string,
    minIdleMs: number,
    startId: string,
    countToken: 'COUNT',
    count: number,
  ): Promise<unknown>;
  xack(key: string, group: string, ...ids: string[]): Promise<number>;
  xadd(key: string, id: string, ...args: string[]): Promise<string | null>;
  xpending?(key: string, group: string, start: string, end: string, count: number): Promise<unknown>;
}

export class AegisGateway {
  public readonly app: Express;
  public readonly server: http.Server;
  public readonly wss: WebSocketServer;
  public readonly validator: InvariantValidator;
  public readonly regret: RegretTracker;

  private readonly db: DbClient;
  private readonly quantWsUrl: string;
  private readonly quantHttpUrl: string;
  private readonly gammaRiskAversion: number;
  private readonly kappaOrderIntensity: number;
  private readonly configHash: string;
  private readonly streamClaimMinIdleMs: number;
  private readonly streamMaxDeliveries: number;
  private readonly streamDeadLetterKey: string;
  private readonly instrumentRegistry: Record<string, InstrumentRegistryEntry>;
  private readonly nowMsFn: () => number;
  private readonly streamDeliveryCounts = new Map<string, number>();
  private redisPub: Redis | null = null;
  private redisSub: Redis | null = null;

  private runId: string = uuidv4();
  private quantWs: WebSocket | null = null;
  private reconnectTimer: NodeJS.Timeout | null = null;
  private closed = false;

  private halted = false;
  private dbLocked = false;
  private haltReason: string | null = null;
  private adaptiveSpreadMult = 1.0;

  private policyFeedbackPendingRetry = false;
  private lastFeedbackDeliveryError: string | null = null;
  private feedbackAttempts = 0;
  private feedbackFailures = 0;
  private pendingFeedbackRejectedIds = new Set<string>();
  private lastHttpFeedbackAttemptMs = 0;
  private readonly adminToken: string;
  private readonly instanceId: string;
  private readonly recoverLockedRun: boolean;
  private readonly httpFeedbackTimeoutMs: number;

  private positions: Record<string, PositionState> = {};
  private lastCommittedMtm: Record<string, number> = {};
  private lastCommittedNotional: Record<string, number> = {};
  private latestBooks: Record<string, OrderBookSnapshot> = {};
  private latestQuotes: Record<string, QuoteEvent> = {};
  private latestPortfolioDv01: PortfolioDv01Summary = { net_dv01: 0, gross_dv01: 0, by_symbol: {} };
  private latestStrategyProfile: StrategyProfile = 'phase2_baseline';
  private latestPhase3State: Phase3TelemetrySnapshot | null = null;
  private streamBacklog = 0;
  private redisStreamActive = false;
  private redisPendingCount = 0;
  private redisDlqCount = 0;
  private recentViolations: ViolationRecord[] = [];
  private pnlHistory: PnlHistoryPoint[] = [];

  private heatmapBuckets = new Map<number, Map<string, HeatmapBucketEntry>>();
  private heatmapSettledTradeIds = new Set<string>();
  private chaos: ChaosConfig = {
    latency_ms: 0,
    packet_loss_pct: 0,
    stale_quote_freeze: false,
    vol_multiplier: 1.0,
    predator_aggression: 1.0,
    blackout_active: false,
  };

  private peakEquityPnl = 0;
  private droppedTicksTotal = 0;
  private lastQueueLagMs = 0;
  private lastSeq = 0;
  private totalAcceptedTrades = 0;
  private totalRejectedTrades = 0;
  private tickCounter = 0;
  private readonly execTimestampsMs: number[] = [];
  private readonly execLatenciesMs: number[] = [];
  private reclaimCursors = new Map<string, string>();
  private outboxStatsCache = { pending: 0, delivered: 0, failed: 0 };

  // Serializes in-process concurrent submissions before/alongside DB row locks
  private commitQueue: Promise<void> = Promise.resolve();

  constructor(
    db: DbClient,
    options?: {
      quantWsUrl?: string;
      quantHttpUrl?: string;
      redisUrl?: string;
      policyConfig?: Partial<InvariantPolicyConfig>;
      gammaRiskAversion?: number;
      kappaOrderIntensity?: number;
      configHash?: string;
      streamClaimMinIdleMs?: number;
      streamMaxDeliveries?: number;
      streamDeadLetterKey?: string;
      instruments?: Record<string, InstrumentRegistryEntry>;
      nowMsFn?: () => number;
      adminToken?: string;
      instanceId?: string;
      recoverLockedRun?: boolean;
      httpFeedbackTimeoutMs?: number;
    },
  ) {
    this.db = db;
    this.quantWsUrl = options?.quantWsUrl ?? process.env.QUANT_WS_URL ?? 'ws://127.0.0.1:8001/ws/stream';
    this.quantHttpUrl = options?.quantHttpUrl ?? process.env.QUANT_HTTP_URL ?? 'http://127.0.0.1:8001';
    this.gammaRiskAversion = options?.gammaRiskAversion ?? 0.3;
    this.kappaOrderIntensity = options?.kappaOrderIntensity ?? 25.0;
    this.validator = new InvariantValidator(options?.policyConfig);
    this.configHash = options?.configHash ?? '';
    this.streamClaimMinIdleMs = options?.streamClaimMinIdleMs ?? 1000;
    this.streamMaxDeliveries = options?.streamMaxDeliveries ?? 3;
    this.streamDeadLetterKey = options?.streamDeadLetterKey ?? 'aegis:stream:ticks:dlq';
    this.instrumentRegistry = options?.instruments ?? DEFAULT_INSTRUMENT_REGISTRY;
    this.nowMsFn = options?.nowMsFn ?? (() => Date.now());
    this.adminToken = (options?.adminToken ?? process.env.AEGIS_ADMIN_TOKEN ?? '').trim();
    this.instanceId = options?.instanceId ?? uuidv4();
    this.recoverLockedRun = options?.recoverLockedRun ?? false;
    const envHttpTimeout = Number(process.env.AEGIS_FEEDBACK_HTTP_TIMEOUT_MS ?? 1500);
    const resolvedHttpTimeout =
      options?.httpFeedbackTimeoutMs ??
      (Number.isFinite(envHttpTimeout) && envHttpTimeout > 0 ? envHttpTimeout : 1500);
    this.httpFeedbackTimeoutMs = Math.max(50, Math.round(resolvedHttpTimeout));
    this.regret = new RegretTracker(this.validator.config.toxicMarkoutThresholdBps);
    this.regret.setInstruments(this.instrumentRegistry);

    const redisUrl = options?.redisUrl ?? process.env.REDIS_URL;
    if (redisUrl) {
      this.redisPub = new Redis(redisUrl, { lazyConnect: true, maxRetriesPerRequest: 1 });
      this.redisSub = new Redis(redisUrl, { lazyConnect: true, maxRetriesPerRequest: 1 });
      this.redisPub.on('error', () => {});
      this.redisSub.on('error', () => {});
    }

    this.initPositions();

    const allowedOriginsRaw =
      process.env.AEGIS_ALLOWED_ORIGINS ??
      'http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173';
    const allowedOrigins = new Set(
      allowedOriginsRaw
        .split(',')
        .map((s) => s.trim())
        .filter((s) => s.length > 0),
    );
    this.app = express();
    this.app.use(
      cors({
        origin: (origin, callback) => {
          if (!origin || allowedOrigins.has(origin)) {
            callback(null, true);
          } else {
            callback(new Error('Origin not allowed by AEGIS CORS policy'));
          }
        },
      }),
    );
    this.app.use(express.json());
    this.registerRoutes();

    this.server = http.createServer(this.app);
    this.wss = new WebSocketServer({ server: this.server, path: '/ws/mission-control' });
    this.wss.on('connection', (ws) => {
      ws.send(JSON.stringify({ type: 'SNAPSHOT', payload: this.buildSnapshot() }));
    });
  }

  private initPositions(): void {
    this.positions = {};
    this.lastCommittedMtm = {};
    this.lastCommittedNotional = {};
    for (const [sym, inst] of Object.entries(this.instrumentRegistry)) {
      this.positions[sym] = {
        symbol: sym,
        inventory: 0,
        avgCost: 0,
        realizedPnl: 0,
        mtmPnl: 0,
        lastMid: inst.refPrice,
      };
      this.lastCommittedMtm[sym] = 0;
      this.lastCommittedNotional[sym] = 0;
    }
  }

  public getRunId(): string {
    return this.runId;
  }

  public isHalted(): boolean {
    return this.halted;
  }

  public isDbLocked(): boolean {
    return this.dbLocked;
  }

  public async initializeRun(options?: {
    recoverLockedRun?: boolean;
    recoverRunId?: string;
  }): Promise<void> {
    const shouldRecover = options?.recoverLockedRun ?? this.recoverLockedRun;
    if (shouldRecover) {
      const lockedRes = options?.recoverRunId
        ? await this.db.query<DbRunRow & { run_id: string }>(
            `SELECT run_id, status, halted, halt_reason, initial_capital, peak_equity, current_equity
             FROM engine_runs
             WHERE run_id = $1 AND status = 'LOCKED'
             LIMIT 1`,
            [options.recoverRunId],
          )
        : await this.db.query<DbRunRow & { run_id: string }>(
            `SELECT run_id, status, halted, halt_reason, initial_capital, peak_equity, current_equity
             FROM engine_runs
             WHERE status = 'LOCKED'
             ORDER BY locked_at DESC NULLS LAST, started_at DESC
             LIMIT 1`,
          );
      const lockedRow = lockedRes.rows[0];
      if (lockedRow) {
        this.runId = String(lockedRow.run_id);
        this.halted = true;
        this.dbLocked = true;
        this.haltReason = lockedRow.halt_reason ?? 'MAX_DRAWDOWN_KILL_SWITCH';
        this.peakEquityPnl = Math.max(
          0,
          Number(lockedRow.peak_equity) - Number(lockedRow.initial_capital),
        );
        const posRes = await this.db.query<DbPositionRow>(
          `SELECT symbol, inventory, avg_cost, realized_pnl, mtm_pnl, last_mid
           FROM positions
           WHERE run_id = $1`,
          [this.runId],
        );
        this.initPositions();
        for (const r of posRes.rows) {
          const inv = Number(r.inventory);
          const mtmPnl = Number(r.mtm_pnl);
          const lastMid = Number(r.last_mid);
          this.positions[r.symbol] = {
            symbol: r.symbol,
            inventory: inv,
            avgCost: Number(r.avg_cost),
            realizedPnl: Number(r.realized_pnl),
            mtmPnl,
            lastMid,
          };
          this.lastCommittedMtm[r.symbol] = mtmPnl;
          this.lastCommittedNotional[r.symbol] = Math.abs(inv * lastMid);
        }
        this.policyFeedbackPendingRetry = true;
        await this.flushPolicyOutbox({ syncHttpFallback: true, forceHttpRetry: true });
        return;
      }
    }

    this.runId = uuidv4();
    this.halted = false;
    this.dbLocked = false;
    this.haltReason = null;
    this.peakEquityPnl = 0;
    this.initPositions();

    await this.db.withTransaction(async (tx) => {
      await tx.query(
        `INSERT INTO engine_runs (
          run_id, status, halted, gamma_risk_aversion, kappa_order_intensity,
          initial_capital, peak_equity, current_equity,
          max_notional_exposure, max_drawdown_pct, max_toxic_fill_rate
        ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`,
        [
          this.runId,
          'RUNNING',
          false,
          this.gammaRiskAversion,
          this.kappaOrderIntensity,
          this.validator.config.initialCapital,
          this.validator.config.initialCapital,
          this.validator.config.initialCapital,
          this.validator.config.maxNotionalExposure,
          this.validator.config.maxDrawdownPct,
          this.validator.config.maxToxicFillRate,
        ],
      );

      const symCount = Math.max(1, Object.keys(this.instrumentRegistry).length);
      const sliceNotional = Number((this.validator.config.maxNotionalExposure / symCount).toFixed(4));
      const sliceLoss = Number(
        ((this.validator.config.initialCapital * this.validator.config.maxDrawdownPct) / symCount).toFixed(4),
      );
      for (const [sym, inst] of Object.entries(this.instrumentRegistry)) {
        await tx.query(
          `INSERT INTO positions (
             run_id, symbol, inventory, avg_cost, realized_pnl, mtm_pnl, last_mid,
             allocated_notional, allocated_loss_budget, peak_sym_pnl
           )
           VALUES ($1, $2, 0, 0, 0, 0, $3, $4, $5, 0)
           ON CONFLICT (run_id, symbol) DO NOTHING`,
          [this.runId, sym, inst.refPrice, sliceNotional, sliceLoss],
        );
      }
    });
  }

  public async connectRedis(): Promise<void> {
    if (!this.redisPub || !this.redisSub) return;
    const ticksStream = 'aegis:stream:ticks';
    const groupName = 'gateway-ticks-group';
    try {
      if (this.redisPub.status === 'wait') await this.redisPub.connect();
      if (this.redisSub.status === 'wait') await this.redisSub.connect();
      try {
        await this.redisSub.xgroup('CREATE', ticksStream, groupName, '0', 'MKSTREAM');
      } catch (err) {
        if (!String(err).includes('BUSYGROUP')) throw err;
      }
      this.redisStreamActive = true;
    } catch {
      this.redisStreamActive = false;
    }
    void this.consumeRedisStreamLoop(ticksStream, groupName, `gateway-${this.instanceId}`);
  }

  private trackStreamDelivery(msgId: string): number {
    const seenCount = (this.streamDeliveryCounts.get(msgId) ?? 0) + 1;
    this.streamDeliveryCounts.set(msgId, seenCount);
    if (this.streamDeliveryCounts.size > 5000) {
      const oldestKey = this.streamDeliveryCounts.keys().next().value;
      if (oldestKey !== undefined) {
        this.streamDeliveryCounts.delete(oldestKey);
      }
    }
    return seenCount;
  }

  public async processStreamMessages(
    client: RedisStreamClient,
    streamKey: string,
    groupName: string,
    messages: Array<[string, string[]]>,
  ): Promise<number> {
    let acked = 0;
    for (const [msgId, kv] of messages) {
      const payloadIdx = kv.indexOf('payload');
      const raw = payloadIdx >= 0 ? kv[payloadIdx + 1] : undefined;
      const seenCount = this.trackStreamDelivery(msgId);

      let deliveryCount = seenCount;
      if (client.xpending) {
        try {
          const pendingInfo = await client.xpending(streamKey, groupName, msgId, msgId, 1);
          if (Array.isArray(pendingInfo) && pendingInfo.length > 0 && Array.isArray(pendingInfo[0])) {
            const redisDeliveries = Number((pendingInfo[0] as unknown[])[3]);
            if (Number.isFinite(redisDeliveries) && redisDeliveries > deliveryCount) {
              deliveryCount = redisDeliveries;
            }
          }
        } catch {
          // fallback to in-process seenCount
        }
      }

      if (deliveryCount > this.streamMaxDeliveries) {
        await client.xadd(
          this.streamDeadLetterKey,
          '*',
          'original_msg_id',
          msgId,
          'delivery_count',
          String(deliveryCount),
          'reason',
          'MAX_DELIVERIES_EXCEEDED',
          'payload',
          raw ?? '',
        );
        await client.xack(streamKey, groupName, msgId);
        this.streamDeliveryCounts.delete(msgId);
        acked += 1;
        continue;
      }

      try {
        if (raw) {
          const envelope = JSON.parse(raw) as TickEnvelope;
          if (envelope.type !== 'TICK_BUNDLE') {
            throw new Error(`Invalid envelope type: ${String((envelope as { type?: unknown }).type)}`);
          }
          await this.processTickEnvelope(envelope);
        }
        // XACK strictly after PostgreSQL commit completes
        await client.xack(streamKey, groupName, msgId);
        this.streamDeliveryCounts.delete(msgId);
        acked += 1;
      } catch (err) {
        if (deliveryCount >= this.streamMaxDeliveries) {
          await client.xadd(
            this.streamDeadLetterKey,
            '*',
            'original_msg_id',
            msgId,
            'delivery_count',
            String(deliveryCount),
            'reason',
            String(err),
            'payload',
            raw ?? '',
          );
          await client.xack(streamKey, groupName, msgId);
          this.streamDeliveryCounts.delete(msgId);
          acked += 1;
        } else {
          throw err;
        }
      }
    }
    return acked;
  }

  public async reclaimPendingEntries(
    client: RedisStreamClient,
    streamKey: string,
    groupName: string,
    consumerName: string,
    minIdleMs = this.streamClaimMinIdleMs,
    maxBatches = 10,
  ): Promise<number> {
    let totalAcked = 0;
    const cursorKey = `${streamKey}::${groupName}`;
    let cursor = this.reclaimCursors.get(cursorKey) ?? '0-0';
    for (let iter = 0; iter < maxBatches; iter += 1) {
      const claimed = await client.xautoclaim(
        streamKey,
        groupName,
        consumerName,
        minIdleMs,
        cursor,
        'COUNT',
        20,
      );
      if (!Array.isArray(claimed) || claimed.length < 2) {
        this.reclaimCursors.set(cursorKey, '0-0');
        break;
      }
      const nextCursor = String(claimed[0] ?? '0-0');
      const entries = claimed[1];
      if (Array.isArray(entries) && entries.length > 0) {
        totalAcked += await this.processStreamMessages(
          client,
          streamKey,
          groupName,
          entries as Array<[string, string[]]>,
        );
      }
      if (!Array.isArray(entries) || entries.length === 0 || nextCursor === '0-0' || nextCursor === cursor) {
        this.reclaimCursors.set(cursorKey, '0-0');
        break;
      }
      cursor = nextCursor;
      this.reclaimCursors.set(cursorKey, cursor);
    }
    return totalAcked;
  }

  private async consumeRedisStreamLoop(
    streamKey: string,
    groupName: string,
    consumerName: string,
  ): Promise<void> {
    if (!this.redisSub) return;
    const sub = this.redisSub;
    const streamClient: RedisStreamClient = {
      xautoclaim: (key, group, consumer, minIdleMs, startId, countToken, count) =>
        sub.xautoclaim(key, group, consumer, minIdleMs, startId, countToken, count),
      xack: (key, group, ...ids) => sub.xack(key, group, ...ids),
      xadd: (key, id, ...args) => sub.xadd(key, id, ...args),
      xpending: (key, group, start, end, count) => sub.xpending(key, group, start, end, count),
    };
    let cursor = '0';
    let loopCount = 0;
    while (!this.closed) {
      try {
        if (!this.redisStreamActive || sub.status !== 'ready') {
          if (sub.status === 'wait') await sub.connect();
          if (this.redisPub && this.redisPub.status === 'wait') await this.redisPub.connect();
          try {
            await sub.xgroup('CREATE', streamKey, groupName, '0', 'MKSTREAM');
          } catch (err) {
            if (!String(err).includes('BUSYGROUP')) throw err;
          }
          this.redisStreamActive = true;
          cursor = '0';
        }

        loopCount += 1;
        if (loopCount % 5 === 1) {
          await this.reclaimPendingEntries(
            streamClient,
            streamKey,
            groupName,
            consumerName,
            this.streamClaimMinIdleMs,
          );
          try {
            const pendSummary = await sub.xpending(streamKey, groupName);
            if (Array.isArray(pendSummary) && pendSummary.length > 0) {
              this.redisPendingCount = Number(pendSummary[0] ?? 0) || 0;
            }
            this.redisDlqCount = Number(await sub.xlen(this.streamDeadLetterKey)) || 0;
          } catch {
            // non-fatal stats read error
          }
        }

        const res = await sub.xreadgroup(
          'GROUP',
          groupName,
          consumerName,
          'COUNT',
          20,
          'BLOCK',
          cursor === '>' ? 500 : 10,
          'STREAMS',
          streamKey,
          cursor,
        );
        if (!res || !Array.isArray(res) || res.length === 0) {
          cursor = '>';
          continue;
        }
        let processedAny = false;
        for (const streamEntry of res as Array<[string, Array<[string, string[]]>]>) {
          const messages = streamEntry[1];
          if (messages.length > 0) {
            processedAny = true;
            await this.processStreamMessages(streamClient, streamKey, groupName, messages);
          }
        }
        if (cursor === '0' && !processedAny) {
          cursor = '>';
        }
      } catch {
        this.redisStreamActive = false;
        await new Promise((r) => setTimeout(r, 300));
      }
    }
  }

  public connectToQuantCore(): void {
    if (this.closed) return;
    if (
      this.quantWs &&
      (this.quantWs.readyState === WebSocket.OPEN || this.quantWs.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }

    const ws = this.adminToken
      ? new WebSocket(this.quantWsUrl, { headers: { 'x-aegis-admin-token': this.adminToken } })
      : new WebSocket(this.quantWsUrl);
    this.quantWs = ws;

    ws.on('open', () => {
      void this.flushPolicyOutbox({ syncHttpFallback: false });
    });

    ws.on('message', (raw: WebSocket.RawData) => {
      void (async () => {
        try {
          const envelope = JSON.parse(raw.toString()) as TickEnvelope;
          if (!this.redisStreamActive && envelope.type === 'TICK_BUNDLE') {
            await this.processTickEnvelope(envelope);
          }
        } catch (err) {
          console.error('[Gateway] Error processing quant tick:', err);
        }
      })();
    });

    ws.on('close', () => {
      this.quantWs = null;
      if (!this.closed) {
        this.reconnectTimer = setTimeout(() => this.connectToQuantCore(), 1000);
      }
    });

    ws.on('error', () => {
      // handled on close
    });
  }

  /**
   * Serialized, ACID row-locked fill evaluation and persistence.
   * Safe under 50+ concurrent identical requests.
   */
  public async submitFillAtomic(fill: FillProposal, ingressNowMs?: number): Promise<CommitFillResult> {
    const t0Ns = process.hrtime.bigint();
    const arrivalNowMs = ingressNowMs ?? this.nowMsFn();
    try {
      // On real PostgreSQL, dispatch directly to pg.Pool so concurrent callers use separate DB connections
      // and serialize strictly via PostgreSQL row locks.
      if (this.db.backend === 'postgres') {
        return await this.executeLockedFillTransaction(fill, arrivalNowMs);
      }

      let release!: () => void;
      const prev = this.commitQueue;
      this.commitQueue = new Promise<void>((resolve) => {
        release = resolve;
      });
      await prev;

      try {
        return await this.executeLockedFillTransaction(fill, arrivalNowMs);
      } finally {
        release();
      }
    } finally {
      const elapsedMs = Number(process.hrtime.bigint() - t0Ns) / 1e6;
      this.execLatenciesMs.push(elapsedMs);
      if (this.execLatenciesMs.length > 200) {
        this.execLatenciesMs.shift();
      }
      const nowWall = Date.now();
      this.execTimestampsMs.push(nowWall);
      while (this.execTimestampsMs.length > 0 && nowWall - this.execTimestampsMs[0]! > 10_000) {
        this.execTimestampsMs.shift();
      }
    }
  }

  private static readonly UUID_RE =
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

  private async executeLockedFillTransaction(
    fill: FillProposal,
    ingressNowMs: number,
  ): Promise<CommitFillResult> {
    let internalQueueDelayMs = 0;
    const rolling = this.regret.getRollingMetrics(
      30,
      this.nowMsFn(),
      this.validator.config.toxicMinSamples,
    );
    const rawOrderId =
      typeof fill?.order_id === 'string' && fill.order_id.length > 0
        ? fill.order_id
        : typeof fill?.trade_id === 'string'
          ? fill.trade_id
          : '';
    const orderId = rawOrderId.slice(0, 128);
    const safeTradeId =
      typeof fill?.trade_id === 'string' && AegisGateway.UUID_RE.test(fill.trade_id)
        ? fill.trade_id
        : uuidv4();
    const wasHaltedBeforeTx = this.halted;
    const symbolKey = typeof fill?.symbol === 'string' ? fill.symbol : '';
    const fillTimeIso = new Date(
      typeof fill?.ts_ms === 'number' && Number.isFinite(fill.ts_ms) ? fill.ts_ms : Date.now(),
    ).toISOString();

    let otherMtmDelta = 0;
    let otherNotionalDelta = 0;
    for (const [sym, p] of Object.entries(this.positions)) {
      if (sym === symbolKey) continue;
      otherMtmDelta += p.mtmPnl - (this.lastCommittedMtm[sym] ?? 0);
      otherNotionalDelta += Math.abs(p.inventory * p.lastMid) - (this.lastCommittedNotional[sym] ?? 0);
    }

    const persistRejectionTx = async (
      tx: DbExecutor,
      ev: ReturnType<InvariantValidator['evaluateFill']>,
      eqPnl: number,
      pkPnl: number,
      lockedPosMap: Record<string, PositionState>,
      initCap: number,
      prevHaltReason: string | null,
      alreadyHalted: boolean,
    ) => {
      for (const v of ev.violations) {
        await this.persistViolationTx(tx, v);
      }
      if (ev.triggerKillSwitch && !alreadyHalted) {
        const reason = ev.violations.map((v) => v.rule_code).join(', ');
        await tx.query(
          `UPDATE engine_runs
           SET status = 'LOCKED', halted = TRUE, halt_reason = $2, locked_at = NOW(),
               current_equity = $3
           WHERE run_id = $1`,
          [this.runId, reason, initCap + eqPnl],
        );
        const mergedInv = Object.fromEntries(
          Object.entries({ ...this.positions, ...lockedPosMap }).map(([s, p]) => [s, p.inventory]),
        );
        const outboxPayload = this.buildPolicyFeedbackPayload(
          {
            halted: true,
            haltReason: reason,
            toxicFillRate: rolling.toxicFillRate,
            adaptiveSpreadMult: Math.max(this.adaptiveSpreadMult, ev.adaptiveSpreadMult),
            rejectedTradeIds: [safeTradeId],
            syncedInventories: mergedInv,
          },
          undefined,
        );
        await this.enqueuePolicyOutboxTx(tx, outboxPayload);
      }
      const currentInv = lockedPosMap[symbolKey]?.inventory ?? 0;
      if (orderId) {
        await tx.query(
          `INSERT INTO order_verdicts (order_id, run_id, accepted, trade_id, inventory_after, violations_json)
           VALUES ($1, $2, FALSE, $3, $4, $5)
           ON CONFLICT (order_id) DO NOTHING`,
          [orderId, this.runId, safeTradeId, currentInv, JSON.stringify(ev.violations)],
        );
      }
      return {
        needsGlobal: false as const,
        accepted: false,
        deduplicated: false,
        orderId: orderId || safeTradeId,
        tradeId: safeTradeId,
        triggerKillSwitch: ev.triggerKillSwitch,
        adaptiveSpreadMult: ev.adaptiveSpreadMult,
        violations: ev.violations,
        inventoryAfter: currentInv,
        lockedPositions: lockedPosMap,
        totalEquityPnl: eqPnl,
        peakEquityPnl: pkPnl,
        runLocked: alreadyHalted || ev.triggerKillSwitch,
        haltReason: prevHaltReason ?? (ev.triggerKillSwitch ? 'MAX_DRAWDOWN_KILL_SWITCH' : null),
      };
    };

    const writeAcceptedMultiCteTx = async (
      tx: DbExecutor,
      candidatePos: PositionState,
      inventoryAfter: number,
      realizedDelta: number,
    ): Promise<{ won: boolean; winnerTradeId?: string; winnerInv?: number }> => {
      const dbCounterpartyType = fill.counterparty_type === 'PREDATOR' ? 'PREDATOR' : 'NOISE_FLOW';
      const writeRes = await tx.query<{ trade_id: string }>(
        `WITH ins_trade AS (
          INSERT INTO trades (
            trade_id, order_id, run_id, quote_id, seq, symbol, side, fill_price, quantity, notional,
            mid_price_at_fill, counterparty_type, quote_age_ms, inventory_after, realized_pnl, fill_time
          ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
          ON CONFLICT (order_id) DO NOTHING
          RETURNING trade_id
        ),
        up_pos AS (
          INSERT INTO positions (
            run_id, symbol, inventory, avg_cost, realized_pnl, mtm_pnl, last_mid, peak_sym_pnl, updated_at
          )
          SELECT $3, $6, $14, $17, $18, $19, $20, $21, NOW()
          FROM ins_trade
          ON CONFLICT (run_id, symbol) DO UPDATE SET
            inventory = EXCLUDED.inventory,
            avg_cost = EXCLUDED.avg_cost,
            realized_pnl = EXCLUDED.realized_pnl,
            mtm_pnl = EXCLUDED.mtm_pnl,
            last_mid = EXCLUDED.last_mid,
            peak_sym_pnl = GREATEST(positions.peak_sym_pnl, EXCLUDED.realized_pnl + EXCLUDED.mtm_pnl),
            updated_at = NOW()
        ),
        ins_reg AS (
          INSERT INTO regret_observations (
            trade_id, symbol, side, fill_price, quantity, status, fill_time
          )
          SELECT $1, $6, $7, $8, $9, 'PENDING', $16
          FROM ins_trade
        ),
        ins_verd AS (
          INSERT INTO order_verdicts (order_id, run_id, accepted, trade_id, inventory_after, violations_json)
          SELECT $2, $3, TRUE, $1, $14, '[]'::jsonb
          FROM ins_trade
          ON CONFLICT (order_id) DO NOTHING
        )
        SELECT trade_id FROM ins_trade`,
        [
          fill.trade_id,
          orderId,
          this.runId,
          fill.quote_id ?? null,
          fill.seq,
          fill.symbol,
          fill.side,
          fill.fill_price,
          fill.quantity,
          Number((fill.fill_price * fill.quantity).toFixed(4)),
          fill.mid_price_at_fill,
          dbCounterpartyType,
          fill.quote_age_ms,
          inventoryAfter,
          realizedDelta,
          fillTimeIso,
          candidatePos.avgCost,
          candidatePos.realizedPnl,
          candidatePos.mtmPnl,
          candidatePos.lastMid,
          Number((candidatePos.realizedPnl + candidatePos.mtmPnl).toFixed(6)),
        ],
      );
      if (writeRes.rows.length > 0) return { won: true };
      const winnerRes = await tx.query<{ trade_id: string; inventory_after: string | number }>(
        `SELECT trade_id, inventory_after FROM trades WHERE order_id = $1`,
        [orderId],
      );
      const winner = winnerRes.rows[0];
      return {
        won: false,
        winnerTradeId: winner ? String(winner.trade_id) : fill.trade_id,
        winnerInv: winner ? Number(winner.inventory_after) : undefined,
      };
    };

    // Attempt 1: Fast sharded per-symbol path (engine_runs FOR SHARE -> positions(symbol) FOR UPDATE; zero cross-symbol locks)
    let txResult = await this.db.withTransaction(async (tx) => {
      const runVerdictRes = await tx.query<{
        status: string;
        halted: boolean;
        halt_reason: string | null;
        initial_capital: string | number;
        peak_equity: string | number;
        current_equity: string | number;
        gross_notional: string | number;
        v_accepted: boolean | null;
        v_trade_id: string | null;
        v_inventory_after: string | number | null;
        v_violations_json: ViolationRecord[] | string | null;
      }>(
        `SELECT r.status, r.halted, r.halt_reason, r.initial_capital, r.peak_equity, r.current_equity, r.gross_notional,
                v.accepted AS v_accepted, v.trade_id AS v_trade_id, v.inventory_after AS v_inventory_after, v.violations_json AS v_violations_json
         FROM engine_runs r
         LEFT JOIN order_verdicts v ON v.order_id = $2
         WHERE r.run_id = $1
         FOR SHARE OF r`,
        [this.runId, orderId],
      );
      const rv = runVerdictRes.rows[0];
      if (!rv) {
        throw new Error(`engine_run ${this.runId} not found`);
      }

      const runHalted = Boolean(rv.halted) || rv.status === 'LOCKED';
      const dbRunPnl = Number(rv.current_equity) - Number(rv.initial_capital);
      const peakRunPnl = Math.max(
        this.peakEquityPnl,
        Number(rv.peak_equity) - Number(rv.initial_capital),
        dbRunPnl,
      );

      if (orderId && rv.v_trade_id !== null) {
        const cachedViolations =
          typeof rv.v_violations_json === 'string'
            ? (JSON.parse(rv.v_violations_json) as ViolationRecord[])
            : (rv.v_violations_json ?? []);
        return {
          needsGlobal: false as const,
          accepted: Boolean(rv.v_accepted),
          deduplicated: true,
          orderId,
          tradeId: String(rv.v_trade_id),
          triggerKillSwitch: false,
          adaptiveSpreadMult: this.adaptiveSpreadMult,
          violations: cachedViolations,
          inventoryAfter: Number(rv.v_inventory_after ?? 0),
          lockedPositions: {} as Record<string, PositionState>,
          totalEquityPnl: dbRunPnl,
          peakEquityPnl: peakRunPnl,
          runLocked: runHalted,
          haltReason: rv.halt_reason,
        };
      }

      const posRes = await tx.query<DbPositionRow>(
        `SELECT symbol, inventory, avg_cost, realized_pnl, mtm_pnl, last_mid,
                allocated_notional, allocated_loss_budget, peak_sym_pnl
         FROM positions WHERE run_id = $1 AND symbol = $2 FOR UPDATE`,
        [this.runId, symbolKey],
      );
      const posRow = posRes.rows[0];

      const lockedPositions: Record<string, PositionState> = {};
      let dbSymInv = 0;
      let dbSymAvgCost = 0;
      let dbSymRealized = 0;
      let dbSymMtm = 0;
      let dbSymLastMid = Number(fill?.mid_price_at_fill ?? 100);
      if (posRow) {
        dbSymInv = Number(posRow.inventory);
        dbSymAvgCost = Number(posRow.avg_cost);
        dbSymRealized = Number(posRow.realized_pnl);
        dbSymMtm = Number(posRow.mtm_pnl);
        dbSymLastMid = Number(posRow.last_mid);
        const liveMid = this.latestBooks[posRow.symbol]?.mid_price ?? dbSymLastMid;
        const liveMtm = dbSymInv !== 0 ? Number(((liveMid - dbSymAvgCost) * dbSymInv).toFixed(6)) : 0;
        lockedPositions[posRow.symbol] = {
          symbol: posRow.symbol,
          inventory: dbSymInv,
          avgCost: dbSymAvgCost,
          realizedPnl: dbSymRealized,
          mtmPnl: liveMtm,
          lastMid: liveMid,
        };
      }

      const allocNotional = Number(posRow?.allocated_notional ?? 0);
      const allocLossBudget = Number(posRow?.allocated_loss_budget ?? 0);
      const peakSymPnl = Number(posRow?.peak_sym_pnl ?? 0);
      const symPos = lockedPositions[symbolKey];
      const liveSymPnl = symPos ? symPos.realizedPnl + symPos.mtmPnl : 0;
      const symDrawdownFromPeak = Math.max(0, peakSymPnl - liveSymPnl);

      const deltaQty =
        fill?.side === 'BUY' && Number.isInteger(fill?.quantity)
          ? fill.quantity
          : fill?.side === 'SELL' && Number.isInteger(fill?.quantity)
            ? -fill.quantity
            : 0;
      const projInv = dbSymInv + deltaQty;
      const isRiskReducing = Math.abs(projInv) < Math.abs(dbSymInv);
      const projSymNotional =
        typeof fill?.fill_price === 'number' && Number.isFinite(fill.fill_price)
          ? Math.abs(projInv * fill.fill_price)
          : Infinity;

      const fitsFastSlice =
        otherMtmDelta === 0 &&
        otherNotionalDelta === 0 &&
        allocNotional > 0 &&
        (isRiskReducing || projSymNotional <= allocNotional) &&
        symDrawdownFromPeak <= allocLossBudget;

      // Conservative portfolio check on fast path: if not in slice or cross-symbol drift exists, escalate cleanly to Global TX
      if (!fitsFastSlice) {
        return {
          needsGlobal: true as const,
          accepted: false,
          deduplicated: false,
          orderId,
          tradeId: safeTradeId,
          triggerKillSwitch: false,
          adaptiveSpreadMult: 1.0,
          violations: [] as ViolationRecord[],
          inventoryAfter: dbSymInv,
          lockedPositions: {} as Record<string, PositionState>,
          totalEquityPnl: dbRunPnl,
          peakEquityPnl: peakRunPnl,
          runLocked: runHalted,
          haltReason: rv.halt_reason,
        };
      }

      const totalEqConservative = Math.min(dbRunPnl, liveSymPnl);
      const evalNowMs = this.nowMsFn();
      internalQueueDelayMs = Number(Math.max(0, evalNowMs - ingressNowMs).toFixed(3));
      const evalRes = this.validator.evaluateFill(fill, {
        runId: this.runId,
        positions: lockedPositions,
        chaos: this.chaos,
        halted: runHalted,
        totalEquityPnl: totalEqConservative,
        peakEquityPnl: Math.max(peakRunPnl, totalEqConservative),
        rollingToxicFillRate: rolling.toxicFillRate,
        settledSampleCount: rolling.settledCount,
        telemetryStale: rolling.telemetryStale,
        symbolTelemetryStale: symbolKey ? rolling.staleSymbols.includes(symbolKey) : false,
        externalGrossNotional: 0,
        instrumentRegistry: this.instrumentRegistry,
        ingressNowMs,
        gatewayNowMs: evalNowMs,
      });

      if (evalRes.triggerKillSwitch) {
        // Triggering global kill switch requires exclusive engine_runs FOR UPDATE lock
        return {
          needsGlobal: true as const,
          accepted: false,
          deduplicated: false,
          orderId,
          tradeId: safeTradeId,
          triggerKillSwitch: false,
          adaptiveSpreadMult: 1.0,
          violations: [] as ViolationRecord[],
          inventoryAfter: dbSymInv,
          lockedPositions: {} as Record<string, PositionState>,
          totalEquityPnl: dbRunPnl,
          peakEquityPnl: peakRunPnl,
          runLocked: runHalted,
          haltReason: rv.halt_reason,
        };
      }

      if (!evalRes.allowed) {
        return persistRejectionTx(
          tx,
          evalRes,
          dbRunPnl,
          peakRunPnl,
          lockedPositions,
          Number(rv.initial_capital),
          rv.halt_reason,
          runHalted,
        );
      }

      const basePos: PositionState = lockedPositions[fill.symbol] ?? {
        symbol: fill.symbol,
        inventory: 0,
        avgCost: fill.fill_price,
        realizedPnl: 0,
        mtmPnl: 0,
        lastMid: fill.mid_price_at_fill,
      };
      const candidatePos: PositionState = { ...basePos };
      const { inventoryAfter, realizedDelta } = this.computePositionTransition(candidatePos, fill);
      const writeOut = await writeAcceptedMultiCteTx(tx, candidatePos, inventoryAfter, realizedDelta);
      if (!writeOut.won) {
        return {
          needsGlobal: false as const,
          accepted: true,
          deduplicated: true,
          orderId,
          tradeId: writeOut.winnerTradeId ?? fill.trade_id,
          triggerKillSwitch: false,
          adaptiveSpreadMult: evalRes.adaptiveSpreadMult,
          violations: [] as ViolationRecord[],
          inventoryAfter: writeOut.winnerInv ?? basePos.inventory,
          lockedPositions,
          totalEquityPnl: dbRunPnl,
          peakEquityPnl: peakRunPnl,
          runLocked: runHalted,
          haltReason: rv.halt_reason,
        };
      }

      lockedPositions[fill.symbol] = candidatePos;
      const approxTotalPnl = dbRunPnl - (dbSymRealized + dbSymMtm) + (candidatePos.realizedPnl + candidatePos.mtmPnl);
      return {
        needsGlobal: false as const,
        accepted: true,
        deduplicated: false,
        orderId,
        tradeId: fill.trade_id,
        triggerKillSwitch: false,
        adaptiveSpreadMult: evalRes.adaptiveSpreadMult,
        violations: evalRes.violations,
        inventoryAfter,
        lockedPositions,
        totalEquityPnl: approxTotalPnl,
        peakEquityPnl: Math.max(peakRunPnl, approxTotalPnl),
        runLocked: runHalted,
        haltReason: rv.halt_reason,
      };
    });

    // Attempt 2: Global portfolio transaction (strict DAG lock order: engine_runs FOR UPDATE -> ordered positions FOR UPDATE)
    if (txResult.needsGlobal) {
      txResult = await this.db.withTransaction(async (tx) => {
        const runRes = await tx.query<DbRunRow>(
          `SELECT status, halted, halt_reason, initial_capital, peak_equity, current_equity
           FROM engine_runs WHERE run_id = $1 FOR UPDATE`,
          [this.runId],
        );
        const runRow = runRes.rows[0];
        if (!runRow) {
          throw new Error(`engine_run ${this.runId} not found`);
        }

        const posRes = await tx.query<DbPositionRow>(
          `SELECT symbol, inventory, avg_cost, realized_pnl, mtm_pnl, last_mid,
                  allocated_notional, allocated_loss_budget
           FROM positions WHERE run_id = $1 ORDER BY symbol ASC FOR UPDATE`,
          [this.runId],
        );

        const lockedPositions: Record<string, PositionState> = {};
        const allocBySym: Record<string, number> = {};
        let realizedTotal = 0;
        let mtmTotal = 0;
        let grossNotionalCommitted = 0;
        for (const r of posRes.rows) {
          const lastMid = this.latestBooks[r.symbol]?.mid_price ?? Number(r.last_mid);
          const inv = Number(r.inventory);
          const avgCost = Number(r.avg_cost);
          const realizedPnl = Number(r.realized_pnl);
          const mtmPnl = inv !== 0 ? Number(((lastMid - avgCost) * inv).toFixed(6)) : 0;
          lockedPositions[r.symbol] = {
            symbol: r.symbol,
            inventory: inv,
            avgCost,
            realizedPnl,
            mtmPnl,
            lastMid,
          };
          allocBySym[r.symbol] = Number(r.allocated_notional ?? 0);
          realizedTotal += realizedPnl;
          mtmTotal += mtmPnl;
          grossNotionalCommitted += Math.abs(inv * lastMid);
        }

        const totalEquityPnl = realizedTotal + mtmTotal;
        const peakEquityPnl = Math.max(
          this.peakEquityPnl,
          Number(runRow.peak_equity) - Number(runRow.initial_capital),
          totalEquityPnl,
        );
        const runHalted = Boolean(runRow.halted) || runRow.status === 'LOCKED';

        if (orderId) {
          const verdRes = await tx.query<DbVerdictRow>(
            `SELECT accepted, trade_id, inventory_after, violations_json
             FROM order_verdicts WHERE order_id = $1`,
            [orderId],
          );
          const existingVerdict = verdRes.rows[0];
          if (existingVerdict) {
            const cachedViolations =
              typeof existingVerdict.violations_json === 'string'
                ? (JSON.parse(existingVerdict.violations_json) as ViolationRecord[])
                : existingVerdict.violations_json;
            return {
              needsGlobal: false as const,
              accepted: Boolean(existingVerdict.accepted),
              deduplicated: true,
              orderId,
              tradeId: String(existingVerdict.trade_id),
              triggerKillSwitch: false,
              adaptiveSpreadMult: this.adaptiveSpreadMult,
              violations: cachedViolations,
              inventoryAfter: Number(existingVerdict.inventory_after),
              lockedPositions,
              totalEquityPnl,
              peakEquityPnl,
              runLocked: runHalted,
              haltReason: runRow.halt_reason,
            };
          }
        }

        const evalNowMs = this.nowMsFn();
        internalQueueDelayMs = Number(Math.max(0, evalNowMs - ingressNowMs).toFixed(3));
        const evalRes = this.validator.evaluateFill(fill, {
          runId: this.runId,
          positions: lockedPositions,
          chaos: this.chaos,
          halted: runHalted,
          totalEquityPnl,
          peakEquityPnl,
          rollingToxicFillRate: rolling.toxicFillRate,
          settledSampleCount: rolling.settledCount,
          telemetryStale: rolling.telemetryStale,
          symbolTelemetryStale: symbolKey ? rolling.staleSymbols.includes(symbolKey) : false,
          instrumentRegistry: this.instrumentRegistry,
          ingressNowMs,
          gatewayNowMs: evalNowMs,
        });

        if (!evalRes.allowed) {
          return persistRejectionTx(
            tx,
            evalRes,
            totalEquityPnl,
            peakEquityPnl,
            lockedPositions,
            Number(runRow.initial_capital),
            runRow.halt_reason,
            runHalted,
          );
        }

        const basePos: PositionState = lockedPositions[fill.symbol] ?? {
          symbol: fill.symbol,
          inventory: 0,
          avgCost: fill.fill_price,
          realizedPnl: 0,
          mtmPnl: 0,
          lastMid: fill.mid_price_at_fill,
        };
        const candidatePos: PositionState = { ...basePos };
        const { inventoryAfter, realizedDelta } = this.computePositionTransition(candidatePos, fill);
        const writeOut = await writeAcceptedMultiCteTx(tx, candidatePos, inventoryAfter, realizedDelta);
        if (!writeOut.won) {
          return {
            needsGlobal: false as const,
            accepted: true,
            deduplicated: true,
            orderId,
            tradeId: writeOut.winnerTradeId ?? fill.trade_id,
            triggerKillSwitch: false,
            adaptiveSpreadMult: evalRes.adaptiveSpreadMult,
            violations: [] as ViolationRecord[],
            inventoryAfter: writeOut.winnerInv ?? basePos.inventory,
            lockedPositions,
            totalEquityPnl,
            peakEquityPnl,
            runLocked: runHalted,
            haltReason: runRow.halt_reason,
          };
        }

        lockedPositions[fill.symbol] = candidatePos;

        // Rebalance unused notional slices cleanly while preserving SUM(allocated_notional) <= maxNotionalExposure
        const newTargetNotional = Math.abs(candidatePos.inventory * candidatePos.lastMid);
        if (newTargetNotional > (allocBySym[fill.symbol] ?? 0)) {
          let totalUsedOther = 0;
          for (const [s, p] of Object.entries(lockedPositions)) {
            if (s !== fill.symbol) totalUsedOther += Math.abs(p.inventory * p.lastMid);
          }
          const remBudget = Math.max(0, this.validator.config.maxNotionalExposure - newTargetNotional);
          const otherSyms = Object.keys(lockedPositions).filter((s) => s !== fill.symbol);
          const extraOtherHeadroom = Math.max(0, remBudget - totalUsedOther);
          const perOtherExtra = otherSyms.length > 0 ? extraOtherHeadroom / otherSyms.length : 0;
          await tx.query(
            `UPDATE positions SET allocated_notional = $3 WHERE run_id = $1 AND symbol = $2`,
            [this.runId, fill.symbol, Number(newTargetNotional.toFixed(4))],
          );
          for (const s of otherSyms) {
            const p = lockedPositions[s]!;
            const nextAlloc = Number((Math.abs(p.inventory * p.lastMid) + perOtherExtra).toFixed(4));
            await tx.query(
              `UPDATE positions SET allocated_notional = $3 WHERE run_id = $1 AND symbol = $2`,
              [this.runId, s, nextAlloc],
            );
          }
        }

        let updatedTotalPnl = 0;
        let updatedGrossNotional = 0;
        for (const p of Object.values(lockedPositions)) {
          updatedTotalPnl += p.realizedPnl + p.mtmPnl;
          updatedGrossNotional += Math.abs(p.inventory * p.lastMid);
        }
        const nextPeakPnl = Math.max(peakEquityPnl, updatedTotalPnl);
        await tx.query(
          `UPDATE engine_runs
           SET current_equity = $2,
               peak_equity = GREATEST(peak_equity, $3),
               gross_notional = $4
           WHERE run_id = $1`,
          [
            this.runId,
            Number(runRow.initial_capital) + updatedTotalPnl,
            Number(runRow.initial_capital) + nextPeakPnl,
            Number(updatedGrossNotional.toFixed(4)),
          ],
        );

        return {
          needsGlobal: false as const,
          accepted: true,
          deduplicated: false,
          orderId,
          tradeId: fill.trade_id,
          triggerKillSwitch: false,
          adaptiveSpreadMult: evalRes.adaptiveSpreadMult,
          violations: evalRes.violations,
          inventoryAfter,
          lockedPositions,
          totalEquityPnl: updatedTotalPnl,
          peakEquityPnl: nextPeakPnl,
          runLocked: runHalted,
          haltReason: runRow.halt_reason,
        };
      });
    }

    // Sync in-memory read cache strictly AFTER PostgreSQL COMMIT succeeds
    Object.assign(this.positions, txResult.lockedPositions);
    for (const [sym, p] of Object.entries(txResult.lockedPositions)) {
      this.lastCommittedMtm[sym] = p.mtmPnl;
      this.lastCommittedNotional[sym] = Math.abs(p.inventory * p.lastMid);
    }
    this.peakEquityPnl = Math.max(this.peakEquityPnl, txResult.peakEquityPnl);
    this.adaptiveSpreadMult = Math.max(1.0, txResult.adaptiveSpreadMult);

    const newlyLocked = (txResult.runLocked || txResult.triggerKillSwitch) && !wasHaltedBeforeTx;
    if (txResult.runLocked || txResult.triggerKillSwitch) {
      this.halted = true;
      this.dbLocked = true;
      this.haltReason = txResult.haltReason ?? this.haltReason ?? 'MAX_DRAWDOWN_KILL_SWITCH';
    }

    for (const v of txResult.violations) {
      this.recentViolations.unshift(v);
      if (this.recentViolations.length > 100) this.recentViolations.length = 100;
    }

    if (txResult.accepted && !txResult.deduplicated) {
      this.totalAcceptedTrades += 1;
      const baselineMids: Record<string, number> = {};
      for (const [sym, p] of Object.entries(txResult.lockedPositions)) {
        baselineMids[sym] = p.lastMid;
      }
      this.regret.registerFill(fill, baselineMids);
      this.recordHeatmapFill(fill.ts_ms, fill.symbol);
    } else if (!txResult.accepted && !txResult.deduplicated) {
      this.totalRejectedTrades += 1;
    }

    let feedbackDelivered: boolean | undefined;
    const latestRolling = this.regret.getRollingMetrics(
      30,
      this.nowMsFn(),
      this.validator.config.toxicMinSamples,
    );
    if (newlyLocked) {
      feedbackDelivered = await this.flushPolicyOutbox({
        syncHttpFallback: true,
        forceHttpRetry: true,
      });
      this.broadcast({
        type: 'TICK_UPDATE',
        payload: this.buildSnapshot(),
        newViolations: txResult.violations,
        regretUpdates: [],
      });
    } else if (
      this.policyFeedbackPendingRetry ||
      (this.halted && !txResult.accepted && !txResult.deduplicated)
    ) {
      const flushed = await this.flushPolicyOutbox({
        syncHttpFallback: this.halted,
      });
      feedbackDelivered =
        flushed ||
        (await this.sendPolicyFeedback(
          txResult.accepted ? [] : [txResult.tradeId],
          latestRolling.toxicFillRate,
          { syncHttpFallback: this.halted },
        ));
    }

    return {
      accepted: txResult.accepted,
      deduplicated: txResult.deduplicated,
      orderId: txResult.orderId,
      tradeId: txResult.tradeId,
      triggerKillSwitch: txResult.triggerKillSwitch,
      adaptiveSpreadMult: txResult.adaptiveSpreadMult,
      violations: txResult.violations,
      inventoryAfter: txResult.inventoryAfter,
      internalQueueDelayMs,
      ...(feedbackDelivered !== undefined ? { feedbackDelivered } : {}),
    };
  }

  public async processTickEnvelope(env: TickEnvelope): Promise<{
    acceptedIds: string[];
    rejectedIds: string[];
    violations: ViolationRecord[];
  }> {
    if (
      this.configHash !== '' &&
      env.config_hash !== undefined &&
      env.config_hash !== '' &&
      env.config_hash !== this.configHash
    ) {
      const violation: ViolationRecord = {
        violation_id: uuidv4(),
        run_id: this.runId,
        rule_code: 'CONFIG_HASH_MISMATCH',
        severity: 'CRITICAL',
        symbol: 'SYSTEM',
        proposed_side: null,
        proposed_qty: null,
        proposed_price: null,
        metric_value: 1,
        threshold_value: 0,
        action_taken: 'REJECT_TRADE',
        details: {
          gateway_config_hash: this.configHash,
          quant_config_hash: env.config_hash,
          seq: env.seq,
        },
        created_at: new Date().toISOString(),
      };
      await this.db.withTransaction(async (tx) => {
        await this.persistViolationTx(tx, violation);
      });
      this.recentViolations.unshift(violation);
      if (this.recentViolations.length > 100) this.recentViolations.length = 100;
      const rejectedIds = env.fill_proposals.map((f) => f.trade_id);
      this.totalRejectedTrades += rejectedIds.length;
      await this.sendPolicyFeedback(rejectedIds, this.regret.getRollingMetrics().toxicFillRate, {
        syncHttpFallback: this.halted,
      });
      return { acceptedIds: [], rejectedIds, violations: [violation] };
    }

    const isFreshSeq = env.seq >= this.lastSeq;
    this.lastSeq = Math.max(this.lastSeq, env.seq);
    this.tickCounter += 1;
    if (isFreshSeq) {
      this.chaos = env.chaos;
      this.lastQueueLagMs = env.queue_lag_ms;
      this.droppedTicksTotal += env.dropped_ticks_delta;
      this.streamBacklog = env.stream_backlog ?? 0;
      if (env.strategy_profile) {
        this.latestStrategyProfile = env.strategy_profile;
      }
      if ('phase3_state' in env) {
        this.latestPhase3State = env.phase3_state ?? null;
      }
      if (env.portfolio_dv01) {
        this.latestPortfolioDv01 = env.portfolio_dv01;
      }

      for (const book of env.books) {
        this.latestBooks[book.symbol] = book;
        const pos = this.positions[book.symbol];
        if (pos) {
          pos.lastMid = book.mid_price;
          pos.mtmPnl = pos.inventory !== 0 ? Number(((book.mid_price - pos.avgCost) * pos.inventory).toFixed(6)) : 0;
        }
      }

      for (const quote of env.quotes) {
        this.latestQuotes[quote.symbol] = quote;
      }
    }

    // Check mark-to-market drawdown even on ticks with zero new fills (Scenario A: Flash Crash)
    await this.checkMarkToMarketDrawdown(env.ts_ms);

    if (this.tickCounter % 5 === 0) {
      for (const q of env.quotes) {
        await this.db.query(
          `INSERT INTO quotes (
            quote_id, run_id, seq, symbol, bid_price, ask_price, bid_size, ask_size,
            reservation_price, fair_value, spread_bps, inventory, volatility_annual, quote_age_ms, status
          ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
          ON CONFLICT (quote_id) DO NOTHING`,
          [
            q.quote_id,
            this.runId,
            q.seq,
            q.symbol,
            q.bid_price,
            q.ask_price,
            q.bid_size,
            q.ask_size,
            q.reservation_price,
            q.fair_value,
            q.spread_bps,
            q.inventory,
            q.volatility_annual,
            q.quote_age_ms,
            q.status,
          ],
        );
      }
    }

    const acceptedIds: string[] = [];
    const rejectedIds: string[] = [];
    const newViolations: ViolationRecord[] = [];
    const envelopeIngressNowMs = this.nowMsFn();

    for (const fill of env.fill_proposals) {
      const res = await this.submitFillAtomic(fill, envelopeIngressNowMs);
      newViolations.push(...res.violations);
      if (res.accepted) {
        acceptedIds.push(fill.trade_id);
      } else {
        rejectedIds.push(fill.trade_id);
      }
    }

    const settledUpdates = await this.regret.advanceWithTick(env.ts_ms, env.mid_prices, this.db);
    for (const obs of settledUpdates) {
      if (obs.markout_500ms_bps !== null && obs.status !== 'PENDING') {
        const tsMs = Date.parse(obs.fill_time);
        this.recordHeatmapSettled(obs.trade_id, tsMs, obs.symbol, obs.is_toxic_fill, obs.markout_500ms_bps);
      }
    }

    const totals = this.computePnlTotals();
    this.peakEquityPnl = Math.max(this.peakEquityPnl, totals.totalPnl);
    const rolling = this.regret.getRollingMetrics(
      30,
      env.ts_ms,
      this.validator.config.toxicMinSamples,
    );

    if (this.policyFeedbackPendingRetry || this.halted) {
      await this.flushPolicyOutbox({
        syncHttpFallback: this.halted || this.policyFeedbackPendingRetry,
      });
    }

    if (
      rejectedIds.length > 0 ||
      this.halted ||
      this.policyFeedbackPendingRetry ||
      this.adaptiveSpreadMult > 1.0 ||
      this.tickCounter % 10 === 0
    ) {
      await this.sendPolicyFeedback(rejectedIds, rolling.toxicFillRate, {
        syncHttpFallback: this.halted || this.policyFeedbackPendingRetry,
      });
    }

    this.pnlHistory.push({
      tsMs: env.ts_ms,
      realizedPnl: totals.realizedPnl,
      mtmPnl: totals.mtmPnl,
      totalPnl: totals.totalPnl,
      cumulativeRegret: rolling.cumulativeRegret,
      toxicFillRate: rolling.toxicFillRate,
      queueLagMs: env.queue_lag_ms,
    });
    if (this.pnlHistory.length > 180) {
      this.pnlHistory.shift();
    }

    if (this.tickCounter % 10 === 0) {
      await this.db.query(
        `INSERT INTO telemetry_snapshots (
          snapshot_id, run_id, total_realized_pnl, total_mtm_pnl, cumulative_regret,
          gross_notional, toxic_fill_rate, avg_markout_500ms_bps, queue_lag_ms, dropped_ticks, engine_halted
        ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)`,
        [
          uuidv4(),
          this.runId,
          totals.realizedPnl,
          totals.mtmPnl,
          rolling.cumulativeRegret,
          totals.grossNotional,
          rolling.toxicFillRate,
          rolling.avgMarkout500Bps,
          this.lastQueueLagMs,
          this.droppedTicksTotal,
          this.halted,
        ],
      );
    }

    this.broadcast({
      type: 'TICK_UPDATE',
      payload: this.buildSnapshot(),
      newViolations,
      regretUpdates: settledUpdates,
    });

    return { acceptedIds, rejectedIds, violations: newViolations };
  }

  private async checkMarkToMarketDrawdown(tsMs: number): Promise<void> {
    if (this.halted) return;
    const totals = this.computePnlTotals();
    const peakCap = Math.max(
      this.validator.config.initialCapital,
      this.validator.config.initialCapital + this.peakEquityPnl,
    );
    const currCap = this.validator.config.initialCapital + totals.totalPnl;
    const drawdownPct = Math.max(0, (peakCap - currCap) / peakCap);

    if (drawdownPct > this.validator.config.maxDrawdownPct) {
      const violation: ViolationRecord = {
        violation_id: uuidv4(),
        run_id: this.runId,
        rule_code: 'MAX_DRAWDOWN_KILL_SWITCH',
        severity: 'CRITICAL',
        symbol: 'PORTFOLIO',
        proposed_side: null,
        proposed_qty: null,
        proposed_price: null,
        metric_value: Number((drawdownPct * 100).toFixed(4)),
        threshold_value: Number((this.validator.config.maxDrawdownPct * 100).toFixed(4)),
        action_taken: 'KILL_SWITCH',
        details: {
          peak_capital: Number(peakCap.toFixed(2)),
          current_capital: Number(currCap.toFixed(2)),
          ts_ms: tsMs,
        },
        created_at: new Date().toISOString(),
      };

      const rollingMtm = this.regret.getRollingMetrics(
        30,
        this.nowMsFn(),
        this.validator.config.toxicMinSamples,
      );
      await this.db.withTransaction(async (tx) => {
        await tx.query(
          `UPDATE engine_runs
           SET status = 'LOCKED', halted = TRUE, halt_reason = $2, locked_at = NOW(), current_equity = $3
           WHERE run_id = $1`,
          [this.runId, 'MAX_DRAWDOWN_KILL_SWITCH', currCap],
        );
        await this.persistViolationTx(tx, violation);
        const outboxPayload = this.buildPolicyFeedbackPayload({
          halted: true,
          haltReason: 'MAX_DRAWDOWN_KILL_SWITCH',
          toxicFillRate: rollingMtm.toxicFillRate,
          adaptiveSpreadMult: this.adaptiveSpreadMult,
          rejectedTradeIds: [],
          syncedInventories: Object.fromEntries(
            Object.entries(this.positions).map(([s, p]) => [s, p.inventory]),
          ),
        });
        await this.enqueuePolicyOutboxTx(tx, outboxPayload);
      });

      this.halted = true;
      this.dbLocked = true;
      this.haltReason = 'MAX_DRAWDOWN_KILL_SWITCH';
      this.recentViolations.unshift(violation);
      if (this.recentViolations.length > 100) this.recentViolations.length = 100;
      await this.flushPolicyOutbox({
        syncHttpFallback: true,
        forceHttpRetry: true,
      });
    }
  }

  private computePositionTransition(
    pos: PositionState,
    fill: FillProposal,
  ): { inventoryAfter: number; realizedDelta: number } {
    const signedQty = fill.side === 'BUY' ? fill.quantity : -fill.quantity;
    const prevInv = pos.inventory;
    const newInv = prevInv + signedQty;
    let realizedDelta = 0;

    if (prevInv === 0 || Math.sign(prevInv) === Math.sign(signedQty)) {
      const totalAbs = Math.abs(prevInv) + Math.abs(signedQty);
      pos.avgCost =
        (Math.abs(prevInv) * pos.avgCost + Math.abs(signedQty) * fill.fill_price) / totalAbs;
    } else {
      const closedQty = Math.min(Math.abs(prevInv), Math.abs(signedQty));
      realizedDelta =
        prevInv > 0
          ? (fill.fill_price - pos.avgCost) * closedQty
          : (pos.avgCost - fill.fill_price) * closedQty;
      pos.realizedPnl = Number((pos.realizedPnl + realizedDelta).toFixed(6));

      if (newInv === 0) {
        pos.avgCost = 0;
      } else if (Math.sign(newInv) !== Math.sign(prevInv)) {
        pos.avgCost = fill.fill_price;
      }
    }

    pos.inventory = newInv;
    pos.lastMid = fill.mid_price_at_fill;
    pos.mtmPnl = newInv !== 0 ? Number(((pos.lastMid - pos.avgCost) * newInv).toFixed(6)) : 0;

    return {
      inventoryAfter: newInv,
      realizedDelta: Number(realizedDelta.toFixed(6)),
    };
  }

  private computePnlTotals(): {
    realizedPnl: number;
    mtmPnl: number;
    totalPnl: number;
    grossNotional: number;
  } {
    let realizedPnl = 0;
    let mtmPnl = 0;
    let grossNotional = 0;
    for (const pos of Object.values(this.positions)) {
      realizedPnl += pos.realizedPnl;
      mtmPnl += pos.mtmPnl;
      grossNotional += Math.abs(pos.inventory * (pos.lastMid || 100));
    }
    return {
      realizedPnl: Number(realizedPnl.toFixed(4)),
      mtmPnl: Number(mtmPnl.toFixed(4)),
      totalPnl: Number((realizedPnl + mtmPnl).toFixed(4)),
      grossNotional: Number(grossNotional.toFixed(2)),
    };
  }

  private recordHeatmapFill(tsMs: number, symbol: string): void {
    const bucketTs = Math.floor(tsMs / 5000) * 5000;
    let symMap = this.heatmapBuckets.get(bucketTs);
    if (!symMap) {
      symMap = new Map();
      this.heatmapBuckets.set(bucketTs, symMap);
    }
    const entry = symMap.get(symbol) ?? {
      totalFills: 0,
      toxicFills: 0,
      sumMarkoutBps: 0,
      markoutCount: 0,
    };
    entry.totalFills += 1;
    symMap.set(symbol, entry);

    if (this.heatmapBuckets.size > 24) {
      const oldest = Math.min(...this.heatmapBuckets.keys());
      this.heatmapBuckets.delete(oldest);
    }
  }

  private recordHeatmapSettled(
    tradeId: string,
    tsMs: number,
    symbol: string,
    isToxic: boolean,
    markoutBps: number,
  ): void {
    if (this.heatmapSettledTradeIds.has(tradeId)) return;
    this.heatmapSettledTradeIds.add(tradeId);
    if (this.heatmapSettledTradeIds.size > 600) {
      const first = this.heatmapSettledTradeIds.values().next().value;
      if (first) this.heatmapSettledTradeIds.delete(first);
    }
    const bucketTs = Math.floor(tsMs / 5000) * 5000;
    const symMap = this.heatmapBuckets.get(bucketTs);
    if (!symMap) return;
    const entry = symMap.get(symbol);
    if (!entry) return;
    if (isToxic) entry.toxicFills += 1;
    entry.sumMarkoutBps += markoutBps;
    entry.markoutCount += 1;
  }

  private buildHeatmap(): HeatmapCell[] {
    const sortedBuckets = Array.from(this.heatmapBuckets.keys()).sort((a, b) => a - b).slice(-12);
    const cells: HeatmapCell[] = [];
    for (const bucketTs of sortedBuckets) {
      const symMap = this.heatmapBuckets.get(bucketTs);
      if (!symMap) continue;
      const label = new Date(bucketTs).toISOString().slice(11, 19);
      for (const sym of Object.keys(this.instrumentRegistry)) {
        const entry = symMap.get(sym);
        const total = entry?.totalFills ?? 0;
        const toxic = entry?.toxicFills ?? 0;
        cells.push({
          bucketLabel: label,
          bucketTs,
          symbol: sym,
          totalFills: total,
          toxicFills: toxic,
          toxicRate: total > 0 ? Number((toxic / total).toFixed(3)) : 0,
          avgMarkoutBps:
            entry && entry.markoutCount > 0
              ? Number((entry.sumMarkoutBps / entry.markoutCount).toFixed(2))
              : 0,
        });
      }
    }
    return cells;
  }

  private async persistViolationTx(tx: DbExecutor, v: ViolationRecord): Promise<void> {
    const safeSym = String(v.symbol ?? 'UNKNOWN').slice(0, 32) || 'UNKNOWN';
    const safeSide =
      v.proposed_side !== null && v.proposed_side !== undefined
        ? String(v.proposed_side).slice(0, 8)
        : null;
    const safeQty =
      v.proposed_qty !== null &&
      v.proposed_qty !== undefined &&
      Number.isInteger(v.proposed_qty) &&
      v.proposed_qty >= -2147483648 &&
      v.proposed_qty <= 2147483647
        ? v.proposed_qty
        : null;
    const safePrice =
      v.proposed_price !== null &&
      v.proposed_price !== undefined &&
      Number.isFinite(v.proposed_price) &&
      Math.abs(v.proposed_price) < 1e11
        ? v.proposed_price
        : null;
    const safeMetric =
      Number.isFinite(v.metric_value) && Math.abs(v.metric_value) < 1e11 ? v.metric_value : 0;
    const safeThreshold =
      Number.isFinite(v.threshold_value) && Math.abs(v.threshold_value) < 1e11
        ? v.threshold_value
        : 0;

    await tx.query(
      `INSERT INTO invariant_violations (
        violation_id, run_id, rule_code, severity, symbol, proposed_side,
        proposed_qty, proposed_price, metric_value, threshold_value, action_taken, details, created_at
      ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)`,
      [
        v.violation_id,
        v.run_id,
        v.rule_code,
        v.severity,
        safeSym,
        safeSide,
        safeQty,
        safePrice,
        safeMetric,
        safeThreshold,
        v.action_taken,
        JSON.stringify(v.details),
        v.created_at,
      ],
    );
  }

  public getFeedbackDeliveryState(): {
    pendingRetry: boolean;
    lastError: string | null;
    attempts: number;
    failures: number;
  } {
    return {
      pendingRetry: this.policyFeedbackPendingRetry,
      lastError: this.lastFeedbackDeliveryError,
      attempts: this.feedbackAttempts,
      failures: this.feedbackFailures,
    };
  }

  public async getOutboxStats(): Promise<{ pending: number; delivered: number; failed: number }> {
    const res = await this.db.query<{ status: string; cnt: string | number }>(
      `SELECT status, COUNT(*)::int AS cnt FROM policy_outbox WHERE run_id = $1 GROUP BY status`,
      [this.runId],
    );
    let pending = 0;
    let delivered = 0;
    let failed = 0;
    for (const row of res.rows) {
      const cnt = Number(row.cnt ?? 0);
      if (row.status === 'PENDING') pending = cnt;
      else if (row.status === 'DELIVERED') delivered = cnt;
      else if (row.status === 'FAILED') failed = cnt;
    }
    this.outboxStatsCache = { pending, delivered, failed };
    return { pending, delivered, failed };
  }

  private buildPolicyFeedbackPayload(
    params: {
      halted: boolean;
      haltReason: string | null;
      toxicFillRate: number;
      adaptiveSpreadMult: number;
      rejectedTradeIds: string[];
      syncedInventories: Record<string, number>;
      resetAuthorized?: boolean;
    },
    eventId: string = uuidv4(),
  ): Record<string, unknown> {
    return {
      event_id: eventId,
      run_id: this.runId,
      halted: params.halted,
      halt_reason: params.haltReason,
      toxic_fill_rate: params.toxicFillRate,
      adaptive_spread_mult: params.adaptiveSpreadMult,
      rejected_trade_ids: params.rejectedTradeIds,
      synced_inventories: params.syncedInventories,
      reset_authorized: Boolean(params.resetAuthorized),
    };
  }

  private async enqueuePolicyOutboxTx(
    tx: DbExecutor,
    payload: Record<string, unknown>,
  ): Promise<string> {
    const eventId = typeof payload.event_id === 'string' ? payload.event_id : uuidv4();
    await tx.query(
      `INSERT INTO policy_outbox (event_id, run_id, event_type, payload_json, status, attempts)
       VALUES ($1, $2, 'POLICY_FEEDBACK', $3, 'PENDING', 0)
       ON CONFLICT (event_id) DO NOTHING`,
      [eventId, this.runId, JSON.stringify(payload)],
    );
    return eventId;
  }

  private async deliverPolicyPayload(
    feedbackPayload: Record<string, unknown>,
    options?: { syncHttpFallback?: boolean; forceHttpRetry?: boolean; httpTimeoutMs?: number },
  ): Promise<{ delivered: boolean; skippedRateLimit?: boolean; error?: string }> {
    const serialized = JSON.stringify({
      type: 'POLICY_FEEDBACK',
      payload: feedbackPayload,
    });

    this.feedbackAttempts += 1;
    let wsSent = false;
    let redisSent = false;
    let httpSent = false;
    const errors: string[] = [];

    if (this.quantWs && this.quantWs.readyState === WebSocket.OPEN) {
      try {
        this.quantWs.send(serialized);
        wsSent = true;
      } catch (err) {
        errors.push(`ws:${String(err)}`);
      }
    }

    if (this.redisPub && this.redisPub.status === 'ready') {
      try {
        await this.redisPub.xadd('aegis:stream:policy', 'MAXLEN', '~', '500', '*', 'payload', serialized);
        redisSent = true;
      } catch (err) {
        errors.push(`redis:${String(err)}`);
      }
    }

    const nowMs = Date.now();
    const canAttemptHttp =
      Boolean(options?.forceHttpRetry) || nowMs - this.lastHttpFeedbackAttemptMs >= 500;
    if (!wsSent && !redisSent && options?.syncHttpFallback && this.quantHttpUrl && canAttemptHttp) {
      this.lastHttpFeedbackAttemptMs = nowMs;
      try {
        const headers: Record<string, string> = { 'Content-Type': 'application/json' };
        if (this.adminToken) {
          headers['x-aegis-admin-token'] = this.adminToken;
        }
        const res = await fetch(`${this.quantHttpUrl}/api/policy`, {
          method: 'POST',
          headers,
          body: JSON.stringify(feedbackPayload),
          signal: AbortSignal.timeout(options?.httpTimeoutMs ?? this.httpFeedbackTimeoutMs),
        });
        if (res.ok) {
          httpSent = true;
        } else {
          errors.push(`http:${res.status}`);
        }
      } catch (err) {
        errors.push(`http:${String(err)}`);
      }
    }

    const delivered = wsSent || redisSent || httpSent;
    if (delivered) {
      this.policyFeedbackPendingRetry = false;
      this.lastFeedbackDeliveryError = null;
      return { delivered: true };
    }

    if (!canAttemptHttp && options?.syncHttpFallback) {
      return { delivered: false, skippedRateLimit: true, error: 'http_rate_limited' };
    }

    this.feedbackFailures += 1;
    const errMsg = errors.length > 0 ? errors.join('; ') : 'no_active_quant_feedback_transport';
    this.lastFeedbackDeliveryError = errMsg;
    return { delivered: false, error: errMsg };
  }

  public async flushPolicyOutbox(options?: {
    syncHttpFallback?: boolean;
    forceHttpRetry?: boolean;
    httpTimeoutMs?: number;
    maxAttempts?: number;
  }): Promise<boolean> {
    const claimed = await this.db.withTransaction(async (tx) => {
      const rowsRes = await tx.query<{
        event_id: string;
        payload_json: Record<string, unknown> | string;
        attempts: number;
      }>(
        `SELECT event_id, payload_json, attempts
         FROM policy_outbox
         WHERE run_id = $1
           AND status = 'PENDING'
           AND (locked_until IS NULL OR locked_until < NOW())
         ORDER BY created_at ASC
         LIMIT 10
         FOR UPDATE SKIP LOCKED`,
        [this.runId],
      );
      const out: Array<{ eventId: string; payload: Record<string, unknown>; attempts: number }> = [];
      for (const r of rowsRes.rows) {
        const nextAttempts = Number(r.attempts ?? 0) + 1;
        await tx.query(
          `UPDATE policy_outbox
           SET locked_by = $2,
               locked_until = NOW() + INTERVAL '5 seconds',
               attempts = $3
           WHERE event_id = $1`,
          [r.event_id, this.instanceId, nextAttempts],
        );
        const parsed =
          typeof r.payload_json === 'string'
            ? (JSON.parse(r.payload_json) as Record<string, unknown>)
            : r.payload_json;
        out.push({ eventId: String(r.event_id), payload: parsed, attempts: nextAttempts });
      }
      return out;
    });

    if (claimed.length === 0) {
      const stats = await this.getOutboxStats();
      this.policyFeedbackPendingRetry = stats.pending > 0 || stats.failed > 0;
      return stats.pending === 0 && stats.failed === 0;
    }

    const maxAttempts = options?.maxAttempts ?? 10;
    let allDelivered = true;
    for (const item of claimed) {
      const res = await this.deliverPolicyPayload(item.payload, {
        syncHttpFallback: options?.syncHttpFallback ?? true,
        forceHttpRetry: options?.forceHttpRetry ?? false,
        httpTimeoutMs: options?.httpTimeoutMs,
      });
      if (res.delivered) {
        await this.db.query(
          `UPDATE policy_outbox
           SET status = 'DELIVERED',
               delivered_at = NOW(),
               locked_by = NULL,
               locked_until = NULL,
               last_error = NULL
           WHERE event_id = $1 AND locked_by = $2`,
          [item.eventId, this.instanceId],
        );
      } else {
        allDelivered = false;
        const nextStatus = item.attempts >= maxAttempts ? 'FAILED' : 'PENDING';
        await this.db.query(
          `UPDATE policy_outbox
           SET status = $2,
               locked_by = NULL,
               locked_until = NULL,
               last_error = $3
           WHERE event_id = $1 AND locked_by = $4`,
          [item.eventId, nextStatus, res.error ?? 'delivery_failed', this.instanceId],
        );
      }
    }

    const remaining = await this.getOutboxStats();
    this.policyFeedbackPendingRetry = remaining.pending > 0 || remaining.failed > 0;
    return allDelivered && !this.policyFeedbackPendingRetry;
  }

  private async sendPolicyFeedback(
    rejectedTradeIds: string[],
    toxicFillRate: number,
    options?: { syncHttpFallback?: boolean; forceHttpRetry?: boolean; resetAuthorized?: boolean },
  ): Promise<boolean> {
    for (const tid of rejectedTradeIds) {
      if (tid) this.pendingFeedbackRejectedIds.add(tid);
    }
    const effectiveRejectedIds = Array.from(this.pendingFeedbackRejectedIds);

    const syncedInventories: Record<string, number> = {};
    for (const [sym, pos] of Object.entries(this.positions)) {
      syncedInventories[sym] = pos.inventory;
    }
    const feedbackPayload = this.buildPolicyFeedbackPayload({
      halted: this.halted,
      haltReason: this.haltReason,
      toxicFillRate,
      adaptiveSpreadMult: this.adaptiveSpreadMult,
      rejectedTradeIds: effectiveRejectedIds,
      syncedInventories,
      resetAuthorized: options?.resetAuthorized,
    });

    const result = await this.deliverPolicyPayload(feedbackPayload, options);
    if (result.delivered) {
      this.pendingFeedbackRejectedIds.clear();
      return true;
    }
    if (result.skippedRateLimit) {
      return false;
    }
    if (this.halted || options?.syncHttpFallback) {
      this.policyFeedbackPendingRetry = true;
      console.error(
        `[Gateway] POLICY_FEEDBACK delivery failed (halted=${this.halted}): ${result.error ?? 'unknown'}`,
      );
    }
    return false;
  }

  public buildSnapshot() {
    const totals = this.computePnlTotals();
    const rolling = this.regret.getRollingMetrics();
    const peakCap = Math.max(
      this.validator.config.initialCapital,
      this.validator.config.initialCapital + this.peakEquityPnl,
    );
    const currCap = this.validator.config.initialCapital + totals.totalPnl;
    const drawdownDollars = Math.max(0, Number((peakCap - currCap).toFixed(4)));
    const drawdownPct = Number(((drawdownDollars / peakCap) * 100).toFixed(2));
    const nowWall = Date.now();
    while (this.execTimestampsMs.length > 0 && nowWall - this.execTimestampsMs[0]! > 10_000) {
      this.execTimestampsMs.shift();
    }
    const throughputVerdictsPerSec = Number((this.execTimestampsMs.length / 10).toFixed(2));
    const sortedLat = [...this.execLatenciesMs].sort((a, b) => a - b);
    const pct = (p: number) =>
      sortedLat.length === 0
        ? 0
        : Number(
            sortedLat[Math.min(sortedLat.length - 1, Math.max(0, Math.ceil((p / 100) * sortedLat.length) - 1))]!.toFixed(2),
          );
    const strategyRegime = this.halted
      ? 'HALTED'
      : this.chaos.blackout_active
        ? 'BLACKOUT'
        : this.chaos.latency_ms >= 500
          ? 'HIGH_LATENCY'
          : this.chaos.vol_multiplier >= 2.0
            ? 'HIGH_VOLATILITY'
            : this.chaos.predator_aggression >= 2.0
              ? 'PREDATOR_ATTACK'
              : 'NORMAL_MM';

    return {
      runId: this.runId,
      seq: this.lastSeq,
      dataSourceMode: 'SIMULATED_QUANT' as const,
      strategyProfile: this.latestStrategyProfile,
      strategyRegime,
      phase3State: this.latestPhase3State,
      dbBackend: this.db.backend,
      dbLocked: this.dbLocked,
      redisStreamActive: this.redisStreamActive,
      streamBacklog: this.streamBacklog,
      redisPendingCount: this.redisPendingCount,
      redisDlqCount: this.redisDlqCount,
      quantConnected: this.quantWs?.readyState === WebSocket.OPEN || this.redisStreamActive,
      halted: this.halted,
      haltReason: this.haltReason,
      adaptiveSpreadMult: this.adaptiveSpreadMult,
      staleSymbols: rolling.staleSymbols,
      chaos: this.chaos,
      portfolioDv01: this.latestPortfolioDv01,
      policyConfig: this.validator.config,
      telemetry: {
        realizedPnl: totals.realizedPnl,
        mtmPnl: totals.mtmPnl,
        totalPnl: totals.totalPnl,
        peakEquityPnl: Number(this.peakEquityPnl.toFixed(4)),
        drawdownDollars,
        drawdownPct,
        grossNotional: totals.grossNotional,
        toxicFillRate: rolling.toxicFillRate,
        avgMarkout500Bps: rolling.avgMarkout500Bps,
        cumulativeRegret: rolling.cumulativeRegret,
        settledSamples: rolling.settledCount,
        queueLagMs: this.lastQueueLagMs,
        droppedTicksTotal: this.droppedTicksTotal,
        acceptedTrades: this.totalAcceptedTrades,
        rejectedTrades: this.totalRejectedTrades,
        throughputVerdictsPerSec,
        latencyP50Ms: pct(50),
        latencyP95Ms: pct(95),
        latencyP99Ms: pct(99),
        outboxPending: this.outboxStatsCache.pending,
        outboxDelivered: this.outboxStatsCache.delivered,
        outboxFailures: this.feedbackFailures,
      },
      positions: Object.values(this.positions),
      books: Object.values(this.latestBooks),
      quotes: Object.values(this.latestQuotes),
      regretLedger: this.regret.getAllObservations(40),
      violations: this.recentViolations.slice(0, 40),
      heatmap: this.buildHeatmap(),
      pnlHistory: this.pnlHistory,
    };
  }

  private broadcast(message: unknown): void {
    const payload = JSON.stringify(message);
    for (const client of this.wss.clients) {
      if (client.readyState === WebSocket.OPEN) {
        client.send(payload);
      }
    }
  }

  private isAuthorizedOperator(req: express.Request): boolean {
    if (!this.adminToken) return false;
    const headerToken = req.header('x-aegis-admin-token')?.trim() ?? '';
    const authHeader = req.header('authorization')?.trim() ?? '';
    const bearer =
      authHeader && authHeader.toLowerCase().startsWith('bearer ')
        ? authHeader.slice(7).trim()
        : '';
    const presented = headerToken || bearer;
    if (!presented) return false;
    const expectedDigest = crypto.createHash('sha256').update(this.adminToken, 'utf8').digest();
    const presentedDigest = crypto.createHash('sha256').update(presented, 'utf8').digest();
    return crypto.timingSafeEqual(expectedDigest, presentedDigest);
  }

  private buildQuantAdminHeaders(): Record<string, string> {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (this.adminToken) {
      headers['x-aegis-admin-token'] = this.adminToken;
    }
    return headers;
  }

  private registerRoutes(): void {
    this.app.get('/api/health', async (_req, res) => {
      let outbox = { pending: 0, delivered: 0, failed: 0 };
      try {
        outbox = await this.getOutboxStats();
      } catch {
        // fallback if health queried during shutdown
      }
      res.json({
        status: 'ok',
        dbBackend: this.db.backend,
        dbLocked: this.dbLocked,
        quantConnected: this.quantWs?.readyState === WebSocket.OPEN || this.redisStreamActive,
        redisStreamActive: this.redisStreamActive,
        redisPendingCount: this.redisPendingCount,
        redisDlqCount: this.redisDlqCount,
        halted: this.halted,
        seq: this.lastSeq,
        feedbackPendingRetry: this.policyFeedbackPendingRetry,
        lastFeedbackDeliveryError: this.lastFeedbackDeliveryError,
        outbox,
      });
    });

    this.app.get('/api/snapshot', (_req, res) => {
      res.json(this.buildSnapshot());
    });

    this.app.post('/api/trades', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for trade submission.' });
        return;
      }
      try {
        if (!req.body || typeof req.body !== 'object' || Array.isArray(req.body)) {
          res.status(422).json({
            accepted: false,
            deduplicated: false,
            violations: [
              {
                rule_code: 'INVALID_INPUT',
                severity: 'BREACH',
                action_taken: 'REJECT_TRADE',
                details: { reason: 'Malformed JSON object body' },
              },
            ],
          });
          return;
        }
        const ingressNowMs = this.nowMsFn();
        const fill = req.body as FillProposal;
        const result = await this.submitFillAtomic(fill, ingressNowMs);
        res.status(result.accepted ? 201 : 422).json(result);
      } catch (err) {
        res.status(500).json({ error: String(err) });
      }
    });

    this.app.post('/api/strategy/profile', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for strategy profile change.' });
        return;
      }
      const requested = String((req.body as { strategy_profile?: unknown })?.strategy_profile ?? '').trim();
      if (requested !== 'phase2_baseline' && requested !== 'phase3_adaptive') {
        res.status(400).json({ error: 'strategy_profile must be phase2_baseline or phase3_adaptive' });
        return;
      }
      try {
        const response = await fetch(`${this.quantHttpUrl}/api/strategy/profile`, {
          method: 'POST',
          headers: this.buildQuantAdminHeaders(),
          body: JSON.stringify({ strategy_profile: requested }),
          signal: AbortSignal.timeout(this.httpFeedbackTimeoutMs),
        });
        const data = (await response.json()) as { ok?: boolean; strategy_profile?: StrategyProfile; error?: string };
        if (!response.ok) {
          res.status(response.status).json(data);
          return;
        }
        if (data.strategy_profile === 'phase2_baseline' || data.strategy_profile === 'phase3_adaptive') {
          this.latestStrategyProfile = data.strategy_profile;
          if (data.strategy_profile === 'phase2_baseline') {
            this.latestPhase3State = null;
          }
        }
        this.broadcast({ type: 'SNAPSHOT', payload: this.buildSnapshot() });
        res.json({ ok: true, strategy_profile: this.latestStrategyProfile });
      } catch (err) {
        res.status(502).json({ error: `Quant strategy profile update unavailable: ${String(err)}` });
      }
    });

    this.app.post('/api/chaos', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for chaos control.' });
        return;
      }
      try {
        const body = (req.body ?? {}) as Partial<ChaosConfig>;
        const latencyMs =
          body.latency_ms !== undefined ? Number(body.latency_ms) : this.chaos.latency_ms;
        const packetLossPct =
          body.packet_loss_pct !== undefined
            ? Number(body.packet_loss_pct)
            : this.chaos.packet_loss_pct;
        const volMult =
          body.vol_multiplier !== undefined
            ? Number(body.vol_multiplier)
            : this.chaos.vol_multiplier;
        const predAgg =
          body.predator_aggression !== undefined
            ? Number(body.predator_aggression)
            : this.chaos.predator_aggression;
        if (
          !Number.isFinite(latencyMs) ||
          latencyMs < 0 ||
          !Number.isFinite(packetLossPct) ||
          packetLossPct < 0 ||
          packetLossPct > 100 ||
          !Number.isFinite(volMult) ||
          volMult <= 0 ||
          !Number.isFinite(predAgg) ||
          predAgg < 0
        ) {
          res.status(400).json({ error: 'INVALID_INPUT: invalid finite bounds for chaos config.' });
          return;
        }
        const nextChaos: ChaosConfig = {
          latency_ms: latencyMs,
          packet_loss_pct: packetLossPct,
          stale_quote_freeze: Boolean(body.stale_quote_freeze ?? this.chaos.stale_quote_freeze),
          vol_multiplier: volMult,
          predator_aggression: predAgg,
          blackout_active: Boolean(body.blackout_active ?? this.chaos.blackout_active),
        };
        this.chaos = nextChaos;

        await this.db.query(
          `INSERT INTO chaos_events (
            event_id, run_id, latency_ms, packet_loss_pct, stale_quote_freeze,
            vol_multiplier, predator_aggression, blackout_active
          ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)`,
          [
            uuidv4(),
            this.runId,
            nextChaos.latency_ms,
            nextChaos.packet_loss_pct,
            nextChaos.stale_quote_freeze,
            nextChaos.vol_multiplier,
            nextChaos.predator_aggression,
            nextChaos.blackout_active,
          ],
        );

        if (this.quantWs?.readyState === WebSocket.OPEN) {
          this.quantWs.send(JSON.stringify({ type: 'SET_CHAOS', payload: nextChaos }));
        } else {
          await fetch(`${this.quantHttpUrl}/api/chaos`, {
            method: 'POST',
            headers: this.buildQuantAdminHeaders(),
            body: JSON.stringify(nextChaos),
          }).catch(() => {});
        }
        res.json({ ok: true, chaos: nextChaos });
      } catch (err) {
        res.status(500).json({ error: String(err) });
      }
    });

    this.app.post('/api/shock', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for shock injection.' });
        return;
      }
      const body = (req.body ?? {}) as { symbol?: string; bps_jump?: number };
      const symbol = typeof body.symbol === 'string' && body.symbol.trim() ? body.symbol.trim() : 'GOVT-10Y';
      const bps_jump = body.bps_jump !== undefined ? Number(body.bps_jump) : 12;
      if (!Number.isFinite(bps_jump) || !(symbol in this.instrumentRegistry)) {
        res.status(400).json({ error: 'INVALID_INPUT: invalid shock symbol or non-finite bps_jump.' });
        return;
      }
      if (this.quantWs?.readyState === WebSocket.OPEN) {
        this.quantWs.send(JSON.stringify({ type: 'FORCE_SHOCK', payload: { symbol, bps_jump } }));
      } else if (this.quantHttpUrl) {
        await fetch(`${this.quantHttpUrl}/api/shock`, {
          method: 'POST',
          headers: this.buildQuantAdminHeaders(),
          body: JSON.stringify({ symbol, bps_jump }),
          signal: AbortSignal.timeout(500),
        }).catch(() => {});
      }
      res.json({ ok: true, symbol, bps_jump });
    });

    this.app.post('/api/policy/config', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for policy configuration.' });
        return;
      }
      const rawBody = req.body as Record<string, unknown> | null;
      if (!rawBody || typeof rawBody !== 'object' || Array.isArray(rawBody)) {
        res.status(400).json({ error: 'INVALID_INPUT: expected JSON object.' });
        return;
      }
      for (const [k, v] of Object.entries(rawBody)) {
        if (k !== 'fatFingerMode' && v !== undefined && (typeof v !== 'number' || !Number.isFinite(v) || v < 0)) {
          res.status(400).json({ error: `INVALID_INPUT: invalid policy field ${k}` });
          return;
        }
      }
      const updated = this.validator.updateConfig(rawBody as Partial<InvariantPolicyConfig>);
      this.regret.setToxicThresholdBps(updated.toxicMarkoutThresholdBps);
      const symCount = Math.max(1, Object.keys(this.instrumentRegistry).length);
      await this.db.query(
        `UPDATE positions SET allocated_notional = $2, allocated_loss_budget = $3 WHERE run_id = $1`,
        [
          this.runId,
          Number((updated.maxNotionalExposure / symCount).toFixed(4)),
          Number(((updated.initialCapital * updated.maxDrawdownPct) / symCount).toFixed(4)),
        ],
      );
      res.json({ ok: true, policyConfig: updated });
    });

    this.app.post('/api/kill-switch/toggle', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for kill-switch control.' });
        return;
      }
      const body = (req.body ?? {}) as { halted?: boolean; reason?: string; authorize_reset?: boolean };
      const nextHalt = body.halted !== undefined ? Boolean(body.halted) : !this.halted;
      if (!nextHalt && this.haltReason === 'MAX_DRAWDOWN_KILL_SWITCH' && !body.authorize_reset) {
        res.status(409).json({
          error:
            'Run locked by MAX_DRAWDOWN_KILL_SWITCH; explicit authorized POST /api/reset or authorize_reset=true required.',
        });
        return;
      }
      const nextReason = nextHalt ? String(body.reason ?? 'MANUAL_OPERATOR_HALT') : null;
      const nextPeakPnl = !nextHalt ? this.computePnlTotals().totalPnl : this.peakEquityPnl;
      await this.db.withTransaction(async (tx) => {
        await tx.query(
          `UPDATE engine_runs SET status = $2, halted = $3, halt_reason = $4 WHERE run_id = $1`,
          [this.runId, nextHalt ? 'LOCKED' : 'RUNNING', nextHalt, nextReason],
        );
        const outboxPayload = this.buildPolicyFeedbackPayload({
          halted: nextHalt,
          haltReason: nextReason,
          toxicFillRate: this.regret.getRollingMetrics().toxicFillRate,
          adaptiveSpreadMult: this.adaptiveSpreadMult,
          rejectedTradeIds: [],
          syncedInventories: Object.fromEntries(
            Object.entries(this.positions).map(([s, p]) => [s, p.inventory]),
          ),
          resetAuthorized: !nextHalt && Boolean(body.authorize_reset),
        });
        await this.enqueuePolicyOutboxTx(tx, outboxPayload);
      });
      this.halted = nextHalt;
      this.dbLocked = nextHalt;
      this.haltReason = nextReason;
      this.peakEquityPnl = nextPeakPnl;
      const delivered = await this.flushPolicyOutbox({
        syncHttpFallback: true,
        forceHttpRetry: true,
      });
      res.json({
        ok: true,
        halted: this.halted,
        dbLocked: this.dbLocked,
        haltReason: this.haltReason,
        feedbackDelivered: delivered,
      });
    });

    this.app.post('/api/reset', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for run reset.' });
        return;
      }
      await this.db.query(
        `UPDATE engine_runs SET status = 'STOPPED', ended_at = NOW()
         WHERE run_id = $1 OR status = 'LOCKED'`,
        [this.runId],
      );
      await this.db.query(
        `UPDATE policy_outbox SET status = 'DELIVERED', delivered_at = COALESCE(delivered_at, NOW())
         WHERE status = 'PENDING'`,
      );
      this.adaptiveSpreadMult = 1.0;
      this.droppedTicksTotal = 0;
      this.totalAcceptedTrades = 0;
      this.totalRejectedTrades = 0;
      this.recentViolations = [];
      this.pnlHistory = [];
      this.heatmapBuckets.clear();
      this.heatmapSettledTradeIds.clear();
      this.policyFeedbackPendingRetry = false;
      this.lastFeedbackDeliveryError = null;
      this.pendingFeedbackRejectedIds.clear();
      this.initPositions();
      this.regret.reset();
      await this.initializeRun({ recoverLockedRun: false });
      if (this.quantWs?.readyState === WebSocket.OPEN) {
        this.quantWs.send(JSON.stringify({ type: 'RESET' }));
      } else if (this.quantHttpUrl) {
        await fetch(`${this.quantHttpUrl}/api/reset`, {
          method: 'POST',
          headers: this.buildQuantAdminHeaders(),
          signal: AbortSignal.timeout(500),
        }).catch(() => {});
      }
      await this.sendPolicyFeedback([], 0, {
        syncHttpFallback: true,
        forceHttpRetry: true,
        resetAuthorized: true,
      });
      res.json({ ok: true, runId: this.runId });
    });

    this.app.post('/api/postmortem', async (req, res) => {
      if (!this.isAuthorizedOperator(req)) {
        res.status(403).json({ error: 'Unauthorized operator token for postmortem generation.' });
        return;
      }
      try {
        const snap = this.buildSnapshot();
        const response = await fetch(`${this.quantHttpUrl}/api/postmortem`, {
          method: 'POST',
          headers: this.buildQuantAdminHeaders(),
          body: JSON.stringify({
            telemetry: snap.telemetry,
            chaos: snap.chaos,
            recent_violations: snap.violations.slice(0, 15),
            recent_regrets: snap.regretLedger.slice(0, 20),
          }),
        });
        const data = (await response.json()) as Record<string, unknown>;
        if (!response.ok) {
          res.status(response.status).json(data);
          return;
        }
        res.json(data);
      } catch (err) {
        res.status(502).json({ error: `Quant postmortem unavailable: ${String(err)}` });
      }
    });

    const staticCandidates = [
      path.resolve(process.cwd(), 'dashboard/dist'),
      path.resolve(process.cwd(), '../dashboard/dist'),
      path.resolve(process.cwd(), '../../src/dashboard/dist'),
    ];
    const staticDir = staticCandidates.find((d) => fs.existsSync(path.join(d, 'index.html')));
    if (staticDir) {
      this.app.use(express.static(staticDir));
      this.app.get('*', (req, res, next) => {
        if (req.path.startsWith('/api/') || req.path.startsWith('/ws/')) {
          next();
          return;
        }
        res.sendFile(path.join(staticDir, 'index.html'));
      });
    }
  }

  public async listen(port: number): Promise<void> {
    await new Promise<void>((resolve) => {
      this.server.listen(port, () => resolve());
    });
  }

  public async close(): Promise<void> {
    this.closed = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.quantWs) this.quantWs.close();
    if (this.redisPub) this.redisPub.disconnect();
    if (this.redisSub) this.redisSub.disconnect();
    await new Promise<void>((resolve) => this.wss.close(() => resolve()));
    await new Promise<void>((resolve) => this.server.close(() => resolve()));
    await this.db.close();
  }
}
