"""SYNTHETIC fixture provider (demo_synthetic) - clearly labelled, NOT market data.

Purpose: exercise the entire pipeline (raw capture -> normalization -> validation ->
universe -> gates -> factors -> backtest -> statistics -> screening -> dashboard)
in an environment where TSETMC/Codal are unreachable, and to verify that the
statistical machinery detects an embedded effect and rejects traps.

The payload shapes are identical to iran-bourse-mcp 0.6.0 outputs so the exact
production adapter code path is used.

Embedded structure (labels are stored ONLY in the fixture manifest, never in the
analytics tables, so the pipeline cannot see them):
  NOISE     100 symbols  no embedded predictability
  GENUINE    20 symbols  lagged NCF positively predicts next-5-day return
  MOMENTUM   20 symbols  lagged 5-day momentum positively predicts next-5-day return
  TRAP       15 symbols  big spikes on low relative volume, then mean-revert;
                         frequently end up locked at the upper limit (queue traps)
  ILLIQUID   15 symbols  tiny traded value (must be excluded by liquidity gate G03)
  DELIST      5 symbols  stop trading mid-history (survivorship-bias test)
  SUSPEND     5 symbols  suspended window mid-history (G01 test)
Deterministic for a given seed. All instruments carry symbol prefix 'SYN'.
"""
from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from ..util.timeutil import utc_now_iso
from .mcp_client import ToolCallResult

SESSIONS_START = date(2024, 1, 6)   # a Saturday
SESSIONS_END = date(2026, 12, 10)
HOLIDAYS = {  # a few fixed non-trading days (synthetic simplification, NOT a real calendar)
    date(2024, 3, 20), date(2024, 3, 21), date(2024, 4, 1), date(2024, 6, 17),
    date(2025, 3, 20), date(2025, 3, 21), date(2025, 4, 1), date(2025, 6, 6),
    date(2026, 3, 20), date(2026, 3, 21), date(2026, 4, 1), date(2026, 6, 26),
}

INDUSTRIES = ["فلزات اساسی", "بانک‌ها", "پتروشیمی", "خودرو", "دارویی", "غذایی", "سیمان", "سرمایه‌گذاری"]


def trading_days(start: date = SESSIONS_START, end: date = SESSIONS_END) -> list[date]:
    out = []
    d = start
    while d <= end:
        # Iranian trading week: Saturday(5) .. Wednesday(2) -> weekday() in {5,6,0,1,2}
        if d.weekday() in (5, 6, 0, 1, 2) and d not in HOLIDAYS:
            out.append(d)
        d += timedelta(days=1)
    return out


@dataclass
class SynthSymbol:
    idx: int
    ins_code: str
    symbol: str
    name: str
    group: str
    industry: str
    market: str          # 'bourse' or 'fara-bourse'
    board: str
    p0: float
    band: float
    beta: float
    mu: float
    rho_mom: float
    alpha_ncf: float
    adv_base: float      # base daily traded value (rial)
    base_volume: float
    delist_at: int | None = None
    suspend_range: tuple[int, int] | None = None
    # series filled by the generator
    dates: list[str] = field(default_factory=list)
    o: list[float] = field(default_factory=list)
    h: list[float] = field(default_factory=list)
    l: list[float] = field(default_factory=list)
    c: list[float] = field(default_factory=list)
    last: list[float] = field(default_factory=list)
    vol: list[float] = field(default_factory=list)
    val: list[float] = field(default_factory=list)
    trd: list[float] = field(default_factory=list)
    chg: list[float] = field(default_factory=list)
    ncf: list[float] = field(default_factory=list)
    queue: list[str | None] = field(default_factory=list)   # None | 'buy_queue' | 'sell_queue'
    status: list[str] = field(default_factory=list)


class SyntheticMarket:
    """Deterministic synthetic TSE/IFB-like market, provider-shaped payloads."""

    def __init__(self, seed: int = 42, n_symbols: int = 180, sessions: int | None = None):
        self.seed = seed
        self.rng = random.Random(seed)
        self.all_days = trading_days()
        if sessions:
            self.all_days = self.all_days[-sessions:]
        self.dates = [d.isoformat() for d in self.all_days]
        self.n_days = len(self.dates)
        self.market_factor = [self.rng.gauss(0.0004, 0.011) for _ in range(self.n_days)]
        self.symbols: dict[str, SynthSymbol] = {}
        self._build_symbols(n_symbols)
        for s in self.symbols.values():
            self._simulate(s)

    # ------------------------------------------------------------------ construction
    def _build_symbols(self, n: int) -> None:
        plan = [("NOISE", n - 80), ("GENUINE", 20), ("MOMENTUM", 20), ("TRAP", 15),
                ("ILLIQUID", 15), ("DELIST", 5), ("SUSPEND", 5)]
        idx = 0
        for group, count in plan:
            for _ in range(count):
                idx += 1
                ins = f"SYN{idx:05d}"
                sym = f"SYN{idx:03d}"
                is_fara = idx % 6 == 0
                band = 0.10 if idx % 17 == 0 else 0.05
                p0 = round(self.rng.choice([1200, 2500, 4800, 7300, 12500, 21000, 48000, 96000]) *
                           self.rng.uniform(0.85, 1.15), 0)
                adv = self.rng.uniform(4e10, 6e11)
                if group == "ILLIQUID":
                    adv = self.rng.uniform(3e8, 2.5e10)
                base_vol = max(1000.0, adv / max(p0, 1) * 0.5)
                s = SynthSymbol(
                    idx=idx, ins_code=ins, symbol=sym, name=f"شرکت نمونه {idx}",
                    group=group, industry=INDUSTRIES[idx % len(INDUSTRIES)],
                    market="fara-bourse" if is_fara else "bourse",
                    board="تابلو اصلی" if is_fara else "تابلو اول",
                    p0=float(p0), band=band, beta=max(0.3, self.rng.gauss(1.0, 0.25)),
                    mu=self.rng.gauss(0.0002, 0.0006),
                    rho_mom=0.10 if group == "MOMENTUM" else (0.12 if group == "TRAP" else 0.0),
                    alpha_ncf=0.0045 if group == "GENUINE" else 0.0,
                    adv_base=adv, base_volume=base_vol,
                    delist_at=int(self.n_days * 0.60) if group == "DELIST" else None,
                    suspend_range=(int(self.n_days * 0.45), int(self.n_days * 0.45) + 12) if group == "SUSPEND" else None,
                )
                self.symbols[s.ins_code] = s

    def _fresh5(self, c: list[float], i: int) -> float:
        if i < 5:
            return 0.0
        return c[i - 1] / c[i - 6] - 1.0

    def _simulate(self, s: SynthSymbol) -> None:
        rng = self.rng
        c = s.p0
        prev_close = s.p0
        lock_remaining = 0
        lock_side: str | None = None
        lock_price = s.p0
        ncf_prev = 0.0
        last_ncf = 0.0
        last_real_ratio = 0.5
        for i in range(self.n_days):
            mdate = self.dates[i]
            alive = (s.delist_at is None or i < s.delist_at)
            suspended = s.suspend_range is not None and s.suspend_range[0] <= i <= s.suspend_range[1]
            # ---- locked day: no trades, price pinned at limit
            if alive and not suspended and lock_remaining > 0:
                lock_remaining -= 1
                price = lock_price
                s.dates.append(mdate); s.o.append(price); s.h.append(price); s.l.append(price)
                s.c.append(price); s.last.append(price); s.vol.append(0.0); s.val.append(0.0)
                s.trd.append(0.0); s.chg.append((price / prev_close - 1.0) * 100 if prev_close else 0.0)
                s.queue.append(lock_side); s.status.append("TRADING")
                s.ncf.append(0.0)
                prev_close = price
                continue
            if not alive or suspended:
                # no trade day: close carries forward, volume zero
                s.dates.append(mdate); s.o.append(prev_close); s.h.append(prev_close); s.l.append(prev_close)
                s.c.append(prev_close); s.last.append(prev_close); s.vol.append(0.0); s.val.append(0.0)
                s.trd.append(0.0); s.chg.append(0.0); s.queue.append(None)
                s.status.append("DELISTED" if not alive else "SUSPENDED")
                s.ncf.append(0.0)
                continue

            # ---- NCF latent process (persistent for GENUINE)
            if s.group == "GENUINE":
                ncf = max(-0.9, min(0.9, 0.55 * ncf_prev + rng.gauss(0.0, 0.22) + 0.05))
            else:
                ncf = max(-0.9, min(0.9, rng.gauss(0.0, 0.16) + 0.02))
            z_ncf = ncf_prev / 0.16    # standardized lagged NCF signal used in the return eq.
            f5 = self._fresh5(s.c, i) if len(s.c) == i else 0.0

            # ---- expected return
            mu = s.mu + s.beta * self.market_factor[i] + s.rho_mom * f5 + s.alpha_ncf * z_ncf
            if s.group == "TRAP" and f5 > 0.12:
                mu -= 0.030          # spike then mean reversion (trap)
            r = rng.gauss(mu, 0.016)
            # price limits
            r = max(-s.band, min(s.band, r))
            new_close = max(1.0, round(prev_close * (1.0 + r), 0))
            # volume: correlated with |r| and for GENUINE with lagged NCF; TRAP spikes have low relative volume
            base_turnover = s.adv_base
            rel = abs(r) / 0.02
            if s.group == "TRAP":
                vol_mult = 0.5 + 0.3 * rel + rng.uniform(0.0, 0.4)
            elif s.group == "GENUINE":
                vol_mult = 0.8 + 0.5 * rel + 1.2 * max(0.0, z_ncf) + rng.uniform(0.0, 0.3)
            else:
                vol_mult = 0.8 + 0.6 * rel + rng.uniform(0.0, 0.4)
            value = max(1e6, base_turnover * max(0.05, vol_mult))
            vwap = (prev_close + new_close) / 2.0
            volume = round(value / max(vwap, 1.0), 0)
            trades = max(1, int(min(4000, 30 + volume / max(s.base_volume, 1) * 60 * rng.uniform(0.5, 1.5))))
            hi = round(max(prev_close, new_close) * (1 + abs(rng.gauss(0, 0.004))), 0)
            lo = round(min(prev_close, new_close) * (1 - abs(rng.gauss(0, 0.004))), 0)
            op = round(prev_close * (1 + rng.gauss(0, 0.004)), 0)
            hi = min(hi, round(prev_close * (1 + s.band), 0))
            lo = max(lo, round(prev_close * (1 - s.band), 0))

            upper = round(prev_close * (1 + s.band), 0)
            lower = round(prev_close * (1 - s.band), 0)
            at_upper = new_close >= upper
            at_lower = new_close <= lower
            q = None
            lock_prob = 0.65 if s.group == "TRAP" else 0.18
            if at_upper and rng.random() < lock_prob:
                q = "buy_queue"; lock_side = "buy_queue"; lock_price = upper
                lock_remaining = 1 + int(rng.expovariate(1 / 0.9))
            elif at_lower and rng.random() < 0.30:
                q = "sell_queue"; lock_side = "sell_queue"; lock_price = lower
                lock_remaining = 1 + int(rng.expovariate(1 / 0.7))
            s.dates.append(mdate); s.o.append(op); s.h.append(hi); s.l.append(lo)
            s.c.append(new_close); s.last.append(new_close); s.vol.append(float(volume))
            s.val.append(float(value)); s.trd.append(float(trades))
            s.chg.append((new_close / prev_close - 1.0) * 100 if prev_close else 0.0)
            s.queue.append(q); s.status.append("TRADING")
            # real/legal split consistent with NCF = (real_buy - real_sell)/V
            rb = value * (1.0 + ncf) / 2.0
            rs = value * (1.0 - ncf) / 2.0
            s.ncf.append((rb - rs) / value)
            last_ncf, last_real_ratio = ncf, rb / value
            prev_close = new_close
            ncf_prev = 0.6 * ncf_prev + 0.4 * ncf if s.group == "GENUINE" else ncf

    # ------------------------------------------------------------------ provider-shaped payloads
    def _brief(self, s: SynthSymbol) -> dict:
        return {"symbol": s.symbol, "name": s.name, "ins_code": s.ins_code, "market": s.market, "board": s.board}

    def _identity(self, s: SynthSymbol) -> dict:
        return {"symbol": s.symbol, "name": s.name, "name_en": f"Sample Co {s.idx}", "ins_code": s.ins_code,
                "isin": f"IRO1SYN{s.idx:05d}1", "instrument_id": s.ins_code, "market": s.market,
                "board": s.board, "sector": s.industry, "sector_code": f"SEC{s.industry[:3]}",
                "sub_sector": s.industry, "instrument_kind": "stock"}

    def _last_traded_idx(self, s: SynthSymbol) -> int:
        for i in range(len(s.c) - 1, -1, -1):
            if s.status[i] == "TRADING":
                return i
        return 0

    def quote(self, symbol: str) -> dict:
        s = self._by_symbol(symbol)
        i = len(s.c) - 1
        j = self._last_traded_idx(s)
        prev = s.c[i - 1] if i > 0 else s.p0
        upper = round(prev * (1 + s.band), 0)
        lower = round(prev * (1 - s.band), 0)
        last = s.last[i]
        close = s.c[i]
        return {
            "instrument": self._brief(s), "date": s.dates[i], "jdate": "—",
            "last_update": "12:29:58",
            "status": {"code": "1" if s.status[i] == "TRADING" else "3", "title": s.status[i],
                       "under_supervision": s.status[i] == "SUSPENDED"},
            "last": {"price": last, "change": round(last - prev, 2),
                     "change_pct": round((last / prev - 1) * 100, 2) if prev else None},
            "close": {"price": close, "change": round(close - prev, 2),
                      "change_pct": round((close / prev - 1) * 100, 2) if prev else None},
            "yesterday_close": prev, "open": s.o[i], "high": s.h[i], "low": s.l[i],
            "volume": s.vol[i], "value": s.val[i], "trades": s.trd[i], "vwap": round(s.val[i] / s.vol[i], 2) if s.vol[i] else None,
            "price_limits": {"upper": upper, "lower": lower},
            "at_upper_limit": bool(last >= upper), "at_lower_limit": bool(last <= lower),
            "ranges": {"week": {"low": min(s.l[max(0, i - 4):i + 1]), "high": max(s.h[max(0, i - 4):i + 1])},
                       "year": {"low": min(s.l), "high": max(s.h)}},
            "avg_volume": s.base_volume, "volume_vs_avg": round(s.vol[i] / s.base_volume, 2) if s.base_volume else None,
            "fundamentals": {"eps": round(s.p0 / 8, 0), "pe": 8.0, "sector_pe": 8.5, "psr": 1.2,
                             "shares_outstanding": round(s.adv_base / 10 * 1000 / s.p0, 0),
                             "market_cap": None, "note": "synthetic"},
            "units": "rial",
        }

    def price_history(self, symbol: str, adjusted: bool = False, limit: int = 5000) -> dict:
        s = self._by_symbol(symbol)
        rows = []
        n = len(s.c)
        # synthetic corporate action: for every 4th symbol, a 20% capital increase at 55% of history
        ca_idx = int(n * 0.55) if s.group == "NOISE" and s.idx % 4 == 0 else None
        factor_before = 1.0
        if ca_idx is not None:
            factor_before = 1.0 / 1.2   # pre-event prices scaled down to make series continuous
        for i in range(n):
            scale = factor_before if (ca_idx is not None and i < ca_idx and adjusted) else 1.0
            rows.append({
                "date": s.dates[i], "jdate": "—",
                "open": round(s.o[i] * scale, 2), "high": round(s.h[i] * scale, 2),
                "low": round(s.l[i] * scale, 2), "close": round(s.c[i] * scale, 2),
                "last": round(s.last[i] * scale, 2), "volume": int(s.vol[i]), "value": int(s.val[i]),
                "trades": int(s.trd[i]), "change_pct": round(s.chg[i], 2),
            })
        events = None
        if adjusted and ca_idx is not None:
            events = [{"date": s.dates[ca_idx], "factor": round(1 / 1.2, 6)}]
        rows = rows[-limit:]
        return {"instrument": self._brief(s), "adjusted": adjusted, "adjustment_events": events,
                "total_in_range": len(s.c), "returned": len(rows), "rows": rows, "units": "rial", "note": "SYNTHETIC"}

    def real_legal_flow(self, symbol: str, days: int = 10) -> dict:
        s = self._by_symbol(symbol)
        n = len(s.c)
        hist = []
        start = 0 if (days <= 0 or days >= n) else n - days
        for i in range(start, n):
            value = s.val[i]
            ncf = s.ncf[i]
            rb, rs = value * (1 + ncf) / 2, value * (1 - ncf) / 2
            hist.append({
                "date": s.dates[i], "jdate": "—",
                "real_net_volume": round((rb - rs) / max(s.c[i], 1), 0),
                "real_net_value": round(rb - rs, 0), "real_buy_value": round(rb, 0), "real_sell_value": round(rs, 0),
                "real_buy_count": int(20 + abs(ncf) * 30), "real_sell_count": int(20 + abs(ncf) * 25),
                "real_buyer_power": round(1.0 + 0.3 * ncf, 2), "legal_net_value": round(rs - rb, 0),
            })
        latest = hist[-1] if hist else {}
        return {"instrument": self._brief(s), "latest_session": {"date": s.dates[-1], **latest},
                "history": hist, "history_summary": {"days": len(hist)},
                "units": "value=rial, volume=shares", "note": "SYNTHETIC"}

    def order_book(self, symbol: str) -> dict:
        s = self._by_symbol(symbol)
        i = len(s.c) - 1
        prev = s.c[i - 1] if i > 0 else s.p0
        upper = round(prev * (1 + s.band), 0)
        lower = round(prev * (1 - s.band), 0)
        px = s.last[i]
        q = s.queue[i]
        bids, asks = [], []
        tick = max(1.0, round(px * 0.001, 0))
        if q == "buy_queue":
            bids = [{"level": lvl, "price": upper, "volume": int(s.base_volume * (1.5 if lvl == 1 else 0.8) / lvl), "orders": 50 * lvl} for lvl in range(1, 6)]
            asks = []
        elif q == "sell_queue":
            asks = [{"level": lvl, "price": lower, "volume": int(s.base_volume * (1.5 if lvl == 1 else 0.8) / lvl), "orders": 50 * lvl} for lvl in range(1, 6)]
            bids = []
        else:
            for lvl in range(1, 6):
                bids.append({"level": lvl, "price": px - tick * lvl, "volume": int(s.base_volume * (0.6 / lvl)), "orders": 12 * lvl})
                asks.append({"level": lvl, "price": px + tick * lvl, "volume": int(s.base_volume * (0.6 / lvl)), "orders": 12 * lvl})
        bv = sum(b["volume"] for b in bids)
        av = sum(a["volume"] for a in asks)
        best_bid = bids[0]["price"] if bids else None
        best_ask = asks[0]["price"] if asks else None
        total = bv + av
        return {"instrument": self._brief(s), "as_of": {"date": s.dates[i], "last_trade_time": "12:29:58"},
                "bids": bids, "asks": asks,
                "best_bid": best_bid, "best_ask": best_ask,
                "spread": (best_ask - best_bid) if (best_bid and best_ask) else None,
                "spread_pct": round((best_ask / best_bid - 1) * 100, 3) if (best_bid and best_ask) else None,
                "total_bid_volume": bv, "total_ask_volume": av,
                "total_bid_orders": sum(b["orders"] for b in bids), "total_ask_orders": sum(a["orders"] for a in asks),
                "imbalance": round((bv - av) / total, 4) if total else None,
                "queue": {"state": q, "queue_volume": (bids[0]["volume"] if q == "buy_queue" and bids else (asks[0]["volume"] if q == "sell_queue" and asks else 0)),
                          "queue_orders": (bids[0]["orders"] if q == "buy_queue" and bids else (asks[0]["orders"] if q == "sell_queue" and asks else 0)),
                          "queue_value": 0},
                "price_limits": {"upper": upper, "lower": lower},
                "units": "price in rial, volume in shares", "note": "SYNTHETIC"}

    def order_book_history(self, symbol: str, date: str | None = None) -> dict:
        s = self._by_symbol(symbol)
        idx = self._resolve_date_index(s, date)
        q = s.queue[idx]
        samples, episodes = [], []
        for k, t in enumerate(["08:30:00", "09:30:00", "10:30:00", "11:30:00", "12:25:00"]):
            samples.append({"time": t, "best_bid": s.c[idx] * 0.999, "best_ask": s.c[idx] * 1.001,
                            "bid_volume": int(s.base_volume * 0.4), "ask_volume": int(s.base_volume * 0.4),
                            "imbalance": 0.0, "queue": q if k >= 2 else None,
                            "queue_volume": int(s.base_volume) if (q and k >= 2) else 0})
        if q:
            episodes.append({"type": q, "start": "10:30:00", "end": "12:25:00",
                             "start_volume": int(s.base_volume), "end_volume": int(s.base_volume),
                             "peak_volume": int(s.base_volume * 1.2)})
        return {"instrument": self._brief(s), "date": s.dates[idx], "jdate": "—",
                "total_events": len(samples), "events_span": {"first": "08:30:00", "last": "12:25:00", "covers_full_session": True},
                "warning": None, "price_limits": {"upper": round(s.c[idx] * (1 + s.band)), "lower": round(s.c[idx] * (1 - s.band))},
                "window": {"from": "08:30:00", "to": "12:35:00"}, "snapshots_in_range": len(samples),
                "samples": samples, "queue_episodes": episodes,
                "max_bid_volume": int(s.base_volume * 0.5), "max_ask_volume": int(s.base_volume * 0.5),
                "note": "SYNTHETIC"}

    def trades(self, symbol: str, date: str | None = None, limit: int = 200000) -> dict:
        s = self._by_symbol(symbol)
        idx = self._resolve_date_index(s, date)
        vol, val, px = s.vol[idx], s.val[idx], (s.val[idx] / s.vol[idx] if s.vol[idx] else s.c[idx])
        n_ticks = 40
        if vol <= 0:
            ticks = []
        else:
            per = int(vol // n_ticks)
            remainder = int(vol) - per * n_ticks
            ticks = []
            for k in range(n_ticks):
                v = per + (remainder if k == n_ticks - 1 else 0)
                ticks.append({"n": k + 1, "time": f"{9 + (k * 5) // 60:02d}:{(k * 5) % 60:02d}:00",
                              "price": px, "volume": v, "value": v * px})
        return {"instrument": self._brief(s), "date": s.dates[idx], "jdate": "—", "matched": len(ticks),
                "returned": len(ticks), "truncated": False, "trades": ticks[:limit],
                "units": "price/value in rial, volume in shares", "note": "SYNTHETIC"}

    def market_watch(self, limit: int = 700) -> dict:
        rows = []
        for s in self.symbols.values():
            i = len(s.c) - 1
            rows.append({"symbol": s.symbol, "name": s.name, "ins_code": s.ins_code, "instrument_id": s.ins_code,
                         "last": s.last[i], "last_pct": round(s.chg[i], 2), "close": s.c[i], "close_pct": round(s.chg[i], 2),
                         "yesterday": s.c[i - 1] if i else s.p0, "open": s.o[i], "high": s.h[i], "low": s.l[i],
                         "volume": s.vol[i], "value": s.val[i], "trades": s.trd[i],
                         "market": s.market, "board": s.board, "industry": s.industry, "sub_industry": s.industry,
                         "status": s.status[i], "security_type": "سهام"})
        rows.sort(key=lambda r: -(r["value"] or 0))
        return {"total_instruments": len(rows), "source": "demo_synthetic", "matched": len(rows),
                "returned": min(limit, len(rows)), "sorted_by": "value", "rows": rows[:limit],
                "units": "rial", "note": "SYNTHETIC"}

    def market_snapshot(self, date: str | None = None, limit: int = 300) -> dict:
        """End-of-day all-market table for a past date (mirrors iran-bourse-mcp market_snapshot)."""
        if not date or date not in self.dates:
            return {"date": date, "jdate": "—", "count": 0, "rows": [], "note": "No data (holiday or non-trading date)."}
        i = self.dates.index(date)
        rows = []
        for s in self.symbols.values():
            if i >= len(s.c):
                continue
            if s.status[i] != "TRADING" or s.vol[i] <= 0:
                continue
            prev = s.c[i - 1] if i > 0 else s.p0
            rows.append({"symbol": s.symbol, "name": s.name, "close": s.c[i], "last": s.last[i],
                         "yesterday": prev, "change_pct": round((s.c[i] / prev - 1) * 100, 2) if prev else None,
                         "open": s.o[i], "high": s.h[i], "low": s.l[i], "volume": s.vol[i],
                         "value": s.val[i], "trades": s.trd[i], "instrument_id": s.ins_code})
        rows.sort(key=lambda r: -(r["value"] or 0))
        return {"date": date, "jdate": "—", "traded_instruments": len(rows), "count": min(limit, len(rows)),
                "rows": rows[:limit], "units": "rial", "note": "SYNTHETIC"}

    def top_movers(self, kind: str = "buy_queue", date: str | None = None, limit: int = 100) -> dict:
        """Confirmed queues at the close of a past session (mirrors top_movers(kind=..., date=...))."""
        if kind not in ("buy_queue", "sell_queue"):
            return {"kind": kind, "date": date, "count": 0, "rows": [], "note": "SYNTHETIC: only queues supported"}
        if not date or date not in self.dates:
            return {"kind": kind, "date": date, "count": 0, "confirmed": 0, "rows": [],
                    "note": "No data (holiday or non-trading date)."}
        i = self.dates.index(date)
        rows = []
        for s in self.symbols.values():
            if i >= len(s.queue) or s.queue[i] != kind:
                continue
            prev = s.c[i - 1] if i > 0 else s.p0
            band = s.band
            lim = round(prev * (1 + band)) if kind == "buy_queue" else round(prev * (1 - band))
            qv = int(s.base_volume * 1.5)
            rows.append({"symbol": s.symbol, "name": s.name, "industry": s.industry,
                         "last": s.last[i], "last_pct": round((s.last[i] / prev - 1) * 100, 2),
                         "close": s.c[i], "close_pct": round(s.chg[i], 2), "yesterday": prev,
                         "volume": s.vol[i], "value": s.val[i], "trades": s.trd[i],
                         "price_limits": {"upper": lim, "lower": round(prev * (1 - band))},
                         "queue_volume": qv, "queue_orders": 60, "queue_value": int(qv * lim),
                         "book_time": "12:29:58", "queue_since": "11:00:00", "held_last_30_minutes": True})
        rows.sort(key=lambda r: -(r["queue_value"] or 0))
        return {"kind": kind, "date": date, "jdate": "—", "count": min(limit, len(rows)),
                "confirmed": len(rows), "rows": rows[:limit], "candidates": {"traded_instruments": len(self.symbols)},
                "units": "price/value in rial, volume in shares", "note": "SYNTHETIC"}

    def codal_filings(self, symbol: str | None = None, limit: int = 50) -> dict:
        filings = []
        for s in self.symbols.values():
            if symbol and s.symbol != symbol:
                continue
            for k, title in enumerate(["صورت‌های مالی میان‌دوره‌ای", "افزایش سرمایه", "گزارش فعالیت ماهانه"]):
                filings.append({"tracing_no": f"{s.idx:04d}{k:02d}", "symbol": s.symbol, "company": s.name,
                                "title": title, "letter_code": "ن-10", "published": "1404/09/01 10:00",
                                "sent": "1404/09/01 09:50", "under_supervision": False, "is_estimate": False,
                                "links": {"page": "https://codal.ir/synthetic", "pdf": None, "excel": None, "attachments": None}})
        return {"total_matches": len(filings), "returned": min(limit, len(filings)), "filings": filings[:limit],
                "note": "SYNTHETIC"}

    # ------------------------------------------------------------------ lookup/helpers
    def _by_symbol(self, symbol: str) -> SynthSymbol:
        if symbol in self.symbols:
            return self.symbols[symbol]
        for s in self.symbols.values():
            if s.symbol == symbol or s.ins_code == symbol:
                return s
        raise KeyError(f"unknown synthetic symbol: {symbol}")

    def _resolve_date_index(self, s: SynthSymbol, date: str | None) -> int:
        if not date:
            return len(s.c) - 1
        if date in s.dates:
            return s.dates.index(date)
        return len(s.c) - 1

    # ------------------------------------------------------------------ manifest
    def manifest(self) -> dict:
        """Ground-truth group labels. Stored OUTSIDE the analytics tables (reports/var only)."""
        return {
            "note": "SYNTHETIC fixture ground truth - NOT market data; labels are never stored in analytics tables",
            "seed": self.seed, "n_symbols": len(self.symbols), "n_sessions": self.n_days,
            "start": self.dates[0], "end": self.dates[-1],
            "groups": {g: [s.symbol for s in self.symbols.values() if s.group == g]
                       for g in sorted({s.group for s in self.symbols.values()})},
            "embedded_signals": {
                "GENUINE": "lagged NCF (ownership transfer) positively predicts next 5-day return (alpha_ncf=0.45%/day per sigma)",
                "MOMENTUM": "lagged 5-day momentum positively predicts next 5-day return (rho=0.10/day)",
                "TRAP": "spikes mean-revert; high probability of locked buy queue after limit-up (non-executable entry)",
                "ILLIQUID": "daily traded value below G03 threshold (must be excluded by liquidity gate)",
                "DELIST": "trading stops at 60% of history (survivorship-bias test)",
                "SUSPEND": "12-session suspension window (G01 test)",
            },
        }


class FixtureClient:
    """Drop-in replacement for McpClient backed by SyntheticMarket (same ToolCallResult)."""

    def __init__(self, market: SyntheticMarket | None = None, seed: int = 42, n_symbols: int = 180):
        self.market = market or SyntheticMarket(seed=seed, n_symbols=n_symbols)
        self.server_name = "synthetic-mcp"
        self.server_version = "fixture-1.0"
        self.started = True

    def list_tools(self) -> list[dict]:
        return [
            {"name": "quote", "description": "SYNTHETIC quote", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}, "required": ["symbol"]},
            {"name": "price_history", "description": "SYNTHETIC price history", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}, "required": ["symbol"]},
            {"name": "real_legal_flow", "description": "SYNTHETIC real/legal", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}, "days": {"type": "integer"}}, "required": ["symbol"]}, "required": ["symbol"]},
            {"name": "order_book", "description": "SYNTHETIC order book", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}, "required": ["symbol"]},
            {"name": "order_book_history", "description": "SYNTHETIC order book history", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}, "date": {"type": "string"}}, "required": ["symbol"]}, "required": ["symbol"]},
            {"name": "trades", "description": "SYNTHETIC ticks", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}, "date": {"type": "string"}}, "required": ["symbol"]}, "required": ["symbol"]},
            {"name": "market_watch", "description": "SYNTHETIC market watch", "input_schema": {"type": "object", "properties": {}}, "required": []},
            {"name": "market_snapshot", "description": "SYNTHETIC EOD all-market snapshot", "input_schema": {"type": "object", "properties": {"date": {"type": "string"}}, "required": ["date"]}, "required": ["date"]},
            {"name": "top_movers", "description": "SYNTHETIC confirmed queues for a past date", "input_schema": {"type": "object", "properties": {"kind": {"type": "string"}, "date": {"type": "string"}}}, "required": []},
            {"name": "codal_filings", "description": "SYNTHETIC codal", "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}}, "required": []},
        ]

    def call_tool(self, tool: str, arguments: dict | None = None, timeout: float | None = None,
                  min_interval_s: float = 0.0) -> ToolCallResult:
        args = dict(arguments or {})
        req = utc_now_iso()
        try:
            if tool == "quote":
                payload = self.market.quote(args["symbol"])
            elif tool == "price_history":
                payload = self.market.price_history(args["symbol"], adjusted=bool(args.get("adjusted", False)),
                                                    limit=int(args.get("limit", 5000)))
            elif tool == "real_legal_flow":
                payload = self.market.real_legal_flow(args["symbol"], days=int(args.get("days", 10)))
            elif tool == "order_book":
                payload = self.market.order_book(args["symbol"])
            elif tool == "order_book_history":
                payload = self.market.order_book_history(args["symbol"], date=args.get("date"))
            elif tool == "trades":
                payload = self.market.trades(args["symbol"], date=args.get("date"))
            elif tool == "market_watch":
                payload = self.market.market_watch(limit=int(args.get("limit", 700)))
            elif tool == "market_snapshot":
                payload = self.market.market_snapshot(date=args.get("date"), limit=int(args.get("limit", 300)))
            elif tool == "top_movers":
                payload = self.market.top_movers(kind=args.get("kind", "buy_queue"), date=args.get("date"),
                                                 limit=int(args.get("limit", 100)))
            elif tool == "codal_filings":
                payload = self.market.codal_filings(symbol=args.get("symbol"))
            else:
                raise KeyError(f"synthetic provider has no tool {tool}")
            rec = utc_now_iso()
            return ToolCallResult(True, tool, args, payload, json.dumps(payload, ensure_ascii=False), None,
                                  req, rec, 1, self.server_name, self.server_version)
        except Exception as exc:  # noqa: BLE001
            rec = utc_now_iso()
            return ToolCallResult(False, tool, args, None, None, f"{type(exc).__name__}: {exc}",
                                  req, rec, 1, self.server_name, self.server_version)

    def close(self) -> None:
        return None
