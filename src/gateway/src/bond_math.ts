export interface BondTerms {
  couponBps: number;
  maturityYears: number;
  frequency: number;
  dayCount?: string;
  faceValue: number;
}

export function dayCountYearFraction(
  elapsedDays: number,
  periodDays = 182,
  frequency = 2,
  dayCount = 'ACT/ACT',
): number {
  if (elapsedDays <= 0) return 0;
  const dc = dayCount.trim().toUpperCase();
  if (dc === 'ACT/365') return elapsedDays / 365;
  if (dc === 'ACT/360') return elapsedDays / 360;
  if (dc === '30/360') {
    return Math.min(elapsedDays, 360 / Math.max(1, frequency)) / 360;
  }
  return elapsedDays / Math.max(1, periodDays * Math.max(1, frequency));
}

export function computeAccruedInterest(
  couponRate: number,
  faceValue = 100,
  frequency = 2,
  dayCount = 'ACT/ACT',
  elapsedDays = 0,
  periodDays = 182,
): number {
  return faceValue * couponRate * dayCountYearFraction(elapsedDays, periodDays, frequency, dayCount);
}

function bondPriceAndDerivative(
  ytm: number,
  couponRate: number,
  maturityYears: number,
  faceValue: number,
  frequency: number,
  dayCount = 'ACT/ACT',
  daysSinceLastCoupon = 0,
  periodDays = 182,
): { price: number; dpDy: number } {
  const periods = Math.max(1, Math.round(maturityYears * frequency));
  const couponCf = faceValue * (couponRate / frequency);
  const base = Math.max(1e-6, 1 + ytm / frequency);
  const elapsedYrFrac = dayCountYearFraction(daysSinceLastCoupon, periodDays, frequency, dayCount);
  const elapsedPeriodFrac = Math.min(0.9999, Math.max(0, elapsedYrFrac * frequency));

  let dirtyPrice = 0;
  let dpDy = 0;
  for (let k = 1; k <= periods; k += 1) {
    const cf = couponCf + (k === periods ? faceValue : 0);
    const effK = k - elapsedPeriodFrac;
    dirtyPrice += cf * base ** -effK;
    dpDy += (-effK * cf * base ** (-effK - 1)) / frequency;
  }
  const accrued = daysSinceLastCoupon > 0 ? faceValue * couponRate * elapsedYrFrac : 0;
  return { price: dirtyPrice - accrued, dpDy };
}

/**
 * Authoritative Gateway-side Newton-Raphson YTM solver (returns yield in %).
 * Uses each instrument's shared registry terms; never trusts producer-supplied yields.
 */
export function solveYtmPctFromPrice(
  marketPrice: number,
  terms: BondTerms,
  tol = 1e-9,
  maxIter = 50,
  daysSinceLastCoupon = 0,
): number {
  const face = terms.faceValue;
  const freq = terms.frequency;
  const dayCount = terms.dayCount ?? 'ACT/ACT';
  const couponRate = terms.couponBps / 10000;
  const target = Math.max(1.0, marketPrice);

  let y = Math.max(0.0005, couponRate);
  let low = -0.05;
  let high = 0.6;

  for (let i = 0; i < maxIter; i += 1) {
    const { price, dpDy } = bondPriceAndDerivative(
      y,
      couponRate,
      terms.maturityYears,
      face,
      freq,
      dayCount,
      daysSinceLastCoupon,
    );
    const diff = price - target;
    if (Math.abs(diff) < tol) {
      return Number((y * 100).toFixed(6));
    }

    if (diff > 0) {
      low = Math.max(low, y);
    } else {
      high = Math.min(high, y);
    }

    if (Math.abs(dpDy) < 1e-10) {
      y = 0.5 * (low + high);
      continue;
    }

    const candidate = y - diff / dpDy;
    if (candidate <= low || candidate >= high || !Number.isFinite(candidate)) {
      y = 0.5 * (low + high);
    } else {
      y = candidate;
    }
  }

  return Number((y * 100).toFixed(6));
}

export function computeModifiedDurationFromPrice(marketPrice: number, terms: BondTerms): number {
  const ytm = solveYtmPctFromPrice(marketPrice, terms) / 100;
  const freq = terms.frequency;
  const face = terms.faceValue;
  const couponRate = terms.couponBps / 10000;
  const periods = Math.max(1, Math.round(terms.maturityYears * freq));
  const couponCf = face * (couponRate / freq);
  const base = Math.max(1e-6, 1 + ytm / freq);

  let pvTotal = 0;
  let pvWeightedT = 0;
  for (let k = 1; k <= periods; k += 1) {
    const cf = couponCf + (k === periods ? face : 0);
    const pv = cf * base ** -k;
    pvTotal += pv;
    pvWeightedT += (k / freq) * pv;
  }
  const macDur = pvWeightedT / Math.max(1e-9, pvTotal);
  return Number((macDur / Math.max(1e-6, 1 + ytm / freq)).toFixed(6));
}

export function computeUnitDv01FromPrice(marketPrice: number, terms: BondTerms): number {
  const modDur = computeModifiedDurationFromPrice(marketPrice, terms);
  return Number(((modDur * marketPrice) / 10000).toFixed(6));
}
