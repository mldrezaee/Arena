"""Collection driver: bounded, rate-limited ingestion from a provider adapter.

`collect_demo_market` builds the full historical panel used by the synthetic
pipeline tests. For the live provider, the same adapter methods are used with
the provider's own (real) responses.
"""
from __future__ import annotations

import time
from typing import Callable, Iterable

from .adapters import Adapter


def symbols_from_market_watch(adapter: Adapter, limit: int = 700) -> list[str]:
    res = adapter.ingest_market_watch(limit=limit)
    if not res["ok"]:
        raise RuntimeError(f"market_watch failed: {res['error']}")
    rows = (res.get("payload") or {}).get("rows") or []
    out = []
    for r in rows:
        sym = r.get("symbol")
        if sym:
            out.append(sym)
    return out


def collect_symbol_history(adapter: Adapter, symbols: Iterable[str], *, history_limit: int = 5000,
                           real_legal_days: int = 0, with_ticks_last_day: bool = True,
                           progress: Callable[[int, int, str], None] | None = None) -> dict:
    """Full-history ingestion for a list of symbols.

    real_legal_days=0 asks the provider for all available history (provider clamps to its max).
    """
    symbols = list(symbols)
    stats = {"symbols": 0, "price_rows": 0, "investor_rows": 0, "ticks": 0, "failures": []}
    t0 = time.time()
    for i, sym in enumerate(symbols):
        r = adapter.ingest_price_history(sym, limit=history_limit)
        if not r["ok"]:
            stats["failures"].append({"symbol": sym, "stage": "price_history", "error": r["error"]})
        else:
            stats["price_rows"] += r.get("rows", 0)
        r2 = adapter.ingest_real_legal(sym, days=real_legal_days)
        if not r2["ok"]:
            stats["failures"].append({"symbol": sym, "stage": "real_legal_flow", "error": r2["error"]})
        else:
            stats["investor_rows"] += r2.get("rows", 0)
        if with_ticks_last_day:
            r3 = adapter.ingest_trades(sym)
            if r3["ok"]:
                stats["ticks"] += r3.get("ticks", 0)
        stats["symbols"] += 1
        if progress and (i + 1) % 25 == 0:
            progress(i + 1, len(symbols), f"{time.time() - t0:.1f}s")
    stats["elapsed_s"] = round(time.time() - t0, 1)
    return stats


def collect_queue_history(adapter: Adapter, dates: Iterable[str], *, progress=None) -> dict:
    """Ingest confirmed buy/sell queues at the close of each historical date (point-in-time)."""
    dates = list(dates)
    stats = {"dates": 0, "buy_queue_rows": 0, "sell_queue_rows": 0, "failures": []}
    t0 = time.time()
    for i, d in enumerate(dates):
        rb = adapter.ingest_top_movers_queues("buy_queue", d)
        rs = adapter.ingest_top_movers_queues("sell_queue", d)
        if rb["ok"]:
            stats["buy_queue_rows"] += rb.get("queues", 0)
        else:
            stats["failures"].append({"date": d, "kind": "buy_queue", "error": rb["error"]})
        if rs["ok"]:
            stats["sell_queue_rows"] += rs.get("queues", 0)
        else:
            stats["failures"].append({"date": d, "kind": "sell_queue", "error": rs["error"]})
        stats["dates"] += 1
        if progress and (i + 1) % 100 == 0:
            progress(i + 1, len(dates), f"{time.time() - t0:.1f}s")
    stats["elapsed_s"] = round(time.time() - t0, 1)
    return stats
