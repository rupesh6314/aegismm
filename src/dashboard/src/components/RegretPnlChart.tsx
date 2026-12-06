import {
  CartesianGrid,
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
      <div className="flex h-40 items-center justify-center font-mono text-[11px] text-[#8E95A2]">
        Collecting live stream equity &amp; regret telemetry...
      </div>
    );
  }

  const rows: ChartRow[] = data.map((pt) => ({
    time: new Date(pt.tsMs).toISOString().slice(11, 19),
    totalPnl: Number(pt.totalPnl.toFixed(2)),
    cumulativeRegret: Number(pt.cumulativeRegret.toFixed(2)),
  }));

  return (
    <div className="h-44 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={rows} margin={{ top: 6, right: 10, left: -10, bottom: 0 }}>
          <CartesianGrid stroke="#22252E" strokeDasharray="2 3" />
          <XAxis
            dataKey="time"
            tick={{ fill: '#59606D', fontSize: 10, fontFamily: 'ui-monospace, monospace' }}
            minTickGap={28}
            stroke="#262930"
          />
          <YAxis
            tick={{ fill: '#59606D', fontSize: 10, fontFamily: 'ui-monospace, monospace' }}
            stroke="#262930"
            tickFormatter={(v: number) => `$${v}`}
          />
          <ReferenceLine y={0} stroke="#363B47" strokeDasharray="3 3" />
          <Tooltip
            contentStyle={{
              backgroundColor: '#14161A',
              borderColor: '#262930',
              borderRadius: 3,
              fontSize: 11,
              color: '#E6E8EC',
              fontFamily: 'ui-monospace, monospace',
            }}
          />
          <Line
            type="monotone"
            dataKey="totalPnl"
            name="Net Equity PnL ($)"
            stroke="#6B8CAE"
            strokeWidth={1.85}
            dot={false}
            isAnimationActive={false}
          />
          <Line
            type="monotone"
            dataKey="cumulativeRegret"
            name="Counterfactual Regret ($)"
            stroke="#D4952A"
            strokeWidth={1.5}
            strokeDasharray="4 2"
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
