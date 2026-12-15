"""Eligibility gating engine (spec Part 8: G01-G06).

All gates are evaluated strictly on information available at the decision timestamp
(end of trading day t). A symbol failing any mandatory gate is excluded from ranking;
no factor score can restore it.

Thresholds come from config `[gates]` and are labelled PROVISIONAL_UNCALIBRATED until
decision D05 freezes them on empirical evidence.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .panel import Panel

GATE_CODES = ["G01", "G02", "G03", "G04", "G05", "G06"]

GATE_NAMES = {
    "G01": "trading_status",
    "G02": "data_quality",
    "G03": "liquidity",
    "G04": "execution_feasibility",
    "G05": "supply_event_risk",
    "G06": "price_limit_lock_risk",
}


@dataclass
class GateRules:
    rule_version: str
    calibration_status: str
    min_median_daily_value: float
    min_trading_frequency: float
    max_spread_pct: float
    min_adv_depth_multiple: float
    max_lock_probability: float
    min_price: float
    max_consecutive_locked_buy_queue_days: int
    liquidity_window: int = 20
    lock_window: int = 60
    min_history_days: int = 20
    min_obs_ratio: float = 0.75

    @classmethod
    def from_config(cls, cfg: dict) -> "GateRules":
        g = cfg["gates"]
        return cls(
            rule_version=g["rule_version"], calibration_status=g["calibration_status"],
            min_median_daily_value=float(g["min_median_daily_value_rial"]),
            min_trading_frequency=float(g["min_trading_frequency"]),
            max_spread_pct=float(g["max_spread_pct"]),
            min_adv_depth_multiple=float(g["min_adv_depth_multiple"]),
            max_lock_probability=float(g["max_lock_probability"]),
            min_price=float(g["min_price_rial"]),
            max_consecutive_locked_buy_queue_days=int(g["max_consecutive_locked_buy_queue_days"]),
        )


@dataclass
class GateOutcome:
    t: int
    passed: np.ndarray                         # bool[n_symbols]
    gates: dict[str, np.ndarray] = field(default_factory=dict)       # code -> bool[n_symbols]
    reasons: dict[str, list[str]] = field(default_factory=dict)      # code -> [reason per symbol or ""]
    metrics: dict[str, np.ndarray] = field(default_factory=dict)     # supporting metrics

    def first_failure(self, j: int) -> str:
        for code in GATE_CODES:
            if not self.gates[code][j]:
                return f"{code}:{self.reasons[code][j]}"
        return ""

    def summary(self, j: int) -> dict:
        out = {}
        for code in GATE_CODES:
            out[code] = {"passed": bool(self.gates[code][j]), "reason": self.reasons[code][j]}
        return out


def _window_slice(arr: np.ndarray, t: int, w: int) -> np.ndarray:
    return arr[max(0, t - w + 1): t + 1]


def _nanmedian_rows(block: np.ndarray) -> np.ndarray:
    with np.errstate(all="ignore"):
        return np.nanmedian(block, axis=0) if block.size else np.full(block.shape[1], np.nan)


def evaluate_gates(panel: Panel, t: int, rules: GateRules) -> GateOutcome:
    """Evaluate G01-G06 for every symbol at decision date index t (information <= t only)."""
    import warnings
    warnings.filterwarnings("ignore", message="All-NaN slice encountered", category=RuntimeWarning)
    n = panel.n_symbols
    close_t = panel.close[t]
    vol_t = panel.volume[t]
    val_t = panel.value[t]

    # ---------------- G01 trading status: must have traded on t and not suspended
    g01 = np.isfinite(close_t) & np.isfinite(vol_t) & (vol_t > 0)
    r01 = np.where(g01, "", "not traded / suspended on decision date")

    # ---------------- G02 data quality: required fields present, history coverage, sanity
    w = rules.liquidity_window
    close_w = _window_slice(panel.close, t, w)          # (<=w, n)
    vol_w = _window_slice(panel.volume, t, w)
    val_w = _window_slice(panel.value, t, w)
    obs_vol = np.sum(np.isfinite(vol_w) & (vol_w > 0), axis=0)
    obs_ratio = obs_vol / float(w)
    nonzero_val = np.nansum(np.where(np.isfinite(val_w), val_w, 0.0), axis=0)
    have_fields = np.isfinite(close_w[-1]) & np.isfinite(val_w[-1]) & np.isfinite(vol_w[-1])
    price_ok = np.isfinite(close_t) & (close_t >= rules.min_price)
    # price continuity: reject single-day jumps > 60% (unresolved anomaly / unadjusted corporate action)
    prev_close = panel.close[t - 1] if t > 0 else np.full(n, np.nan)
    chg = np.where(np.isfinite(prev_close) & (prev_close > 0) & np.isfinite(close_t),
                   np.abs(close_t / prev_close - 1.0), 0.0)
    anomaly = chg > 0.60
    g02 = have_fields & price_ok & (obs_vol >= rules.min_history_days) & (obs_ratio >= rules.min_obs_ratio) & ~anomaly
    r02 = np.full(n, "", dtype=object)
    r02[~have_fields] = "missing mandatory price/volume/value"
    r02[have_fields & ~price_ok] = f"price below minimum {rules.min_price}"
    r02[have_fields & price_ok & (obs_vol < rules.min_history_days)] = "insufficient history"
    r02[have_fields & price_ok & (obs_vol >= rules.min_history_days) & (obs_ratio < rules.min_obs_ratio)] = "sparse trading history"
    r02[have_fields & price_ok & anomaly] = "unresolved price jump > 60%"

    # ---------------- G03 liquidity: median traded value, trading frequency, price level
    with np.errstate(all="ignore"):
        med_val = np.nanmedian(np.where(np.isfinite(val_w) & (val_w > 0), val_w, np.nan), axis=0) \
            if val_w.size else np.full(n, np.nan)
    trad_freq = obs_ratio
    g03 = (np.isfinite(med_val) & (med_val >= rules.min_median_daily_value)
           & (trad_freq >= rules.min_trading_frequency))
    r03 = np.full(n, "", dtype=object)
    r03[~(np.isfinite(med_val) & (med_val >= rules.min_median_daily_value))] = (
        f"median daily value below threshold ({rules.min_median_daily_value:.3g} rial)")
    r03[np.isfinite(med_val) & (med_val >= rules.min_median_daily_value)
        & (trad_freq < rules.min_trading_frequency)] = "trading frequency below threshold"

    # ---------------- G04 execution feasibility: not locked in a buy queue at close of t
    q_t = panel.queue_state[t]
    locked_buy = q_t == "buy_queue"
    # consecutive locked days ending at t
    consec = np.zeros(n, dtype=int)
    for back in range(0, 10):
        if t - back < 0:
            break
        col = panel.queue_state[t - back] == "buy_queue"
        if back == 0:
            consec = col.astype(int)
        else:
            consec = np.where(consec == back, consec + col.astype(int), consec)
    g04 = ~locked_buy & (consec <= rules.max_consecutive_locked_buy_queue_days)
    r04 = np.where(g04, "", "locked buy queue at close (entry at T+1 not executable)")

    # ---------------- G05 supply / event risk: corporate action proximity + abnormal behaviour
    # corporate actions are not in the normalized panel yet; use a conservative proxy from the
    # data we do have: an unresolved >60% jump is already G02; here flag extreme one-day spike
    # (> +30% in 2 days with low relative volume) as event/abnormal-behaviour risk.
    f2 = np.full(n, np.nan)
    if t >= 2:
        c2 = panel.close[t - 2]
        with np.errstate(all="ignore"):
            f2 = np.where(np.isfinite(c2) & (c2 > 0) & np.isfinite(close_t), close_t / c2 - 1.0, np.nan)
    vol_prev = np.full(n, np.nan)
    if t >= 1:
        with np.errstate(all="ignore"):
            vol_prev = np.nanmedian(np.where(np.isfinite(vol_w[:-1]) & (vol_w[:-1] > 0), vol_w[:-1], np.nan), axis=0) \
                if vol_w[:-1].size else np.full(n, np.nan)
    rel_vol = np.where(np.isfinite(vol_prev) & (vol_prev > 0) & np.isfinite(vol_t), vol_t / vol_prev, np.nan)
    event_risk = np.isfinite(f2) & (f2 > 0.30) & (np.isfinite(rel_vol) & (rel_vol < 1.0))
    g05 = ~event_risk
    r05 = np.where(g05, "", "abnormal price spike on low relative volume (event/supply risk proxy)")

    # ---------------- G06 price-limit & lock risk: historical probability of lock-ups
    lock_w = rules.lock_window
    q_w = _window_slice(panel.queue_state, t, lock_w)
    n_locked = np.sum(q_w == "buy_queue", axis=0) + np.sum(q_w == "sell_queue", axis=0)
    denom = np.maximum(np.sum(np.isfinite(vol_w), axis=0) * 0, lock_w)  # window length
    n_days_in_w = min(t + 1, lock_w)
    lock_prob = n_locked / float(n_days_in_w)
    g06 = lock_prob <= rules.max_lock_probability
    r06 = np.where(g06, "", f"historical lock probability above {rules.max_lock_probability}")

    gates = {"G01": g01, "G02": g02, "G03": g03, "G04": g04, "G05": g05, "G06": g06}
    reasons = {"G01": list(r01), "G02": list(r02), "G03": list(r03), "G04": list(r04),
               "G05": list(r05), "G06": list(r06)}
    passed = g01 & g02 & g03 & g04 & g05 & g06
    metrics = {"median_daily_value": med_val, "trading_frequency": trad_freq,
               "rel_volume": rel_vol, "lock_probability": lock_prob}
    return GateOutcome(t=t, passed=passed, gates=gates, reasons=reasons, metrics=metrics)


def explain_failure(outcome: GateOutcome, j: int) -> list[str]:
    return [f"{code} {GATE_NAMES[code]}: {outcome.reasons[code][j]}"
            for code in GATE_CODES if not outcome.gates[code][j]]
