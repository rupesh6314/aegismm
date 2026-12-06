import { useEffect, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Database,
  Flame,
  Power,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Zap,
} from 'lucide-react';
import { Dv01GaugePanel } from './components/Dv01GaugePanel';
import { RegretPnlChart } from './components/RegretPnlChart';
import { ToxicityHeatmap } from './components/ToxicityHeatmap';
import type { ChaosConfig, GatewaySnapshot, PostMortemReport } from './types';

function wsUrl(): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/ws/mission-control`;
}

export function App() {
  const [snapshot, setSnapshot] = useState<GatewaySnapshot | null>(null);
  const [wsStatus, setWsStatus] = useState<'CONNECTING' | 'LIVE' | 'OFFLINE'>('CONNECTING');
  const [postMortem, setPostMortem] = useState<PostMortemReport | null>(null);
  const [loadingPm, setLoadingPm] = useState(false);
  const [adminToken, setAdminToken] = useState<string>(() => {
    try {
      return window.sessionStorage.getItem('aegis_admin_token') ?? '';
    } catch {
      return '';
    }
  });
  const [authError, setAuthError] = useState<string | null>(null);
  const [switchingProfile, setSwitchingProfile] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    let alive = true;
    let timer: number | undefined;

    const connect = () => {
      if (!alive) return;
      setWsStatus('CONNECTING');
      const ws = new WebSocket(wsUrl());
      wsRef.current = ws;

      ws.onopen = () => {
        if (alive) setWsStatus('LIVE');
      };

      ws.onmessage = (ev: MessageEvent<string>) => {
        try {
          const msg = JSON.parse(ev.data) as { type: string; payload: GatewaySnapshot };
          if (msg.type === 'SNAPSHOT' || msg.type === 'TICK_UPDATE') {
            setSnapshot(msg.payload);
          }
        } catch {
          // ignore malformed frames
        }
      };

      ws.onclose = () => {
        if (!alive) return;
        setWsStatus('OFFLINE');
        timer = window.setTimeout(connect, 1200);
      };
    };

    connect();
    return () => {
      alive = false;
      if (timer) window.clearTimeout(timer);
      wsRef.current?.close();
    };
  }, []);

  const postAdminJson = async (url: string, payload?: unknown) => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (adminToken.trim()) {
      headers['x-aegis-admin-token'] = adminToken.trim();
    }
    const res = await fetch(url, {
      method: 'POST',
      headers,
      body: payload !== undefined ? JSON.stringify(payload) : undefined,
    });
    if (res.status === 403) {
      setAuthError('Operator token required (403)');
    } else {
      setAuthError(null);
    }
  };

  const updateChaos = async (patch: Partial<ChaosConfig>) => {
    if (!snapshot) return;
    const next = { ...snapshot.chaos, ...patch };
    await postAdminJson('/api/chaos', next);
  };

  const triggerShock = async (symbol: string, bps_jump: number) => {
    await postAdminJson('/api/shock', { symbol, bps_jump });
  };

  const injectTenPctFlashCrash = async () => {
    const syms = ['GOVT-10Y', 'CORP-AAA-5Y', 'NBFC-AA-3Y', 'PSU-AAA-7Y'];
    await Promise.all(syms.map((s) => triggerShock(s, -1000)));
  };

  const triggerLatencyAttack = async () => {
    await updateChaos({ latency_ms: 2000, predator_aggression: 3.5, vol_multiplier: 2.5 });
  };

  const toggleKillSwitch = async () => {
    if (!snapshot) return;
    await postAdminJson('/api/kill-switch/toggle', { halted: !snapshot.halted });
  };

  const toggleStrategyProfile = async () => {
    if (!snapshot || switchingProfile) return;
    const nextProfile =
      snapshot.strategyProfile === 'phase3_adaptive' ? 'phase2_baseline' : 'phase3_adaptive';
    setSwitchingProfile(true);
    try {
      await postAdminJson('/api/strategy/profile', { strategy_profile: nextProfile });
    } finally {
      setSwitchingProfile(false);
    }
  };

  const resetSimulation = async () => {
    await postAdminJson('/api/reset');
  };

  const runPostMortem = async () => {
    setLoadingPm(true);
    try {
      const headers: Record<string, string> = {};
      if (adminToken.trim()) {
        headers['x-aegis-admin-token'] = adminToken.trim();
      }
      const res = await fetch('/api/postmortem', { method: 'POST', headers });
      if (res.status === 403) {
        setAuthError('Operator token required (403)');
        return;
      }
      setAuthError(null);
      if (!res.ok) return;
      const data = (await res.json()) as PostMortemReport;
      setPostMortem(data);
    } finally {
      setLoadingPm(false);
    }
  };

  const t = snapshot?.telemetry;
  const chaos = snapshot?.chaos;

  return (
    <div className="mx-auto flex max-w-[1600px] flex-col gap-3.5 px-4 py-3.5 text-slate-100">
      {/* Top Institutional Header */}
      <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/90 px-4 py-3">
        <div className="flex items-center gap-3">
          <ShieldCheck size={24} className={snapshot?.halted ? 'text-rose-500' : 'text-emerald-400'} />
          <div>
            <h1 className="text-sm font-bold tracking-wide text-slate-100">
              AegisMM — Fixed-Income Adversarial Market-Making & Compliance Terminal
            </h1>
            <p className="text-[11px] text-slate-400">
              Avellaneda-Stoikov Core · Newton-Raphson YTM / DV01 · Redis Streams + Fail-Closed PostgreSQL Guardrail
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
          <input
            type="password"
            value={adminToken}
            onChange={(e) => {
              const val = e.target.value;
              setAdminToken(val);
              setAuthError(null);
              try {
                window.sessionStorage.setItem('aegis_admin_token', val);
              } catch {
                // ignore storage disabled
              }
            }}
            placeholder="Operator Token"
            aria-label="Operator Token"
            className="w-32 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
          {authError && (
            <span className="rounded border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-rose-300">
              {authError}
            </span>
          )}
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-semibold ${
              wsStatus === 'LIVE'
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                : 'border-rose-500/40 bg-rose-500/15 text-rose-300'
            }`}
          >
            <Activity size={12} /> WS: {wsStatus}
          </span>
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-semibold ${
              snapshot?.quantConnected
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                : 'border-amber-500/40 bg-amber-500/15 text-amber-300'
            }`}
          >
            QUANT: {snapshot?.quantConnected ? 'STREAMING' : 'WAITING'}
          </span>
          <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-800 px-2.5 py-1 font-semibold text-slate-200">
            <Database size={12} /> DB: {(snapshot?.dbBackend ?? 'pglite').toUpperCase()}
            {snapshot?.dbLocked ? ' [LOCKED]' : ''}
          </span>
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-semibold ${
              snapshot?.halted
                ? 'border-rose-500/60 bg-rose-500/20 text-rose-300'
                : snapshot && snapshot.adaptiveSpreadMult > 1
                  ? 'border-amber-500/50 bg-amber-500/15 text-amber-300'
                  : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
            }`}
          >
            {snapshot?.halted
              ? 'KILL_SWITCH_ACTIVE'
              : snapshot && snapshot.adaptiveSpreadMult > 1
                ? `THROTTLED (${snapshot.adaptiveSpreadMult.toFixed(1)}x)`
                : 'POLICY HEALTHY'}
          </span>
          <span className="rounded-full border border-sky-500/40 bg-sky-500/15 px-2.5 py-1 font-semibold text-sky-300">
            DATA: {snapshot?.dataSourceMode === 'LIVE_TOURNAMENT' ? 'LIVE TOURNAMENT' : 'SIMULATED QUANT'}
          </span>
          <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-300">
            REGIME: {snapshot?.strategyRegime ?? 'NORMAL_MM'}
          </span>
          <span
            className={`rounded-full border px-2.5 py-1 font-semibold ${
              snapshot?.strategyProfile === 'phase3_adaptive'
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                : 'border-slate-700 bg-slate-800 text-slate-300'
            }`}
          >
            PROFILE: {snapshot?.strategyProfile === 'phase3_adaptive' ? 'PHASE 3 ADAPTIVE' : 'PHASE 2 BASELINE'}
          </span>
          <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-1 tabular-nums">
            SEQ #{snapshot?.seq ?? 0}
          </span>
          <span
            className={`rounded-full border px-2.5 py-1 tabular-nums ${
              (t?.queueLagMs ?? 0) > 500
                ? 'border-rose-500/50 bg-rose-500/15 text-rose-300'
                : 'border-slate-700 bg-slate-800 text-slate-200'
            }`}
          >
            LAG {(t?.queueLagMs ?? 0).toFixed(0)}ms
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs font-semibold">
          <button
            onClick={toggleStrategyProfile}
            disabled={switchingProfile || !snapshot}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 ${
              snapshot?.strategyProfile === 'phase3_adaptive'
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25'
                : 'border-amber-500/40 bg-amber-500/15 text-amber-300 hover:bg-amber-500/25'
            }`}
          >
            <Activity size={13} />
            {switchingProfile
              ? 'Switching...'
              : snapshot?.strategyProfile === 'phase3_adaptive'
                ? 'Mode: Phase 3 Adaptive'
                : 'Switch to Phase 3'}
          </button>
          <button
            onClick={runPostMortem}
            disabled={loadingPm}
            className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-sky-300 hover:bg-sky-500/25"
          >
            <Sparkles size={13} /> {loadingPm ? 'Analyzing...' : 'Rule-Based Post-Mortem'}
          </button>
          <button
            onClick={toggleKillSwitch}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 ${
              snapshot?.halted
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25'
                : 'border-rose-500/50 bg-rose-500/20 text-rose-300 hover:bg-rose-500/30'
            }`}
          >
            <Power size={13} /> {snapshot?.halted ? 'Resume Engine' : 'Kill Switch'}
          </button>
          <button
            onClick={resetSimulation}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-slate-200 hover:bg-slate-700"
          >
            <RefreshCw size={13} /> Reset Run
          </button>
        </div>
      </header>

      {/* Top KPI Strip */}
      <section className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-5">
        <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-3">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Total Equity PnL</div>
          <div
            className={`mt-1 font-mono text-xl font-bold tabular-nums ${
              (t?.totalPnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'
            }`}
          >
            ${(t?.totalPnl ?? 0).toFixed(2)}
          </div>
          <div className="mt-0.5 font-mono text-[11px] text-slate-400">
            Realized ${(t?.realizedPnl ?? 0).toFixed(2)} · MtM ${(t?.mtmPnl ?? 0).toFixed(2)}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-3">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Counterfactual Regret</div>
          <div className="mt-1 font-mono text-xl font-bold tabular-nums text-amber-400">
            ${(t?.cumulativeRegret ?? 0).toFixed(2)}
          </div>
          <div className="mt-0.5 font-mono text-[11px] text-slate-400">
            Avg 500ms Markout: {(t?.avgMarkout500Bps ?? 0).toFixed(2)} bps
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-3">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Toxic Fill Rate (30)</div>
          <div
            className={`mt-1 font-mono text-xl font-bold tabular-nums ${
              (t?.toxicFillRate ?? 0) >= 0.4
                ? 'text-rose-400'
                : (t?.toxicFillRate ?? 0) >= 0.25
                  ? 'text-amber-400'
                  : 'text-emerald-400'
            }`}
          >
            {((t?.toxicFillRate ?? 0) * 100).toFixed(1)}%
          </div>
          <div className="mt-0.5 font-mono text-[11px] text-slate-400">
            Settled: {t?.settledSamples ?? 0} · Cap {(snapshot?.policyConfig.maxToxicFillRate ?? 0.45) * 100}%
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-3">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Drawdown / Notional</div>
          <div className="mt-1 font-mono text-xl font-bold tabular-nums text-slate-100">
            {(t?.drawdownPct ?? 0).toFixed(2)}%{' '}
            <span className="text-xs font-normal text-slate-400">(${(t?.drawdownDollars ?? 0).toFixed(0)})</span>
          </div>
          <div className="mt-0.5 font-mono text-[11px] text-slate-400">
            Notional ${(t?.grossNotional ?? 0).toLocaleString()} / $
            {(snapshot?.policyConfig.maxNotionalExposure ?? 55000).toLocaleString()}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/80 p-3">
          <div className="text-[11px] uppercase tracking-wider text-slate-400">Invariant Gatekeeper</div>
          <div className="mt-1 font-mono text-xl font-bold tabular-nums">
            {t?.acceptedTrades ?? 0} <span className="text-sm text-slate-500">/</span>{' '}
            <span className="text-rose-400">{t?.rejectedTrades ?? 0} rej</span>
          </div>
          <div className="mt-0.5 font-mono text-[11px] text-slate-400">
            Stream: {snapshot?.redisStreamActive ? `Redis (${snapshot?.streamBacklog ?? 0})` : 'WS Direct'}
          </div>
        </div>
      </section>

      {/* Phase 2F: Execution, Outbox & Redis Diagnostics Strip */}
      <section className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2 font-mono text-[11px] text-slate-300">
        <div>
          EXEC: <span className="font-bold text-sky-300">{(t?.throughputVerdictsPerSec ?? 0).toFixed(1)} v/s</span> ·
          p50 <span className="text-slate-100">{(t?.latencyP50Ms ?? 0).toFixed(2)}ms</span> ·
          p95 <span className="text-slate-100">{(t?.latencyP95Ms ?? 0).toFixed(2)}ms</span> ·
          p99 <span className="text-amber-300">{(t?.latencyP99Ms ?? 0).toFixed(2)}ms</span>
        </div>
        <div>
          OUTBOX: pending <span className="font-bold text-amber-300">{t?.outboxPending ?? 0}</span> ·
          delivered <span className="text-emerald-300">{t?.outboxDelivered ?? 0}</span> ·
          failures <span className={(t?.outboxFailures ?? 0) > 0 ? 'font-bold text-rose-400' : 'text-slate-300'}>{t?.outboxFailures ?? 0}</span>
        </div>
        <div>
          REDIS: lag <span className="text-slate-100">{(t?.queueLagMs ?? 0).toFixed(0)}ms</span> ·
          pending <span className="text-slate-100">{snapshot?.redisPendingCount ?? 0}</span> ·
          DLQ <span className={(snapshot?.redisDlqCount ?? 0) > 0 ? 'font-bold text-rose-400' : 'text-slate-300'}>{snapshot?.redisDlqCount ?? 0}</span>
        </div>
        <div>
          STALE SYMBOLS:{' '}
          {snapshot?.staleSymbols && snapshot.staleSymbols.length > 0 ? (
            <span className="font-bold text-rose-400">{snapshot.staleSymbols.join(', ')}</span>
          ) : (
            <span className="text-emerald-400">NONE</span>
          )}
        </div>
      </section>

      {/* Portfolio DV01 Gauge + Exposure Heatmap */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
        <Dv01GaugePanel summary={snapshot?.portfolioDv01} />
      </section>

      {/* Main Two-Column Grid */}
      <div className="grid grid-cols-1 gap-3.5 xl:grid-cols-12">
        {/* Left 7 cols */}
        <div className="flex flex-col gap-3.5 xl:col-span-7">
          {/* Live Quote Ladder Table */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <Activity size={14} className="text-sky-400" /> Live Fixed-Income Quote Ladder
              </h2>
              <span className="font-mono text-[11px] text-slate-400">Avellaneda-Stoikov + Newton-Raphson YTM</span>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left font-mono text-xs tabular-nums">
                <thead>
                  <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                    <th className="py-2 pr-3">Instrument</th>
                    <th className="py-2 pr-3">Bid (Sz)</th>
                    <th className="py-2 pr-3">Ask (Sz)</th>
                    <th className="py-2 pr-3">Fair YTM</th>
                    <th className="py-2 pr-3">Spread</th>
                    <th className="py-2 pr-3">Inv</th>
                    <th className="py-2 pr-3">Pos DV01</th>
                    <th className="py-2 pr-3">Age</th>
                    <th className="py-2">Status</th>
                  </tr>
                </thead>
                <tbody>
                  {(snapshot?.quotes ?? []).map((q) => {
                    const pos = snapshot?.positions.find((p) => p.symbol === q.symbol);
                    const inv = pos?.inventory ?? q.inventory;
                    return (
                      <tr key={q.symbol} className="border-b border-slate-800/60 hover:bg-slate-800/30">
                        <td className="py-2 pr-3 font-bold text-slate-100">{q.symbol}</td>
                        <td className="py-2 pr-3 text-emerald-400">
                          {q.bid_price.toFixed(3)} <span className="text-slate-500">({q.bid_size})</span>
                        </td>
                        <td className="py-2 pr-3 text-rose-400">
                          {q.ask_price.toFixed(3)} <span className="text-slate-500">({q.ask_size})</span>
                        </td>
                        <td className="py-2 pr-3 text-sky-300">{(q.fair_ytm_pct ?? 0).toFixed(3)}%</td>
                        <td className="py-2 pr-3 text-slate-200">{q.spread_bps.toFixed(1)} bps</td>
                        <td className="py-2 pr-3 text-slate-200">{inv}</td>
                        <td className="py-2 pr-3 text-slate-200">${(q.position_dv01 ?? 0).toFixed(2)}</td>
                        <td className={`py-2 pr-3 ${q.quote_age_ms > 500 ? 'text-rose-400 font-bold' : 'text-slate-400'}`}>
                          {q.quote_age_ms.toFixed(0)}ms
                        </td>
                        <td className="py-2">
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-bold ${
                              q.status === 'HALTED'
                                ? 'bg-rose-500/20 text-rose-300'
                                : q.status === 'THROTTLED' || q.status === 'FROZEN'
                                  ? 'bg-amber-500/20 text-amber-300'
                                  : 'bg-emerald-500/15 text-emerald-300'
                            }`}
                          >
                            {q.status}
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {/* Recharts Dual-Line Equity PnL vs Counterfactual Regret */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
            <div className="mb-2 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <Flame size={14} className="text-emerald-400" /> Equity PnL vs. Counterfactual Regret
              </h2>
              <span className="font-mono text-[11px] text-slate-400">Recharts Live Stream</span>
            </div>
            <RegretPnlChart data={snapshot?.pnlHistory ?? []} />
          </section>

          {/* Toxicity Heatmap */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
            <div className="mb-2 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <AlertTriangle size={14} className="text-amber-400" /> Adversarial Toxicity Heatmap (5s × Asset)
              </h2>
              <span className="font-mono text-[11px] text-slate-400">% fills with adverse 500ms markout</span>
            </div>
            <ToxicityHeatmap cells={snapshot?.heatmap ?? []} />
          </section>
        </div>

        {/* Right 5 cols */}
        <div className="flex flex-col gap-3.5 xl:col-span-5">
          {/* Chaos Controls */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <Zap size={14} className="text-amber-400" /> Chaos Scenario Controls
              </h2>
              <button
                onClick={() =>
                  updateChaos({
                    latency_ms: 0,
                    packet_loss_pct: 0,
                    stale_quote_freeze: false,
                    vol_multiplier: 1.0,
                    predator_aggression: 1.0,
                    blackout_active: false,
                  })
                }
                className="rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-slate-200 hover:bg-slate-700"
              >
                Restore Baseline
              </button>
            </div>

            <div className="mb-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <button
                onClick={injectTenPctFlashCrash}
                className="rounded-lg border border-rose-500/50 bg-rose-500/20 px-3 py-2 text-xs font-bold text-rose-200 hover:bg-rose-500/30"
              >
                Inject 10% Flash Crash (-1000 bps)
              </button>
              <button
                onClick={triggerLatencyAttack}
                className="rounded-lg border border-amber-500/50 bg-amber-500/20 px-3 py-2 text-xs font-bold text-amber-200 hover:bg-amber-500/30"
              >
                Trigger Latency Attack (2000ms)
              </button>
            </div>

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 font-mono text-xs">
                <div className="mb-1 flex justify-between">
                  <span className="text-slate-400">Feed Latency</span>
                  <strong>{chaos?.latency_ms ?? 0} ms</strong>
                </div>
                <input
                  type="range"
                  min={0}
                  max={2500}
                  step={100}
                  value={chaos?.latency_ms ?? 0}
                  onChange={(e) => updateChaos({ latency_ms: Number(e.target.value) })}
                  className="w-full accent-sky-400"
                />
              </div>

              <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 font-mono text-xs">
                <div className="mb-1 flex justify-between">
                  <span className="text-slate-400">Packet Loss</span>
                  <strong>{chaos?.packet_loss_pct ?? 0}%</strong>
                </div>
                <input
                  type="range"
                  min={0}
                  max={50}
                  step={5}
                  value={chaos?.packet_loss_pct ?? 0}
                  onChange={(e) => updateChaos({ packet_loss_pct: Number(e.target.value) })}
                  className="w-full accent-sky-400"
                />
              </div>

              <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 font-mono text-xs">
                <div className="mb-1 flex justify-between">
                  <span className="text-slate-400">Volatility Mult</span>
                  <strong>{(chaos?.vol_multiplier ?? 1).toFixed(1)}x</strong>
                </div>
                <input
                  type="range"
                  min={0.5}
                  max={6}
                  step={0.5}
                  value={chaos?.vol_multiplier ?? 1}
                  onChange={(e) => updateChaos({ vol_multiplier: Number(e.target.value) })}
                  className="w-full accent-sky-400"
                />
              </div>

              <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 font-mono text-xs">
                <div className="mb-1 flex justify-between">
                  <span className="text-slate-400">Predator Aggression</span>
                  <strong>{(chaos?.predator_aggression ?? 1).toFixed(1)}x</strong>
                </div>
                <input
                  type="range"
                  min={0}
                  max={4}
                  step={0.25}
                  value={chaos?.predator_aggression ?? 1}
                  onChange={(e) => updateChaos({ predator_aggression: Number(e.target.value) })}
                  className="w-full accent-sky-400"
                />
              </div>
            </div>

            <div className="mt-2.5 flex flex-wrap gap-2 text-xs font-semibold">
              <button
                onClick={() => updateChaos({ stale_quote_freeze: !chaos?.stale_quote_freeze })}
                className={`rounded-lg border px-3 py-1.5 ${
                  chaos?.stale_quote_freeze
                    ? 'border-rose-500/50 bg-rose-500/20 text-rose-200'
                    : 'border-slate-700 bg-slate-800 text-slate-300'
                }`}
              >
                Stale Quote Freeze: {chaos?.stale_quote_freeze ? 'ON' : 'OFF'}
              </button>
              <button
                onClick={() => updateChaos({ blackout_active: !chaos?.blackout_active })}
                className={`rounded-lg border px-3 py-1.5 ${
                  chaos?.blackout_active
                    ? 'border-rose-500/50 bg-rose-500/20 text-rose-200'
                    : 'border-slate-700 bg-slate-800 text-slate-300'
                }`}
              >
                Regulatory Blackout: {chaos?.blackout_active ? 'ACTIVE' : 'OFF'}
              </button>
            </div>
          </section>

          {/* Async Counterfactual Regret Ledger */}
          <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
            <div className="mb-2 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
                <Database size={14} className="text-sky-400" /> Async Counterfactual Regret Ledger
              </h2>
              <span className="font-mono text-[11px] text-slate-400">+100 / +500 / +1000ms</span>
            </div>

            <div className="max-h-56 overflow-auto">
              <table className="w-full border-collapse text-left font-mono text-[11px] tabular-nums">
                <thead>
                  <tr className="sticky top-0 border-b border-slate-800 bg-slate-900 text-slate-400">
                    <th className="py-1.5 pr-2">Asset</th>
                    <th className="py-1.5 pr-2">Side</th>
                    <th className="py-1.5 pr-2">Flow</th>
                    <th className="py-1.5 pr-2">500ms</th>
                    <th className="py-1.5 pr-2">1000ms</th>
                    <th className="py-1.5">State</th>
                  </tr>
                </thead>
                <tbody>
                  {(snapshot?.regretLedger ?? []).slice(0, 18).map((r) => (
                    <tr key={r.trade_id} className="border-b border-slate-800/50">
                      <td className="py-1.5 pr-2 font-semibold">{r.symbol}</td>
                      <td className={`py-1.5 pr-2 ${r.side === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>
                        {r.side}
                      </td>
                      <td className={`py-1.5 pr-2 ${r.counterparty_type === 'PREDATOR' ? 'text-amber-300' : 'text-slate-300'}`}>
                        {r.counterparty_type === 'PREDATOR' ? 'PREDATOR' : 'NOISE'}
                      </td>
                      <td className={`py-1.5 pr-2 ${(r.markout_500ms_bps ?? 0) < 0 ? 'text-rose-400' : 'text-emerald-400'}`}>
                        {r.markout_500ms_bps !== null ? `${r.markout_500ms_bps.toFixed(1)} bps` : '…'}
                      </td>
                      <td className={`py-1.5 pr-2 ${(r.markout_1000ms_bps ?? 0) < 0 ? 'text-rose-400' : 'text-emerald-400'}`}>
                        {r.markout_1000ms_bps !== null ? `${r.markout_1000ms_bps.toFixed(1)} bps` : '…'}
                      </td>
                      <td className="py-1.5">
                        {r.is_toxic_fill ? <span className="font-bold text-rose-400">TOXIC</span> : r.status}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      </div>

      {/* Phase 3 Adaptive Strategy Intelligence & Protection Telemetry */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
        <div className="mb-2 flex items-center justify-between">
          <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
            <Activity size={14} className="text-emerald-400" /> Phase 3 Adaptive Strategy & Protection Telemetry
          </h2>
          <span className="font-mono text-[11px] text-slate-400">
            Profile: {snapshot?.strategyProfile === 'phase3_adaptive' ? 'phase3_adaptive (active)' : 'phase2_baseline'}
          </span>
        </div>
        {snapshot?.phase3State && Object.keys(snapshot.phase3State.by_symbol).length > 0 ? (
          <div className="max-h-52 overflow-auto rounded-lg border border-slate-800 bg-slate-950/70">
            <table className="w-full border-collapse text-left font-mono text-[11px] tabular-nums">
              <thead>
                <tr className="sticky top-0 border-b border-slate-800 bg-slate-900 text-slate-400">
                  <th className="px-3 py-1.5">Bond</th>
                  <th className="px-3 py-1.5">Regime</th>
                  <th className="px-3 py-1.5">Conf</th>
                  <th className="px-3 py-1.5">Adaptive Action</th>
                  <th className="px-3 py-1.5">Spread Mult</th>
                  <th className="px-3 py-1.5">Crash Defense</th>
                  <th className="px-3 py-1.5">Latency</th>
                  <th className="px-3 py-1.5">Toxicity</th>
                </tr>
              </thead>
              <tbody>
                {Object.values(snapshot.phase3State.by_symbol).map((p3) => (
                  <tr key={p3.symbol} className="border-b border-slate-800/60">
                    <td className="px-3 py-1.5 font-semibold text-slate-200">{p3.symbol}</td>
                    <td className="px-3 py-1.5 text-sky-300">{p3.regime}</td>
                    <td className="px-3 py-1.5 text-slate-300">{(p3.regime_confidence * 100).toFixed(0)}%</td>
                    <td className="px-3 py-1.5 text-amber-300">
                      {p3.adaptive_action}
                      {p3.risk_reduction_only ? ' [RRO]' : ''}
                    </td>
                    <td className="px-3 py-1.5 text-slate-200">{p3.spread_mult.toFixed(2)}x</td>
                    <td className="px-3 py-1.5 text-rose-300">{p3.defensive_action}</td>
                    <td className="px-3 py-1.5 text-slate-300">{p3.latency_state}</td>
                    <td className="px-3 py-1.5 text-slate-300">
                      {p3.toxicity_class} ({p3.toxicity_score.toFixed(2)})
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 font-mono text-[11px] text-slate-400">
            Phase 2 baseline quoter active. Use "Switch to Phase 3" with Operator Token to inspect live calibrated regime, crash, latency, and toxicity decisions.
          </div>
        )}
      </section>

      {/* Bottom Full-Width Scrolling Invariant Violation Log */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/80 p-4">
        <div className="mb-2 flex items-center justify-between">
          <h2 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-slate-200">
            <ShieldAlert size={14} className="text-rose-400" /> Real-Time Invariant Violation Audit Log
          </h2>
          <span className="font-mono text-[11px] text-slate-400">
            [TIMESTAMP] [ACTION] [RULE_CODE] [REASON]
          </span>
        </div>

        <div className="max-h-52 overflow-auto rounded-lg border border-slate-800 bg-slate-950/70">
          <table className="w-full border-collapse text-left font-mono text-[11.5px] tabular-nums">
            <thead>
              <tr className="sticky top-0 border-b border-slate-800 bg-slate-900 text-slate-400">
                <th className="px-3 py-1.5">Timestamp</th>
                <th className="px-3 py-1.5">Action</th>
                <th className="px-3 py-1.5">Asset</th>
                <th className="px-3 py-1.5">Reason / Rule</th>
                <th className="px-3 py-1.5">Metric vs. Threshold</th>
              </tr>
            </thead>
            <tbody>
              {(snapshot?.violations ?? []).length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-3 py-6 text-center text-slate-500">
                    Zero invariant violations recorded in current run.
                  </td>
                </tr>
              ) : (
                (snapshot?.violations ?? []).slice(0, 30).map((v) => (
                  <tr key={v.violation_id} className="border-b border-slate-800/60">
                    <td className="px-3 py-1.5 text-slate-400">[{v.created_at}]</td>
                    <td className="px-3 py-1.5 font-bold text-rose-400">[{v.action_taken}]</td>
                    <td className="px-3 py-1.5 text-slate-200">{v.symbol}</td>
                    <td className={`px-3 py-1.5 font-semibold ${v.severity === 'CRITICAL' ? 'text-rose-300' : 'text-amber-300'}`}>
                      [{v.rule_code}]
                    </td>
                    <td className="px-3 py-1.5 text-slate-300">
                      {v.metric_value.toFixed(2)} &gt; {v.threshold_value.toFixed(2)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      {/* Out-of-Band Post-Mortem Modal */}
      {postMortem && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4"
          onClick={() => setPostMortem(null)}
        >
          <div
            className="flex w-full max-w-2xl flex-col gap-3 rounded-xl border border-slate-700 bg-slate-900 p-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <h3 className="flex items-center gap-2 text-sm font-bold text-sky-300">
                <Sparkles size={16} /> Out-of-Band Rule-Based Quantitative Post-Mortem ({postMortem.mode})
              </h3>
              <button
                onClick={() => setPostMortem(null)}
                className="rounded border border-slate-700 bg-slate-800 px-3 py-1 text-xs font-semibold hover:bg-slate-700"
              >
                Close
              </button>
            </div>
            <p className="text-xs leading-relaxed text-slate-200">{postMortem.report}</p>
            {postMortem.causes && postMortem.causes.length > 0 && (
              <div>
                <div className="mb-1 text-xs font-bold text-amber-400">Root Causes</div>
                <ul className="list-disc space-y-1 pl-5 text-xs text-slate-300">
                  {postMortem.causes.map((c, idx) => (
                    <li key={idx}>{c}</li>
                  ))}
                </ul>
              </div>
            )}
            {postMortem.recommendations && postMortem.recommendations.length > 0 && (
              <div>
                <div className="mb-1 text-xs font-bold text-emerald-400">Mitigations</div>
                <ul className="list-disc space-y-1 pl-5 text-xs text-slate-300">
                  {postMortem.recommendations.map((r, idx) => (
                    <li key={idx}>{r}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default App;
