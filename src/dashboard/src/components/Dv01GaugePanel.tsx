import type { BondRiskMetrics, PortfolioDv01Summary } from '../types';

const DEFAULT_SYMBOLS = ['GOVT-2Y', 'NBFC-AA-3Y', 'CORP-AAA-5Y', 'PSU-AAA-7Y', 'GOVT-10Y', 'INFRA-15Y'];

export function Dv01GaugePanel({ summary }: { summary?: PortfolioDv01Summary }) {
  const symbols = Object.keys(summary?.by_symbol ?? {});
  const activeSymbols = symbols.length > 0 ? symbols : DEFAULT_SYMBOLS;

  const rows = activeSymbols.map((sym) => {
    const m: BondRiskMetrics | undefined = summary?.by_symbol[sym];
    return {
      symbol: sym,
      posDv01: m ? Number(m.position_dv01.toFixed(2)) : 0,
      absDv01: m ? Number(m.abs_dv01.toFixed(2)) : 0,
      modDur: m ? Number(m.modified_duration.toFixed(2)) : 0,
      ytm: m ? Number(m.ytm_pct.toFixed(2)) : 0,
    };
  });

  const maxScale = Math.max(2.5, ...rows.map((r) => r.absDv01));

  return (
    <div className="flex flex-col gap-1.5 font-mono text-[11px] tabular-nums">
      {rows.map((r) => {
        const pct = Math.min(48, Math.round((r.absDv01 / maxScale) * 48));
        const isPos = r.posDv01 > 0;
        const isNeg = r.posDv01 < 0;
        return (
          <div
            key={r.symbol}
            className="grid grid-cols-[88px_1fr_72px] items-center gap-2.5"
            title={`${r.symbol}: DV01 ${r.posDv01 >= 0 ? '+' : '-'}$${Math.abs(r.posDv01).toFixed(2)}/bp · YTM ${r.ytm.toFixed(2)}% · ModDur ${r.modDur.toFixed(2)}y`}
          >
            <span className="truncate font-semibold text-[#D7DBE2]">{r.symbol}</span>
            <div className="relative h-2.5 rounded-[1px] border border-[#23262E] bg-[#111214]">
              <div className="absolute inset-y-0 left-1/2 w-px bg-[#363B47]" />
              {isPos && (
                <div
                  className="absolute inset-y-[1px] left-1/2 bg-[#6B8CAE]"
                  style={{ width: `${pct}%` }}
                />
              )}
              {isNeg && (
                <div
                  className="absolute inset-y-[1px] right-1/2 bg-[#D4952A]"
                  style={{ width: `${pct}%` }}
                />
              )}
            </div>
            <span
              className={`text-right ${
                isPos ? 'text-[#7DA0C4]' : isNeg ? 'text-[#D4952A]' : 'text-[#59606D]'
              }`}
            >
              {r.posDv01 === 0 ? '$0.00' : `${isPos ? '+' : '-'}$${Math.abs(r.posDv01).toFixed(2)}`}
            </span>
          </div>
        );
      })}
    </div>
  );
}
