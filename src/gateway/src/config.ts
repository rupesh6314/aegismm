import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { FatFingerMode, InstrumentRegistryEntry, InvariantPolicyConfig } from './types.js';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

export class ConfigValidationError extends Error {
  constructor(message: string) {
    super(`[ConfigValidationError] ${message}`);
    this.name = 'ConfigValidationError';
  }
}

export interface GatewayRuntimeConfig {
  port: number;
  gammaRiskAversion: number;
  kappaOrderIntensity: number;
  horizonYears: number;
  streamClaimMinIdleMs: number;
  streamMaxDeliveries: number;
  streamDeadLetterKey: string;
  jumpVolRatioTrigger: number;
  jumpReturnZscoreTrigger: number;
  jumpPauseTicks: number;
  jumpCooldownTicks: number;
  jumpWidenMult: number;
  instruments: Record<string, InstrumentRegistryEntry>;
  configHash: string;
  policy: InvariantPolicyConfig;
}

function findSharedRepoFile(filename: string): string | undefined {
  const candidates = [
    path.resolve(process.cwd(), filename),
    path.resolve(process.cwd(), '..', filename),
    path.resolve(process.cwd(), '../..', filename),
    path.resolve(__dirname, '../../..', filename),
    `/app/${filename}`,
  ];
  return candidates.find((p) => fs.existsSync(p));
}

export function loadInstrumentRegistry(): Record<string, InstrumentRegistryEntry> {
  const filePath = findSharedRepoFile('instruments.json');
  if (!filePath) {
    throw new ConfigValidationError('Could not locate shared instruments.json registry');
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(fs.readFileSync(filePath, 'utf-8'));
  } catch (err) {
    throw new ConfigValidationError(`Invalid JSON in instruments.json: ${String(err)}`);
  }
  if (!Array.isArray(parsed) || parsed.length === 0) {
    throw new ConfigValidationError('instruments.json must be a non-empty JSON array');
  }
  const out: Record<string, InstrumentRegistryEntry> = {};
  for (const raw of parsed as Array<Record<string, unknown>>) {
    const symbol = String(raw.symbol ?? '').trim();
    const couponBps = Number(raw.coupon_bps);
    const maturityYears = Number(raw.maturity_years);
    const frequency = Number(raw.frequency ?? 2);
    const dayCount = String(raw.day_count ?? 'ACT/ACT').trim();
    const faceValue = Number(raw.face_value ?? 100);
    const tickSize = Number(raw.tick_size ?? 0.005);
    const lotSize = Number(raw.lot_size ?? 10);
    const maxInventory = Number(raw.max_inventory ?? 150);
    const refPrice = Number(raw.ref_price ?? 100);
    if (!symbol || !Number.isFinite(couponBps) || couponBps < 0) {
      throw new ConfigValidationError(`Invalid instrument coupon_bps for "${symbol}"`);
    }
    if (!Number.isFinite(maturityYears) || maturityYears <= 0) {
      throw new ConfigValidationError(`Invalid maturity_years for "${symbol}"`);
    }
    if (!Number.isInteger(frequency) || frequency < 1) {
      throw new ConfigValidationError(`Invalid frequency for "${symbol}"`);
    }
    if (!Number.isFinite(faceValue) || faceValue <= 0) {
      throw new ConfigValidationError(`Invalid face_value for "${symbol}"`);
    }
    if (!dayCount) {
      throw new ConfigValidationError(`Missing day_count for "${symbol}"`);
    }
    out[symbol] = {
      symbol,
      name: String(raw.name ?? symbol),
      sector: String(raw.sector ?? 'FIXED_INCOME'),
      couponBps,
      maturityYears,
      frequency,
      dayCount,
      faceValue,
      tickSize,
      lotSize,
      maxInventory,
      refPrice,
    };
  }
  return out;
}

export const DEFAULT_INSTRUMENT_REGISTRY: Record<string, InstrumentRegistryEntry> =
  loadInstrumentRegistry();

/**
 * Single authoritative default configuration aligned with aegis.env + instruments.json.
 */
export const DEFAULT_POLICY_CONFIG: InvariantPolicyConfig = {
  initialCapital: 10000,
  defaultMaxInventory: 150,
  maxInventoryBySymbol: Object.fromEntries(
    Object.values(DEFAULT_INSTRUMENT_REGISTRY).map((inst) => [inst.symbol, inst.maxInventory]),
  ),
  maxNotionalExposure: 55000,
  maxDrawdownPct: 0.15,
  maxToxicFillRate: 0.45,
  warnToxicFillRate: 0.25,
  toxicMinSamples: 8,
  warnSpreadMult: 1.65,
  critSpreadMult: 2.6,
  maxQuoteAgeMs: 500,
  maxClockSkewMs: 250,
  fatFingerMode: 'price_pct',
  maxPriceBandPct: 0.05,
  maxYieldBandBps: 50,
  toxicMarkoutThresholdBps: 1.5,
  blackoutUtcWindows: [],
};

const HHMM_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;

function loadSharedEnvFile(): Record<string, string> {
  const found = findSharedRepoFile('aegis.env');
  const out: Record<string, string> = {};
  if (!found) return out;
  const content = fs.readFileSync(found, 'utf-8');
  for (const rawLine of content.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#') || !line.includes('=')) continue;
    const eqIdx = line.indexOf('=');
    const key = line.slice(0, eqIdx).trim();
    const val = line.slice(eqIdx + 1).trim();
    out[key] = val;
  }
  return out;
}

function getEnvVal(
  env: NodeJS.ProcessEnv,
  fileVals: Record<string, string>,
  key: string,
): string | undefined {
  const proc = env[key];
  if (proc !== undefined && proc.trim() !== '') return proc.trim();
  const fileV = fileVals[key];
  if (fileV !== undefined && fileV.trim() !== '') return fileV.trim();
  return undefined;
}

function parseNumberEnv(
  env: NodeJS.ProcessEnv,
  fileVals: Record<string, string>,
  key: string,
  fallback: number,
): number {
  const raw = getEnvVal(env, fileVals, key);
  if (raw === undefined) return fallback;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed)) {
    throw new ConfigValidationError(`${key} must be a finite number, got "${raw}"`);
  }
  return parsed;
}

function parseFatFingerMode(
  env: NodeJS.ProcessEnv,
  fileVals: Record<string, string>,
): FatFingerMode {
  const raw = getEnvVal(env, fileVals, 'AEGIS_FAT_FINGER_MODE');
  if (raw === undefined) return DEFAULT_POLICY_CONFIG.fatFingerMode;
  if (raw === 'price_pct' || raw === 'yield_bps') return raw;
  throw new ConfigValidationError(
    `AEGIS_FAT_FINGER_MODE must be "price_pct" or "yield_bps", got "${raw}"`,
  );
}

function parseBlackoutWindows(
  env: NodeJS.ProcessEnv,
  fileVals: Record<string, string>,
): Array<{ startUtcHHMM: string; endUtcHHMM: string }> {
  const raw = getEnvVal(env, fileVals, 'AEGIS_BLACKOUT_UTC_WINDOWS');
  if (raw === undefined) return [];
  return raw.split(',').map((segment) => {
    const parts = segment.trim().split('-');
    if (parts.length !== 2 || !parts[0] || !parts[1]) {
      throw new ConfigValidationError(
        `Invalid blackout window "${segment}". Expected "HH:MM-HH:MM".`,
      );
    }
    return { startUtcHHMM: parts[0].trim(), endUtcHHMM: parts[1].trim() };
  });
}

function parseInventoryMap(
  env: NodeJS.ProcessEnv,
  fileVals: Record<string, string>,
): Record<string, number> {
  const raw = getEnvVal(env, fileVals, 'AEGIS_MAX_INVENTORY_JSON');
  if (raw === undefined) {
    return { ...DEFAULT_POLICY_CONFIG.maxInventoryBySymbol };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new ConfigValidationError(`AEGIS_MAX_INVENTORY_JSON is not valid JSON: "${raw}"`);
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new ConfigValidationError('AEGIS_MAX_INVENTORY_JSON must be a JSON object');
  }
  const out: Record<string, number> = { ...DEFAULT_POLICY_CONFIG.maxInventoryBySymbol };
  for (const [sym, val] of Object.entries(parsed as Record<string, unknown>)) {
    if (typeof val !== 'number' || !Number.isFinite(val)) {
      throw new ConfigValidationError(`Inventory cap for "${sym}" must be a finite number`);
    }
    out[sym] = val;
  }
  return out;
}

function fmtNum(val: number): string {
  const s = val.toFixed(8).replace(/\.?0+$/, '');
  return s === '-0' || s === '' ? '0' : s;
}

export function computeConfigHash(params: {
  policy: InvariantPolicyConfig;
  gamma: number;
  kappa: number;
  horizonYears: number;
  jumpVolRatioTrigger: number;
  jumpReturnZscoreTrigger: number;
  jumpPauseTicks: number;
  jumpCooldownTicks: number;
  jumpWidenMult: number;
  instruments: Record<string, InstrumentRegistryEntry>;
}): string {
  const sortedInv: Record<string, string> = {};
  for (const k of Object.keys(params.policy.maxInventoryBySymbol).sort()) {
    const val = params.policy.maxInventoryBySymbol[k];
    if (val !== undefined) sortedInv[k] = fmtNum(Math.trunc(val));
  }
  const canonicalInstruments: Record<string, Record<string, string>> = {};
  for (const sym of Object.keys(params.instruments).sort()) {
    const spec = params.instruments[sym];
    if (spec) {
      canonicalInstruments[sym] = {
        couponBps: fmtNum(spec.couponBps),
        dayCount: spec.dayCount,
        faceValue: fmtNum(spec.faceValue),
        frequency: fmtNum(spec.frequency),
        maturityYears: fmtNum(spec.maturityYears),
      };
    }
  }
  const canonical: Record<string, unknown> = {
    defaultMaxInventory: fmtNum(Math.trunc(params.policy.defaultMaxInventory)),
    fatFingerMode: params.policy.fatFingerMode,
    gamma: fmtNum(params.gamma),
    horizonYears: fmtNum(params.horizonYears),
    initialCapital: fmtNum(params.policy.initialCapital),
    instruments: canonicalInstruments,
    jumpCooldownTicks: fmtNum(Math.trunc(params.jumpCooldownTicks)),
    jumpPauseTicks: fmtNum(Math.trunc(params.jumpPauseTicks)),
    jumpReturnZscoreTrigger: fmtNum(params.jumpReturnZscoreTrigger),
    jumpVolRatioTrigger: fmtNum(params.jumpVolRatioTrigger),
    jumpWidenMult: fmtNum(params.jumpWidenMult),
    kappa: fmtNum(params.kappa),
    maxClockSkewMs: fmtNum(params.policy.maxClockSkewMs),
    maxDrawdownPct: fmtNum(params.policy.maxDrawdownPct),
    maxInventoryBySymbol: sortedInv,
    maxNotionalExposure: fmtNum(params.policy.maxNotionalExposure),
    maxPriceBandPct: fmtNum(params.policy.maxPriceBandPct),
    maxQuoteAgeMs: fmtNum(params.policy.maxQuoteAgeMs),
    maxToxicFillRate: fmtNum(params.policy.maxToxicFillRate),
    maxYieldBandBps: fmtNum(params.policy.maxYieldBandBps),
    warnToxicFillRate: fmtNum(params.policy.warnToxicFillRate),
  };
  return crypto.createHash('sha256').update(JSON.stringify(canonical), 'utf8').digest('hex');
}

export function validatePolicyConfig(cfg: InvariantPolicyConfig): InvariantPolicyConfig {
  if (!Number.isFinite(cfg.initialCapital) || cfg.initialCapital <= 0) {
    throw new ConfigValidationError(`initialCapital must be > 0, got ${cfg.initialCapital}`);
  }
  if (!Number.isFinite(cfg.defaultMaxInventory) || cfg.defaultMaxInventory <= 0) {
    throw new ConfigValidationError(
      `defaultMaxInventory must be > 0, got ${cfg.defaultMaxInventory}`,
    );
  }
  for (const [sym, cap] of Object.entries(cfg.maxInventoryBySymbol)) {
    if (!Number.isFinite(cap) || cap <= 0) {
      throw new ConfigValidationError(`maxInventoryBySymbol[${sym}] must be > 0, got ${cap}`);
    }
  }
  if (!Number.isFinite(cfg.maxNotionalExposure) || cfg.maxNotionalExposure <= 0) {
    throw new ConfigValidationError(
      `maxNotionalExposure must be > 0, got ${cfg.maxNotionalExposure}`,
    );
  }
  if (!Number.isFinite(cfg.maxDrawdownPct) || cfg.maxDrawdownPct <= 0 || cfg.maxDrawdownPct > 1) {
    throw new ConfigValidationError(
      `maxDrawdownPct must be in (0, 1], got ${cfg.maxDrawdownPct}`,
    );
  }
  if (!Number.isFinite(cfg.maxQuoteAgeMs) || cfg.maxQuoteAgeMs <= 0) {
    throw new ConfigValidationError(`maxQuoteAgeMs must be > 0, got ${cfg.maxQuoteAgeMs}`);
  }
  if (!Number.isFinite(cfg.maxClockSkewMs) || cfg.maxClockSkewMs < 0) {
    throw new ConfigValidationError(`maxClockSkewMs must be >= 0, got ${cfg.maxClockSkewMs}`);
  }
  if (cfg.fatFingerMode !== 'price_pct' && cfg.fatFingerMode !== 'yield_bps') {
    throw new ConfigValidationError(
      `fatFingerMode must be "price_pct" or "yield_bps", got ${String(cfg.fatFingerMode)}`,
    );
  }
  if (!Number.isFinite(cfg.maxPriceBandPct) || cfg.maxPriceBandPct <= 0 || cfg.maxPriceBandPct > 1) {
    throw new ConfigValidationError(
      `maxPriceBandPct must be in (0, 1], got ${cfg.maxPriceBandPct}`,
    );
  }
  if (!Number.isFinite(cfg.maxYieldBandBps) || cfg.maxYieldBandBps <= 0) {
    throw new ConfigValidationError(`maxYieldBandBps must be > 0, got ${cfg.maxYieldBandBps}`);
  }
  if (
    !Number.isFinite(cfg.warnToxicFillRate) ||
    cfg.warnToxicFillRate < 0 ||
    cfg.warnToxicFillRate > 1
  ) {
    throw new ConfigValidationError(
      `warnToxicFillRate must be in [0, 1], got ${cfg.warnToxicFillRate}`,
    );
  }
  if (
    !Number.isFinite(cfg.maxToxicFillRate) ||
    cfg.maxToxicFillRate < cfg.warnToxicFillRate ||
    cfg.maxToxicFillRate > 1
  ) {
    throw new ConfigValidationError(
      `maxToxicFillRate must be in [warnToxicFillRate, 1], got ${cfg.maxToxicFillRate}`,
    );
  }
  if (!Number.isInteger(cfg.toxicMinSamples) || cfg.toxicMinSamples < 1) {
    throw new ConfigValidationError(
      `toxicMinSamples must be an integer >= 1, got ${cfg.toxicMinSamples}`,
    );
  }
  if (!Number.isFinite(cfg.warnSpreadMult) || cfg.warnSpreadMult < 1) {
    throw new ConfigValidationError(`warnSpreadMult must be >= 1, got ${cfg.warnSpreadMult}`);
  }
  if (!Number.isFinite(cfg.critSpreadMult) || cfg.critSpreadMult < cfg.warnSpreadMult) {
    throw new ConfigValidationError(
      `critSpreadMult must be >= warnSpreadMult, got ${cfg.critSpreadMult}`,
    );
  }
  if (!Number.isFinite(cfg.toxicMarkoutThresholdBps) || cfg.toxicMarkoutThresholdBps <= 0) {
    throw new ConfigValidationError(
      `toxicMarkoutThresholdBps must be > 0, got ${cfg.toxicMarkoutThresholdBps}`,
    );
  }
  for (const w of cfg.blackoutUtcWindows) {
    if (!HHMM_RE.test(w.startUtcHHMM) || !HHMM_RE.test(w.endUtcHHMM)) {
      throw new ConfigValidationError(
        `Invalid blackout window "${w.startUtcHHMM}-${w.endUtcHHMM}": expected 24h HH:MM`,
      );
    }
    if (w.startUtcHHMM > w.endUtcHHMM) {
      throw new ConfigValidationError(
        `Blackout window start "${w.startUtcHHMM}" must be <= end "${w.endUtcHHMM}"`,
      );
    }
  }
  return cfg;
}

export function loadGatewayConfig(env: NodeJS.ProcessEnv = process.env): GatewayRuntimeConfig {
  const fileVals = loadSharedEnvFile();
  const instruments = loadInstrumentRegistry();

  const port = parseNumberEnv(env, fileVals, 'PORT', 8090);
  if (!Number.isInteger(port) || port <= 0 || port > 65535) {
    throw new ConfigValidationError(`PORT must be an integer in [1, 65535], got ${port}`);
  }

  const gammaRiskAversion = parseNumberEnv(env, fileVals, 'AEGIS_GAMMA', 0.3);
  const kappaOrderIntensity = parseNumberEnv(env, fileVals, 'AEGIS_KAPPA', 25.0);
  const horizonYears = parseNumberEnv(env, fileVals, 'AEGIS_HORIZON_YEARS', 0.00005);
  if (gammaRiskAversion <= 0 || kappaOrderIntensity <= 0 || horizonYears <= 0) {
    throw new ConfigValidationError('AEGIS_GAMMA, AEGIS_KAPPA, and AEGIS_HORIZON_YEARS must be > 0');
  }

  const streamClaimMinIdleMs = parseNumberEnv(env, fileVals, 'AEGIS_STREAM_CLAIM_MIN_IDLE_MS', 1000);
  const streamMaxDeliveries = parseNumberEnv(env, fileVals, 'AEGIS_STREAM_MAX_DELIVERIES', 3);
  const streamDeadLetterKey =
    getEnvVal(env, fileVals, 'AEGIS_STREAM_DLQ_KEY') ?? 'aegis:stream:ticks:dlq';
  if (streamClaimMinIdleMs <= 0) {
    throw new ConfigValidationError(`AEGIS_STREAM_CLAIM_MIN_IDLE_MS must be > 0`);
  }
  if (!Number.isInteger(streamMaxDeliveries) || streamMaxDeliveries < 1) {
    throw new ConfigValidationError(`AEGIS_STREAM_MAX_DELIVERIES must be an integer >= 1`);
  }

  const policy = validatePolicyConfig({
    initialCapital: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_INITIAL_CAPITAL',
      DEFAULT_POLICY_CONFIG.initialCapital,
    ),
    defaultMaxInventory: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_DEFAULT_MAX_INVENTORY',
      DEFAULT_POLICY_CONFIG.defaultMaxInventory,
    ),
    maxInventoryBySymbol: parseInventoryMap(env, fileVals),
    maxNotionalExposure: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_MAX_NOTIONAL_EXPOSURE',
      DEFAULT_POLICY_CONFIG.maxNotionalExposure,
    ),
    maxDrawdownPct: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_MAX_DRAWDOWN_PCT',
      DEFAULT_POLICY_CONFIG.maxDrawdownPct,
    ),
    maxToxicFillRate: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_MAX_TOXIC_FILL_RATE',
      DEFAULT_POLICY_CONFIG.maxToxicFillRate,
    ),
    warnToxicFillRate: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_WARN_TOXIC_FILL_RATE',
      DEFAULT_POLICY_CONFIG.warnToxicFillRate,
    ),
    toxicMinSamples: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_TOXIC_MIN_SAMPLES',
      DEFAULT_POLICY_CONFIG.toxicMinSamples,
    ),
    warnSpreadMult: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_WARN_SPREAD_MULT',
      DEFAULT_POLICY_CONFIG.warnSpreadMult,
    ),
    critSpreadMult: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_CRIT_SPREAD_MULT',
      DEFAULT_POLICY_CONFIG.critSpreadMult,
    ),
    maxQuoteAgeMs: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_MAX_QUOTE_AGE_MS',
      DEFAULT_POLICY_CONFIG.maxQuoteAgeMs,
    ),
    maxClockSkewMs: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_MAX_CLOCK_SKEW_MS',
      DEFAULT_POLICY_CONFIG.maxClockSkewMs,
    ),
    fatFingerMode: parseFatFingerMode(env, fileVals),
    maxPriceBandPct: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_MAX_PRICE_BAND_PCT',
      DEFAULT_POLICY_CONFIG.maxPriceBandPct,
    ),
    maxYieldBandBps: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_MAX_YIELD_BAND_BPS',
      DEFAULT_POLICY_CONFIG.maxYieldBandBps,
    ),
    toxicMarkoutThresholdBps: parseNumberEnv(
      env,
      fileVals,
      'AEGIS_TOXIC_MARKOUT_THRESHOLD_BPS',
      DEFAULT_POLICY_CONFIG.toxicMarkoutThresholdBps,
    ),
    blackoutUtcWindows: parseBlackoutWindows(env, fileVals),
  });

  const jumpVolRatioTrigger = parseNumberEnv(env, fileVals, 'AEGIS_JUMP_VOL_RATIO_TRIGGER', 2.8);
  const jumpReturnZscoreTrigger = parseNumberEnv(env, fileVals, 'AEGIS_JUMP_RETURN_ZSCORE_TRIGGER', 100);
  const jumpPauseTicks = parseNumberEnv(env, fileVals, 'AEGIS_JUMP_PAUSE_TICKS', 3);
  const jumpCooldownTicks = parseNumberEnv(env, fileVals, 'AEGIS_JUMP_COOLDOWN_TICKS', 10);
  const jumpWidenMult = parseNumberEnv(env, fileVals, 'AEGIS_JUMP_WIDEN_MULT', 2.5);

  const configHash = computeConfigHash({
    policy,
    gamma: gammaRiskAversion,
    kappa: kappaOrderIntensity,
    horizonYears,
    jumpVolRatioTrigger,
    jumpReturnZscoreTrigger,
    jumpPauseTicks,
    jumpCooldownTicks,
    jumpWidenMult,
    instruments,
  });

  return {
    port,
    gammaRiskAversion,
    kappaOrderIntensity,
    horizonYears,
    streamClaimMinIdleMs,
    streamMaxDeliveries,
    streamDeadLetterKey,
    jumpVolRatioTrigger,
    jumpReturnZscoreTrigger,
    jumpPauseTicks,
    jumpCooldownTicks,
    jumpWidenMult,
    instruments,
    configHash,
    policy,
  };
}
