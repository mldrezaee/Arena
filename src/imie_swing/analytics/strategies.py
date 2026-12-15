"""Candidate and benchmark strategies for Historical Test A (spec Part 11.8-11.9).

Candidates:
  momentum   - top-N by 5-day return among fully gated eligible symbols
  buy_queue  - symbols in a confirmed buy queue at the close of T (queue-based selection;
               G04 is intentionally not applied to selection because the strategy's whole
               hypothesis is queue entry; entry at T+1 uses the standard executable model
               and failures are recorded, which is the point of the comparison)
  random     - seeded random sample from the fully gated eligible universe (control)
Benchmarks:
  cash       - zero return
  universe_ew- equal-weighted fully gated eligible universe with identical entry/exit model
  random_match - random sample matched to the candidate on industry and liquidity tercile
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .backtest import CostModel, ExecConfig, equal_weight_universe_return, simulate_trade
from .gates import GateRules, evaluate_gates
from .panel import Panel

MAX_WATCHLIST = 10


@dataclass
class PeriodResult:
    t: int
    signal_date: str
    eligible_count: int
    candidates: dict = field(default_factory=dict)     # strategy -> list of trade dicts
    portfolio: dict = field(default_factory=dict)      # strategy -> portfolio metrics
    benchmarks: dict = field(default_factory=dict)
    ic: dict = field(default_factory=dict)            # strategy/score -> rank IC
    scores: dict = field(default_factory=dict)         # strategy -> {instrument_id: score} for IC


def _forward_net_returns(panel: Panel, t: int, costs: CostModel, ex: ExecConfig) -> np.ndarray:
    """Net executable 5-session return for every symbol when bought at T+1 open (NaN if not enterable)."""
    n = panel.n_symbols
    out = np.full(n, np.nan)
    if t + 1 >= panel.n_dates:
        return out
    tr = None
    for j in range(n):
        tr = simulate_trade(panel, j, t, costs, ex)
        if tr and tr["outcome"] in ("CLOSED", "CENSORED_LOCKED"):
            out[j] = tr["net_return"]
    return out


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    """Spearman rank correlation over pairs where both finite."""
    m = np.isfinite(a) & np.isfinite(b)
    if m.sum() < 5:
        return float("nan")
    ra = _rank(a[m]); rb = _rank(b[m])
    ra = ra - ra.mean(); rb = rb - rb.mean()
    denom = np.sqrt((ra ** 2).sum() * (rb ** 2).sum())
    if denom == 0:
        return float("nan")
    return float((ra * rb).sum() / denom)


def _rank(x: np.ndarray) -> np.ndarray:
    order = x.argsort()
    r = np.empty(len(x), dtype=float)
    r[order] = np.arange(len(x), dtype=float)
    # average ties
    _, inv, counts = np.unique(x, return_inverse=True, return_counts=True)
    sums = np.zeros(len(counts)); np.add.at(sums, inv, r)
    return (sums / counts)[inv]


def _liquidity_terciles(panel: Panel, t: int, window: int = 20) -> np.ndarray:
    """Cross-sectional liquidity tercile (0/1/2) from median daily traded value; -1 if unknown."""
    block = panel.value[max(0, t - window + 1): t + 1]
    valid_block = np.isfinite(block) & (block > 0)
    with np.errstate(all="ignore"):
        med = np.where(valid_block.sum(axis=0) > 0,
                       np.nansum(np.where(valid_block, block, 0.0), axis=0) / np.maximum(valid_block.sum(axis=0), 1),
                       np.nan)
    out = np.full(panel.n_symbols, -1, dtype=int)
    ok = np.isfinite(med)
    if ok.sum() < 3:
        out[ok] = 0
        return out
    q1, q2 = np.quantile(med[ok], [1 / 3, 2 / 3])
    out[ok] = np.where(med[ok] <= q1, 0, np.where(med[ok] <= q2, 1, 2))
    return out


def run_period(panel: Panel, t: int, rules: GateRules, costs: CostModel, ex: ExecConfig,
               rng: np.random.Generator, top_n: int = MAX_WATCHLIST, with_buy_queue: bool = True) -> PeriodResult:
    """Evaluate all strategies for the rebalance at decision date index t."""
    g = evaluate_gates(panel, t, rules)
    eligible = g.passed & np.isfinite(panel.close[t])
    elig_idx = np.where(eligible)[0]
    res = PeriodResult(t=t, signal_date=panel.dates[t], eligible_count=int(len(elig_idx)))
    fwd = None

    if len(elig_idx) == 0:
        res.benchmarks = {"cash": 0.0, "universe_ew": np.nan, "random_match": np.nan}
        return res

    fwd = _forward_net_returns(panel, t, costs, ex)

    # ---------------- momentum: 5-day return
    mom = np.full(panel.n_symbols, np.nan)
    if t >= 5:
        c0, c1 = panel.close[t - 5], panel.close[t]
        with np.errstate(all="ignore"):
            mom = np.where(np.isfinite(c0) & (c0 > 0) & np.isfinite(c1), c1 / c0 - 1.0, np.nan)
    res.scores["momentum"] = {panel.symbols[j]: float(mom[j]) for j in elig_idx if np.isfinite(mom[j])}
    mom_valid = [j for j in elig_idx if np.isfinite(mom[j])]
    mom_sorted = sorted(mom_valid, key=lambda j: -mom[j])[:top_n]
    res.ic["momentum"] = _spearman(mom, fwd)

    # ---------------- random control (seeded)
    rand_idx = rng.choice(elig_idx, size=min(top_n, len(elig_idx)), replace=False) if len(elig_idx) else np.array([], dtype=int)
    res.scores["random"] = {panel.symbols[j]: 0.0 for j in elig_idx}

    # ---------------- buy queue (confirmed queue at close of t)
    bq_idx = []
    if with_buy_queue:
        q = panel.queue_state[t]
        bq_idx = [j for j in elig_idx if q[j] == "buy_queue"]
        # Note: G04 excludes buy_queue entries from the fully gated eligible set, so by
        # construction this strategy's candidates come from the gates-minus-G04 pool.
        g_no_g04 = g.gates["G01"] & g.gates["G02"] & g.gates["G03"] & g.gates["G05"] & g.gates["G06"]
        bq_idx = [j for j in np.where(g_no_g04 & np.isfinite(panel.close[t]))[0] if q[j] == "buy_queue"]
        bq_sorted = sorted(bq_idx, key=lambda j: -(panel.value[t, j] if np.isfinite(panel.value[t, j]) else 0.0))[:top_n]
        res.scores["buy_queue"] = {panel.symbols[j]: float(panel.value[t, j]) for j in bq_idx}

    def _run(selection: list[int], name: str) -> dict:
        trades, failed = [], 0
        for j in selection:
            tr = simulate_trade(panel, j, t, costs, ex)
            if tr is None:
                continue
            if tr["outcome"] == "ENTRY_FAILED":
                failed += 1
                tr["instrument_id"] = panel.symbols[j]
                tr["symbol"] = panel.meta["symbol"][j]
            trades.append(tr)
        done = [tr for tr in trades if tr["outcome"] in ("CLOSED", "CENSORED_LOCKED")]
        nets = np.array([tr["net_return"] for tr in done]) if done else np.array([])
        res.candidates[name] = trades
        return {"n_selected": len(selection), "n_closed": int(sum(1 for tr in done if tr["outcome"] == "CLOSED")),
                "n_censored": int(sum(1 for tr in done if tr["outcome"] == "CENSORED_LOCKED")),
                "n_entry_failed": failed,
                "entry_failure_rate": (failed / len(selection)) if selection else np.nan,
                "net_return": float(np.mean(nets)) if len(nets) else np.nan,
                "hit_rate": float(np.mean(nets > 0)) if len(nets) else np.nan,
                "median_return": float(np.median(nets)) if len(nets) else np.nan}

    res.portfolio["momentum"] = _run(mom_sorted, "momentum")
    res.portfolio["random"] = _run(list(rand_idx), "random")
    res.portfolio["buy_queue"] = _run(bq_sorted if with_buy_queue else [], "buy_queue")

    # ---------------- benchmarks
    ew = equal_weight_universe_return(panel, t, eligible, costs, ex)
    res.benchmarks["universe_ew"] = ew["net_return"]
    res.benchmarks["cash"] = 0.0
    res.benchmarks["universe_ew_detail"] = ew
    # matched random: match momentum selection on industry x liquidity tercile
    terc = _liquidity_terciles(panel, t)
    selected_meta = [(panel.industry_of(j), int(terc[j])) for j in mom_sorted]
    matched = []
    used = set(mom_sorted)
    for ind, ter in selected_meta:
        pool = [j for j in elig_idx if j not in used and panel.industry_of(j) == ind
                and int(terc[j]) == ter]
        if not pool:
            pool = [j for j in elig_idx if j not in used and panel.industry_of(j) == ind]
        if not pool:
            pool = [j for j in elig_idx if j not in used]
        if pool:
            pick = int(rng.choice(pool))
            used.add(pick)
            matched.append(pick)
    rm = _run(matched, "random_match") if matched else {"net_return": np.nan, "n_selected": 0}
    res.benchmarks["random_match"] = rm["net_return"]
    res.benchmarks["random_match_detail"] = rm
    return res
