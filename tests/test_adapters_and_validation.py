"""Adapter normalization, NCF formula, missing-data semantics and T01-T10 validation tests."""
import json

import pytest
import sqlalchemy as sa


def test_ncf_formula_and_denominator(tiny_db, synthetic_market):
    from imie_swing.providers.adapters import Adapter
    from imie_swing.providers.fixture_provider import FixtureClient
    from imie_swing.db.schema import investor_activity
    ad = Adapter(tiny_db, FixtureClient(market=synthetic_market), "synthetic_mcp", provider_version="fixture-1.0")
    r = ad.ingest_real_legal("SYN001", days=10)
    assert r["ok"] and r["rows"] == 10
    with tiny_db.connect() as conn:
        rows = conn.execute(sa.select(investor_activity)).mappings().all()
    assert len(rows) == 10
    for row in rows:
        if row["denominator_source"] == "sum_sides_real_only":
            expected = (row["real_buy_value"] - row["real_sell_value"]) / row["total_trade_value"]
            assert row["ncf"] == pytest.approx(expected, abs=1e-9)
        # NCF is a fraction, always within [-1, 1] for a well-formed row
        if row["ncf"] is not None:
            assert -1.0 <= row["ncf"] <= 1.0


def test_missing_values_stay_null_not_zero(tiny_db):
    """A quote payload with absent fields must store NULL, never 0 (spec 1.3 #13)."""
    from imie_swing.providers.adapters import Adapter
    from imie_swing.providers.mcp_client import ToolCallResult
    from imie_swing.db.schema import market_quotes
    from imie_swing.util.timeutil import utc_now_iso

    class PartialClient:
        server_version = "x"
        def call_tool(self, tool, arguments=None, timeout=None, min_interval_s=0):
            ts = utc_now_iso()
            payload = {"instrument": {"ins_code": "INS9", "symbol": "SYN9", "market": "bourse"},
                       "date": "20261120", "last_update": "12:29:58",
                       "last": {"price": None}, "close": {"price": None}, "yesterday_close": None,
                       "open": None, "high": None, "low": None, "volume": None, "value": None,
                       "trades": None, "price_limits": {}, "status": {}}
            return ToolCallResult(True, tool, arguments or {}, payload, json.dumps(payload), None, ts, ts, 1, "x", "x")
        def close(self): pass

    ad = Adapter(tiny_db, PartialClient(), "synthetic_mcp", provider_version="x")
    res = ad.ingest_quote("SYN9")
    assert res["ok"]
    with tiny_db.connect() as conn:
        row = conn.execute(sa.select(market_quotes)).mappings().first()
    assert row["last_price"] is None
    assert row["volume"] is None
    assert row["value"] is None
    assert row["market_date"] == "2026-11-20"


def test_validation_tests_run_and_persist(ingested_db):
    from imie_swing.validate import engine as val
    from imie_swing.db.schema import validation_tests
    eng = ingested_db["engine"]
    res = val.run_all(eng, run_label="pytest", dataset_label="SYNTHETIC")
    codes = [r.test_code for r in res]
    assert codes == [f"T{i:02d}" for i in range(1, 11)]
    statuses = {r.test_code: r.status for r in res}
    # structural tests with well-formed fixture data must pass
    for c in ("T01", "T03", "T04", "T05", "T06", "T09"):
        assert statuses[c] == "PASS", f"{c}: {next(r.summary for r in res if r.test_code == c)}"
    with eng.connect() as conn:
        n = conn.execute(sa.select(sa.func.count()).select_from(validation_tests)).scalar()
    assert n >= 10


def test_t06_detects_tick_reconciliation_failure(ingested_db):
    """If ticks do not sum to official volume, T06 must FAIL (blocking live pilot)."""
    from imie_swing.validate import engine as val
    from imie_swing.db.schema import trade_ticks
    eng = ingested_db["engine"]
    with eng.connect() as conn:
        row = conn.execute(sa.select(trade_ticks).limit(1)).mappings().first()
    with eng.begin() as conn:
        conn.execute(sa.update(trade_ticks).where(trade_ticks.c.id == row["id"]).values(volume=row["volume"] * 0.5))
    res = val.run_all(eng, run_label="tamper", dataset_label="SYNTHETIC")
    t06 = next(r for r in res if r.test_code == "T06")
    assert t06.status == "FAIL" and t06.n_failed >= 1


def test_reconciliation_detects_10x_unit_mismatch(tiny_db):
    from imie_swing.validate.reconciliation import compare_rows
    r = compare_rows(tiny_db, instrument_id="X", market_date="2026-01-01", field="last_price",
                     provider_a="a", value_a=10000, unit_a="IRR",
                     provider_b="b", value_b=1000, unit_b="TOMAN")
    assert r["outcome"] == "MATCH" or r["outcome"] == "UNIT_MISMATCH"
    r2 = compare_rows(tiny_db, instrument_id="X", market_date="2026-01-01", field="last_price",
                      provider_a="a", value_a=10000, unit_a="IRR",
                      provider_b="b", value_b=1000, unit_b="IRR")   # same declared unit, 10x value
    assert r2["outcome"] == "UNIT_MISMATCH"
    r3 = compare_rows(tiny_db, instrument_id="X", market_date="2026-01-01", field="last_price",
                      provider_a="a", value_a=10000, unit_a="IRR",
                      provider_b="b", value_b=10010, unit_b="IRR")
    assert r3["outcome"] == "MATCH"


def test_adapter_upsert_is_idempotent(ingested_db):
    from imie_swing.db.schema import price_history, investor_activity
    eng = ingested_db["engine"]
    with eng.connect() as conn:
        before = conn.execute(sa.select(sa.func.count()).select_from(price_history)).scalar()
    from imie_swing.providers.adapters import Adapter
    from imie_swing.providers.fixture_provider import FixtureClient
    ad = Adapter(eng, FixtureClient(market=ingested_db["market"]), "synthetic_mcp", provider_version="fixture-1.0")
    ad.ingest_price_history("SYN001", limit=1000)
    with eng.connect() as conn:
        after = conn.execute(sa.select(sa.func.count()).select_from(price_history)).scalar()
    assert after == before, "re-ingesting must upsert, not duplicate price history rows"
