import { Fragment } from 'react';
import type { HeatmapCell } from '../types';

const DEFAULT_SYMBOLS = ['GOVT-2Y', 'NBFC-AA-3Y', 'CORP-AAA-5Y', 'PSU-AAA-7Y', 'GOVT-10Y', 'INFRA-15Y'];

function cellClasses(cell: HeatmapCell | undefined): string {
  if (!cell || cell.totalFills === 0) return 'bg-slate-950 text-slate-600 border-slate-800';
  const r = cell.toxicRate;
  if (r >= 0.5) return 'bg-rose-500/60 text-rose-100 border-rose-500/70';
  if (r >= 0.3) return 'bg-amber-500/50 text-amber-100 border-amber-500/60';
  if (r > 0) return 'bg-amber-500/20 text-amber-200 border-amber-500/40';
  return 'bg-emerald-500/20 text-emerald-300 border-emerald-500/40';
}

export function ToxicityHeatmap({ cells }: { cells: HeatmapCell[] }) {
  const buckets = Array.from(new Set(cells.map((c) => c.bucketTs))).sort((a, b) => a - b);
  if (buckets.length === 0) {
    return (
      <div className="py-8 text-center font-mono text-xs text-slate-400">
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
        style={{ gridTemplateColumns: `112px repeat(${buckets.length}, minmax(48px, 1fr))` }}
      >
        <div className="font-mono text-[10px] text-slate-400">ASSET \ UTC</div>
        {buckets.map((b) => {
          const sample = cells.find((c) => c.bucketTs === b);
          return (
            <div key={b} className="text-center font-mono text-[10px] text-slate-400">
              {sample?.bucketLabel.slice(3) ?? ''}
            </div>
          );
        })}

        {activeSymbols.map((sym) => (
          <Fragment key={sym}>
            <div className="font-mono text-[11px] font-semibold text-slate-200">{sym}</div>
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
                  className={`flex h-7 items-center justify-center rounded border font-mono text-[10.5px] font-semibold tabular-nums ${cellClasses(cell)}`}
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
