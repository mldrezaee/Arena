"""Immutable raw-response store (append-only, hash-chained) - spec 4.4 / 5.3.

Every provider call (success or failure) is written to `raw_market_data` with:
  - exact tool name, provider name/version and arguments
  - request / received timestamps, latency, success flag, error message
  - the complete raw payload JSON
  - SHA-256 of the payload and a chain hash over (prev_chain_hash, payload hash)

Rows are never updated or deleted. A correction is a new row.
"""
from __future__ import annotations

import threading
from typing import Any

import sqlalchemy as sa

from ..db import source_id as lookup_source_id
from ..db.schema import raw_market_data
from ..util.hashing import canonical_json, chain_hash, payload_hash
from ..util.timeutil import utc_now_iso

_WRITE_LOCK = threading.Lock()


class RawStore:
    def __init__(self, engine: sa.Engine):
        self.engine = engine

    def record_call(
        self,
        *,
        provider_name: str,
        provider_version: str | None,
        tool_name: str,
        arguments: dict,
        source: str,
        success: bool,
        request_timestamp: str,
        received_timestamp: str,
        latency_ms: int | None,
        payload: Any,
        error_message: str | None = None,
        instrument_id: str | None = None,
        market_date: str | None = None,
        source_timestamp: str | None = None,
        schema_version: str = "v1",
    ) -> int:
        """Append one raw call record; returns raw_id."""
        with _WRITE_LOCK, self.engine.begin() as conn:
            sid = lookup_source_id(conn, source)
            last = conn.execute(
                sa.select(raw_market_data.c.chain_hash).order_by(raw_market_data.c.id.desc()).limit(1)
            ).first()
            prev = last[0] if last else None
            phash = payload_hash(payload if payload is not None else {"__none__": True})
            body = {
                "provider_name": provider_name,
                "provider_version": provider_version,
                "tool_name": tool_name,
                "arguments": arguments,
                "request_timestamp": request_timestamp,
                "received_timestamp": received_timestamp,
                "payload_hash": phash,
                "success": success,
            }
            chash = chain_hash(prev, body)
            fact_id = payload_hash({"tool": tool_name, "args": arguments, "req": request_timestamp,
                                    "provider": provider_name})[:32]
            res = conn.execute(raw_market_data.insert().values(
                fact_id=fact_id,
                provider_name=provider_name,
                provider_version=provider_version,
                tool_name=tool_name,
                arguments_json=canonical_json(arguments),
                source_id=sid,
                instrument_id=instrument_id,
                market_date=market_date,
                request_timestamp=request_timestamp,
                received_timestamp=received_timestamp,
                source_timestamp=source_timestamp,
                latency_ms=latency_ms,
                success=bool(success),
                error_message=error_message,
                raw_payload_json=canonical_json(payload) if payload is not None else None,
                raw_payload_hash=phash,
                prev_chain_hash=prev,
                chain_hash=chash,
                schema_version=schema_version,
            ))
            return int(res.inserted_primary_key[0])

    # ------------------------------------------------------------------ audit
    def verify_chain(self) -> dict:
        """Recompute the chain over all rows; returns {'ok', 'checked', 'first_break_id'}."""
        import json as _json

        prev = None
        checked = 0
        with self.engine.connect() as conn:
            rows = conn.execute(
                sa.select(raw_market_data).order_by(raw_market_data.c.id.asc())
            ).mappings().all()
            for r in rows:
                body = {
                    "provider_name": r["provider_name"],
                    "provider_version": r["provider_version"],
                    "tool_name": r["tool_name"],
                    "arguments": _json.loads(r["arguments_json"]),
                    "request_timestamp": r["request_timestamp"],
                    "received_timestamp": r["received_timestamp"],
                    "payload_hash": r["raw_payload_hash"],
                    "success": bool(r["success"]),
                }
                expect = chain_hash(prev, body)
                if expect != r["chain_hash"] or (prev is not None and r["prev_chain_hash"] != prev):
                    return {"ok": False, "checked": checked, "first_break_id": int(r["id"])}
                prev = r["chain_hash"]
                checked += 1
        return {"ok": True, "checked": checked, "first_break_id": None}

    def count(self) -> int:
        with self.engine.connect() as conn:
            return int(conn.execute(sa.select(sa.func.count()).select_from(raw_market_data)).scalar() or 0)

    def get(self, raw_id: int) -> dict | None:
        with self.engine.connect() as conn:
            row = conn.execute(sa.select(raw_market_data).where(raw_market_data.c.id == raw_id)).mappings().first()
            return dict(row) if row else None
