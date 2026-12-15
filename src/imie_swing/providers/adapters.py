"""Source-specific adapters: MCP client -> raw capture -> schema normalization.

Rules enforced here (spec 4.4 / 5.2 / 5.4):
  * the raw provider payload is stored first and never modified;
  * every normalized fact carries full lineage and points to its raw_id;
  * missing values stay NULL - they are never replaced with zero;
  * original units are preserved; prices are in Rial (IRR), volumes in shares;
  * nothing here computes analytics: adapters only shape data.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from ..db import source_id as lookup_source_id
from ..db.schema import (
    codal_filings, instruments, investor_activity, market_quotes, normalized_market_data,
    orderbook_events, orderbook_snapshots, orderbook_states, price_history, trade_ticks,
)
from ..util.hashing import canonical_json, payload_hash
from ..util.timeutil import utc_now_iso
from .mcp_client import McpClient, ToolCallResult
from .rawstore import RawStore

# Provider market label -> normalized market code. Raw value is always preserved alongside.
MARKET_MAP = {
    "bourse": "TSE",
    "fara-bourse": "IFB",
    "fara": "IFB",
    "derivatives / options": "DERIVATIVES",
    "bonds / sukuk": "BONDS",
    "energy bourse": "IRENEX",
    "commodity (ime)": "IME",
}

SOURCE_BY_PROVIDER = {
    "iran-bourse-mcp": {"quote": "tsetmc_cdn", "price_history": "tsetmc_cdn", "real_legal_flow": "tsetmc_cdn",
                        "order_book": "tsetmc_cdn", "order_book_history": "tsetmc_cdn", "trades": "tsetmc_cdn",
                        "trade_summary": "tsetmc_cdn", "market_watch": "tsetmc_cdn", "search_symbol": "tsetmc_cdn",
                        "symbol_overview": "tsetmc_cdn", "codal_filings": "codal_search", "corporate_actions": "tsetmc_cdn"},
    "tsetmc-mcp": {"ts_get_quote": "tsetmc_cdn", "ts_price_history": "tsetmc_cdn", "ts_real_legal": "tsetmc_cdn",
                   "ts_order_book": "tsetmc_cdn", "ts_search_symbols": "tsetmc_cdn", "ts_market_movers": "tsetmc_cdn"},
    "synthetic_mcp": {"*": "demo_synthetic"},
}

SCHEMA_VERSION = "v1"


def _f(v: Any) -> float | None:
    """Numeric coercion that preserves None. Strings that are not numbers -> None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _parse_provider_date(value: Any) -> str | None:
    """Provider dates: 'YYYYMMDD' ints (tsetmc shape) or ISO 'YYYY-MM-DD' strings."""
    if value is None:
        return None
    s = str(value).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return None


@dataclass
class CallContext:
    provider: str
    provider_version: str | None
    source: str
    tool: str
    arguments: dict
    raw_id: int | None
    request_timestamp: str
    received_timestamp: str
    market_date: str | None = None
    instrument_id: str | None = None


class Adapter:
    """One provider session with raw capture and normalization into the DB."""

    def __init__(self, engine: sa.Engine, client: McpClient, provider_name: str,
                 provider_version: str | None = None, min_interval_s: float = 0.0, timeout_s: float = 20.0):
        self.engine = engine
        self.client = client
        self.provider = provider_name
        self.provider_version = provider_version or client.server_version
        self.raw = RawStore(engine)
        self.min_interval_s = min_interval_s
        self.timeout_s = timeout_s

    # ------------------------------------------------------------------ transport
    def _source_for(self, tool: str) -> str:
        m = SOURCE_BY_PROVIDER.get(self.provider, {})
        return m.get(tool) or m.get("*") or "tsetmc_cdn"

    def call(self, tool: str, arguments: dict | None = None, *, instrument_id: str | None = None,
             market_date: str | None = None) -> tuple[ToolCallResult, int]:
        """Call provider tool, persist raw record (success AND failure), return (result, raw_id)."""
        args = dict(arguments or {})
        res = self.client.call_tool(tool, args, timeout=self.timeout_s, min_interval_s=self.min_interval_s)
        raw_id = self.raw.record_call(
            provider_name=self.provider,
            provider_version=self.provider_version,
            tool_name=tool,
            arguments=args,
            source=self._source_for(tool),
            success=res.ok,
            request_timestamp=res.request_timestamp,
            received_timestamp=res.received_timestamp,
            latency_ms=res.latency_ms,
            payload=res.payload if res.ok else None,
            error_message=res.error,
            instrument_id=instrument_id,
            market_date=market_date,
            source_timestamp=None,
        )
        if not res.ok:
            self._dq_event("REQUEST_FAILED", "WARN", tool, instrument_id,
                           f"provider call failed: {res.error}")
        return res, raw_id

    def _dq_event(self, event_type: str, severity: str, tool: str, instrument_id: str | None, detail: str,
                  provider: str | None = None) -> None:
        from ..db.schema import data_quality_events
        with self.engine.begin() as conn:
            conn.execute(data_quality_events.insert().values(
                provider_name=provider or self.provider, tool_name=tool, instrument_id=instrument_id,
                event_type=event_type, severity=severity, detail=detail, created_at=utc_now_iso()))

    def _ctx(self, tool: str, res: ToolCallResult, raw_id: int, **kw) -> CallContext:
        return CallContext(self.provider, self.provider_version, self._source_for(tool), tool, res.arguments,
                           raw_id, res.request_timestamp, res.received_timestamp, **kw)

    def _fact(self, conn: sa.Connection, ctx: CallContext, instrument_id: str | None, market_date: str | None,
              field: str, raw_value: Any, normalized: Any, *, unit: str | None = None, text: bool = False) -> str:
        fact_id = payload_hash({"p": self.provider, "t": ctx.tool, "i": instrument_id, "d": market_date,
                                "f": field, "v": raw_value, "r": ctx.raw_id})[:32]
        sid = lookup_source_id(conn, ctx.source)
        conn.execute(normalized_market_data.insert().values(
            fact_id=fact_id, instrument_id=instrument_id, source_id=sid, provider_name=self.provider,
            provider_version=self.provider_version, tool_name=ctx.tool,
            request_timestamp=ctx.request_timestamp, source_timestamp=None,
            received_timestamp=ctx.received_timestamp, market_date=market_date, unit=unit,
            validation_status="NORMALIZED", verification_status="UNVERIFIED", confidence=None,
            raw_payload_hash=payload_hash(raw_value), schema_version=SCHEMA_VERSION,
            raw_id=ctx.raw_id, field=field, raw_value=None if raw_value is None else str(raw_value),
            normalized_value=None if (normalized is None or text) else float(normalized),
            normalized_text=str(normalized) if (text and normalized is not None) else None,
        ))
        return fact_id

    # ------------------------------------------------------------------ instruments
    def upsert_instrument(self, conn: sa.Connection, inst: dict, *, source_raw_id: int | None = None) -> str:
        instrument_id = str(inst.get("ins_code") or inst.get("instrument_id") or "").strip()
        if not instrument_id:
            raise ValueError("instrument lacks stable identifier (ins_code)")
        market_raw = inst.get("market")
        market = MARKET_MAP.get((market_raw or "").strip().lower(), (market_raw or "").upper() or None)
        now = utc_now_iso()
        existing = conn.execute(sa.select(instruments.c.instrument_id).where(
            instruments.c.instrument_id == instrument_id)).first()
        vals = {
            "symbol": inst.get("symbol"), "name": inst.get("name"), "name_en": inst.get("name_en"),
            "isin": inst.get("isin"), "market": market, "market_raw": market_raw, "board": inst.get("board"),
            "instrument_kind": inst.get("instrument_kind"), "sector": inst.get("sector") or inst.get("industry"),
            "sector_code": inst.get("sector_code"), "sub_sector": inst.get("sub_sector") or inst.get("sub_industry"),
            "trading_status": inst.get("trading_status") or "UNKNOWN",
            "status_detail": inst.get("status_detail"), "active": True,
            "last_seen_at": now, "raw_payload_hash": payload_hash(inst) if inst else None,
        }
        if existing:
            conn.execute(instruments.update().where(instruments.c.instrument_id == instrument_id).values(**vals))
        else:
            conn.execute(instruments.insert().values(instrument_id=instrument_id, first_seen_at=now, **vals))
        return instrument_id

    # ------------------------------------------------------------------ quote
    def ingest_quote(self, symbol: str, *, instrument_id: str | None = None) -> dict:
        """Call provider `quote`, store raw + market_quotes row. Returns summary dict."""
        res, raw_id = self.call("quote", {"symbol": symbol}, instrument_id=instrument_id)
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        inst = p.get("instrument") or {}
        market_date = _parse_provider_date(p.get("date"))
        instrument_id = str(inst.get("ins_code") or instrument_id or "")
        ctx = self._ctx("quote", res, raw_id, market_date=market_date, instrument_id=instrument_id)
        last = p.get("last") or {}
        close = p.get("close") or {}
        limits = p.get("price_limits") or {}
        fund = p.get("fundamentals") or {}
        status = p.get("status") or {}
        row = {
            "fact_id": payload_hash({"q": instrument_id, "d": market_date, "r": raw_id})[:32],
            "instrument_id": instrument_id, "source_id": None,  # filled inside transaction
            "provider_name": self.provider, "provider_version": self.provider_version, "tool_name": "quote",
            "request_timestamp": ctx.request_timestamp, "source_timestamp": f"{market_date}T{p.get('last_update') or ''}",
            "received_timestamp": ctx.received_timestamp, "market_date": market_date, "unit": "IRR",
            "validation_status": "NORMALIZED", "verification_status": "UNVERIFIED", "confidence": None,
            "raw_payload_hash": payload_hash(p), "schema_version": SCHEMA_VERSION,
            "raw_id": raw_id,
            "last_price": _f(last.get("price")), "close_price": _f(close.get("price")),
            "yesterday_close": _f(p.get("yesterday_close")), "open_price": _f(p.get("open")),
            "high_price": _f(p.get("high")), "low_price": _f(p.get("low")),
            "volume": _f(p.get("volume")), "value": _f(p.get("value")), "trades": _f(p.get("trades")),
            "vwap": _f(p.get("vwap")), "upper_limit": _f(limits.get("upper")), "lower_limit": _f(limits.get("lower")),
            "at_upper_limit": p.get("at_upper_limit"), "at_lower_limit": p.get("at_lower_limit"),
            "avg_volume": _f(p.get("avg_volume")), "shares_outstanding": _f(fund.get("shares_outstanding")),
            "market_cap": _f(fund.get("market_cap")), "status_code": status.get("code"),
            "status_title": status.get("title"), "units": "price=IRR, volume=shares, value=IRR",
        }
        with self.engine.begin() as conn:
            row["source_id"] = lookup_source_id(conn, ctx.source)
            self.upsert_instrument(conn, inst, source_raw_id=raw_id)
            conn.execute(market_quotes.insert().values(**row))
            for fld in ("last_price", "close_price", "volume", "value", "upper_limit", "lower_limit"):
                self._fact(conn, ctx, instrument_id, market_date, fld, row[fld], row[fld], unit="IRR" if "price" in fld or "limit" in fld else None)
            self._fact(conn, ctx, instrument_id, market_date, "quote_status_code", row["status_code"], row["status_code"], text=True)
        return {"ok": True, "raw_id": raw_id, "instrument_id": instrument_id, "market_date": market_date,
                "payload": p}

    # ------------------------------------------------------------------ price history
    def ingest_price_history(self, symbol: str, *, adjusted: bool = False, limit: int = 250,
                             from_date: str | None = None, to_date: str | None = None,
                             granularity: str = "daily") -> dict:
        args: dict[str, Any] = {"symbol": symbol, "adjusted": adjusted, "limit": limit, "granularity": granularity}
        if from_date:
            args["from_date"] = from_date
        if to_date:
            args["to_date"] = to_date
        res, raw_id = self.call("price_history", args)
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        inst = p.get("instrument") or {}
        instrument_id = str(inst.get("ins_code") or "")
        rows = p.get("rows") or []
        inserted = 0
        with self.engine.begin() as conn:
            self.upsert_instrument(conn, inst, source_raw_id=raw_id)
            sid = lookup_source_id(conn, self._source_for("price_history"))
            existing = {
                r[0]: r[1] for r in conn.execute(
                    sa.select(price_history.c.market_date, price_history.c.id).where(
                        price_history.c.instrument_id == instrument_id,
                        price_history.c.adjusted == bool(adjusted),
                        price_history.c.provider_name == self.provider)).all()
            }
            to_insert = []
            for r in rows:
                mdate = _parse_provider_date(r.get("date"))
                if not mdate:
                    continue
                vals = {
                    "fact_id": payload_hash({"ph": instrument_id, "d": mdate, "adj": adjusted, "r": raw_id})[:32],
                    "instrument_id": instrument_id, "source_id": sid,
                    "provider_name": self.provider, "provider_version": self.provider_version,
                    "tool_name": "price_history", "request_timestamp": res.request_timestamp,
                    "source_timestamp": mdate, "received_timestamp": res.received_timestamp,
                    "market_date": mdate, "unit": "IRR", "validation_status": "NORMALIZED",
                    "verification_status": "UNVERIFIED", "raw_payload_hash": payload_hash(r),
                    "schema_version": SCHEMA_VERSION, "raw_id": raw_id, "adjusted": bool(adjusted),
                    "open": _f(r.get("open")), "high": _f(r.get("high")), "low": _f(r.get("low")),
                    "close": _f(r.get("close")), "last": _f(r.get("last")), "volume": _f(r.get("volume")),
                    "value": _f(r.get("value")), "trades": _f(r.get("trades")),
                    "change_pct": _f(r.get("change_pct")),
                }
                if mdate in existing:
                    conn.execute(price_history.update().where(
                        price_history.c.id == existing[mdate]).values(**vals))
                else:
                    to_insert.append(vals)
                inserted += 1
            if to_insert:
                conn.execute(price_history.insert(), to_insert)
        return {"ok": True, "raw_id": raw_id, "instrument_id": instrument_id, "rows": inserted,
                "adjusted": adjusted, "payload": p}

    # ------------------------------------------------------------------ real/legal flow
    def ingest_real_legal(self, symbol: str, days: int = 10) -> dict:
        res, raw_id = self.call("real_legal_flow", {"symbol": symbol, "days": days})
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        inst = p.get("instrument") or {}
        instrument_id = str(inst.get("ins_code") or "")
        latest = p.get("latest_session") or {}
        history = p.get("history") or []
        n = 0
        with self.engine.begin() as conn:
            self.upsert_instrument(conn, inst, source_raw_id=raw_id)
            sid = lookup_source_id(conn, self._source_for("real_legal_flow"))
            existing = {
                r[0]: r[1] for r in conn.execute(sa.select(
                    investor_activity.c.market_date, investor_activity.c.id).where(
                    investor_activity.c.instrument_id == instrument_id,
                    investor_activity.c.provider_name == self.provider)).all()
            }
            bulk = []
            # history rows carry the per-day real/legal breakdown
            for r in history:
                mdate = _parse_provider_date(r.get("date"))
                if not mdate:
                    continue
                vals = self._investor_vals(
                    sid, res, raw_id, instrument_id, mdate,
                    real_buy_value=_f(r.get("real_buy_value")), real_sell_value=_f(r.get("real_sell_value")),
                    real_buy_count=_f(r.get("real_buy_count")), real_sell_count=_f(r.get("real_sell_count")),
                    real_buyer_power=_f(r.get("real_buyer_power")), total_trade_value=None, raw_row=r)
                if mdate in existing:
                    conn.execute(investor_activity.update().where(
                        investor_activity.c.id == existing[mdate]).values(**vals))
                else:
                    bulk.append(vals)
                n += 1
            if bulk:
                conn.execute(investor_activity.insert(), bulk)
            if not history and latest:
                mdate = _parse_provider_date(latest.get("date"))
                if mdate:
                    real = latest.get("real") or {}
                    legal = latest.get("legal") or {}
                    vals = self._investor_vals(
                        sid, res, raw_id, instrument_id, mdate,
                        real_buy_value=_f((real.get("buy") or {}).get("value")),
                        real_sell_value=_f((real.get("sell") or {}).get("value")),
                        real_buy_count=_f((real.get("buy") or {}).get("count")),
                        real_sell_count=_f((real.get("sell") or {}).get("count")),
                        real_buyer_power=_f(latest.get("real_buyer_power")),
                        total_trade_value=None, raw_row=latest)
                    if mdate in existing:
                        conn.execute(investor_activity.update().where(
                            investor_activity.c.id == existing[mdate]).values(**vals))
                    else:
                        conn.execute(investor_activity.insert().values(**vals))
                    n += 1
        return {"ok": True, "raw_id": raw_id, "instrument_id": instrument_id, "rows": n, "payload": p}

    def _investor_vals(self, sid, res, raw_id, instrument_id, mdate, *, real_buy_value,
                       real_sell_value, real_buy_count, real_sell_count,
                       real_buyer_power, total_trade_value, raw_row) -> dict:
        """Build one investor-activity row dict. NCF denominator: closing total value if provided,
        else sum of real sides when both are present, else NULL + MISSING (never zero-filled)."""
        denom_source = "MISSING"
        total_value = total_trade_value
        if total_value is not None and total_value > 0:
            denom_source = "closing_info_value"
        elif real_buy_value is not None and real_sell_value is not None and (real_buy_value + real_sell_value) > 0:
            total_value = real_buy_value + real_sell_value
            denom_source = "sum_sides_real_only"
        elif real_buy_value is not None and real_sell_value is not None and real_buy_value == 0 and real_sell_value == 0:
            # Explicitly reported zero activity: legitimately no NCF (NOT missing data, per spec 9.3)
            denom_source = "zero_activity"
        ncf = None
        if real_buy_value is not None and real_sell_value is not None and total_value and total_value > 0:
            ncf = (real_buy_value - real_sell_value) / total_value
        return {
            "fact_id": payload_hash({"rl": instrument_id, "d": mdate, "r": raw_id})[:32],
            "instrument_id": instrument_id, "source_id": sid,
            "provider_name": self.provider, "provider_version": self.provider_version,
            "tool_name": "real_legal_flow", "request_timestamp": res.request_timestamp,
            "source_timestamp": mdate, "received_timestamp": res.received_timestamp,
            "market_date": mdate, "unit": "value=IRR, volume=shares", "validation_status": "NORMALIZED",
            "verification_status": "UNVERIFIED", "raw_payload_hash": payload_hash(raw_row),
            "schema_version": SCHEMA_VERSION, "raw_id": raw_id,
            "real_buy_value": real_buy_value, "real_sell_value": real_sell_value,
            "real_buy_count": real_buy_count, "real_sell_count": real_sell_count,
            "real_buy_volume": None, "real_sell_volume": None, "legal_buy_value": None, "legal_sell_value": None,
            "legal_buy_volume": None, "legal_sell_volume": None, "legal_buy_count": None, "legal_sell_count": None,
            "total_trade_value": total_value, "ncf": ncf, "real_buyer_power": real_buyer_power,
            "denominator_source": denom_source,
        }

    # ------------------------------------------------------------------ order book
    def ingest_order_book(self, symbol: str) -> dict:
        res, raw_id = self.call("order_book", {"symbol": symbol})
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        inst = p.get("instrument") or {}
        instrument_id = str(inst.get("ins_code") or "")
        as_of = p.get("as_of") or {}
        mdate = _parse_provider_date(as_of.get("date"))
        queue = p.get("queue") or {}
        limits = p.get("price_limits") or {}
        levels = {"bids": p.get("bids") or [], "asks": p.get("asks") or []}
        for side in ("bids", "asks"):
            for lvl in levels[side]:
                # completeness of the 5-level structure is validated later (T05)
                pass
        with self.engine.begin() as conn:
            self.upsert_instrument(conn, inst, source_raw_id=raw_id)
            sid = lookup_source_id(conn, self._source_for("order_book"))
            conn.execute(orderbook_snapshots.insert().values(
                fact_id=payload_hash({"ob": instrument_id, "r": raw_id})[:32], instrument_id=instrument_id,
                source_id=sid, provider_name=self.provider, provider_version=self.provider_version,
                tool_name="order_book", request_timestamp=res.request_timestamp,
                source_timestamp=f"{mdate} {as_of.get('last_trade_time') or ''}".strip(),
                received_timestamp=res.received_timestamp, market_date=mdate,
                unit="price=IRR, volume=shares", validation_status="NORMALIZED",
                verification_status="UNVERIFIED", raw_payload_hash=payload_hash(p),
                schema_version=SCHEMA_VERSION, raw_id=raw_id,
                snapshot_time=as_of.get("last_trade_time"),
                best_bid=_f(p.get("best_bid")), best_ask=_f(p.get("best_ask")),
                spread=_f(p.get("spread")), spread_pct=_f(p.get("spread_pct")),
                total_bid_volume=_f(p.get("total_bid_volume")), total_ask_volume=_f(p.get("total_ask_volume")),
                imbalance=_f(p.get("imbalance")), queue_state=queue.get("state"),
                queue_volume=_f(queue.get("queue_volume")), queue_value=_f(queue.get("queue_value")),
                upper_limit=_f(limits.get("upper")), lower_limit=_f(limits.get("lower")),
                levels_json=canonical_json(levels),
            ))
        return {"ok": True, "raw_id": raw_id, "instrument_id": instrument_id, "market_date": mdate, "payload": p}

    def ingest_order_book_history(self, symbol: str, date: str | None = None) -> dict:
        """Store raw delta events + reconstructed states reported by the provider.

        We persist the provider's reconstruction output honestly labelled with the
        provider's reconstruction algorithm; an independent reconstruction check is
        performed in the validation layer (T07)."""
        args: dict[str, Any] = {"symbol": symbol}
        if date:
            args["date"] = date
        res, raw_id = self.call("order_book_history", args)
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        inst = p.get("instrument") or {}
        instrument_id = str(inst.get("ins_code") or "")
        mdate = _parse_provider_date(p.get("date"))
        samples = p.get("samples") or []
        episodes = p.get("queue_episodes") or p.get("episodes") or []
        n_states = 0
        with self.engine.begin() as conn:
            self.upsert_instrument(conn, inst, source_raw_id=raw_id)
            sid = lookup_source_id(conn, self._source_for("order_book_history"))
            for s in samples:
                conn.execute(orderbook_states.insert().values(
                    fact_id=payload_hash({"obs": instrument_id, "d": mdate, "t": s.get("time"), "r": raw_id})[:32],
                    instrument_id=instrument_id, source_id=sid, provider_name=self.provider,
                    provider_version=self.provider_version, tool_name="order_book_history",
                    request_timestamp=res.request_timestamp, source_timestamp=f"{mdate} {s.get('time') or ''}".strip(),
                    received_timestamp=res.received_timestamp, market_date=mdate,
                    unit="price=IRR, volume=shares", validation_status="NORMALIZED",
                    verification_status="UNVERIFIED", raw_payload_hash=payload_hash(s),
                    schema_version=SCHEMA_VERSION, raw_id=raw_id,
                    reconstruction_version=f"provider:{self.provider}:{self.provider_version}",
                    state_time=s.get("time"), n_events_applied=None,
                    best_bid=_f(s.get("best_bid")), best_ask=_f(s.get("best_ask")),
                    queue_state=s.get("queue"), queue_volume=_f(s.get("queue_volume")),
                    levels_json=canonical_json(s), reconstruction_ok=True, reconstruction_error=None,
                ))
                n_states += 1
        return {"ok": True, "raw_id": raw_id, "instrument_id": instrument_id, "market_date": mdate,
                "states": n_states, "episodes": len(episodes), "payload": p}

    # ------------------------------------------------------------------ ticks
    def ingest_trades(self, symbol: str, date: str | None = None, limit: int = 200000) -> dict:
        args: dict[str, Any] = {"symbol": symbol, "limit": limit}
        if date:
            args["date"] = date
        res, raw_id = self.call("trades", args)
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        inst = p.get("instrument") or {}
        instrument_id = str(inst.get("ins_code") or "")
        mdate = _parse_provider_date(p.get("date"))
        rows = p.get("trades") or p.get("rows") or []
        n = 0
        with self.engine.begin() as conn:
            self.upsert_instrument(conn, inst, source_raw_id=raw_id)
            sid = lookup_source_id(conn, self._source_for("trades"))
            for i, t in enumerate(rows):
                # provider tick keys vary: (time, price, volume, value) with optional cancellation flag
                conn.execute(trade_ticks.insert().values(
                    fact_id=payload_hash({"tk": instrument_id, "d": mdate, "i": i, "t": t, "r": raw_id})[:32],
                    instrument_id=instrument_id, source_id=sid, provider_name=self.provider,
                    provider_version=self.provider_version, tool_name="trades",
                    request_timestamp=res.request_timestamp,
                    source_timestamp=f"{mdate} {t.get('time') or ''}".strip(),
                    received_timestamp=res.received_timestamp, market_date=mdate,
                    unit="price=IRR, volume=shares", validation_status="NORMALIZED",
                    verification_status="UNVERIFIED", raw_payload_hash=payload_hash(t),
                    schema_version=SCHEMA_VERSION, raw_id=raw_id,
                    tick_time=str(t.get("time")) if t.get("time") is not None else None,
                    tick_index=i, price=_f(t.get("price")), volume=_f(t.get("volume")),
                    value=_f(t.get("value")), is_cancelled=(t.get("cancelled") if "cancelled" in t else t.get("is_cancelled")),
                ))
                n += 1
        return {"ok": True, "raw_id": raw_id, "instrument_id": instrument_id, "market_date": mdate,
                "ticks": n, "payload": p}

    # ------------------------------------------------------------------ market watch
    def ingest_market_watch(self, *, market: str | None = None, limit: int = 700,
                            min_value: float = 0.0, only_traded: bool = True) -> dict:
        args: dict[str, Any] = {"security_type": "سهام", "only_traded": only_traded, "sort_by": "value",
                                "descending": True, "limit": limit, "min_value": min_value, "detail": "full"}
        if market:
            args["market"] = market
        res, raw_id = self.call("market_watch", args)
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        rows = p.get("rows") or []
        now = utc_now_iso()
        with self.engine.begin() as conn:
            for r in rows:
                # market_watch rows use instrumentId (TSE gateway id); ins_code may be present in full detail
                ins_code = str(r.get("ins_code") or r.get("instrumentId") or "")
                if not ins_code:
                    continue
                inst = {
                    "symbol": r.get("symbol"), "name": r.get("name"), "ins_code": ins_code,
                    "market": r.get("market"), "board": r.get("board"), "industry": r.get("industry"),
                    "sub_industry": r.get("sub_industry"), "instrument_kind": "stock",
                    "trading_status": (r.get("status") or "UNKNOWN"),
                }
                self.upsert_instrument(conn, inst, source_raw_id=raw_id)
        return {"ok": True, "raw_id": raw_id, "rows": len(rows), "payload": p}

    # ------------------------------------------------------------------ codal
    def ingest_codal_filings(self, symbol: str | None = None, limit: int = 50) -> dict:
        args: dict[str, Any] = {"limit": limit}
        if symbol:
            args["symbol"] = symbol
        res, raw_id = self.call("codal_filings", args)
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        filings = p.get("filings") or []
        n = 0
        with self.engine.begin() as conn:
            sid = lookup_source_id(conn, "codal_search")
            for f in filings:
                tr = str(f.get("tracing_no") or "")
                if not tr:
                    continue
                ex = conn.execute(sa.select(codal_filings.c.id).where(
                    codal_filings.c.tracing_no == tr, codal_filings.c.provider_name == self.provider)).first()
                links = f.get("links") or {}
                vals = {
                    "fact_id": payload_hash({"codal": tr, "r": raw_id})[:32], "instrument_id": None,
                    "source_id": sid, "provider_name": self.provider, "provider_version": self.provider_version,
                    "tool_name": "codal_filings", "request_timestamp": res.request_timestamp,
                    "source_timestamp": f.get("published"), "received_timestamp": res.received_timestamp,
                    "market_date": None, "unit": None, "validation_status": "NORMALIZED",
                    "verification_status": "UNVERIFIED", "raw_payload_hash": payload_hash(f),
                    "schema_version": SCHEMA_VERSION, "raw_id": raw_id,
                    "tracing_no": tr, "symbol": f.get("symbol"), "company": f.get("company"),
                    "title": f.get("title"), "letter_code": f.get("letter_code"),
                    "published_jalali": f.get("published"), "sent_jalali": f.get("sent"),
                    "under_supervision": f.get("under_supervision"),
                    "url_page": links.get("page"), "url_pdf": links.get("pdf"),
                }
                if ex:
                    conn.execute(codal_filings.update().where(codal_filings.c.id == ex[0]).values(**vals))
                else:
                    conn.execute(codal_filings.insert().values(**vals))
                n += 1
        return {"ok": True, "raw_id": raw_id, "filings": n, "payload": p}

    # ------------------------------------------------------------------ historical queues (point-in-time)
    def ingest_market_snapshot(self, date: str, limit: int = 300) -> dict:
        """Store the raw end-of-day all-market table for a date. Normalization of rows happens in
        the historical builder (it reconstructs the point-in-time trading table)."""
        res, raw_id = self.call("market_snapshot", {"date": date, "limit": limit})
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        return {"ok": True, "raw_id": raw_id, "date": p.get("date"), "rows": len(p.get("rows") or []),
                "payload": p}

    def ingest_top_movers_queues(self, kind: str, date: str, limit: int = 100) -> dict:
        """Store raw confirmed queues (buy_queue / sell_queue) for the close of a past session."""
        res, raw_id = self.call("top_movers", {"kind": kind, "date": date, "limit": limit})
        if not res.ok:
            return {"ok": False, "error": res.error, "raw_id": raw_id}
        p = res.payload or {}
        rows = p.get("rows") or []
        n = 0
        with self.engine.begin() as conn:
            sid = lookup_source_id(conn, self._source_for("market_snapshot"))
            for r in rows:
                sym = r.get("symbol")
                # resolve instrument_id from instruments by symbol
                row = conn.execute(sa.select(instruments.c.instrument_id).where(
                    instruments.c.symbol == sym).limit(1)).first()
                instrument_id = row[0] if row else None
                conn.execute(orderbook_snapshots.insert().values(
                    fact_id=payload_hash({"q": kind, "d": date, "s": sym, "r": raw_id})[:32],
                    instrument_id=instrument_id, source_id=sid, provider_name=self.provider,
                    provider_version=self.provider_version, tool_name="top_movers",
                    request_timestamp=res.request_timestamp, source_timestamp=f"{date} {r.get('book_time') or ''}".strip(),
                    received_timestamp=res.received_timestamp, market_date=date,
                    unit="price=IRR, volume=shares", validation_status="NORMALIZED",
                    verification_status="UNVERIFIED", raw_payload_hash=payload_hash(r),
                    schema_version=SCHEMA_VERSION, raw_id=raw_id,
                    snapshot_time=r.get("book_time"),
                    best_bid=_f((r.get("price_limits") or {}).get("upper")) if kind == "buy_queue" else None,
                    best_ask=_f((r.get("price_limits") or {}).get("lower")) if kind == "sell_queue" else None,
                    spread=None, spread_pct=None, total_bid_volume=None, total_ask_volume=None,
                    imbalance=None, queue_state=kind, queue_volume=_f(r.get("queue_volume")),
                    queue_value=_f(r.get("queue_value")),
                    upper_limit=_f((r.get("price_limits") or {}).get("upper")),
                    lower_limit=_f((r.get("price_limits") or {}).get("lower")),
                    levels_json=canonical_json(r),
                ))
                n += 1
        return {"ok": True, "raw_id": raw_id, "queues": n, "payload": p}
