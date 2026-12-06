import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  PolarAngleAxis,
  RadialBar,
  RadialBarChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { BondRiskMetrics, PortfolioDv01Summary } from '../types';

const DEFAULT_SYMBOLS = ['GOVT-2Y', 'NBFC-AA-3Y', 'CORP-AAA-5Y', 'PSU-AAA-7Y', 'GOVT-10Y', 'INFRA-15Y'];

function heatTileClass(absDv01: number): string {
  if (absDv01 >= 10) return 'border-rose-500/60 bg-rose-500/20 text-rose-200';
  if (absDv01 >= 5) return 'border-amber-500/60 bg-amber-500/20 text-amber-200';
  if (absDv01 > 0) return 'border-sky-500/50 bg-sky-500/15 text-sky-200';
  return 'border-slate-800 bg-slate-900/70 text-slate-400';
}

export function Dv01GaugePanel({ summary }: { summary?: PortfolioDv01Summary }) {
  const netDv01 = summary?.net_dv01 ?? 0;
  const grossDv01 = summary?.gross_dv01 ?? 0;
  const maxGauge = 25;
  const pct = Math.min(100, Math.round((Math.abs(netDv01) / maxGauge) * 100));

  const gaugeData = [
    {
      name: 'Net DV01',
      value: pct,
      fill: Math.abs(netDv01) > 15 ? '#f43f5e' : Math.abs(netDv01) > 8 ? '#f59e0b' : '#38bdf8',
    },
  ];

  const symbols = Object.keys(summary?.by_symbol ?? {});
  const activeSymbols = symbols.length > 0 ? symbols : DEFAULT_SYMBOLS;

  const barRows = activeSymbols.map((sym) => {
    const m: BondRiskMetrics | undefined = summary?.by_symbol[sym];
    return {
      symbol: sym,
      posDv01: m ? Number(m.position_dv01.toFixed(2)) : 0,
      absDv01: m ? Number(m.abs_dv01.toFixed(2)) : 0,
      unitDv01: m ? Number(m.unit_dv01.toFixed(4)) : 0,
      modDur: m ? Number(m.modified_duration.toFixed(2)) : 0,
      ytm: m ? Number(m.ytm_pct.toFixed(3)) : 0,
    };
  });

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
      {/* Radial Portfolio Net DV01 Gauge */}
      <div className="flex flex-col items-center justify-between rounded-lg border border-slate-800 bg-slate-900/70 p-3 lg:col-span-4">
        <div className="w-full flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
          <span>Portfolio Net DV01</span>
          <span className="font-mono text-sky-400">$/1bp Shift</span>
        </div>

        <div className="relative h-36 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <RadialBarChart
              cx="50%"
              cy="68%"
              innerRadius="70%"
              outerRadius="105%"
              startAngle={180}
              endAngle={0}
              data={gaugeData}
            >
              <PolarAngleAxis type="number" domain={[0, 100]} angleAxisId={0} tick={false} />
              <RadialBar background={{ fill: '#1e293b' }} dataKey="value" cornerRadius={6} isAnimationActive={false} />
            </RadialBarChart>
          </ResponsiveContainer>
          <div className="pointer-events-none absolute inset-x-0 bottom-3 text-center">
            <div className="font-mono text-xl font-bold tabular-nums text-slate-100">
              {netDv01 >= 0 ? '+' : '-'}${Math.abs(netDv01).toFixed(2)}
            </div>
            <div className="font-mono text-[10px] text-slate-400">
              per 1bp yield move · Gross ${grossDv01.toFixed(2)}
            </div>
          </div>
        </div>
      </div>

      {/* Per-Instrument DV01 Exposure Heatmap + Recharts Bar */}
      <div className="flex flex-col gap-3 rounded-lg border border-slate-800 bg-slate-900/70 p-3 lg:col-span-8">
        <div className="flex items-center justify-between text-[11px] uppercase tracking-wider text-slate-400">
          <span>DV01 Risk Heatmap (Tenor Sensitivity per +1bp Yield Shock)</span>
          <span className="font-mono text-slate-400">Newton-Raphson YTM</span>
        </div>

        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
          {barRows.map((r) => (
            <div key={r.symbol} className={`rounded-md border p-2.5 ${heatTileClass(r.absDv01)}`}>
              <div className="font-mono text-[11px] font-bold">{r.symbol}</div>
              <div className="mt-1 font-mono text-base font-bold tabular-nums">
                {r.posDv01 >= 0 ? '+' : '-'}${Math.abs(r.posDv01).toFixed(2)}
              </div>
              <div className="mt-0.5 font-mono text-[10px] opacity-80">
                YTM {r.ytm.toFixed(2)}% · Dmod {r.modDur.toFixed(2)}y
              </div>
            </div>
          ))}
        </div>

        <div className="h-24 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={barRows} margin={{ top: 4, right: 8, left: -12, bottom: 0 }}>
              <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="symbol" tick={{ fill: '#94a3b8', fontSize: 10 }} stroke="#334155" />
              <YAxis tick={{ fill: '#94a3b8', fontSize: 10 }} stroke="#334155" />
              <Tooltip
                contentStyle={{
                  backgroundColor: '#0f172a',
                  borderColor: '#334155',
                  borderRadius: 8,
                  fontSize: 11,
                  fontFamily: 'ui-monospace, monospace',
                }}
              />
              <Bar dataKey="posDv01" name="Position DV01 ($/bp)" radius={[4, 4, 0, 0]} isAnimationActive={false}>
                {barRows.map((entry) => (
                  <Cell key={entry.symbol} fill={entry.posDv01 >= 0 ? '#38bdf8' : '#f43f5e'} />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>
    </div>
  );
}
