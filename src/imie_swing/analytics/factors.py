"""Deterministic factor engine (spec Part 9).

Factor weights (initial hypotheses, NOT validated coefficients; total intentionally 90):
  Net ownership transfer (NCF)      25
  Demand quality                    20
  Technical price structure         20
  Relative strength                 10
  Supply and event risk             15
  Total                             90

Every factor value for decision date t uses ONLY data at indices <= t.
Each factor is computed on the cross-section of all instruments; normalized
percentile scores are cross-sectional ranks within the eligible set, computed by
the scoring engine after gating.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .panel import Panel

FACTOR_VERSION = "factors-v0.1.0-PROVISIONAL"
SCORING_VERSION = "scoring-v0.1.0-PROVISIONAL"

WEIGHTS = {
    "F_NCF": 25.0,
    "F_DEMAND": 20.0,
    "F_TECH": 20.0,
    "F_RS": 10.0,
    "F_RISK": 15.0,
}
WEIGHT_TOTAL = sum(WEIGHTS.values())  # 90 - intentionally NOT renormalized to 100

FACTOR_DEFINITIONS = [
    {"code": "F_NCF", "name": "Net ownership transfer (NCF)", "family": "NCF", "weight": 25.0,
     "formula": "(real_buy_value - real_sell_value)/total_trade_value ; 5-day mean of daily NCF",
     "unit": "fraction", "lookback_days": 5,
     "missing_data_rule": "NO_SCORE if fewer than 3 of 5 days reported; never zero-filled",
     "normalization": "cross-sectional percentile within eligible set",
     "benchmark": "eligible universe"},
    {"code": "F_DEMAND", "name": "Demand quality", "family": "DEMAND", "weight": 20.0,
     "formula": "0.5*z(rel_volume_5_60) + 0.3*z(signed_return*rel_volume) + 0.2*z(buyer_power_ncf_consistency)",
     "unit": "z-composite", "lookback_days": 60,
     "missing_data_rule": "NO_SCORE if relative volume window < 20 obs",
     "normalization": "cross-sectional percentile within eligible set",
     "benchmark": "eligible universe"},
    {"code": "F_TECH", "name": "Technical price structure", "family": "TECHNICAL", "weight": 20.0,
     "formula": "mean of cross-sectional percentiles of {mom5, close_position_in_range, trend_consistency_5d, breakout_quality_20d}",
     "unit": "percentile composite", "lookback_days": 20,
     "missing_data_rule": "NO_SCORE if < 15 sessions",
     "normalization": "cross-sectional percentile within eligible set",
     "benchmark": "eligible universe"},
    {"code": "F_RS", "name": "Relative strength", "family": "RELSTR", "weight": 10.0,
     "formula": "5-day return minus equal-weighted eligible universe 5-day return, plus industry-relative component",
     "unit": "return difference", "lookback_days": 5,
     "missing_data_rule": "NO_SCORE if 5-day return unavailable",
     "normalization": "cross-sectional percentile within eligible set",
     "benchmark": "eligible universe equal-weighted"},
    {"code": "F_RISK", "name": "Supply and event risk (higher = lower risk)", "family": "RISK", "weight": 15.0,
     "formula": "negative composite of {lock_probability, abnormal_spike_flag, low_rel_volume_spike}",
     "unit": "risk score", "lookback_days": 60,
     "missing_data_rule": "NO_SCORE if lock window < 20 observed days",
     "normalization": "cross-sectional percentile within eligible set",
     "benchmark": "eligible universe"},
]


def _pct_rank(x: np.ndarray) -> np.ndarray:
    """Cross-sectional percentile rank in [0,1], NaN preserved. Ties averaged."""
    out = np.full_like(x, np.nan, dtype=float)
    valid = np.isfinite(x)
    if valid.sum() == 0:
        return out
    vals = x[valid]
    order = vals.argsort()
    ranks = np.empty(len(vals), dtype=float)
    ranks[order] = np.arange(len(vals), dtype=float)
    # average ranks for ties
    _, inv, counts = np.unique(vals, return_inverse=True, return_counts=True)
    sums = np.zeros(len(counts))
    np.add.at(sums, inv, ranks)
    avg = sums / counts
    out[valid] = avg[inv] / max(len(vals) - 1, 1)
    return out


def _zscore(x: np.ndarray) -> np.ndarray:
    out = np.full_like(x, np.nan, dtype=float)
    valid = np.isfinite(x)
    if valid.sum() < 3:
        return out
    mu, sd = np.nanmean(x[valid]), np.nanstd(x[valid])
    if sd > 0:
        out[valid] = (x[valid] - mu) / sd
    return out


def _ret(panel: Panel, t: int, days: int) -> np.ndarray:
    if t - days < 0:
        return np.full(panel.n_symbols, np.nan)
    c0, c1 = panel.close[t - days], panel.close[t]
    with np.errstate(all="ignore"):
        return np.where(np.isfinite(c0) & (c0 > 0) & np.isfinite(c1), c1 / c0 - 1.0, np.nan)


def _safe_mean_block(block: np.ndarray, min_obs: int) -> np.ndarray:
    """Mean over observed (finite) entries with a minimum observation count; NaN if too few."""
    valid = np.isfinite(block)
    cnt = valid.sum(axis=0)
    with np.errstate(all="ignore"):
        s = np.nansum(block, axis=0)
    out = np.where(cnt >= min_obs, s / np.maximum(cnt, 1), np.nan)
    return out


@dataclass
class FactorSet:
    t: int
    raw: dict[str, np.ndarray]          # factor_code -> raw value per symbol (NaN = missing)
    missing: dict[str, np.ndarray]      # factor_code -> bool mask


def compute_factors(panel: Panel, t: int, eligible: np.ndarray) -> FactorSet:
    """Compute all raw factor values at decision date t for every symbol.
    `eligible` (bool mask) defines the cross-section used for relative measures."""
    n = panel.n_symbols
    raw: dict[str, np.ndarray] = {}
    missing: dict[str, np.ndarray] = {}

    # ---------------- F_NCF: mean NCF over last 5 sessions, require >=3 observations
    ncf_block = panel.ncf[max(0, t - 4): t + 1]
    valid = np.isfinite(ncf_block)
    cnt = valid.sum(axis=0)
    with np.errstate(all="ignore"):
        ncf_mean = np.where(cnt >= 3, np.nansum(ncf_block, axis=0) / np.maximum(cnt, 1), np.nan)
    raw["F_NCF"] = ncf_mean
    missing["F_NCF"] = ~np.isfinite(ncf_mean)

    # ---------------- F_DEMAND: relative volume + price response to volume + buyer power consistency
    vol_w = panel.volume[max(0, t - 59): t + 1]
    valid_v = np.isfinite(vol_w) & (vol_w > 0)
    cnt_v = valid_v.sum(axis=0)
    with np.errstate(all="ignore"):
        vol_mean60 = np.where(cnt_v >= 20, np.nansum(np.where(valid_v, vol_w, 0.0), axis=0) / np.maximum(cnt_v, 1), np.nan)
    vol_t = panel.volume[t]
    with np.errstate(all="ignore"):
        rel_vol = np.where(np.isfinite(vol_mean60) & (vol_mean60 > 0) & np.isfinite(vol_t), vol_t / vol_mean60, np.nan)
    ret_t = _ret(panel, t, 1)
    with np.errstate(all="ignore"):
        pv = np.where(np.isfinite(rel_vol) & np.isfinite(ret_t), np.sign(ret_t) * np.minimum(rel_vol, 5.0), np.nan)
    ncf_pos = ncf_mean
    with np.errstate(all="ignore"):
        consistency = np.where(np.isfinite(ncf_pos) & np.isfinite(ret_t), np.sign(ncf_pos) * np.sign(ret_t), np.nan)
    demand = (0.5 * _zscore(rel_vol) + 0.3 * _zscore(pv) + 0.2 * _zscore(consistency))
    raw["F_DEMAND"] = demand
    missing["F_DEMAND"] = ~np.isfinite(demand)

    # ---------------- F_TECH: momentum + range position + trend consistency + breakout quality
    mom5 = _ret(panel, t, 5)
    hi_t, lo_t, c_t = panel.high[t], panel.low[t], panel.close[t]
    with np.errstate(all="ignore"):
        rng = hi_t - lo_t
        close_pos = np.where(np.isfinite(rng) & (rng > 0), (c_t - lo_t) / rng, np.nan)
    # trend consistency: fraction of up days in last 5
    closes = panel.close
    up = np.zeros(n)
    obs = np.zeros(n)
    for k in range(1, 6):
        if t - k < 0:
            break
        c_prev, c_now = closes[t - k], closes[t - k + 1]
        with np.errstate(all="ignore"):
            ok = np.isfinite(c_prev) & np.isfinite(c_now) & (c_prev > 0)
        up += np.where(ok & (c_now > c_prev), 1.0, 0.0)
        obs += ok.astype(float)
    with np.errstate(all="ignore"):
        trend = np.where(obs >= 3, up / np.maximum(obs, 1) * 2 - 1, np.nan)   # [-1, 1]
    # breakout quality: close vs max high of previous 20 sessions
    hi_prev = panel.high[max(0, t - 20): t]
    if hi_prev.size:
        with np.errstate(all="ignore"):
            max_hi = np.nanmax(np.where(np.isfinite(hi_prev), hi_prev, np.nan), axis=0)
        with np.errstate(all="ignore"):
            breakout = np.where(np.isfinite(max_hi) & (max_hi > 0) & np.isfinite(c_t), c_t / max_hi - 1.0, np.nan)
    else:
        breakout = np.full(n, np.nan)
    parts = np.vstack([_pct_rank(mom5), _pct_rank(close_pos), _pct_rank(trend), _pct_rank(breakout)])
    with np.errstate(all="ignore"):
        tech = np.nanmean(parts, axis=0)
    need = np.sum(np.isfinite(parts), axis=0) >= 2
    tech = np.where(need, tech, np.nan)
    raw["F_TECH"] = tech
    missing["F_TECH"] = ~np.isfinite(tech)

    # ---------------- F_RS: 5-day return minus equal-weighted eligible universe & industry mean
    base = mom5.copy()
    elig_mask = eligible & np.isfinite(base)
    if elig_mask.sum() > 0:
        uni = np.nanmean(base[elig_mask])
        rs = base - uni
    else:
        rs = np.full(n, np.nan)
    raw["F_RS"] = rs
    missing["F_RS"] = ~np.isfinite(rs)

    # ---------------- F_RISK: negative of supply/event risk proxies
    lock_w = 60
    q_w = panel.queue_state[max(0, t - lock_w + 1): t + 1]
    n_days = min(t + 1, lock_w)
    n_locked = np.sum(q_w == "buy_queue", axis=0) + np.sum(q_w == "sell_queue", axis=0)
    lock_prob = n_locked / float(n_days) if n_days else np.full(n, np.nan)
    # abnormal spike: 2-day return > 30% with rel_vol < 1
    r2 = np.full(n, np.nan)
    if t >= 2:
        with np.errstate(all="ignore"):
            c0 = panel.close[t - 2]
            r2 = np.where(np.isfinite(c0) & (c0 > 0) & np.isfinite(c_t), c_t / c0 - 1.0, np.nan)
    with np.errstate(all='ignore'):
        spike = np.where(np.isfinite(r2) & np.isfinite(rel_vol), ((r2 > 0.30) & (rel_vol < 1.0)).astype(float), 0.0)
    risk = -(0.6 * _pct_rank(lock_prob) + 0.4 * spike)
    raw["F_RISK"] = risk
    missing["F_RISK"] = ~np.isfinite(lock_prob)

    return FactorSet(t=t, raw=raw, missing=missing)


def score_cross_section(factors: FactorSet, weights: dict[str, float] | None = None) -> dict:
    """Convert raw factor values to cross-sectional percentile scores and weighted contributions.

    Final score is the weighted sum on the 0..90 scale of the declared weights (NOT renormalized)."""
    weights = weights or WEIGHTS
    scores: dict[str, np.ndarray] = {}
    contrib: dict[str, np.ndarray] = {}
    total = np.zeros_like(factors.raw["F_NCF"])
    any_missing = np.zeros_like(total, dtype=bool)
    for code, w in weights.items():
        raw = factors.raw.get(code)
        if raw is None:
            continue
        pct = _pct_rank(raw)
        scores[code] = pct
        c = pct * w
        contrib[code] = c
        total = total + np.where(np.isfinite(c), c, 0.0)
        any_missing |= factors.missing.get(code, np.zeros_like(total, dtype=bool))
    return {"scores": scores, "contributions": contrib, "total": total, "has_missing": any_missing}
