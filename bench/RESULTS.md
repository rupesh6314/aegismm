# AegisMM Benchmark Report [LOCAL — FRESH HELD-OUT (3001..3050)]

> Scope & Provenance Notice: All numbers below were measured in a single LOCAL run (2026-12-04T21:10:39.374Z). Local numbers and CI numbers are always labeled separately and never mixed.

## 1. Environment & Frozen Configuration

| Field | Measured Value |
|---|---|
| Execution Label | `LOCAL` (`full`) |
| Git Commit | `UNCOMMITTED_WORKTREE (no .git repository)` |
| Config SHA-256 (`aegis.env` + `instruments.json`) | `269c5e39177f2b3bd0b319653bc2e7cb7e6c00731121017163f819ec280d047b` |
| CPU Model | 11th Gen Intel(R) Core(TM) i5-1155G7 @ 2.50GHz |
| Logical CPU Cores | 8 |
| System RAM | 15.65 GB |
| Operating System | win32 10.0.26300 (x64) |
| Python Version | `3.10.11` |
| Node.js Version | `v22.13.1` |
| PostgreSQL Version | `PostgreSQL 18.1 on x86_64-windows, compiled by msvc-19.44.35221, 64-bit` |
| Redis Runtime | `not measured locally (redis:7.4.1-alpine configured for --ci)` |
| Inside Docker Container | `false` |
| Gateway `pg.Pool` Max Connections | `60` |
| Detector Design & Validation Seeds | `1..20 (20 seeds) & 21..40 (20 val seeds)` |
| Previously Seen Seeds (reclassified dev) | `1001..1050 (50 previously seen seeds)` |
| Fresh Unseen Held-Out Evaluation Seeds | `3001..3050 (50 fresh unseen held-out seeds)` |
| Simulator Horizon | `100` ticks/episode x 6 instruments (`dt=0.1s`) |
| Invariant Evaluator (Strategy Bench) | Python 1-to-1 port (app/invariant_port.py: evaluate_fill_python_port), parity-verified against 25 TypeScript InvariantValidator golden boundary vectors and 5-seed x 2-regime E2E AegisGateway traces. |

Frozen Strategy & Policy Parameters (`aegis.env`, frozen before running seeds `3001..3050`):

```json
{
  "initial_capital": 10000,
  "default_max_inventory": 150,
  "max_inventory_by_symbol": {
    "CORP-AAA-5Y": 150,
    "GOVT-10Y": 200,
    "GOVT-2Y": 250,
    "INFRA-15Y": 120,
    "NBFC-AA-3Y": 100,
    "PSU-AAA-7Y": 150
  },
  "max_notional_exposure": 55000,
  "max_drawdown_pct": 0.15,
  "max_quote_age_ms": 500,
  "max_clock_skew_ms": 250,
  "fat_finger_mode": "price_pct",
  "max_price_band_pct": 0.05,
  "max_yield_band_bps": 50,
  "warn_toxic_fill_rate": 0.25,
  "max_toxic_fill_rate": 0.45,
  "gamma": 0.3,
  "kappa": 25,
  "horizon_years": 0.00005,
  "mean_reversion_kappa": 8,
  "jump_vol_ratio_trigger": 2.8,
  "jump_return_zscore_trigger": 100,
  "jump_pause_ticks": 3,
  "jump_cooldown_ticks": 10,
  "jump_widen_mult": 2.5
}
```

## 2. Fresh Held-Out Strategy Benchmark [LOCAL] (Seeds `3001..3050 (50 fresh unseen held-out seeds)`)

- **Annualized Sharpe Definition:** Per-seed Sharpe = (mean(r_t) / std(r_t, ddof=1)) * sqrt(1 / effective_dt_years), where r_t = (pnl_t - pnl_{t-1}) / initial_capital and effective_dt_years = (dt_sec * 60) / (252 * 6.5 * 3600) => annualization = sqrt(982800) = 991.3627; 0.0 if std(r_t) == 0.
- **Sharpe Caveat Row:** Annualized Sharpe extrapolates 10s (100-tick, 0.1s/tick) simulated episodes across a full year; always read alongside unannualized `Mean/Std`, `Worst Seed`, `p5`, and `CVaR(5%)`.
- **CVaR(5%) Definition:** CVaR(5%) = mean of worst k=max(1, round(0.05 * n_seeds)) seed PnLs.
- **Rejections Blocked Pre-Commit vs Violations Committed:** `rejections blocked pre-commit` counts candidate fills rejected fail-closed before any trade insertion or inventory mutation. `violations committed` counts invariant breaches written into `trades`/`positions` (`0` across all runs).
- **AegisMM Fresh Held-Out Invariant Audit:** `violations committed` = `0`, `double fills` = `0`, `inventory-cap breaches` = `0`, `rejections blocked pre-commit` = `16846`.

| Regime | Strategy | Mean PnL (USD) | Std PnL (USD) | Unann Mean/Std | Worst Seed (USD) | p5 (USD) | CVaR 5% (USD) | 95% Boot CI (USD) | Paired Diff vs Naive [95% CI] | Ann. Sharpe (caveated) | Max DD (USD) | Peak \|Inv\| | Quote Uptime | Avg Spread (bps) | Fills/Ep | Toxic Rate | +1/+5/+20 Markout (bps) | Adv Sel Loss (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|
| `calm` | `AegisMM` | 13.06 | 5.49 | 2.38 | 2.92 | 4.61 | 3.24 | [11.64, 14.63] | -0.74 [-1.84, 0.38] | 304.31 | 3.02 | 35.3 | 100.0% | 10.06 | 47.8 | 12.8% | 3.38 / 3.40 / 3.41 | 3.42 |
| `calm` | `AS_SimpleCircuitBreaker` | 8.20 | 4.98 | 1.65 | -6.38 | -0.59 | -3.63 | [6.96, 9.61] | -5.60 [-6.86, -4.46] | 215.97 | 2.80 | 34.3 | 62.8% | 8.00 | 28.6 | 4.3% | 3.88 / 3.89 / 3.71 | 0.38 |
| `calm` | `AS_NoDefense` | 9.95 | 5.48 | 1.82 | -3.60 | 0.40 | -2.44 | [8.50, 11.44] | -3.85 [-5.12, -2.63] | 258.44 | 3.61 | 36.0 | 100.0% | 8.11 | 53.3 | 16.2% | 2.44 / 2.46 / 2.54 | 4.77 |
| `calm` | `AS_NoDefense_KillSwitch` | 9.95 | 5.48 | 1.82 | -3.60 | 0.40 | -2.44 | [8.50, 11.44] | -3.85 [-5.12, -2.63] | 258.44 | 3.61 | 36.0 | 100.0% | 8.11 | 53.3 | 16.2% | 2.44 / 2.46 / 2.54 | 4.77 |
| `calm` | `NaiveWithGuards` | 13.80 | 5.98 | 2.31 | -0.65 | 3.23 | 0.24 | [12.30, 15.41] | +0.00 [0.00, 0.00] | 281.25 | 3.15 | 48.7 | 100.0% | 7.00 | 47.8 | 3.8% | 3.48 / 3.51 / 3.43 | 0.61 |
| `calm` | `NaiveFixedSpread` | 13.80 | 5.98 | 2.31 | -0.65 | 3.23 | 0.24 | [12.30, 15.41] | 0.00 [baseline] | 281.25 | 3.15 | 48.7 | 100.0% | 7.00 | 47.8 | 3.8% | 3.48 / 3.51 / 3.43 | 0.61 |
| `high_volatility` | `AegisMM` | -1.33 | 5.55 | -0.24 | -14.68 | -10.34 | -13.28 | [-2.93, 0.21] | +10.57 [5.01, 16.36] | -13.65 | 7.91 | 17.6 | 100.0% | 20.31 | 58.7 | 43.7% | 0.18 / 0.07 / -0.10 | 24.80 |
| `high_volatility` | `AS_SimpleCircuitBreaker` | 0.31 | 4.72 | 0.07 | -11.05 | -8.11 | -10.38 | [-0.98, 1.68] | +12.21 [6.81, 17.57] | 11.89 | 4.13 | 10.5 | 6.5% | 8.04 | 2.8 | 12.3% | 4.03 / 4.31 / 5.07 | 0.17 |
| `high_volatility` | `AS_NoDefense` | -73.83 | 18.93 | -3.90 | -116.72 | -109.71 | -113.55 | [-79.27, -68.67] | -61.93 [-68.03, -55.48] | -626.59 | 74.50 | 15.4 | 100.0% | 9.31 | 138.8 | 62.3% | -5.79 / -5.75 / -5.82 | 92.40 |
| `high_volatility` | `AS_NoDefense_KillSwitch` | -73.83 | 18.93 | -3.90 | -116.72 | -109.71 | -113.55 | [-79.27, -68.67] | -61.93 [-68.03, -55.48] | -626.59 | 74.50 | 15.4 | 100.0% | 9.31 | 138.8 | 62.3% | -5.79 / -5.75 / -5.82 | 92.40 |
| `high_volatility` | `NaiveWithGuards` | -11.90 | 19.89 | -0.60 | -68.25 | -48.58 | -64.09 | [-17.46, -6.51] | +0.00 [0.00, 0.00] | -48.23 | 25.30 | 66.5 | 100.0% | 7.00 | 97.0 | 50.8% | -1.70 / -1.72 / -1.56 | 33.95 |
| `high_volatility` | `NaiveFixedSpread` | -11.90 | 19.89 | -0.60 | -68.25 | -48.58 | -64.09 | [-17.46, -6.51] | 0.00 [baseline] | -48.23 | 25.30 | 66.5 | 100.0% | 7.00 | 97.0 | 50.8% | -1.70 / -1.72 / -1.56 | 33.95 |
| `jump_flash_crash` | `AegisMM` | -4.48 | 73.56 | -0.06 | -182.22 | -147.40 | -181.28 | [-24.59, 14.79] | +452.03 [379.15, 526.23] | 0.55 | 44.24 | 23.3 | 94.0% | 17.25 | 49.5 | 36.3% | 2.05 / 2.05 / 6.37 | 72.18 |
| `jump_flash_crash` | `AS_SimpleCircuitBreaker` | -44.27 | 119.90 | -0.37 | -362.35 | -246.93 | -326.12 | [-74.72, -12.74] | +412.25 [348.17, 477.68] | -19.19 | 75.77 | 19.3 | 16.7% | 8.12 | 8.8 | 25.5% | -31.18 / -38.41 / -51.38 | 33.85 |
| `jump_flash_crash` | `AS_NoDefense` | -320.04 | 72.53 | -4.41 | -452.73 | -437.08 | -451.73 | [-339.45, -299.23] | +136.48 [65.39, 210.74] | -147.38 | 321.64 | 25.5 | 100.0% | 8.85 | 117.4 | 56.6% | -32.55 / -33.93 / -35.17 | 464.69 |
| `jump_flash_crash` | `AS_NoDefense_KillSwitch` | -320.04 | 72.53 | -4.41 | -452.73 | -437.08 | -451.73 | [-339.45, -299.23] | +136.48 [65.39, 210.74] | -147.38 | 321.64 | 25.5 | 100.0% | 8.85 | 117.4 | 56.6% | -32.55 / -33.93 / -35.17 | 464.69 |
| `jump_flash_crash` | `NaiveWithGuards` | -456.52 | 279.98 | -1.63 | -1090.08 | -1001.33 | -1086.76 | [-531.28, -382.70] | +0.00 [0.00, 0.00] | -127.36 | 471.95 | 67.1 | 100.0% | 7.00 | 88.7 | 50.2% | -40.64 / -42.34 / -50.26 | 406.40 |
| `jump_flash_crash` | `NaiveFixedSpread` | -456.52 | 279.98 | -1.63 | -1090.08 | -1001.33 | -1086.76 | [-531.28, -382.70] | 0.00 [baseline] | -127.36 | 471.95 | 67.1 | 100.0% | 7.00 | 88.7 | 50.2% | -40.64 / -42.34 / -50.26 | 406.40 |
| `extreme_crash` | `AegisMM` | -2.67 | 152.15 | -0.02 | -416.13 | -256.73 | -363.64 | [-45.34, 41.36] | +5746.55 [5004.04, 6488.40] | 3.30 | 91.27 | 13.8 | 91.0% | 27.54 | 48.7 | 47.9% | 0.29 / -5.81 / -15.44 | 329.70 |
| `extreme_crash` | `AS_SimpleCircuitBreaker` | 21.73 | 347.49 | 0.06 | -1215.83 | -689.05 | -1066.28 | [-79.20, 113.23] | +5770.94 [5018.97, 6502.85] | 41.21 | 111.23 | 8.1 | 3.5% | 8.03 | 1.9 | 24.6% | 2.38 / 5.87 / 26.73 | 0.25 |
| `extreme_crash` | `AS_NoDefense` | -3084.81 | 155.76 | -19.81 | -3350.36 | -3295.79 | -3329.74 | [-3125.58, -3040.46] | +2664.41 [1895.13, 3417.45] | -254.81 | 3085.20 | 27.6 | 100.0% | 11.45 | 225.4 | 70.5% | -186.59 / -189.65 / -202.18 | 4330.53 |
| `extreme_crash` | `AS_NoDefense_KillSwitch` | -2164.37 | 197.39 | -10.97 | -2670.29 | -2589.32 | -2656.58 | [-2221.09, -2111.14] | +3584.85 [2827.72, 4334.54] | -205.25 | 2167.58 | 22.8 | 46.1% | 10.06 | 106.4 | 69.7% | -210.61 / -204.10 / -247.69 | 2711.36 |
| `extreme_crash` | `NaiveWithGuards` | -2914.36 | 1208.83 | -2.41 | -5354.96 | -4702.20 | -5062.51 | [-3239.60, -2576.05] | +2834.86 [2361.71, 3367.55] | -165.75 | 3090.54 | 75.8 | 40.0% | 7.00 | 86.2 | 63.9% | -151.53 / -163.71 / -340.39 | 1942.17 |
| `extreme_crash` | `NaiveFixedSpread` | -5749.22 | 2777.67 | -2.07 | -12314.46 | -10428.44 | -11478.80 | [-6524.08, -5002.05] | 0.00 [baseline] | -192.97 | 5930.29 | 152.0 | 100.0% | 7.00 | 226.7 | 66.4% | -183.45 / -191.33 / -354.34 | 4336.53 |
| `predator_on` | `AegisMM` | 10.68 | 4.38 | 2.44 | -0.53 | 3.87 | 1.20 | [9.43, 11.89] | +9.04 [6.63, 11.55] | 239.65 | 2.85 | 28.4 | 100.0% | 12.96 | 55.4 | 26.7% | 2.48 / 2.32 / 2.19 | 7.79 |
| `predator_on` | `AS_SimpleCircuitBreaker` | 6.38 | 4.23 | 1.51 | -2.42 | -0.30 | -2.04 | [5.24, 7.64] | +4.75 [2.96, 6.63] | 169.42 | 2.95 | 28.3 | 46.9% | 8.02 | 23.0 | 9.1% | 3.77 / 3.58 / 3.75 | 0.60 |
| `predator_on` | `AS_NoDefense` | -0.42 | 4.78 | -0.09 | -10.28 | -7.94 | -9.45 | [-1.73, 0.94] | -2.06 [-4.38, 0.29] | -6.56 | 6.04 | 28.6 | 100.0% | 8.22 | 80.0 | 37.0% | 0.21 / 0.08 / 0.06 | 15.22 |
| `predator_on` | `AS_NoDefense_KillSwitch` | -0.42 | 4.78 | -0.09 | -10.28 | -7.94 | -9.45 | [-1.73, 0.94] | -2.06 [-4.38, 0.29] | -6.56 | 6.04 | 28.6 | 100.0% | 8.22 | 80.0 | 37.0% | 0.21 / 0.08 / 0.06 | 15.22 |
| `predator_on` | `NaiveWithGuards` | 1.64 | 8.82 | 0.19 | -28.77 | -13.07 | -22.64 | [-0.86, 4.08] | +0.00 [0.00, 0.00] | 33.07 | 9.59 | 73.6 | 100.0% | 7.00 | 82.8 | 38.3% | 0.25 / 0.16 / 0.10 | 12.83 |
| `predator_on` | `NaiveFixedSpread` | 1.64 | 8.82 | 0.19 | -28.77 | -13.07 | -22.64 | [-0.86, 4.08] | 0.00 [baseline] | 33.07 | 9.59 | 73.6 | 100.0% | 7.00 | 82.8 | 38.3% | 0.25 / 0.16 / 0.10 | 12.83 |
| `latency_attack` | `AegisMM` | 0.82 | 2.97 | 0.28 | -6.42 | -4.22 | -5.51 | [-0.02, 1.67] | +108.59 [92.21, 125.36] | 33.09 | 2.50 | 11.6 | 100.0% | 10.17 | 3.9 | 21.4% | 2.12 / 1.94 / 2.22 | 0.29 |
| `latency_attack` | `AS_SimpleCircuitBreaker` | 2.23 | 5.75 | 0.39 | -11.38 | -6.95 | -10.50 | [0.63, 3.79] | +110.00 [94.13, 126.85] | 46.75 | 5.76 | 39.7 | 40.3% | 8.03 | 37.5 | 31.9% | 0.71 / 0.62 / 0.72 | 3.84 |
| `latency_attack` | `AS_NoDefense` | -20.44 | 10.04 | -2.04 | -49.20 | -36.24 | -45.88 | [-23.27, -17.40] | +87.33 [71.10, 103.93] | -251.56 | 23.36 | 48.7 | 100.0% | 8.28 | 131.1 | 47.2% | -1.89 / -1.91 / -2.07 | 35.20 |
| `latency_attack` | `AS_NoDefense_KillSwitch` | -20.44 | 10.04 | -2.04 | -49.20 | -36.24 | -45.88 | [-23.27, -17.40] | +87.33 [71.10, 103.93] | -251.56 | 23.36 | 48.7 | 100.0% | 8.28 | 131.1 | 47.2% | -1.89 / -1.91 / -2.07 | 35.20 |
| `latency_attack` | `NaiveWithGuards` | 0.96 | 5.65 | 0.17 | -13.85 | -7.25 | -11.70 | [-0.70, 2.62] | +108.73 [92.31, 125.59] | 21.24 | 4.27 | 21.5 | 6.0% | 7.00 | 5.8 | 34.1% | 0.85 / 0.72 / 1.13 | 0.84 |
| `latency_attack` | `NaiveFixedSpread` | -107.77 | 64.28 | -1.68 | -277.68 | -209.64 | -252.26 | [-126.33, -89.54] | 0.00 [baseline] | -182.47 | 129.37 | 429.5 | 100.0% | 7.00 | 316.8 | 73.2% | -4.68 / -4.71 / -4.57 | 128.11 |

### 2a. Pre-Commit Guard Firings by Reason Code (Fresh Held-Out Run)

**AegisMM Pre-Commit Rejections:**

| Invariant Reason Code | Pre-Commit Rejections |
|---|---:|
| `STALE_QUOTE_TTL` | 16694 |
| `MAX_TOXIC_FILL_RATE` | 321 |

**NaiveWithGuards (Gateway-Matched Caps & Stale/Drawdown Guards) Firings per Regime:**

| Regime | STALE_QUOTE_TTL | MAX_INVENTORY_PER_ASSET | MAX_NOTIONAL_EXPOSURE | MAX_DRAWDOWN_KILL_SWITCH | KILL_SWITCH_ACTIVE |
|---|---:|---:|---:|---:|---:|
| `calm` | 0 | 0 | 0 | 0 | 0 |
| `high_volatility` | 0 | 0 | 0 | 0 | 0 |
| `jump_flash_crash` | 0 | 0 | 0 | 0 | 0 |
| `extreme_crash` | 0 | 0 | 0 | 49 | 18007 |
| `predator_on` | 0 | 0 | 0 | 0 | 0 |
| `latency_attack` | 28200 | 0 | 0 | 0 | 0 |

### Where AegisMM Wins, Where It Loses, and Why

Regimes where AegisMM leads all baselines (measured on fresh held-out seeds):
- Jump / Flash Crash: AegisMM leads all baselines with -4.48 USD mean PnL at 94.0% quote uptime (next best AS_SimpleCircuitBreaker: -44.27 USD at 16.7% uptime; NaiveFixedSpread: -456.52 USD), holding +5-tick adverse-selection loss to 72.18 USD and max drawdown to 44.24 USD.
- Predator On (Toxic Flow): AegisMM leads all baselines with 10.68 USD mean PnL at 100.0% quote uptime (next best AS_SimpleCircuitBreaker: 6.38 USD at 46.9% uptime; NaiveFixedSpread: 1.64 USD), holding +5-tick adverse-selection loss to 7.79 USD and max drawdown to 2.85 USD.

Regimes where AegisMM trails baselines (honest report, zero post-hoc parameter tuning):
- Calm: AegisMM (13.06 USD, 100.0% uptime, 47.8 fills) trails NaiveWithGuards (13.80 USD, 100.0% uptime), NaiveFixedSpread (13.80 USD, 100.0% uptime) by up to 0.74 USD. Reason: in calm conditions with negligible toxicity, unskewed fixed tight spreads capture slightly more passive spread volume than A-S inventory skew.
- High Volatility: AegisMM (-1.33 USD, 100.0% uptime, 58.7 fills) trails AS_SimpleCircuitBreaker (0.31 USD, 6.5% uptime) by up to 1.64 USD. Reason: AS_SimpleCircuitBreaker shuts off quoting during vol spikes (6.5% uptime, 2.8 fills) vs AegisMM (100.0% uptime, 58.7 fills), avoiding continuous two-sided market-making exposure.
- Extreme Crash: AegisMM (-2.67 USD, 91.0% uptime, 48.7 fills) trails AS_SimpleCircuitBreaker (21.73 USD, 3.5% uptime) by up to 24.39 USD. Reason: AS_SimpleCircuitBreaker shuts off quoting during vol spikes (3.5% uptime, 1.9 fills) vs AegisMM (91.0% uptime, 48.7 fills), avoiding continuous two-sided market-making exposure.
- Latency Attack (2000ms Delay): AegisMM (0.82 USD, 100.0% uptime, 3.9 fills) trails AS_SimpleCircuitBreaker (2.23 USD, 40.3% uptime), NaiveWithGuards (0.96 USD, 6.0% uptime) by up to 1.41 USD. Reason: AegisMM enforces STALE_QUOTE_TTL fail-closed (3.9 fills, adv sel 0.29 USD), whereas AS_SimpleCircuitBreaker (37.5 fills, adv sel 3.84 USD) has no staleness guard.

### 2b. Kill-Switch Overshoot & Gap Risk Bound (`extreme_crash`, 15% Trigger Limit)

> The 15% drawdown threshold (`1500 USD` on initial capital) is a **trigger, not a hard ceiling**: when `-1200 bps` shocks hit existing open inventory in one `0.1s` step, mark-to-market loss across held lots realizes instantaneously before the post-step kill switch halts quoting (`gap risk`).

| Strategy (`extreme_crash`, Kill-Switch Active) | Seeds Triggered | Mean Max DD (USD) | Worst Seed Max DD (USD) | Max Overshoot Beyond 15% (USD) | Mean Overshoot Across Seeds (USD) |
|---|---:|---:|---:|---:|---:|
| `AegisMM` | 0/50 | 91.27 | 421.63 | 0.00 | 0.00 |
| `AS_NoDefense_KillSwitch` | 50/50 | 2167.58 | 2678.22 | 1178.08 | 667.53 |
| `NaiveWithGuards` | 49/50 | 3090.54 | 5383.44 | 3883.34 | 1578.58 |

### 2c. Development (`1..20`) & Previously Seen (`1001..1050`) vs Fresh Held-Out (`3001..3050`)

| Regime | Strategy | Dev (`1..20`) Mean PnL | Development (`previously seen`, `1001..1050`) Mean PnL | Fresh Held-Out (`3001..3050`) Mean PnL | Fresh vs Seen Gap |
|---|---|---:|---:|---:|---:|
| `calm` | `AegisMM` | 13.76 | 13.46 | 13.06 | -0.39 |
| `calm` | `AS_SimpleCircuitBreaker` | 9.63 | 8.90 | 8.20 | -0.71 |
| `calm` | `AS_NoDefense` | 11.85 | 11.56 | 9.95 | -1.62 |
| `calm` | `NaiveWithGuards` | 13.39 | 13.59 | 13.80 | +0.21 |
| `calm` | `NaiveFixedSpread` | 13.39 | 13.59 | 13.80 | +0.21 |
| `high_volatility` | `AegisMM` | -0.75 | -1.98 | -1.33 | +0.66 |
| `high_volatility` | `AS_SimpleCircuitBreaker` | 2.94 | 0.49 | 0.31 | -0.18 |
| `high_volatility` | `AS_NoDefense` | -69.55 | -71.55 | -73.83 | -2.28 |
| `high_volatility` | `NaiveWithGuards` | -8.68 | -12.44 | -11.90 | +0.54 |
| `high_volatility` | `NaiveFixedSpread` | -8.68 | -12.44 | -11.90 | +0.54 |
| `jump_flash_crash` | `AegisMM` | -28.96 | 8.77 | -4.48 | -13.25 |
| `jump_flash_crash` | `AS_SimpleCircuitBreaker` | -56.75 | -4.94 | -44.27 | -39.34 |
| `jump_flash_crash` | `AS_NoDefense` | -343.75 | -319.43 | -320.04 | -0.61 |
| `jump_flash_crash` | `NaiveWithGuards` | -474.31 | -411.02 | -456.52 | -45.49 |
| `jump_flash_crash` | `NaiveFixedSpread` | -474.31 | -411.02 | -456.52 | -45.49 |
| `extreme_crash` | `AegisMM` | 32.96 | 15.60 | -2.67 | -18.27 |
| `extreme_crash` | `AS_SimpleCircuitBreaker` | -67.52 | -85.34 | 21.73 | +107.07 |
| `extreme_crash` | `AS_NoDefense` | -3071.64 | -3077.83 | -3084.81 | -6.98 |
| `extreme_crash` | `NaiveWithGuards` | -3069.13 | -3063.43 | -2914.36 | +149.07 |
| `extreme_crash` | `NaiveFixedSpread` | -6420.29 | -5911.46 | -5749.22 | +162.24 |
| `predator_on` | `AegisMM` | 12.58 | 10.64 | 10.68 | +0.04 |
| `predator_on` | `AS_SimpleCircuitBreaker` | 5.58 | 5.72 | 6.38 | +0.66 |
| `predator_on` | `AS_NoDefense` | -0.22 | -0.26 | -0.42 | -0.16 |
| `predator_on` | `NaiveWithGuards` | 2.46 | 0.48 | 1.64 | +1.16 |
| `predator_on` | `NaiveFixedSpread` | 2.46 | 0.48 | 1.64 | +1.16 |
| `latency_attack` | `AegisMM` | 0.66 | 0.89 | 0.82 | -0.07 |
| `latency_attack` | `AS_SimpleCircuitBreaker` | 2.37 | 1.84 | 2.23 | +0.39 |
| `latency_attack` | `AS_NoDefense` | -17.66 | -17.81 | -20.44 | -2.63 |
| `latency_attack` | `NaiveWithGuards` | -0.57 | -0.31 | 0.96 | +1.27 |
| `latency_attack` | `NaiveFixedSpread` | -92.49 | -115.01 | -107.77 | +7.24 |

### 2d. Long-Horizon Run (2000 Ticks, Seeds 2001..2020)

- Omitted from default `make bench` so local execution stays under 90s; run explicitly via `node scripts/run_bench.mjs --long`.

## 3. Pipeline Benchmark [LOCAL] — Gateway Submit-to-Verdict (Postgres Commit Included, Redis Excluded)

| Benchmark Case | Concurrency | Symbols | Warmup (discarded) | Samples | Throughput (verdicts/sec) | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) | pg_stat_activity Wait Events |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `concurrency_1` | 1 | 1 | 200 | 2000 | **115.90** | 8.317 | 15.887 | 23.131 | 181.184 | `not sampled` |
| `concurrency_10` | 10 | 1 | 200 | 2000 | **151.72** | 65.276 | 107.503 | 139.942 | 221.116 | `not sampled` |
| `same_asset_50way` | 50 | 1 | 200 | 2000 | **166.98** | 332.583 | 632.850 | 839.034 | 1039.184 | `polls=479: Lock:tuple=22524, Lock:transactionid=455, CPU:Running=235, Client:ClientRead=115, IO:WalWrite=26, LWLock:LockManager=1` |
| `diff_asset_50way` | 50 | 6 | 200 | 2000 | **87.24** | 528.918 | 1166.735 | 1528.241 | 1579.728 | `polls=758: Lock:tuple=35723, Lock:transactionid=729, CPU:Running=365, Client:ClientRead=163, IO:WalWrite=32, IO:DataFileExtend=7` |

## 4. Measured Bottleneck Evidence (for `SUBMISSION.md` Section 7)

- **Lock & Queue Path Resolution (`src/gateway/src/gateway.ts`):** `submitFillAtomic` (`lines 497-499`) checks `if (this.db.backend === "postgres") return this.executeLockedFillTransaction(fill);` — `this.commitQueue` does **NOT run** in PostgreSQL mode (it serializes only single-connection `PGlite`). Serialization in Postgres comes strictly from `SELECT ... FROM engine_runs WHERE run_id = $1 FOR UPDATE` and `SELECT ... FROM positions WHERE run_id = $1 ORDER BY symbol ASC FOR UPDATE` (plus `UPDATE engine_runs`).
- **1x vs 10x Concurrent Load (Current Production Locking):** Throughput moves from **115.90 verdicts/sec** (p99 **23.131 ms**) at concurrency=1 to **151.72 verdicts/sec** (p99 **139.942 ms**) at 10x concurrent producers.
- **50-Way Hot-Row Contention (`same_asset_50way` vs `diff_asset_50way`):** Same-asset 50-way contention measures p99 **839.034 ms** (**166.98 verdicts/sec**), and different-asset 50-way load measures p99 **1528.241 ms** (**87.24 verdicts/sec**) because both lock the shared `engine_runs` row and all 6 `positions` rows (evidenced by `pg_stat_activity` `Lock:tuple` / `Lock:transactionid` wait events).

### 4a. Throwaway Narrow-Lock Experiment (measurement-only; weakens portfolio-level invariants — NOT merged)

| Variant (50 Concurrent Producers, Live Postgres 18) | Throughput (verdicts/sec) | p50 (ms) | p99 (ms) | pg_stat_activity Wait Events |
|---|---:|---:|---:|---|
| `same_asset_50way_narrow` (per-symbol `positions` lock only, lockless `engine_runs` read) | **721.56** | 60.961 | 189.927 | `polls=133: Lock:tuple=6168, Lock:transactionid=128, CPU:Running=86, Client:ClientRead=36, IO:WalWrite=8, IO:WalInitWrite=1` |
| `diff_asset_50way_narrow` (6-symbol per-symbol `positions` lock, lockless `engine_runs` read) | **1877.96** | 26.386 | 71.963 | `polls=51: Lock:tuple=1683, Lock:transactionid=325, CPU:Running=63, Client:ClientRead=56, LWLock:BufferContent=5, LWLock:WALWrite=5` |

**One-Paragraph Sharding Design (Next Architecture Step):**
To remove the global `engine_runs FOR UPDATE` bottleneck without weakening cross-asset safety, shard fills by symbol using per-symbol `positions WHERE run_id=$1 AND symbol=$2 FOR UPDATE` locks alongside pre-allocated per-symbol notional budget slices (rebalanced asynchronously every 100ms via coordinator). Per-asset inventory, stale-quote, clock-skew, and fat-finger checks enforce strictly locally at measured 6-symbol Postgres parallelism, while portfolio-wide notional and drawdown halt checks consume partitioned budget limits and an atomic monotonic halt flag read lock-free with `SELECT halted FROM engine_runs`.

**Total Benchmark Wall-Clock Time:** `209.988s` (Strategy Core: `106.325s`, Live Postgres Pipeline: `75.069s`).