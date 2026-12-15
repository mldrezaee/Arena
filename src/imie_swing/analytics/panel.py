"""Point-in-time market panel builder.

Loads normalized tables from the database into dense matrices indexed by
(instrument, date). Every accessor is strictly time-sliced: features for a decision
date t may only read columns <= t (enforced by all factor functions taking t).

No look-ahead: the panel itself contains the full history, but every downstream
function is written against `<= t` slices and this is covered by automated tests.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import sqlalchemy as sa

from ..db.schema import instruments, investor_activity, orderbook_snapshots, price_history


@dataclass
class Panel:
    dates: list[str]                       # ascending Gregorian dates
    date_index: dict[str, int]
    symbols: list[str]                     # instrument_ids
    symbol_index: dict[str, int]
    meta: dict[str, list] = field(default_factory=dict)   # static metadata per symbol
    # matrices: shape (n_dates, n_symbols), NaN where missing (NEVER zero-filled)
    close: np.ndarray = None
    open_: np.ndarray = None
    high: np.ndarray = None
    low: np.ndarray = None
    last: np.ndarray = None
    volume: np.ndarray = None
    value: np.ndarray = None
    trades: np.ndarray = None
    ncf: np.ndarray = None                 # NaN where not reported
    queue_state: np.ndarray = None         # object matrix: '' | 'buy_queue' | 'sell_queue'
    status: np.ndarray = None              # object matrix: 'TRADING' | 'SUSPENDED' | 'DELISTED' | 'NO_DATA'

    @property
    def n_dates(self) -> int:
        return len(self.dates)

    @property
    def n_symbols(self) -> int:
        return len(self.symbols)

    def traded(self, t: int) -> np.ndarray:
        """Boolean mask of symbols that actually traded on date index t (volume > 0)."""
        v = self.volume[t]
        return np.isfinite(v) & (v > 0)

    def has_data(self, t: int) -> np.ndarray:
        return np.isfinite(self.close[t])

    def market_of(self, j: int) -> str | None:
        return self.meta["market"][j]

    def industry_of(self, j: int) -> str | None:
        return self.meta["industry"][j]


def build_panel(engine: sa.Engine, provider_name: str | None = None) -> Panel:
    """Load the normalized price/flow/queue tables into dense matrices."""
    with engine.connect() as conn:
        inst_rows = conn.execute(sa.select(instruments)).mappings().all()
        ph_q = sa.select(price_history.c.instrument_id, price_history.c.market_date,
                         price_history.c.open, price_history.c.high, price_history.c.low,
                         price_history.c.close, price_history.c.last, price_history.c.volume,
                         price_history.c.value, price_history.c.trades).where(
            price_history.c.adjusted == False)  # noqa: E712
        if provider_name:
            ph_q = ph_q.where(price_history.c.provider_name == provider_name)
        ph = conn.execute(ph_q).mappings().all()
        rl_q = sa.select(investor_activity.c.instrument_id, investor_activity.c.market_date,
                         investor_activity.c.ncf)
        if provider_name:
            rl_q = rl_q.where(investor_activity.c.provider_name == provider_name)
        rl = conn.execute(rl_q).mappings().all()
        ob_q = sa.select(orderbook_snapshots.c.instrument_id, orderbook_snapshots.c.market_date,
                         orderbook_snapshots.c.queue_state).where(
            orderbook_snapshots.c.queue_state.isnot(None))
        ob = conn.execute(ob_q).mappings().all()

    dates = sorted({r["market_date"] for r in ph if r["market_date"]})
    date_index = {d: i for i, d in enumerate(dates)}
    symbols = sorted({r["instrument_id"] for r in ph})
    # include instruments with identity rows but no price data too? No: panel is price-driven.
    sym_index = {s: j for j, s in enumerate(symbols)}
    n_d, n_s = len(dates), len(symbols)
    nan = np.full((n_d, n_s), np.nan)

    p = Panel(dates=dates, date_index=date_index, symbols=symbols, symbol_index=sym_index,
              close=nan.copy(), open_=nan.copy(), high=nan.copy(), low=nan.copy(), last=nan.copy(),
              volume=nan.copy(), value=nan.copy(), trades=nan.copy(), ncf=nan.copy(),
              queue_state=np.full((n_d, n_s), "", dtype=object),
              status=np.full((n_d, n_s), "NO_DATA", dtype=object))

    for r in ph:
        i, j = date_index.get(r["market_date"]), sym_index.get(r["instrument_id"])
        if i is None or j is None:
            continue
        p.open_[i, j] = np.nan if r["open"] is None else r["open"]
        p.high[i, j] = np.nan if r["high"] is None else r["high"]
        p.low[i, j] = np.nan if r["low"] is None else r["low"]
        p.close[i, j] = np.nan if r["close"] is None else r["close"]
        p.last[i, j] = np.nan if r["last"] is None else r["last"]
        p.volume[i, j] = np.nan if r["volume"] is None else r["volume"]
        p.value[i, j] = np.nan if r["value"] is None else r["value"]
        p.trades[i, j] = np.nan if r["trades"] is None else r["trades"]
        if r["volume"] is None:
            p.status[i, j] = "NO_DATA"
        elif r["volume"] > 0:
            p.status[i, j] = "TRADING"
        else:
            p.status[i, j] = "NO_TRADE"      # suspended or no trade today (not necessarily delisted)

    for r in rl:
        i, j = date_index.get(r["market_date"]), sym_index.get(r["instrument_id"])
        if i is not None and j is not None and r["ncf"] is not None:
            p.ncf[i, j] = r["ncf"]

    for r in ob:
        i, j = date_index.get(r["market_date"]), sym_index.get(r["instrument_id"])
        if i is not None and j is not None and r["queue_state"]:
            p.queue_state[i, j] = r["queue_state"]

    meta_by_id = {r["instrument_id"]: r for r in inst_rows}
    p.meta = {
        "symbol": [meta_by_id.get(s, {}).get("symbol") for s in symbols],
        "name": [meta_by_id.get(s, {}).get("name") for s in symbols],
        "market": [meta_by_id.get(s, {}).get("market") for s in symbols],
        "industry": [meta_by_id.get(s, {}).get("sector") for s in symbols],
        "board": [meta_by_id.get(s, {}).get("board") for s in symbols],
    }
    return p
