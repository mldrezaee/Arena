"""Historical Test A: executable-return backtest engine (spec Part 11).

Design:
  * Decision timestamp: end of trading day t. Signal uses information <= t only.
  * Entry: first realistically executable opportunity on t+1. If the symbol cannot trade
    on t+1 (suspended / locked buy queue / zero volume) entry FAILS and is recorded
    (not silently dropped). Entry price = open(t+1) adjusted by slippage, capped inside
    the daily price band of t+1 where available.
  * Exit: T+5 close if the symbol trades that day; if locked (sell queue or no trades)
    the position is held and marked until an executable day or max_exit_delay, else
    CENSORED_LOCKED (never silently removed).
  * Costs: entry_cost + exit_cost + slippage each recorded separately (provisional model).
  * Strategies: momentum, buy_queue, random (seeded), benchmarks: equal-weight eligible
    universe, matched random.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .gates import GateRules, evaluate_gates
from .panel import Panel

STRATEGY_VERSION = "backtest-v0.1.0-PROVISIONAL"


@dataclass
class CostModel:
    model_version: str
    entry_cost: float          # fraction (e.g. 0.004)
    exit_cost: float
    slippage_entry: float
    slippage_exit: float

    @classmethod
    def from_config(cls, cfg: dict) -> "CostModel":
        c = cfg["costs"]
        return cls(model_version=c["model_version"], entry_cost=c["entry_cost_pct"] / 100.0,
                   exit_cost=c["exit_cost_pct"] / 100.0,
                   slippage_entry=c["slippage_entry_pct"] / 100.0,
                   slippage_exit=c["slippage_exit_pct"] / 100.0)


@dataclass
class ExecConfig:
    model_version: str
    max_exit_delay_days: int = 10

    @classmethod
    def from_config(cls, cfg: dict) -> "ExecConfig":
        e = cfg["execution"]
        return cls(model_version=e["model_version"], max_exit_delay_days=int(e["max_exit_delay_days"]))


def _executable_entry(panel: Panel, t1: int, j: int) -> tuple[bool, float, str]:
    """Can we buy at t+1? Price = open(t+1) * (1+slippage) if tradable, else FAILED."""
    if t1 >= panel.n_dates:
        return False, np.nan, "no T1 data"
    vol = panel.volume[t1, j]
    close = panel.close[t1, j]
    if not np.isfinite(close) or not np.isfinite(vol) or vol <= 0:
        return False, np.nan, "no trade on T1"
    if panel.queue_state[t1, j] == "buy_queue":
        return False, np.nan, "locked buy queue on T1"
    op = panel.open_[t1, j]
    if not np.isfinite(op) or op <= 0:
        return False, np.nan, "no open price"
    return True, float(op), "OK"


def _executable_exit(panel: Panel, j: int, entry_idx: int, target_idx: int, max_delay: int,
                     sell_locked_closes: bool = False) -> tuple[str, int, float, int]:
    """Find first executable exit day >= target_idx. Returns (outcome, exit_idx, price, locked_days)."""
    n_dates = panel.n_dates
    locked_days = 0
    k = target_idx
    last = min(n_dates - 1, target_idx + max_delay)
    while k <= last:
        vol = panel.volume[k, j]
        close = panel.close[k, j]
        q = panel.queue_state[k, j]
        tradable = np.isfinite(close) and np.isfinite(vol) and vol > 0
        if tradable and q != "sell_queue":
            return "CLOSED", k, float(close), locked_days
        if tradable and q == "sell_queue":
            # theoretical close print inside a sell queue is not a realistic fill: count locked
            if sell_locked_closes:
                return "CLOSED", k, float(close), locked_days
            locked_days += 1
        elif not tradable:
            locked_days += 1
        k += 1
    # never became executable within the delay: censor at last observed close
    last_close = panel.close[min(n_dates - 1, last), j]
    price = float(last_close) if np.isfinite(last_close) else np.nan
    return "CENSORED_LOCKED", last, price, locked_days


@dataclass
class Trade:
    instrument_id: str
    symbol: str
    signal_date: str
    entry_date: str | None
    entry_price: float
    exit_date: str | None
    exit_price: float
    gross_return: float
    entry_cost: float
    exit_cost: float
    slippage_cost: float
    net_return: float
    holding_days: int
    locked_days: int
    outcome: str
    detail: dict = field(default_factory=dict)


def simulate_trade(panel: Panel, j: int, t: int, costs: CostModel, ex: ExecConfig) -> dict | None:
    """Simulate one candidate: signal at end of day t, enter T+1, exit T+5 (or later if locked)."""
    if t + 1 >= panel.n_dates:
        return None
    signal_date = panel.dates[t]
    ok, raw_open, why = _executable_entry(panel, t + 1, j)
    if not ok:
        return {"outcome": "ENTRY_FAILED", "instrument_id": panel.symbols[j],
                "symbol": panel.meta["symbol"][j], "signal_date": signal_date,
                "detail": {"reason": why}}
    entry_price = raw_open * (1.0 + costs.slippage_entry)
    entry_price *= (1.0 + costs.entry_cost)
    # 5 trading sessions starting from the entry session (T+1 .. T+5); exit at close of T+5
    target = t + 5
    outcome, exit_idx, raw_exit, locked_days = _executable_exit(panel, j, t + 1, target, ex.max_exit_delay_days)
    exit_price = raw_exit * (1.0 - costs.slippage_exit) * (1.0 - costs.exit_cost)
    gross = raw_exit / raw_open - 1.0
    net = exit_price / entry_price - 1.0
    return {
        "outcome": outcome,
        "instrument_id": panel.symbols[j], "symbol": panel.meta["symbol"][j],
        "signal_date": signal_date, "entry_date": panel.dates[t + 1],
        "entry_price": entry_price, "exit_date": panel.dates[min(exit_idx, panel.n_dates - 1)],
        "exit_price": exit_price, "gross_return": gross,
        "entry_cost": costs.entry_cost, "exit_cost": costs.exit_cost, "slippage_cost": costs.slippage_entry + costs.slippage_exit,
        "net_return": net, "holding_days": int(exit_idx - (t + 1)),
        "locked_days": int(locked_days),
        "detail": {"reason": why, "raw_open": float(raw_open), "raw_exit": float(raw_exit),
                   "target_exit_date": panel.dates[min(target, panel.n_dates - 1)],
                   "sessions_held": int(exit_idx - (t + 1) + 1)},
    }


def random_eligible(eligible_idx: np.ndarray, k: int, rng: np.random.Generator, weights: np.ndarray | None = None) -> np.ndarray:
    if len(eligible_idx) == 0 or k <= 0:
        return np.array([], dtype=int)
    k = min(k, len(eligible_idx))
    if weights is None:
        return rng.choice(eligible_idx, size=k, replace=False)
    p = weights / weights.sum()
    return rng.choice(eligible_idx, size=k, replace=False, p=p)


def equal_weight_universe_return(panel: Panel, t: int, eligible: np.ndarray, costs: CostModel,
                                 ex: ExecConfig, target_days: int = 5) -> dict:
    """Benchmark: equal-weighted portfolio of the eligible universe, same entry/exit model."""
    idx = np.where(eligible)[0]
    trades = []
    for j in idx:
        tr = simulate_trade(panel, j, t, costs, ex)
        if tr and tr["outcome"] in ("CLOSED", "CENSORED_LOCKED"):
            trades.append(tr)
    if not trades:
        return {"n": 0, "net_return": np.nan, "closed": 0, "censored": 0, "entry_failed": 0}
    nets = np.array([tr["net_return"] for tr in trades])
    return {"n": len(trades), "net_return": float(np.mean(nets)),
            "closed": int(sum(1 for tr in trades if tr["outcome"] == "CLOSED")),
            "censored": int(sum(1 for tr in trades if tr["outcome"] == "CENSORED_LOCKED")),
            "entry_failed": int(len(idx) - len(trades))}
