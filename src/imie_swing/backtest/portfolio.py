"""Track C - Integrated portfolio simulation (spec Part 14, Phase 6).

Simulates a deterministic portfolio over the panel using the screening selection
(momentum-style ranked eligible candidates), with:
  * deterministic position sizing (risk-budget based, capped by max weight and liquidity)
  * max concurrent positions, max exposure per position, cash reserve
  * industry concentration limit
  * T+1 executable entry, T+5 exit, locked-exit handling with mark-to-market and
    capital lock-up tracking; CENSORED_LOCKED positions recorded, never dropped
  * drawdown, turnover, exposure snapshots and risk events
  * benchmark comparison vs equal-weighted universe and cash
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field

import numpy as np
import sqlalchemy as sa

from ..analytics.backtest import CostModel, ExecConfig, _executable_entry, _executable_exit
from ..analytics.gates import GateRules, evaluate_gates
from ..analytics.panel import Panel
from ..db.schema import (locked_positions, paper_portfolios, paper_positions, portfolio_risk_snapshots,
                         risk_events)
from ..util.hashing import safe_json
from ..util.timeutil import utc_now_iso

PORTFOLIO_RULE_VERSION = "portfolio-v0.1.0-PROVISIONAL"


@dataclass
class PortfolioConfig:
    initial_capital: float = 10_000_000_000.0     # 10 bn IRR
    max_positions: int = 5
    max_weight: float = 0.20                        # max exposure per position
    cash_reserve: float = 0.15
    max_industry_weight: float = 0.40
    risk_budget_per_trade: float = 0.01             # 1% of equity at risk per trade
    stop_loss_pct: float = 0.05                     # initial stop (modeled, may gap)
    max_holding_days: int = 5
    position_lot: float = 1.0


@dataclass
class SimPosition:
    instrument_idx: int
    instrument_id: str
    symbol: str
    industry: str
    entry_date_idx: int
    entry_date: str
    signal_date: str
    entry_price: float
    quantity: float
    target_exit_idx: int
    status: str = "OPEN"          # OPEN | CLOSED | CENSORED_LOCKED
    exit_date_idx: int | None = None
    exit_date: str | None = None
    exit_price: float | None = None
    locked_days: int = 0
    net_return: float | None = None
    stop_price: float = 0.0
    detail: dict = field(default_factory=dict)


def simulate_portfolio(panel: Panel, cfg: dict, *, t_start: int | None = None, t_end: int | None = None,
                       pconf: PortfolioConfig | None = None, top_n: int = 5,
                       write: bool = True, engine: sa.Engine | None = None) -> dict:
    rules = GateRules.from_config(cfg)
    costs = CostModel.from_config(cfg)
    ex = ExecConfig.from_config(cfg)
    pconf = pconf or PortfolioConfig()
    period = int(cfg["backtest"]["period_days"])
    rng = np.random.default_rng(int(cfg["backtest"]["random_seed"]))

    n_dates = panel.n_dates
    t_start = 0 if t_start is None else t_start
    t_end = n_dates - 1 if t_end is None else t_end
    # rebalance grid: from t_start + 5 (need history) every `period` sessions
    first_t = max(t_start + 5, 20)
    ts = list(range(first_t, t_end - period, period))

    cash = pconf.initial_capital
    equity_curve = []
    positions: list[SimPosition] = []
    closed: list[SimPosition] = []
    locked_events = []
    risk_evts = []
    peak_equity = pconf.initial_capital
    max_dd = 0.0
    portfolio_id = f"sim-{uuid.uuid4().hex[:8]}"

    # entry queue: decisions made at t are executed at t+1 (T+1 executable entry)
    pending_entries: list[dict] = []

    for t in range(t_start, t_end + 1):
        # ---------- 1. execute pending entries at t (decided at t-1 close)
        due = [o for o in pending_entries if o["exec_t"] == t]
        pending_entries = [o for o in pending_entries if o["exec_t"] > t]
        for order in due:
            j = order["j"]
            ok, raw_open, why = _executable_entry(panel, t, j)
            if not ok:
                risk_evts.append({"type": "ENTRY_FAILED", "instrument_id": panel.symbols[j], "date": panel.dates[t], "reason": why})
                continue
            cost_frac = costs.entry_cost + costs.slippage_entry
            exec_price = raw_open * (1 + costs.slippage_entry) * (1 + costs.entry_cost)
            # position sizing: risk budget / stop distance, capped by max weight and available cash
            stop_price = raw_open * (1 - pconf.stop_loss_pct)
            per_share_risk = max(raw_open - stop_price, raw_open * 0.01)
            qty_risk = (pconf.risk_budget_per_trade * pconf.initial_capital) / per_share_risk
            equity_now = cash + sum(p.quantity * _mark(panel, t, p.instrument_idx) for p in positions)
            qty_weight = (pconf.max_weight * equity_now) / exec_price
            cash_available = max(0.0, cash - pconf.cash_reserve * pconf.initial_capital)
            qty_cash = cash_available / (exec_price * (1 + 0.0))
            qty = float(np.floor(min(qty_risk, qty_weight, qty_cash)))
            if qty <= 0:
                risk_evts.append({"type": "CASH_BLOCKED", "instrument_id": panel.symbols[j], "date": panel.dates[t]})
                continue
            notional = qty * exec_price
            cash -= notional
            pos = SimPosition(instrument_idx=j, instrument_id=panel.symbols[j], symbol=panel.meta["symbol"][j],
                              industry=panel.industry_of(j) or "unknown", entry_date_idx=t,
                              entry_date=panel.dates[t], signal_date=panel.dates[order["decided_t"]],
                              entry_price=exec_price, quantity=qty,
                              target_exit_idx=t + pconf.max_holding_days - 1, stop_price=stop_price)
            positions.append(pos)

        # ---------- 2. mark-to-market & exits for open positions
        still_open = []
        for p in positions:
            j = p.instrument_idx
            close_t = panel.close[t, j]
            # stop loss (conservative: fills at open if gapped below stop, else at stop)
            if np.isfinite(close_t) and t > p.entry_date_idx:
                op = panel.open_[t, j]
                if np.isfinite(op) and op <= p.stop_price:
                    # gapped below stop: fill at open (gap risk)
                    _close_position(panel, p, t, float(op), costs, pconf, "STOP_GAP")
                    cash += p.quantity * p.exit_price
                    closed.append(p)
                    continue
                if np.isfinite(close_t) and close_t <= p.stop_price and panel.queue_state[t, j] != "sell_queue" and panel.volume[t, j] > 0:
                    _close_position(panel, p, t, float(close_t), costs, pconf, "STOP")
                    cash += p.quantity * p.exit_price
                    closed.append(p)
                    continue
            # time-based exit at target
            if t >= p.target_exit_idx:
                outcome, exit_idx, raw_exit, locked_days = _executable_exit(panel, j, p.entry_date_idx, p.target_exit_idx,
                                                                           ex.max_exit_delay_days)
                if outcome == "CLOSED":
                    p.locked_days = locked_days
                    _close_position(panel, p, t, float(raw_exit), costs, pconf, "TIME_EXIT")
                    cash += p.quantity * p.exit_price
                    closed.append(p)
                    continue
                else:
                    if p.status != "LOCKED":
                        p.status = "LOCKED"
                        locked_events.append({"instrument_id": p.instrument_id, "symbol": p.symbol,
                                              "start": panel.dates[t], "locked_days": locked_days})
                    p.locked_days = locked_days
                    if t >= p.target_exit_idx + ex.max_exit_delay_days:
                        p.status = "CENSORED_LOCKED"
                        p.exit_date_idx = t
                        p.exit_date = panel.dates[t]
                        last_close = panel.close[t, j]
                        p.exit_price = float(last_close) * (1 - costs.exit_cost) if np.isfinite(last_close) else None
                        if p.exit_price is not None:
                            p.net_return = p.exit_price / p.entry_price - 1.0
                            cash += p.quantity * p.exit_price
                        closed.append(p)
                        continue
            still_open.append(p)
        positions = still_open

        # ---------- 3. equity, drawdown
        mv = sum(p.quantity * _mark(panel, t, p.instrument_idx) for p in positions)
        equity = cash + mv
        if equity > peak_equity:
            peak_equity = equity
        dd = (equity / peak_equity - 1.0) if peak_equity > 0 else 0.0
        max_dd = min(max_dd, dd)
        equity_curve.append({"date": panel.dates[t], "equity": equity, "cash": cash, "invested": mv,
                             "open_positions": len(positions), "drawdown": dd})

        # ---------- 4. rebalance decision at close of t (queue orders for t+1)
        if t in ts:
            g = evaluate_gates(panel, t, rules)
            eligible = g.passed
            # rank by 5-day momentum among eligible (deterministic; same as Test A momentum strategy)
            if t >= 5:
                c0, c1 = panel.close[t - 5], panel.close[t]
                with np.errstate(all="ignore"):
                    mom = np.where(np.isfinite(c0) & (c0 > 0) & np.isfinite(c1), c1 / c0 - 1.0, np.nan)
                cand = [j for j in np.where(eligible)[0] if np.isfinite(mom[j])]
                cand.sort(key=lambda j: -mom[j])
            else:
                cand = []
            open_ids = {p.instrument_id for p in positions} | {o["id"] for o in pending_entries}
            ind_counts: dict[str, float] = {}
            equity_now = cash + mv
            for p in positions:
                ind_counts[p.industry] = ind_counts.get(p.industry, 0.0) + (p.quantity * _mark(panel, t, p.instrument_idx)) / max(equity_now, 1)
            slots = pconf.max_positions - len(positions) - len(pending_entries)
            for j in cand:
                if slots <= 0:
                    break
                if panel.symbols[j] in open_ids:
                    continue
                ind = panel.industry_of(j) or "unknown"
                if ind_counts.get(ind, 0.0) + pconf.max_weight > pconf.max_industry_weight:
                    risk_evts.append({"type": "CONCENTRATION_BLOCKED", "instrument_id": panel.symbols[j], "date": panel.dates[t], "industry": ind})
                    continue
                pending_entries.append({"j": j, "id": panel.symbols[j], "exec_t": t + 1, "decided_t": t})
                open_ids.add(panel.symbols[j])
                ind_counts[ind] = ind_counts.get(ind, 0.0) + pconf.max_weight
                slots -= 1

    # ---------- finalize any positions still open at t_end (mark-to-market, not closed)
    final_equity = equity_curve[-1]["equity"] if equity_curve else pconf.initial_capital
    closed_nets = [c.net_return for c in closed if c.net_return is not None and np.isfinite(c.net_return)]
    result = {
        "portfolio_id": portfolio_id, "rule_version": PORTFOLIO_RULE_VERSION,
        "start": panel.dates[t_start], "end": panel.dates[t_end], "n_rebalances": len(ts),
        "initial_capital": pconf.initial_capital, "final_equity": float(final_equity),
        "total_return": float(final_equity / pconf.initial_capital - 1.0),
        "max_drawdown": float(max_dd),
        "n_trades_closed": len(closed),
        "n_censored_locked": sum(1 for c in closed if c.status == "CENSORED_LOCKED"),
        "n_positions_open_at_end": len(positions),
        "avg_trade_net_return": float(np.mean(closed_nets)) if closed_nets else None,
        "hit_rate": float(np.mean(np.array(closed_nets) > 0)) if closed_nets else None,
        "locked_events": locked_events, "risk_events": risk_evts[:500],
        "config": pconf.__dict__, "equity_curve": equity_curve,
        "closed_positions": [c.__dict__ for c in closed],
        "open_positions": [p.__dict__ for p in positions],
        "equity_curve_hash": None,
    }
    from ..util.hashing import payload_hash
    result["equity_curve_hash"] = payload_hash([(e["date"], round(e["equity"], 2)) for e in equity_curve])
    if write and engine is not None:
        _persist_portfolio(engine, result, pconf)
    return result


def _mark(panel: Panel, t: int, j: int) -> float:
    c = panel.close[t, j]
    if np.isfinite(c):
        return float(c)
    # carry forward last known close
    k = t
    while k >= 0 and not np.isfinite(panel.close[k, j]):
        k -= 1
    return float(panel.close[k, j]) if k >= 0 and np.isfinite(panel.close[k, j]) else 0.0


def _close_position(panel: Panel, p: SimPosition, t: int, raw_exit: float, costs: CostModel,
                    pconf: PortfolioConfig, reason: str) -> None:
    p.exit_date_idx = t
    p.exit_date = panel.dates[t]
    p.exit_price = raw_exit * (1 - costs.slippage_exit) * (1 - costs.exit_cost)
    p.net_return = p.exit_price / p.entry_price - 1.0
    p.status = "CLOSED"
    p.detail["exit_reason"] = reason


def _persist_portfolio(engine: sa.Engine, result: dict, pconf: PortfolioConfig) -> None:
    now = utc_now_iso()
    with engine.begin() as conn:
        conn.execute(paper_portfolios.insert().values(
            portfolio_id=result["portfolio_id"], name="Track C integrated simulation",
            mode="SIMULATION", initial_capital=pconf.initial_capital, cash=result["final_equity"],
            currency="IRR", rule_version=PORTFOLIO_RULE_VERSION, created_at_date=result["start"], created_at=now))
        for c in result["closed_positions"]:
            conn.execute(paper_positions.insert().values(
                portfolio_id=result["portfolio_id"], instrument_id=c["instrument_id"], symbol=c["symbol"],
                signal_date=c.get("signal_date"),
                entry_date=c["entry_date"], entry_price=c["entry_price"], quantity=c["quantity"],
                target_exit_date=None, exit_date=c["exit_date"], exit_price=c["exit_price"],
                status=c["status"], locked_days=c["locked_days"], net_return=c["net_return"],
                detail_json=safe_json(c.get("detail", {}))))
        for e in result["equity_curve"]:
            conn.execute(portfolio_risk_snapshots.insert().values(
                portfolio_id=result["portfolio_id"], market_date=e["date"], cash=e["cash"],
                invested=e["invested"], open_positions=e["open_positions"],
                locked_positions=0, exposure_pct=(e["invested"] / e["equity"] if e["equity"] else None),
                max_drawdown_pct=result["max_drawdown"], concentration_json=None, created_at=now))
        for le in result["locked_events"]:
            conn.execute(locked_positions.insert().values(
                portfolio_id=result["portfolio_id"], instrument_id=le["instrument_id"],
                lock_start_date=le["start"], locked_days=le.get("locked_days"), censored=False,
                detail_json=safe_json(le)))
        for ev in result["risk_events"]:
            conn.execute(risk_events.insert().values(
                portfolio_id=result["portfolio_id"], instrument_id=ev.get("instrument_id"),
                event_type=ev.get("type"), severity="WARN", detail_json=safe_json(ev), created_at=now))
