import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { PnlPoint } from '../types';

interface ChartRow {
  time: string;
  totalPnl: number;
  cumulativeRegret: number;
}

export function RegretPnlChart({ data }: { data: PnlPoint[] }) {
  if (data.length < 2) {
    return (
      <div className="flex h-52 items-center justify-center text-xs font-mono text-slate-400">
        Collecting live Redis / WebSocket PnL telemetry...
      </div>
    );
  }

  const rows: ChartRow[] = data.map((pt) => ({
    time: new Date(pt.tsMs).toISOString().slice(11, 19),
    totalPnl: Number(pt.totalPnl.toFixed(2)),
    cumulativeRegret: Number(pt.cumulativeRegret.toFixed(2)),
  }));

  return (
    <div className="h-56 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={rows} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
          <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" />
          <XAxis
            dataKey="time"
            tick={{ fill: '#94a3b8', fontSize: 10 }}
            minTickGap={24}
            stroke="#334155"
          />
          <YAxis
            tick={{ fill: '#94a3b8', fontSize: 10 }}
            stroke="#334155"
            tickFormatter={(v: number) => `$${v}`}
          />
          <ReferenceLine y={0} stroke="#475569" strokeDasharray="4 4" />
          <Tooltip
            contentStyle={{
              backgroundColor: '#0f172a',
              borderColor: '#334155',
              borderRadius: 8,
              fontSize: 12,
              fontFamily: 'ui-monospace, monospace',
            }}
          />
          <Legend wrapperStyle={{ fontSize: 11 }} />
          <Line
            type="monotone"
            dataKey="totalPnl"
            name="Equity PnL ($)"
            stroke="#10b981"
            strokeWidth={2.2}
            dot={false}
            isAnimationActive={false}
          />
          <Line
            type="monotone"
            dataKey="cumulativeRegret"
            name="Counterfactual Regret ($)"
            stroke="#f59e0b"
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
