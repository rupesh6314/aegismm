import { Fragment } from 'react';
import type { HeatmapCell } from '../types';

const DEFAULT_SYMBOLS = ['GOVT-2Y', 'NBFC-AA-3Y', 'CORP-AAA-5Y', 'PSU-AAA-7Y', 'GOVT-10Y', 'INFRA-15Y'];

function cellClasses(cell: HeatmapCell | undefined): string {
  if (!cell || cell.totalFills === 0) return 'bg-[#111214] text-[#59606D] border-[#22252D]';
  const r = cell.toxicRate;
  if (r >= 0.5) return 'bg-[#C94A4A]/30 text-[#E6E8EC] border-[#C94A4A]/60';
  if (r >= 0.3) return 'bg-[#D4952A]/25 text-[#E6E8EC] border-[#D4952A]/55';
  if (r > 0) return 'bg-[#D4952A]/12 text-[#D4952A] border-[#D4952A]/35';
  return 'bg-[#2B9A74]/18 text-[#2B9A74] border-[#2B9A74]/40';
}

export function ToxicityHeatmap({ cells }: { cells: HeatmapCell[] }) {
  const buckets = Array.from(new Set(cells.map((c) => c.bucketTs))).sort((a, b) => a - b);
  if (buckets.length === 0) {
    return (
      <div className="py-6 text-center font-mono text-[11px] text-[#8E95A2]">
        Waiting for settled fills to populate 5s time buckets...
      </div>
    );
  }

  const lookup = new Map<string, HeatmapCell>();
  for (const c of cells) {
    lookup.set(`${c.bucketTs}:${c.symbol}`, c);
  }

  const presentSymbols = Array.from(new Set(cells.map((c) => c.symbol)));
  const activeSymbols = presentSymbols.length > 0 ? presentSymbols : DEFAULT_SYMBOLS;

  return (
    <div className="overflow-x-auto">
      <div
        className="grid items-center gap-1"
        style={{ gridTemplateColumns: `98px repeat(${buckets.length}, minmax(40px, 1fr))` }}
      >
        <div className="font-mono text-[10px] uppercase tracking-wider text-[#8E95A2]">Asset / UTC</div>
        {buckets.map((b) => {
          const sample = cells.find((c) => c.bucketTs === b);
          return (
            <div key={b} className="text-center font-mono text-[10px] text-[#8E95A2]">
              {sample?.bucketLabel.slice(3) ?? ''}
            </div>
          );
        })}

        {activeSymbols.map((sym) => (
          <Fragment key={sym}>
            <div className="font-mono text-[11px] font-semibold text-[#D7DBE2]">{sym}</div>
            {buckets.map((b) => {
              const cell = lookup.get(`${b}:${sym}`);
              const pct = cell && cell.totalFills > 0 ? `${Math.round(cell.toxicRate * 100)}%` : '·';
              const title = cell
                ? `${sym} @ ${cell.bucketLabel} | Toxic ${cell.toxicFills}/${cell.totalFills} | Avg Markout: ${cell.avgMarkoutBps} bps`
                : `${sym}: no fills`;
              return (
                <div
                  key={`${sym}-${b}`}
                  title={title}
                  className={`flex h-6 items-center justify-center rounded-[2px] border font-mono text-[10px] font-semibold tabular-nums ${cellClasses(cell)}`}
                >
                  {pct}
                </div>
              );
            })}
          </Fragment>
        ))}
      </div>
    </div>
  );
}
