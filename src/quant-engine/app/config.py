from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from .models import InstrumentSpec


@dataclass(frozen=True)
class QuantConfig:
    initial_capital: float
    default_max_inventory: int
    max_inventory_by_symbol: Dict[str, int]
    max_notional_exposure: float
    max_drawdown_pct: float
    max_quote_age_ms: float
    max_clock_skew_ms: float
    fat_finger_mode: str
    max_price_band_pct: float
    max_yield_band_bps: float
    warn_toxic_fill_rate: float
    max_toxic_fill_rate: float
    gamma: float
    kappa: float
    horizon_years: float
    mean_reversion_kappa: float
    tick_interval_sec: float
    inv_throttle_ratio: float
    inv_soft_skew_ratio: float
    max_pending_fills: int
    chaos_buffer_maxlen: int
    jump_vol_ratio_trigger: float
    jump_return_zscore_trigger: float
    jump_pause_ticks: int
    jump_cooldown_ticks: int
    jump_widen_mult: float
    instruments: Dict[str, InstrumentSpec]
    config_hash: str


def _find_repo_file(filename: str) -> Optional[Path]:
    resolved = Path(__file__).resolve()
    candidates = [
        Path.cwd() / filename,
        Path.cwd().parent / filename,
        Path.cwd().parent.parent / filename,
        *[parent / filename for parent in resolved.parents],
        Path("/app") / filename,
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _load_env_file_values() -> Dict[str, str]:
    path = _find_repo_file("aegis.env")
    out: Dict[str, str] = {}
    if path is None:
        return out
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def load_instrument_registry() -> Dict[str, InstrumentSpec]:
    path = _find_repo_file("instruments.json")
    if path is None:
        raise FileNotFoundError("Could not locate shared instruments.json registry")
    raw_items: List[Dict[str, object]] = json.loads(path.read_text(encoding="utf-8"))
    out: Dict[str, InstrumentSpec] = {}
    for item in raw_items:
        face_raw = item.get("face_value", item.get("par_value", 100.0))
        face = float(face_raw) if isinstance(face_raw, (int, float, str)) else 100.0
        spec = InstrumentSpec(
            symbol=str(item["symbol"]),
            name=str(item["name"]),
            sector=str(item["sector"]),
            coupon_bps=int(str(item["coupon_bps"])),
            maturity_years=float(str(item["maturity_years"])),
            tick_size=float(str(item["tick_size"])),
            lot_size=int(str(item["lot_size"])),
            max_inventory=int(str(item["max_inventory"])),
            ref_price=float(str(item["ref_price"])),
            base_vol_annual=float(str(item.get("base_vol_annual", 0.045))),
            par_value=face,
            frequency=int(str(item.get("frequency", 2))),
            day_count=str(item.get("day_count", "ACT/ACT")),
        )
        out[spec.symbol] = spec
    if not out:
        raise ValueError("instruments.json registry cannot be empty")
    return out


def _get_val(key: str, file_vals: Mapping[str, str], env: Mapping[str, str], default: str) -> str:
    if key in env and env[key].strip() != "":
        return env[key].strip()
    if key in file_vals and file_vals[key].strip() != "":
        return file_vals[key].strip()
    return default


def _fmt_num(val: float) -> str:
    s = f"{float(val):.8f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" or s == "" else s


def compute_config_hash(
    *,
    initial_capital: float,
    default_max_inventory: int,
    max_inventory_by_symbol: Dict[str, int],
    max_notional_exposure: float,
    max_drawdown_pct: float,
    max_quote_age_ms: float,
    max_clock_skew_ms: float,
    fat_finger_mode: str,
    max_price_band_pct: float,
    max_yield_band_bps: float,
    warn_toxic_fill_rate: float,
    max_toxic_fill_rate: float,
    gamma: float,
    kappa: float,
    horizon_years: float,
    jump_vol_ratio_trigger: float,
    jump_return_zscore_trigger: float,
    jump_pause_ticks: int,
    jump_cooldown_ticks: int,
    jump_widen_mult: float,
    instruments: Dict[str, InstrumentSpec],
) -> str:
    canonical_instruments = {
        sym: {
            "couponBps": _fmt_num(spec.coupon_bps),
            "dayCount": spec.day_count,
            "faceValue": _fmt_num(spec.par_value),
            "frequency": _fmt_num(spec.frequency),
            "maturityYears": _fmt_num(spec.maturity_years),
        }
        for sym, spec in sorted(instruments.items())
    }
    canonical = {
        "defaultMaxInventory": _fmt_num(default_max_inventory),
        "fatFingerMode": fat_finger_mode,
        "gamma": _fmt_num(gamma),
        "horizonYears": _fmt_num(horizon_years),
        "initialCapital": _fmt_num(initial_capital),
        "instruments": canonical_instruments,
        "jumpCooldownTicks": _fmt_num(jump_cooldown_ticks),
        "jumpPauseTicks": _fmt_num(jump_pause_ticks),
        "jumpReturnZscoreTrigger": _fmt_num(jump_return_zscore_trigger),
        "jumpVolRatioTrigger": _fmt_num(jump_vol_ratio_trigger),
        "jumpWidenMult": _fmt_num(jump_widen_mult),
        "kappa": _fmt_num(kappa),
        "maxClockSkewMs": _fmt_num(max_clock_skew_ms),
        "maxDrawdownPct": _fmt_num(max_drawdown_pct),
        "maxInventoryBySymbol": {
            k: _fmt_num(max_inventory_by_symbol[k]) for k in sorted(max_inventory_by_symbol)
        },
        "maxNotionalExposure": _fmt_num(max_notional_exposure),
        "maxPriceBandPct": _fmt_num(max_price_band_pct),
        "maxQuoteAgeMs": _fmt_num(max_quote_age_ms),
        "maxToxicFillRate": _fmt_num(max_toxic_fill_rate),
        "maxYieldBandBps": _fmt_num(max_yield_band_bps),
        "warnToxicFillRate": _fmt_num(warn_toxic_fill_rate),
    }
    encoded = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_quant_config(env: Optional[Mapping[str, str]] = None) -> QuantConfig:
    env_map = env if env is not None else os.environ
    file_vals = _load_env_file_values()
    instruments = load_instrument_registry()

    initial_capital = float(_get_val("AEGIS_INITIAL_CAPITAL", file_vals, env_map, "10000"))
    default_max_inventory = int(_get_val("AEGIS_DEFAULT_MAX_INVENTORY", file_vals, env_map, "150"))
    default_inv_json = json.dumps(
        {sym: spec.max_inventory for sym, spec in sorted(instruments.items())},
        separators=(",", ":"),
    )
    inv_raw = _get_val("AEGIS_MAX_INVENTORY_JSON", file_vals, env_map, default_inv_json)
    inv_parsed = json.loads(inv_raw)
    max_inventory_by_symbol: Dict[str, int] = {str(k): int(v) for k, v in inv_parsed.items()}
    max_notional_exposure = float(_get_val("AEGIS_MAX_NOTIONAL_EXPOSURE", file_vals, env_map, "55000"))
    max_drawdown_pct = float(_get_val("AEGIS_MAX_DRAWDOWN_PCT", file_vals, env_map, "0.15"))
    max_quote_age_ms = float(_get_val("AEGIS_MAX_QUOTE_AGE_MS", file_vals, env_map, "500"))
    max_clock_skew_ms = float(_get_val("AEGIS_MAX_CLOCK_SKEW_MS", file_vals, env_map, "250"))
    fat_finger_mode = _get_val("AEGIS_FAT_FINGER_MODE", file_vals, env_map, "price_pct")
    max_price_band_pct = float(_get_val("AEGIS_MAX_PRICE_BAND_PCT", file_vals, env_map, "0.05"))
    max_yield_band_bps = float(_get_val("AEGIS_MAX_YIELD_BAND_BPS", file_vals, env_map, "50"))
    warn_toxic_fill_rate = float(_get_val("AEGIS_WARN_TOXIC_FILL_RATE", file_vals, env_map, "0.25"))
    max_toxic_fill_rate = float(_get_val("AEGIS_MAX_TOXIC_FILL_RATE", file_vals, env_map, "0.45"))

    gamma = float(_get_val("AEGIS_GAMMA", file_vals, env_map, "0.3"))
    kappa = float(_get_val("AEGIS_KAPPA", file_vals, env_map, "25"))
    horizon_years = float(_get_val("AEGIS_HORIZON_YEARS", file_vals, env_map, "0.00005"))
    mean_reversion_kappa = float(_get_val("AEGIS_MEAN_REVERSION_KAPPA", file_vals, env_map, "8"))
    tick_interval_sec = float(_get_val("AEGIS_TICK_INTERVAL_SEC", file_vals, env_map, "0.1"))
    inv_throttle_ratio = float(_get_val("AEGIS_INV_THROTTLE_RATIO", file_vals, env_map, "0.85"))
    inv_soft_skew_ratio = float(_get_val("AEGIS_INV_SOFT_SKEW_RATIO", file_vals, env_map, "0.5"))
    max_pending_fills = int(_get_val("AEGIS_MAX_PENDING_FILLS", file_vals, env_map, "500"))
    chaos_buffer_maxlen = int(_get_val("AEGIS_CHAOS_BUFFER_MAXLEN", file_vals, env_map, "500"))
    jump_vol_ratio_trigger = float(_get_val("AEGIS_JUMP_VOL_RATIO_TRIGGER", file_vals, env_map, "2.8"))
    jump_return_zscore_trigger = float(_get_val("AEGIS_JUMP_RETURN_ZSCORE_TRIGGER", file_vals, env_map, "100"))
    jump_pause_ticks = int(_get_val("AEGIS_JUMP_PAUSE_TICKS", file_vals, env_map, "3"))
    jump_cooldown_ticks = int(_get_val("AEGIS_JUMP_COOLDOWN_TICKS", file_vals, env_map, "10"))
    jump_widen_mult = float(_get_val("AEGIS_JUMP_WIDEN_MULT", file_vals, env_map, "2.5"))

    if gamma <= 0 or kappa <= 0 or horizon_years <= 0 or tick_interval_sec <= 0:
        raise ValueError("AEGIS_GAMMA, AEGIS_KAPPA, AEGIS_HORIZON_YEARS, and AEGIS_TICK_INTERVAL_SEC must be > 0")

    cfg_hash = compute_config_hash(
        initial_capital=initial_capital,
        default_max_inventory=default_max_inventory,
        max_inventory_by_symbol=max_inventory_by_symbol,
        max_notional_exposure=max_notional_exposure,
        max_drawdown_pct=max_drawdown_pct,
        max_quote_age_ms=max_quote_age_ms,
        max_clock_skew_ms=max_clock_skew_ms,
        fat_finger_mode=fat_finger_mode,
        max_price_band_pct=max_price_band_pct,
        max_yield_band_bps=max_yield_band_bps,
        warn_toxic_fill_rate=warn_toxic_fill_rate,
        max_toxic_fill_rate=max_toxic_fill_rate,
        gamma=gamma,
        kappa=kappa,
        horizon_years=horizon_years,
        jump_vol_ratio_trigger=jump_vol_ratio_trigger,
        jump_return_zscore_trigger=jump_return_zscore_trigger,
        jump_pause_ticks=jump_pause_ticks,
        jump_cooldown_ticks=jump_cooldown_ticks,
        jump_widen_mult=jump_widen_mult,
        instruments=instruments,
    )

    return QuantConfig(
        initial_capital=initial_capital,
        default_max_inventory=default_max_inventory,
        max_inventory_by_symbol=max_inventory_by_symbol,
        max_notional_exposure=max_notional_exposure,
        max_drawdown_pct=max_drawdown_pct,
        max_quote_age_ms=max_quote_age_ms,
        max_clock_skew_ms=max_clock_skew_ms,
        fat_finger_mode=fat_finger_mode,
        max_price_band_pct=max_price_band_pct,
        max_yield_band_bps=max_yield_band_bps,
        warn_toxic_fill_rate=warn_toxic_fill_rate,
        max_toxic_fill_rate=max_toxic_fill_rate,
        gamma=gamma,
        kappa=kappa,
        horizon_years=horizon_years,
        mean_reversion_kappa=mean_reversion_kappa,
        tick_interval_sec=tick_interval_sec,
        inv_throttle_ratio=inv_throttle_ratio,
        inv_soft_skew_ratio=inv_soft_skew_ratio,
        max_pending_fills=max_pending_fills,
        chaos_buffer_maxlen=chaos_buffer_maxlen,
        jump_vol_ratio_trigger=jump_vol_ratio_trigger,
        jump_return_zscore_trigger=jump_return_zscore_trigger,
        jump_pause_ticks=jump_pause_ticks,
        jump_cooldown_ticks=jump_cooldown_ticks,
        jump_widen_mult=jump_widen_mult,
        instruments=instruments,
        config_hash=cfg_hash,
    )
