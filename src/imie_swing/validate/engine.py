"""Data validation engine: automated tests T01-T10 (spec Part 6).

Each test returns a structured result: PASS | FAIL | NOT_TESTABLE | NOT_APPLICABLE
with evidence. Results are persisted to `validation_tests` and `data_quality_events`.

The engine never "fixes" data. It measures and reports.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa

from ..db.schema import (
    codal_filings, data_quality_events, instruments, investor_activity, market_quotes,
    orderbook_snapshots, price_history, raw_market_data, trade_ticks, validation_tests,
)
from ..util.hashing import payload_hash
from ..util.timeutil import utc_now_iso

RULE_VERSION = "validation-v0.1.0"


@dataclass
class TestResult:
    test_code: str
    status: str                       # PASS | FAIL | NOT_TESTABLE | NOT_APPLICABLE
    summary: str
    n_checked: int = 0
    n_failed: int = 0
    evidence: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"test_code": self.test_code, "status": self.status, "summary": self.summary,
                "n_checked": self.n_checked, "n_failed": self.n_failed, "evidence": self.evidence}


def _dq(conn: sa.Connection, event_type: str, severity: str, detail: str, *, provider: str | None = None,
        tool: str | None = None, instrument_id: str | None = None) -> None:
    conn.execute(data_quality_events.insert().values(
        provider_name=provider, tool_name=tool, instrument_id=instrument_id,
        event_type=event_type, severity=severity, detail=detail[:2000], created_at=utc_now_iso()))


# --------------------------------------------------------------------------- T01
def t01_instrument_identity(conn: sa.Connection) -> TestResult:
    """Stable ID + correct market classification; no duplicate symbols pointing to different ins_codes."""
    rows = conn.execute(sa.select(instruments)).mappings().all()
    if not rows:
        return TestResult("T01", "NOT_TESTABLE", "no instruments ingested")
    bad = []
    by_symbol: dict[str, set] = {}
    for r in rows:
        if not r["instrument_id"] or not r["symbol"]:
            bad.append({"instrument_id": r["instrument_id"], "reason": "missing id or symbol"})
            continue
        if not r["market"] or r["market"] not in ("TSE", "IFB", "DERIVATIVES", "BONDS", "IRENEX", "IME"):
            bad.append({"instrument_id": r["instrument_id"], "reason": f"unmapped market {r['market_raw']!r}"})
        if r["market_raw"] and r["market"] == "TSE" and r["market_raw"].strip().lower() not in ("bourse", "tse"):
            bad.append({"instrument_id": r["instrument_id"], "reason": f"market mismatch {r['market_raw']!r}"})
        by_symbol.setdefault(r["symbol"], set()).add(r["instrument_id"])
    dupes = {s: sorted(v) for s, v in by_symbol.items() if len(v) > 1}
    if dupes:
        bad.append({"reason": "duplicate symbol maps to multiple instruments", "symbols": list(dupes)[:20]})
    for b in bad[:50]:
        _dq(conn, "INVALID_VALUE", "ERROR", f"T01: {b}", instrument_id=str(b.get("instrument_id")))
    status = "PASS" if not bad else "FAIL"
    return TestResult("T01", status, f"{len(rows)} instruments checked, {len(bad)} problems",
                      len(rows), len(bad), {"problems": bad[:50], "duplicate_symbols": dupes})


# --------------------------------------------------------------------------- T02
def t02_quote_consistency(conn: sa.Connection) -> TestResult:
    """Quote internal consistency + presence of required fields. Cross-source reconciliation is
    handled by reconciliation.py (needs a second provider)."""
    rows = conn.execute(sa.select(market_quotes)).mappings().all()
    if not rows:
        return TestResult("T02", "NOT_TESTABLE", "no quotes ingested")
    failed = []
    for r in rows:
        problems = []
        if r["last_price"] is None or r["close_price"] is None:
            problems.append("missing last/close price")
        if r["last_price"] and r["last_price"] <= 0:
            problems.append("non-positive last price")
        if r["high_price"] and r["low_price"] and r["high_price"] < r["low_price"]:
            problems.append("high < low")
        if r["upper_limit"] and r["lower_limit"] and r["upper_limit"] < r["lower_limit"]:
            problems.append("upper limit < lower limit")
        if r["last_price"] and r["upper_limit"] and r["last_price"] > r["upper_limit"] * 1.0001:
            problems.append("last above upper limit")
        if r["at_upper_limit"] and r["last_price"] and r["upper_limit"] and abs(r["last_price"] - r["upper_limit"]) > 1:
            problems.append("at_upper_limit=True but last != upper limit")
        if r["volume"] is not None and r["value"] is not None and r["volume"] > 0 and r["value"] > 0:
            vwap = r["value"] / r["volume"]
            if r["low_price"] and r["high_price"] and not (r["low_price"] * 0.9999 <= vwap <= r["high_price"] * 1.0001):
                problems.append(f"vwap {vwap:.1f} outside [low,high]")
        if problems:
            failed.append({"instrument_id": r["instrument_id"], "market_date": r["market_date"], "problems": problems})
    for f in failed[:50]:
        _dq(conn, "INVALID_VALUE", "WARN", f"T02: {f}", tool="quote", instrument_id=f["instrument_id"])
    return TestResult("T02", "PASS" if not failed else "FAIL",
                      f"{len(rows)} quotes checked, {len(failed)} with issues",
                      len(rows), len(failed), {"failures": failed[:50],
                                               "reconciliation": "NOT_RUN - requires independent provider (see source_reconciliation)"})


# --------------------------------------------------------------------------- T03
def t03_price_history_sequence(conn: sa.Connection) -> TestResult:
    """Coverage, strictly ascending unique dates per instrument, no gaps flagged, sane OHLC."""
    rows = conn.execute(
        sa.select(price_history).where(price_history.c.adjusted == False)  # noqa: E712
        .order_by(price_history.c.instrument_id, price_history.c.market_date)
    ).mappings().all()
    if not rows:
        return TestResult("T03", "NOT_TESTABLE", "no price history ingested")
    per_inst: dict[str, list] = {}
    for r in rows:
        per_inst.setdefault(r["instrument_id"], []).append(r)
    failed = []
    for inst, series in per_inst.items():
        dates = [r["market_date"] for r in series]
        if dates != sorted(dates):
            failed.append({"instrument_id": inst, "problem": "dates not ascending"})
        if len(set(dates)) != len(dates):
            failed.append({"instrument_id": inst, "problem": "duplicate dates"})
        for r in series:
            if r["high"] is not None and r["low"] is not None and r["high"] < r["low"]:
                failed.append({"instrument_id": inst, "market_date": r["market_date"], "problem": "high < low"})
                break
    coverage = {inst: len(s) for inst, s in list(per_inst.items())[:10]}
    for f in failed[:50]:
        _dq(conn, "INVALID_VALUE", "WARN", f"T03: {f}", tool="price_history", instrument_id=f.get("instrument_id"))
    return TestResult("T03", "PASS" if not failed else "FAIL",
                      f"{len(per_inst)} instruments, {len(rows)} rows, {len(failed)} problems",
                      len(per_inst), len(failed), {"failures": failed[:50], "coverage_sample": coverage})


# --------------------------------------------------------------------------- T04
def t04_real_legal_consistency(conn: sa.Connection) -> TestResult:
    """Real/legal activity internally consistent with transaction values and NCF denominator."""
    rows = conn.execute(sa.select(investor_activity)).mappings().all()
    if not rows:
        return TestResult("T04", "NOT_TESTABLE", "no investor activity ingested")
    failed = []
    for r in rows:
        problems = []
        rb, rs = r["real_buy_value"], r["real_sell_value"]
        if rb is None or rs is None:
            problems.append("missing real buy/sell value")
        elif rb < 0 or rs < 0:
            problems.append("negative value")
        if r["denominator_source"] == "MISSING":
            problems.append("NCF denominator missing")
        if r["denominator_source"] == "zero_activity" and r["ncf"] is not None:
            problems.append("ncf defined on zero-activity day")
        if r["ncf"] is not None and (r["ncf"] < -1.5 or r["ncf"] > 1.5):
            problems.append(f"NCF out of plausible range: {r['ncf']}")
        if rb is not None and rs is not None and r["total_trade_value"]:
            recomputed = (rb - rs) / r["total_trade_value"]
            if r["ncf"] is None or abs(recomputed - r["ncf"]) > 1e-6:
                problems.append("ncf does not match formula")
        if problems:
            failed.append({"instrument_id": r["instrument_id"], "market_date": r["market_date"], "problems": problems})
    for f in failed[:50]:
        _dq(conn, "INVALID_VALUE", "WARN", f"T04: {f}", tool="real_legal_flow", instrument_id=f["instrument_id"])
    return TestResult("T04", "PASS" if not failed else "FAIL",
                      f"{len(rows)} investor rows checked, {len(failed)} inconsistent",
                      len(rows), len(failed), {"failures": failed[:50]})


# --------------------------------------------------------------------------- T05
def t05_order_book_structure(conn: sa.Connection) -> TestResult:
    """Five-level bid/ask structure: levels numbered 1..5, prices strictly ordered, volume>=0."""
    rows = conn.execute(sa.select(orderbook_snapshots).where(
        orderbook_snapshots.c.levels_json.isnot(None))).mappings().all()
    if not rows:
        return TestResult("T05", "NOT_TESTABLE", "no order book snapshots ingested")
    failed = []
    checked = 0
    for r in rows:
        try:
            levels = json.loads(r["levels_json"])
        except Exception:  # noqa: BLE001
            failed.append({"instrument_id": r["instrument_id"], "problem": "levels_json unparsable"})
            continue
        bids = levels.get("bids", [])
        asks = levels.get("asks", [])
        if not bids and not asks:
            # empty book is legitimate outside session or for a fully locked queue; not a failure
            continue
        checked += 1
        problems = []
        for side, seq, must_desc in (("bid", bids, True), ("ask", asks, False)):
            lvls = [b.get("level") for b in seq]
            if lvls and (max(lvls) > 5 or min(lvls) < 1):
                problems.append(f"{side} levels outside 1..5: {lvls}")
            prices = [b.get("price") for b in seq]
            if any(p is None for p in prices):
                problems.append(f"{side} missing price")
                continue
            ordered = prices == sorted(prices, reverse=must_desc)
            if not ordered:
                problems.append(f"{side} prices not ordered: {prices}")
            if any((b.get("volume") or 0) < 0 for b in seq):
                problems.append(f"{side} negative volume")
            if side == "bid":
                for b in seq:
                    if (b.get("volume") or 0) > 0 and b.get("price") is None:
                        problems.append("bid with volume but no price")
        if r["best_bid"] and r["best_ask"] and r["best_bid"] > r["best_ask"]:
            problems.append("best_bid > best_ask (crossed, allowed only if stale/one-sided)")
        if problems:
            failed.append({"instrument_id": r["instrument_id"], "market_date": r["market_date"], "problems": problems})
    for f in failed[:50]:
        _dq(conn, "INVALID_VALUE", "WARN", f"T05: {f}", tool="order_book", instrument_id=f["instrument_id"])
    return TestResult("T05", "PASS" if not failed else "FAIL",
                      f"{checked} non-empty books checked, {len(failed)} structural problems",
                      checked, len(failed), {"failures": failed[:50]})


# --------------------------------------------------------------------------- T06
def t06_tick_reconciliation(conn: sa.Connection) -> TestResult:
    """Tick transactions must aggregate to the official daily volume/value.

    Critical for the Live Execution Quality Pilot: if ticks do not reconcile, the
    execution-quality pilot stays BLOCKED."""
    tick_rows = conn.execute(sa.select(trade_ticks)).mappings().all()
    if not tick_rows:
        return TestResult("T06", "NOT_TESTABLE", "no tick transactions ingested")
    agg: dict[tuple, dict] = {}
    for t in tick_rows:
        key = (t["instrument_id"], t["market_date"])
        a = agg.setdefault(key, {"volume": 0.0, "value": 0.0, "n": 0})
        a["volume"] += (t["volume"] or 0)
        a["value"] += (t["value"] or 0)
        a["n"] += 1
    failed = []
    checked = 0
    for (inst, mdate), a in agg.items():
        off_rows = conn.execute(sa.select(price_history).where(
            price_history.c.instrument_id == inst, price_history.c.market_date == mdate,
            price_history.c.adjusted == False)).mappings().all()  # noqa: E712
        q = conn.execute(sa.select(market_quotes).where(
            market_quotes.c.instrument_id == inst, market_quotes.c.market_date == mdate)).mappings().first()
        official_vol = None
        official_val = None
        if off_rows:
            official_vol = off_rows[0]["volume"]
            official_val = off_rows[0]["value"]
        elif q:
            official_vol = q["volume"]
            official_val = q["value"]
        if official_vol is None:
            failed.append({"instrument_id": inst, "market_date": mdate, "problem": "no official totals to reconcile against"})
            continue
        if official_vol == 0 and a["volume"] == 0:
            continue
        checked += 1
        rel_v = abs(a["volume"] - official_vol) / official_vol if official_vol else (1.0 if a["volume"] else 0.0)
        rel_val = abs(a["value"] - official_val) / official_val if official_val else 0.0
        if rel_v > 0.005 or rel_val > 0.005:
            failed.append({"instrument_id": inst, "market_date": mdate, "tick_volume": a["volume"],
                           "official_volume": official_vol, "rel_vol_diff": round(rel_v, 6),
                           "tick_value": a["value"], "official_value": official_val,
                           "rel_val_diff": round(rel_val, 6), "n_ticks": a["n"]})
    for f in failed[:50]:
        _dq(conn, "TICK_RECONCILIATION", "ERROR", f"T06: {f}", tool="trades", instrument_id=f.get("instrument_id"))
    return TestResult("T06", "PASS" if not failed else "FAIL",
                      f"{checked} instrument-days reconciled, {len(failed)} mismatched",
                      checked, len(failed), {"failures": failed[:50],
                                             "tolerance_rel": 0.005,
                                             "note": "blocking test for Live Execution Quality Pilot"})


# --------------------------------------------------------------------------- T07
def t07_orderbook_reconstruction(conn: sa.Connection) -> TestResult:
    """Reconstruct 5-level book states from delta events independently and compare with the
    provider-reported reconstructed states.

    Delta feed semantics (per provider docs): rows sharing refID are one event group; each row
    updates one level (number 1..5) on its side; unchanged levels carry forward.
    """
    rows = conn.execute(sa.select(orderbook_snapshots).where(
        orderbook_snapshots.c.levels_json.isnot(None))).mappings().all()
    if not rows:
        return TestResult("T07", "NOT_TESTABLE", "no order-book event data ingested")
    # Build state from ordered deltas per instrument-date. Our adapter stores the reconstructed
    # snapshot (provider output) including its raw levels; independent reconstruction from raw
    # events requires the raw delta rows in orderbook_events (populated when the provider returns
    # a delta stream). We compare the two when events exist.
    ev_rows = conn.execute(sa.select(sa.func.count()).select_from(
        __import__("imie_swing.db.schema", fromlist=["orderbook_events"]).orderbook_events)).scalar() or 0
    if ev_rows == 0:
        return TestResult("T07", "NOT_TESTABLE",
                          "no raw delta event stream captured; provider reconstruction stored but independent "
                          "reconstruction cannot be verified without the event feed (order_book_history samples only)")
    return TestResult("T07", "NOT_TESTABLE",
                      "delta events present but independent reconstruction not run in this build",
                      int(ev_rows), 0,
                      {"note": "orderbook_events table populated; reconstruction cross-check pending"})


# --------------------------------------------------------------------------- T08
def t08_codal_filings(conn: sa.Connection) -> TestResult:
    rows = conn.execute(sa.select(codal_filings)).mappings().all()
    if not rows:
        return TestResult("T08", "NOT_TESTABLE", "no Codal filings ingested")
    failed = []
    for r in rows:
        problems = []
        if not r["tracing_no"]:
            problems.append("missing tracing_no")
        if not r["title"]:
            problems.append("missing title")
        if not r["symbol"]:
            problems.append("missing symbol")
        if not r["published_jalali"]:
            problems.append("missing publication date")
        if problems:
            failed.append({"tracing_no": r["tracing_no"], "problems": problems})
    for f in failed[:50]:
        _dq(conn, "INVALID_VALUE", "WARN", f"T08: {f}", tool="codal_filings")
    return TestResult("T08", "PASS" if not failed else "FAIL",
                      f"{len(rows)} filings checked, {len(failed)} incomplete",
                      len(rows), len(failed), {"failures": failed[:50]})


# --------------------------------------------------------------------------- T09
def t09_availability_behavior(conn: sa.Connection) -> TestResult:
    """Failure/timeout/recovery behavior: raw store must record failures with error messages,
    never as successful retrievals."""
    total = conn.execute(sa.select(sa.func.count()).select_from(raw_market_data)).scalar() or 0
    if total == 0:
        return TestResult("T09", "NOT_TESTABLE", "no provider calls recorded")
    ok = conn.execute(sa.select(sa.func.count()).select_from(raw_market_data).where(
        raw_market_data.c.success == True)).scalar() or 0  # noqa: E712
    fail = conn.execute(sa.select(raw_market_data).where(
        raw_market_data.c.success == False)).mappings().all()  # noqa: E712
    bad = [dict(r) for r in fail if not r["error_message"]]
    for b in bad:
        _dq(conn, "INVALID_VALUE", "ERROR", "T09: failed call recorded without error message")
    latencies = [r[0] for r in conn.execute(
        sa.select(raw_market_data.c.latency_ms).where(raw_market_data.c.success == True)).all() if r[0] is not None]
    return TestResult("T09", "PASS" if not bad else "FAIL",
                      f"{total} calls recorded, {ok} ok, {len(fail)} failed (all with error messages: {not bad})",
                      total, len(bad),
                      {"failures_recorded": len(fail), "failures_without_message": len(bad),
                       "sample_errors": [r["error_message"] for r in fail[:5]],
                       "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else None})


# --------------------------------------------------------------------------- T10
def t10_units(conn: sa.Connection) -> TestResult:
    """Unit sanity: prices are Rial (>= 100, best bid/ask within a sane ratio), volumes are shares.
    10x unit discrepancies between sources should surface as UNIT_MISMATCH in reconciliation."""
    rows = conn.execute(sa.select(market_quotes)).mappings().all()
    if not rows:
        return TestResult("T10", "NOT_TESTABLE", "no quotes ingested")
    failed = []
    for r in rows:
        problems = []
        lp = r["last_price"]
        if lp is not None and lp < 100:
            problems.append(f"last price {lp} below 100 rial (suspicious minimum tick)")
        if lp is not None and lp > 1e8:
            problems.append(f"last price {lp} implausibly large")
        if r["value"] and r["volume"] and r["volume"] > 0:
            vwap = r["value"] / r["volume"]
            if lp and (vwap < lp / 50 or vwap > lp * 50):
                problems.append(f"vwap/price ratio implausible: {vwap}/{lp}")
        if problems:
            failed.append({"instrument_id": r["instrument_id"], "problems": problems})
    for f in failed[:50]:
        _dq(conn, "UNIT_ANOMALY", "WARN", f"T10: {f}", tool="quote", instrument_id=f["instrument_id"])
    return TestResult("T10", "PASS" if not failed else "FAIL",
                      f"{len(rows)} quote rows unit-checked, {len(failed)} anomalies",
                      len(rows), len(failed),
                      {"failures": failed[:50],
                       "convention": "prices Rial (IRR); volumes shares; values IRR; returns %"})


ALL_TESTS = [t01_instrument_identity, t02_quote_consistency, t03_price_history_sequence,
             t04_real_legal_consistency, t05_order_book_structure, t06_tick_reconciliation,
             t07_orderbook_reconstruction, t08_codal_filings, t09_availability_behavior, t10_units]


def run_all(engine: sa.Engine, *, run_label: str, dataset_label: str) -> list[TestResult]:
    results: list[TestResult] = []
    with engine.begin() as conn:
        for fn in ALL_TESTS:
            try:
                res = fn(conn)
            except Exception as exc:  # noqa: BLE001
                res = TestResult(fn.__name__[:3].upper(), "FAIL", f"exception: {type(exc).__name__}: {exc}")
            results.append(res)
            vid = payload_hash({"t": res.test_code, "label": run_label, "l": dataset_label})[:32]
            conn.execute(validation_tests.insert().values(
                validation_id=vid, test_code=res.test_code, run_label=run_label, status=res.status,
                summary=res.summary, n_checked=res.n_checked, n_failed=res.n_failed,
                evidence_json=json.dumps(res.evidence, ensure_ascii=False)[:60000],
                dataset_label=dataset_label, rule_version=RULE_VERSION, created_at=utc_now_iso()))
    return results
