import { useEffect, useRef, useState } from 'react';
import { Dv01GaugePanel } from './components/Dv01GaugePanel';
import { RegretPnlChart } from './components/RegretPnlChart';
import { ToxicityHeatmap } from './components/ToxicityHeatmap';
import type { ChaosConfig, GatewaySnapshot, PostMortemReport } from './types';

function wsUrl(): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/ws/mission-control`;
}

function regimeTagClass(regime: string): string {
  if (regime === 'CALM') {
    return 'text-[#2B9A74] border-[#2B9A74]/35 bg-[#2B9A74]/10';
  }
  if (regime === 'HIGH_VOLATILITY' || regime === 'PREDATOR_FLOW' || regime === 'LIQUIDITY_STRESS') {
    return 'text-[#D4952A] border-[#D4952A]/40 bg-[#D4952A]/10';
  }
  if (
    regime === 'FLASH_CRASH' ||
    regime === 'EXTREME_CRASH' ||
    regime === 'TOXIC_FLOW' ||
    regime === 'PRICE_JUMP' ||
    regime === 'DATA_STALE'
  ) {
    return 'text-[#E38B8B] border-[#C94A4A]/45 bg-[#C94A4A]/12';
  }
  return 'text-[#8E95A2] border-[#2D313B] bg-[#1E2128]';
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
  const [rightTab, setRightTab] = useState<'chaos' | 'toxicity' | 'regret'>('chaos');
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
          // ignore malformed WS packet
        }
      };

      ws.onclose = () => {
        if (!alive) return;
        setWsStatus('OFFLINE');
        timer = window.setTimeout(connect, 1000);
      };
    };

    connect();
    fetch('/api/snapshot')
      .then((r) => r.json())
      .then((s: GatewaySnapshot) => {
        if (alive) setSnapshot(s);
      })
      .catch(() => {});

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
    } else if (res.ok) {
      setAuthError(null);
    }
    return res;
  };

  const updateChaos = async (patch: Partial<ChaosConfig>) => {
    if (!snapshot) return;
    await postAdminJson('/api/chaos', { ...snapshot.chaos, ...patch });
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

  const setStrategyProfile = async (target: 'phase2_baseline' | 'phase3_adaptive') => {
    if (!snapshot || switchingProfile || snapshot.strategyProfile === target) return;
    setSwitchingProfile(true);
    try {
      await postAdminJson('/api/strategy/profile', { strategy_profile: target });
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
      const headers: Record<string, string> = { 'Content-Type': 'application/json' };
      if (adminToken.trim()) {
        headers['x-aegis-admin-token'] = adminToken.trim();
      }
      const res = await fetch('/api/postmortem', { method: 'POST', headers });
      if (res.status === 403) {
        setAuthError('Operator token required (403)');
        return;
      }
      if (res.ok) {
        setAuthError(null);
      }
      const data = (await res.json()) as PostMortemReport;
      setPostMortem(data);
    } finally {
      setLoadingPm(false);
    }
  };

  const t = snapshot?.telemetry;
  const chaos = snapshot?.chaos;
  const isPhase3 = snapshot?.strategyProfile === 'phase3_adaptive';
  const netCapital = (snapshot?.policyConfig.initialCapital ?? 10000) + (t?.totalPnl ?? 0);
  const netPct = (((t?.totalPnl ?? 0) / (snapshot?.policyConfig.initialCapital ?? 10000)) * 100).toFixed(2);
  const maxToxicCapPct = ((snapshot?.policyConfig.maxToxicFillRate ?? 0.45) * 100).toFixed(0);
  const netDv01 = snapshot?.portfolioDv01?.net_dv01 ?? 0;
  const grossDv01 = snapshot?.portfolioDv01?.gross_dv01 ?? 0;

  return (
    <div className="flex min-h-screen flex-col bg-[#111214] text-[#E6E8EC] text-[12px]">
      {/* Slim Top Masthead */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#262930] bg-[#14161A] px-4 py-2">
        <div className="flex flex-wrap items-center gap-4">
          <div className="flex items-baseline gap-2">
            <span className="text-[13px] font-bold tracking-[0.08em] text-[#E6E8EC]">AEGIS</span>
            <span className="text-[11px] tracking-[0.04em] text-[#59606D]">
              // FIXED-INCOME DEALER &amp; COMPLIANCE DESK
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 font-mono text-[11px] text-[#8E95A2]">
            <span className="inline-flex items-center gap-1.5">
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  wsStatus === 'LIVE' ? 'bg-[#2B9A74]' : 'bg-[#C94A4A]'
                }`}
              />
              WS {wsStatus}
            </span>
            <span className="text-[#363B47]">·</span>
            <span className="inline-flex items-center gap-1.5">
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  snapshot?.quantConnected ? 'bg-[#2B9A74]' : 'bg-[#D4952A]'
                }`}
              />
              QUANT {snapshot?.quantConnected ? 'STREAMING' : 'WAITING'}
            </span>
            <span className="text-[#363B47]">·</span>
            <span>
              DB {(snapshot?.dbBackend ?? 'pglite').toUpperCase()}
              {snapshot?.dbLocked ? ' [LOCKED]' : ''}
            </span>
            <span className="text-[#363B47]">·</span>
            <span className="tabular-nums">SEQ #{snapshot?.seq ?? 0}</span>
            <span className="text-[#363B47]">·</span>
            <span
              className={
                snapshot?.halted
                  ? 'font-semibold text-[#C94A4A]'
                  : snapshot && snapshot.adaptiveSpreadMult > 1
                    ? 'font-semibold text-[#D4952A]'
                    : 'text-[#2B9A74]'
              }
            >
              {snapshot?.halted
                ? 'KILL_SWITCH_ACTIVE'
                : snapshot && snapshot.adaptiveSpreadMult > 1
                  ? `THROTTLED (${snapshot.adaptiveSpreadMult.toFixed(1)}x)`
                  : 'POLICY HEALTHY'}
            </span>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {authError && (
            <span className="rounded-[2px] border border-[#C94A4A]/50 bg-[#C94A4A]/12 px-2 py-0.5 font-mono text-[11px] text-[#E38B8B]">
              {authError}
            </span>
          )}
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
            className="w-32 rounded-[3px] border border-[#262930] bg-[#0E1013] px-2.5 py-1 font-mono text-[11px] text-[#E6E8EC] placeholder:text-[#59606D] focus:border-[#6B8CAE] focus:outline-none"
          />

          <div className="inline-flex overflow-hidden rounded-[3px] border border-[#262930] bg-[#0E1013] text-[11px]">
            <button
              type="button"
              onClick={() => setStrategyProfile('phase2_baseline')}
              disabled={switchingProfile || !snapshot}
              className={`px-2.5 py-1 transition-colors ${
                !isPhase3
                  ? 'bg-[#22262E] font-semibold text-[#E6E8EC]'
                  : 'text-[#8E95A2] hover:text-[#E6E8EC]'
              }`}
            >
              Phase 2 Baseline
            </button>
            <button
              type="button"
              onClick={() => setStrategyProfile('phase3_adaptive')}
              disabled={switchingProfile || !snapshot}
              className={`border-l border-[#262930] px-2.5 py-1 transition-colors ${
                isPhase3
                  ? 'bg-[#22262E] font-semibold text-[#E6E8EC]'
                  : 'text-[#8E95A2] hover:text-[#E6E8EC]'
              }`}
            >
              Phase 3 Adaptive
            </button>
          </div>

          <button
            type="button"
            onClick={runPostMortem}
            disabled={loadingPm}
            className="rounded-[3px] border border-[#2D313B] bg-[#1B1E24] px-2.5 py-1 text-[11px] font-medium text-[#D5D9E0] hover:border-[#3D4350] hover:bg-[#22262E]"
          >
            {loadingPm ? 'Analyzing...' : 'Rule-Based Post-Mortem'}
          </button>

          <button
            type="button"
            onClick={toggleKillSwitch}
            className={`rounded-[3px] border px-2.5 py-1 text-[11px] font-semibold ${
              snapshot?.halted
                ? 'border-[#2B9A74]/50 bg-[#2B9A74]/14 text-[#2B9A74] hover:bg-[#2B9A74]/22'
                : 'border-[#C94A4A]/55 bg-[#C94A4A]/14 text-[#E38B8B] hover:bg-[#C94A4A]/22'
            }`}
          >
            {snapshot?.halted ? 'Resume Engine' : 'Kill Switch'}
          </button>
        </div>
      </header>

      {/* Hairline Metric Ticker Strip */}
      <section className="grid grid-cols-2 border-b border-[#262930] bg-[#14161A] sm:grid-cols-3 lg:grid-cols-6">
        <div className="border-b border-r border-[#262930] px-4 py-2.5 lg:border-b-0">
          <div className="text-[10px] uppercase tracking-[0.07em] text-[#8E95A2]">Net Portfolio Equity</div>
          <div className="mt-0.5 font-mono text-[17px] font-semibold tabular-nums text-[#E6E8EC]">
            ${netCapital.toFixed(2)}
          </div>
          <div
            className={`font-mono text-[11px] tabular-nums ${
              (t?.totalPnl ?? 0) >= 0 ? 'text-[#2B9A74]' : 'text-[#C94A4A]'
            }`}
          >
            {(t?.totalPnl ?? 0) >= 0 ? '+' : ''}
            {netPct}% vs ${((snapshot?.policyConfig.initialCapital ?? 10000) / 1000).toFixed(0)}k cap
          </div>
        </div>

        <div className="border-b border-r border-[#262930] px-4 py-2.5 lg:border-b-0">
          <div className="text-[10px] uppercase tracking-[0.07em] text-[#8E95A2]">Realized / MTM PnL</div>
          <div
            className={`mt-0.5 font-mono text-[17px] font-semibold tabular-nums ${
              (t?.realizedPnl ?? 0) >= 0 ? 'text-[#2B9A74]' : 'text-[#C94A4A]'
            }`}
          >
            {(t?.realizedPnl ?? 0) >= 0 ? '+' : '-'}${Math.abs(t?.realizedPnl ?? 0).toFixed(2)}
          </div>
          <div className="font-mono text-[11px] tabular-nums text-[#8E95A2]">
            MTM{' '}
            <span className={(t?.mtmPnl ?? 0) >= 0 ? 'text-[#2B9A74]' : 'text-[#C94A4A]'}>
              {(t?.mtmPnl ?? 0) >= 0 ? '+' : '-'}${Math.abs(t?.mtmPnl ?? 0).toFixed(2)}
            </span>
          </div>
        </div>

        <div className="border-b border-r border-[#262930] px-4 py-2.5 lg:border-b-0">
          <div className="text-[10px] uppercase tracking-[0.07em] text-[#8E95A2]">Drawdown / Kill Cap</div>
          <div
            className={`mt-0.5 font-mono text-[17px] font-semibold tabular-nums ${
              (t?.drawdownPct ?? 0) >= 12 ? 'text-[#C94A4A]' : 'text-[#E6E8EC]'
            }`}
          >
            {(t?.drawdownPct ?? 0).toFixed(2)}%
          </div>
          <div className="font-mono text-[11px] tabular-nums text-[#8E95A2]">
            ${(t?.drawdownDollars ?? 0).toFixed(2)} /{' '}
            {((snapshot?.policyConfig.maxDrawdownPct ?? 0.15) * 100).toFixed(1)}%
          </div>
        </div>

        <div className="border-b border-r border-[#262930] px-4 py-2.5 lg:border-b-0">
          <div className="text-[10px] uppercase tracking-[0.07em] text-[#8E95A2]">Portfolio DV01</div>
          <div className="mt-0.5 font-mono text-[17px] font-semibold tabular-nums text-[#7DA0C4]">
            {netDv01 >= 0 ? '+' : '-'}${Math.abs(netDv01).toFixed(2)}
            <span className="text-[11px] font-normal text-[#8E95A2]"> /bp</span>
          </div>
          <div className="font-mono text-[11px] tabular-nums text-[#8E95A2]">
            Gross ${grossDv01.toFixed(2)} · Notional ${(t?.grossNotional ?? 0).toFixed(0)}
          </div>
        </div>

        <div className="border-r border-[#262930] px-4 py-2.5">
          <div className="text-[10px] uppercase tracking-[0.07em] text-[#8E95A2]">Rolling Toxicity Rate</div>
          <div
            className={`mt-0.5 font-mono text-[17px] font-semibold tabular-nums ${
              (t?.toxicFillRate ?? 0) >= 0.45
                ? 'text-[#C94A4A]'
                : (t?.toxicFillRate ?? 0) >= 0.25
                  ? 'text-[#D4952A]'
                  : 'text-[#2B9A74]'
            }`}
          >
            {((t?.toxicFillRate ?? 0) * 100).toFixed(1)}%
          </div>
          <div className="font-mono text-[11px] tabular-nums text-[#8E95A2]">
            500ms {(t?.avgMarkout500Bps ?? 0).toFixed(1)} bps · {maxToxicCapPct}% cap
          </div>
        </div>

        <div className="px-4 py-2.5">
          <div className="text-[10px] uppercase tracking-[0.07em] text-[#8E95A2]">Execution Throughput</div>
          <div className="mt-0.5 font-mono text-[17px] font-semibold tabular-nums text-[#E6E8EC]">
            {(t?.throughputVerdictsPerSec ?? 0).toFixed(0)}{' '}
            <span className="text-[11px] font-normal text-[#8E95A2]">V/s</span>
          </div>
          <div className="font-mono text-[11px] tabular-nums text-[#8E95A2]">
            p95 {(t?.latencyP95Ms ?? 0).toFixed(1)}ms · Lag {(t?.queueLagMs ?? 0).toFixed(1)}ms ·{' '}
            {t?.acceptedTrades ?? 0}/{t?.rejectedTrades ?? 0}
          </div>
        </div>
      </section>

      {/* Main Asymmetric Workspace */}
      <main className="grid flex-1 grid-cols-1 gap-2.5 p-3 lg:grid-cols-12">
        {/* Left Column: Unified Quoting Blotter + Audit Tape */}
        <div className="flex flex-col gap-2.5 lg:col-span-8">
          <section className="overflow-hidden rounded-[3px] border border-[#262930] bg-[#17191D]">
            <div className="flex h-8 items-center justify-between border-b border-[#262930] bg-[#14161A] px-3">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#C4C9D2]">
                6-Bond Quoting Blotter &amp; Phase 3 Defense Matrix
              </h2>
              <span className="font-mono text-[11px] text-[#8E95A2]">
                Profile: {snapshot?.strategyProfile ?? 'phase2_baseline'} · Regime:{' '}
                {snapshot?.strategyRegime ?? 'NORMAL_MM'}
              </span>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left font-mono text-[11.5px] tabular-nums">
                <thead>
                  <tr className="border-b border-[#262930] bg-[#15171B] text-[10px] uppercase tracking-[0.05em] text-[#8E95A2]">
                    <th className="px-2.5 py-1.5">Instrument</th>
                    <th className="px-2.5 py-1.5 text-right">Bid Sz × Px</th>
                    <th className="px-2.5 py-1.5 text-right">Fair / Mid</th>
                    <th className="px-2.5 py-1.5 text-right">Ask Px × Sz</th>
                    <th className="px-2.5 py-1.5 text-right">Sprd</th>
                    <th className="px-2.5 py-1.5 text-right">YTM %</th>
                    <th className="px-2.5 py-1.5 text-right">Inv / DV01</th>
                    <th className="px-2.5 py-1.5">Regime (Conf)</th>
                    <th className="px-2.5 py-1.5 text-right">Mult</th>
                    <th className="px-2.5 py-1.5">Tox / Defense</th>
                  </tr>
                </thead>
                <tbody>
                  {(snapshot?.quotes ?? []).length === 0 ? (
                    <tr>
                      <td colSpan={10} className="px-3 py-8 text-center text-[#8E95A2]">
                        Waiting for live bond quotes from Quant Engine...
                      </td>
                    </tr>
                  ) : (
                    (snapshot?.quotes ?? []).map((q) => {
                      const pos = snapshot?.positions.find((p) => p.symbol === q.symbol);
                      const inv = pos?.inventory ?? q.inventory;
                      const posDv01 = q.position_dv01 ?? snapshot?.portfolioDv01?.by_symbol[q.symbol]?.position_dv01 ?? 0;
                      const p3 = snapshot?.phase3State?.by_symbol[q.symbol];
                      return (
                        <tr
                          key={q.symbol}
                          className="border-b border-[#20232A] last:border-b-0 hover:bg-[#1C1F25]"
                        >
                          <td className="px-2.5 py-2 font-semibold text-[#E6E8EC]">{q.symbol}</td>
                          <td className="px-2.5 py-2 text-right text-[#2B9A74]">
                            {q.bid_size} × {q.bid_price.toFixed(3)}
                          </td>
                          <td className="px-2.5 py-2 text-right text-[#D7DBE2]">
                            {q.fair_value.toFixed(3)}
                          </td>
                          <td className="px-2.5 py-2 text-right text-[#C94A4A]">
                            {q.ask_price.toFixed(3)} × {q.ask_size}
                          </td>
                          <td className="px-2.5 py-2 text-right text-[#D7DBE2]">
                            {q.spread_bps.toFixed(1)} bps
                          </td>
                          <td className="px-2.5 py-2 text-right text-[#8E95A2]">
                            {(q.fair_ytm_pct ?? 0).toFixed(2)}%
                          </td>
                          <td
                            className={`px-2.5 py-2 text-right ${
                              inv > 0 ? 'text-[#7DA0C4]' : inv < 0 ? 'text-[#D4952A]' : 'text-[#8E95A2]'
                            }`}
                          >
                            {inv >= 0 ? `+${inv}` : inv} / {posDv01 >= 0 ? '+' : ''}
                            {posDv01.toFixed(2)}
                          </td>
                          <td className="px-2.5 py-2">
                            {p3 ? (
                              <span className="inline-flex items-center gap-1.5">
                                <span
                                  className={`rounded-[2px] border px-1.5 py-0.5 text-[10px] font-semibold ${regimeTagClass(p3.regime)}`}
                                >
                                  {p3.regime}
                                </span>
                                <span className="text-[10.5px] text-[#8E95A2]">
                                  {(p3.regime_confidence * 100).toFixed(0)}%
                                </span>
                              </span>
                            ) : (
                              <span className="rounded-[2px] border border-[#2D313B] bg-[#1E2128] px-1.5 py-0.5 text-[10px] text-[#8E95A2]">
                                {q.status}
                              </span>
                            )}
                          </td>
                          <td
                            className={`px-2.5 py-2 text-right ${
                              p3 && p3.spread_mult > 1.05 ? 'text-[#D4952A]' : 'text-[#D7DBE2]'
                            }`}
                          >
                            {p3 ? `${p3.spread_mult.toFixed(2)}x` : `${snapshot?.adaptiveSpreadMult.toFixed(2) ?? '1.00'}x`}
                          </td>
                          <td className="px-2.5 py-2 text-[11px] text-[#8E95A2]">
                            {p3 ? (
                              <span>
                                {p3.toxicity_class.replace('RANDOM_NOISE', 'NOISE').replace('INSUFFICIENT_EVIDENCE', 'WARM')} ·{' '}
                                <span className={p3.defensive_action !== 'NORMAL' ? 'text-[#D4952A]' : 'text-[#D7DBE2]'}>
                                  {p3.defensive_action}
                                </span>
                              </span>
                            ) : (
                              <span>Phase 2 AS</span>
                            )}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {/* Bottom Pre-Trade Invariant Audit Tape */}
          <section className="flex flex-1 flex-col overflow-hidden rounded-[3px] border border-[#262930] bg-[#17191D]">
            <div className="flex h-8 items-center justify-between border-b border-[#262930] bg-[#14161A] px-3">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#C4C9D2]">
                Pre-Trade Invariant Audit Tape
              </h2>
              <span className="font-mono text-[10.5px] text-[#8E95A2]">
                POSTGRES SELECT FOR UPDATE · [TS] [VERDICT] [SYMBOL] [RULE]
              </span>
            </div>

            <div className="max-h-56 flex-1 overflow-auto font-mono text-[11px] tabular-nums">
              <table className="w-full border-collapse text-left">
                <tbody>
                  {(snapshot?.violations ?? []).length === 0 ? (
                    <tr>
                      <td className="px-3 py-6 text-center text-[#8E95A2]">
                        Zero invariant violations recorded in current run. All fills inside risk bounds.
                      </td>
                    </tr>
                  ) : (
                    (snapshot?.violations ?? []).slice(0, 30).map((v) => (
                      <tr key={v.violation_id} className="border-b border-[#1F2229] last:border-b-0">
                        <td className="w-40 px-3 py-1.5 text-[#59606D]">[{v.created_at.slice(11, 21)}]</td>
                        <td className="w-28 px-2 py-1.5 font-semibold text-[#C94A4A]">[{v.action_taken}]</td>
                        <td className="w-28 px-2 py-1.5 text-[#E6E8EC]">{v.symbol}</td>
                        <td
                          className={`w-52 px-2 py-1.5 font-semibold ${
                            v.severity === 'CRITICAL' ? 'text-[#E38B8B]' : 'text-[#D4952A]'
                          }`}
                        >
                          [{v.rule_code}]
                        </td>
                        <td className="px-3 py-1.5 text-[#8E95A2]">
                          {v.metric_value.toFixed(2)} &gt; {v.threshold_value.toFixed(2)}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </div>

        {/* Right Column: Analytical & Stress Control Stack */}
        <div className="flex flex-col gap-2.5 lg:col-span-4">
          <section className="rounded-[3px] border border-[#262930] bg-[#17191D]">
            <div className="flex h-8 items-center justify-between border-b border-[#262930] bg-[#14161A] px-3">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#C4C9D2]">
                Cumulative P&amp;L vs. Regret
              </h2>
              <span className="font-mono text-[10.5px] text-[#8E95A2]">
                <span className="text-[#7DA0C4]">━ Equity</span> &nbsp;{' '}
                <span className="text-[#D4952A]">┈ Regret</span>
              </span>
            </div>
            <div className="p-2.5">
              <RegretPnlChart data={snapshot?.pnlHistory ?? []} />
            </div>
          </section>

          <section className="rounded-[3px] border border-[#262930] bg-[#17191D]">
            <div className="flex h-8 items-center justify-between border-b border-[#262930] bg-[#14161A] px-3">
              <h2 className="text-[11px] font-semibold uppercase tracking-[0.05em] text-[#C4C9D2]">
                Signed DV01 Risk Ladder
              </h2>
              <span className="font-mono text-[10.5px] text-[#8E95A2]">$/bp Centered @ 0</span>
            </div>
            <div className="p-3">
              <Dv01GaugePanel summary={snapshot?.portfolioDv01} />
            </div>
          </section>

          {/* Compact Tabbed Control & Forensic Drawer */}
          <section className="flex flex-1 flex-col overflow-hidden rounded-[3px] border border-[#262930] bg-[#17191D]">
            <div className="flex border-b border-[#262930] bg-[#14161A]">
              {(
                [
                  ['chaos', 'Chaos Controls'],
                  ['toxicity', 'Toxicity Matrix'],
                  ['regret', 'Regret Ledger'],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setRightTab(key)}
                  className={`border-r border-[#262930] px-3 py-2 text-[10.5px] font-semibold uppercase tracking-[0.04em] ${
                    rightTab === key
                      ? 'border-b-2 border-b-[#6B8CAE] bg-[#17191D] text-[#E6E8EC]'
                      : 'text-[#8E95A2] hover:text-[#E6E8EC]'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>

            {rightTab === 'chaos' && (
              <div className="flex flex-col gap-2.5 p-3">
                <div className="grid grid-cols-2 gap-2.5">
                  <div className="rounded-[2px] border border-[#242730] bg-[#131518] p-2">
                    <div className="mb-1 flex justify-between text-[11px] text-[#8E95A2]">
                      <span>Feed Latency</span>
                      <span className="font-mono text-[#E6E8EC]">{chaos?.latency_ms ?? 0} ms</span>
                    </div>
                    <input
                      type="range"
                      min={0}
                      max={2500}
                      step={50}
                      value={chaos?.latency_ms ?? 0}
                      onChange={(e) => updateChaos({ latency_ms: Number(e.target.value) })}
                      className="desk-slider w-full"
                    />
                  </div>

                  <div className="rounded-[2px] border border-[#242730] bg-[#131518] p-2">
                    <div className="mb-1 flex justify-between text-[11px] text-[#8E95A2]">
                      <span>Packet Loss</span>
                      <span className="font-mono text-[#E6E8EC]">{chaos?.packet_loss_pct ?? 0}%</span>
                    </div>
                    <input
                      type="range"
                      min={0}
                      max={50}
                      step={5}
                      value={chaos?.packet_loss_pct ?? 0}
                      onChange={(e) => updateChaos({ packet_loss_pct: Number(e.target.value) })}
                      className="desk-slider w-full"
                    />
                  </div>

                  <div className="rounded-[2px] border border-[#242730] bg-[#131518] p-2">
                    <div className="mb-1 flex justify-between text-[11px] text-[#8E95A2]">
                      <span>Vol Multiplier</span>
                      <span className="font-mono text-[#E6E8EC]">{(chaos?.vol_multiplier ?? 1).toFixed(1)}x</span>
                    </div>
                    <input
                      type="range"
                      min={0.5}
                      max={5}
                      step={0.25}
                      value={chaos?.vol_multiplier ?? 1}
                      onChange={(e) => updateChaos({ vol_multiplier: Number(e.target.value) })}
                      className="desk-slider w-full"
                    />
                  </div>

                  <div className="rounded-[2px] border border-[#242730] bg-[#131518] p-2">
                    <div className="mb-1 flex justify-between text-[11px] text-[#8E95A2]">
                      <span>Predator Flow</span>
                      <span className="font-mono text-[#E6E8EC]">{(chaos?.predator_aggression ?? 1).toFixed(1)}x</span>
                    </div>
                    <input
                      type="range"
                      min={0}
                      max={4}
                      step={0.25}
                      value={chaos?.predator_aggression ?? 1}
                      onChange={(e) => updateChaos({ predator_aggression: Number(e.target.value) })}
                      className="desk-slider w-full"
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2 font-mono text-[11px]">
                  <button
                    type="button"
                    onClick={() => updateChaos({ stale_quote_freeze: !chaos?.stale_quote_freeze })}
                    className={`rounded-[2px] border px-2 py-1.5 font-semibold ${
                      chaos?.stale_quote_freeze
                        ? 'border-[#C94A4A]/55 bg-[#C94A4A]/14 text-[#E38B8B]'
                        : 'border-[#2B303A] bg-[#131518] text-[#8E95A2] hover:text-[#E6E8EC]'
                    }`}
                  >
                    Stale Freeze: {chaos?.stale_quote_freeze ? 'ON' : 'OFF'}
                  </button>

                  <button
                    type="button"
                    onClick={() => updateChaos({ blackout_active: !chaos?.blackout_active })}
                    className={`rounded-[2px] border px-2 py-1.5 font-semibold ${
                      chaos?.blackout_active
                        ? 'border-[#C94A4A]/55 bg-[#C94A4A]/14 text-[#E38B8B]'
                        : 'border-[#2B303A] bg-[#131518] text-[#8E95A2] hover:text-[#E6E8EC]'
                    }`}
                  >
                    Blackout: {chaos?.blackout_active ? 'ON' : 'OFF'}
                  </button>
                </div>

                <div className="grid grid-cols-3 gap-2 font-mono text-[11px]">
                  <button
                    type="button"
                    onClick={injectTenPctFlashCrash}
                    className="rounded-[2px] border border-[#D4952A]/45 bg-[#131518] px-2 py-1.5 font-semibold text-[#D4952A] hover:bg-[#D4952A]/10"
                  >
                    Flash Shock -10%
                  </button>
                  <button
                    type="button"
                    onClick={triggerLatencyAttack}
                    className="rounded-[2px] border border-[#2B303A] bg-[#131518] px-2 py-1.5 font-semibold text-[#D7DBE2] hover:border-[#3A404D]"
                  >
                    Latency Attack
                  </button>
                  <button
                    type="button"
                    onClick={resetSimulation}
                    className="rounded-[2px] border border-[#2B303A] bg-[#131518] px-2 py-1.5 font-semibold text-[#8E95A2] hover:text-[#E6E8EC]"
                  >
                    Reset Run
                  </button>
                </div>
              </div>
            )}

            {rightTab === 'toxicity' && (
              <div className="p-3">
                <ToxicityHeatmap cells={snapshot?.heatmap ?? []} />
              </div>
            )}

            {rightTab === 'regret' && (
              <div className="max-h-56 overflow-auto">
                <table className="w-full border-collapse text-left font-mono text-[11px] tabular-nums">
                  <thead>
                    <tr className="sticky top-0 border-b border-[#262930] bg-[#14161A] text-[10px] uppercase text-[#8E95A2]">
                      <th className="px-2.5 py-1.5">Asset</th>
                      <th className="px-2 py-1.5">Side</th>
                      <th className="px-2 py-1.5 text-right">500ms</th>
                      <th className="px-2 py-1.5 text-right">1000ms</th>
                      <th className="px-2.5 py-1.5 text-right">State</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(snapshot?.regretLedger ?? []).slice(0, 18).map((r) => (
                      <tr key={r.trade_id} className="border-b border-[#1F2229] last:border-b-0">
                        <td className="px-2.5 py-1.5 font-semibold text-[#E6E8EC]">{r.symbol}</td>
                        <td className={`px-2 py-1.5 ${r.side === 'BUY' ? 'text-[#2B9A74]' : 'text-[#C94A4A]'}`}>
                          {r.side}
                        </td>
                        <td
                          className={`px-2 py-1.5 text-right ${
                            (r.markout_500ms_bps ?? 0) < 0 ? 'text-[#C94A4A]' : 'text-[#2B9A74]'
                          }`}
                        >
                          {r.markout_500ms_bps !== null ? `${r.markout_500ms_bps.toFixed(1)} bps` : '…'}
                        </td>
                        <td
                          className={`px-2 py-1.5 text-right ${
                            (r.markout_1000ms_bps ?? 0) < 0 ? 'text-[#C94A4A]' : 'text-[#2B9A74]'
                          }`}
                        >
                          {r.markout_1000ms_bps !== null ? `${r.markout_1000ms_bps.toFixed(1)} bps` : '…'}
                        </td>
                        <td className="px-2.5 py-1.5 text-right">
                          {r.is_toxic_fill ? (
                            <span className="font-semibold text-[#C94A4A]">TOXIC</span>
                          ) : (
                            <span className="text-[#8E95A2]">{r.status}</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      </main>

      {/* Out-of-Band Rule-Based Post-Mortem Modal */}
      {postMortem && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[#090A0C]/80 p-4"
          onClick={() => setPostMortem(null)}
        >
          <div
            className="flex w-full max-w-2xl flex-col gap-3 rounded-[3px] border border-[#262930] bg-[#17191D] p-5"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-[#262930] pb-2.5">
              <h3 className="text-xs font-semibold uppercase tracking-[0.06em] text-[#E6E8EC]">
                Out-of-Band Rule-Based Quantitative Post-Mortem ({postMortem.mode})
              </h3>
              <button
                type="button"
                onClick={() => setPostMortem(null)}
                className="rounded-[3px] border border-[#2D313B] bg-[#1B1E24] px-3 py-1 text-[11px] font-medium text-[#D5D9E0] hover:bg-[#22262E]"
              >
                Close
              </button>
            </div>
            <p className="text-xs leading-relaxed text-[#D7DBE2]">{postMortem.report}</p>
            {postMortem.causes && postMortem.causes.length > 0 && (
              <div>
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-[#D4952A]">
                  Root Causes
                </div>
                <ul className="list-disc space-y-1 pl-5 text-xs text-[#8E95A2]">
                  {postMortem.causes.map((c, idx) => (
                    <li key={idx}>{c}</li>
                  ))}
                </ul>
              </div>
            )}
            {postMortem.recommendations && postMortem.recommendations.length > 0 && (
              <div>
                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-[#2B9A74]">
                  Mitigations
                </div>
                <ul className="list-disc space-y-1 pl-5 text-xs text-[#8E95A2]">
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
