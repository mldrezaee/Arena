"""Source reconciliation between two providers covering the same field (spec 6.1).

Compares values, units and identity. Never averages conflicting market data:
a discrepancy beyond tolerance yields MISMATCH / UNIT_MISMATCH and the caller
decides according to the source hierarchy (primary wins, but the conflict is
recorded and can suspend a signal)."""
from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from ..db.schema import source_reconciliation, data_quality_events
from ..util.timeutil import utc_now_iso

# Relative tolerances by field (provisional; frozen by decision D02)
TOLERANCES = {
    "last_price": 0.005,
    "close_price": 0.005,
    "volume": 0.02,
    "value": 0.02,
    "order_book_best_bid": 0.005,
    "order_book_best_ask": 0.005,
    "real_net_value": 0.05,
}


def compare_rows(engine: sa.Engine, *, instrument_id: str, market_date: str | None, field: str,
                 provider_a: str, value_a: float | None, unit_a: str,
                 provider_b: str, value_b: float | None, unit_b: str) -> dict:
    tol = TOLERANCES.get(field, 0.01)
    outcome = "MATCH"
    abs_diff = rel_diff = None
    detail = ""
    if value_a is None and value_b is None:
        outcome = "ONE_SIDED"
        detail = "both missing"
    elif value_a is None or value_b is None:
        outcome = "ONE_SIDED"
        detail = f"missing on {'A' if value_a is None else 'B'}"
    else:
        abs_diff = abs(value_a - value_b)
        denom = max(abs(value_a), abs(value_b), 1e-9)
        rel_diff = abs_diff / denom
        if rel_diff <= tol:
            outcome = "MATCH"
        else:
            # detect the classic 10x rial/toman mismatch and flag for investigation (never auto-correct)
            ratio = max(abs(value_a), abs(value_b)) / max(min(abs(value_a), abs(value_b)), 1e-9)
            if 9.5 <= ratio <= 10.5 and unit_a != unit_b:
                outcome = "UNIT_MISMATCH"
                detail = f"10x ratio with different units ({unit_a} vs {unit_b}) - investigate, do not correct"
            elif 9.5 <= ratio <= 10.5:
                outcome = "UNIT_MISMATCH"
                detail = f"10x ratio ({ratio:.2f}) - possible rial/toman confusion; investigate"
            else:
                outcome = "MISMATCH"
                detail = f"rel_diff {rel_diff:.4f} > tolerance {tol}"
    with engine.begin() as conn:
        conn.execute(source_reconciliation.insert().values(
            instrument_id=instrument_id, field=field, market_date=market_date,
            provider_a=provider_a, provider_b=provider_b, value_a=value_a, value_b=value_b,
            unit_a=unit_a, unit_b=unit_b, abs_diff=abs_diff, rel_diff=rel_diff,
            tolerance_rel=tol, outcome=outcome, detail=detail, created_at=utc_now_iso()))
        if outcome in ("MISMATCH", "UNIT_MISMATCH"):
            conn.execute(data_quality_events.insert().values(
                provider_name=f"{provider_a}|{provider_b}", tool_name="reconcile", instrument_id=instrument_id,
                event_type="UNIT_ANOMALY" if outcome == "UNIT_MISMATCH" else "SOURCE_MISMATCH",
                severity="WARN", detail=f"{field} {market_date}: {detail}", created_at=utc_now_iso()))
    return {"outcome": outcome, "rel_diff": rel_diff, "tolerance": tol, "detail": detail}


def reconcile_quotes(engine: sa.Engine, instrument_id: str, provider_a: str = "synthetic-a",
                     provider_b: str = "synthetic-b", pairs: list[dict] | None = None) -> list[dict]:
    """Reconcile a list of {field, a, b} quote pairs between two providers for one instrument."""
    out = []
    for p in pairs or []:
        out.append(compare_rows(engine, instrument_id=instrument_id, market_date=p.get("market_date"),
                                field=p["field"], provider_a=provider_a, value_a=p.get("a"), unit_a=p.get("unit_a", "IRR"),
                                provider_b=provider_b, value_b=p.get("b"), unit_b=p.get("unit_b", "IRR")))
    return out
