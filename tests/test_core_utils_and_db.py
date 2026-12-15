"""Core utilities, hashing chain, schema and raw-store immutability tests."""
import json

import pytest
import sqlalchemy as sa

from imie_swing.db.schema import ALL_TABLES, raw_market_data, validation_tests


def test_canonical_json_and_hash_stability():
    from imie_swing.util.hashing import canonical_json, payload_hash
    a = {"b": 1, "a": [1, 2, {"z": True}]}
    b = {"a": [1, 2, {"z": True}], "b": 1}
    assert canonical_json(a) == canonical_json(b)
    assert payload_hash(a) == payload_hash(b)
    assert payload_hash(a) != payload_hash({"b": 2, "a": [1, 2, {"z": True}]})


def test_chain_hash_detects_change():
    from imie_swing.util.hashing import chain_hash
    h1 = chain_hash(None, {"x": 1})
    h2 = chain_hash(h1, {"x": 2})
    assert h2 != chain_hash(h1, {"x": 3})
    assert h2 != chain_hash(None, {"x": 2})


def test_to_jsonable_no_nan():
    from imie_swing.util.hashing import safe_json
    s = safe_json({"a": float("nan"), "b": float("inf"), "c": 1.5})
    assert "NaN" not in s and "Infinity" not in s
    d = json.loads(s)
    assert d["a"] is None and d["b"] is None and d["c"] == 1.5


def test_schema_has_all_required_entities(tiny_db):
    """Every logical entity named in spec Part 17 must exist as a table."""
    required = [
        "data_sources", "mcp_providers", "mcp_tool_registry", "instruments", "instrument_history",
        "market_calendar", "universe_versions", "universe_membership",
        "raw_market_data", "normalized_market_data", "validated_market_data", "source_reconciliation",
        "market_quotes", "price_history", "trade_ticks", "orderbook_snapshots", "orderbook_events",
        "orderbook_states", "investor_activity", "codal_filings", "corporate_actions",
        "factor_definitions", "factor_values", "factor_versions", "scoring_versions",
        "screening_runs", "screening_results", "gate_results", "candidate_evidence",
        "experiment_registry", "backtest_runs", "backtest_trades", "backtest_metrics",
        "benchmark_results", "statistical_tests", "confidence_intervals", "test_protocol_versions",
        "paper_portfolios", "paper_positions", "paper_orders", "execution_events", "locked_positions",
        "portfolio_risk_snapshots", "risk_events",
        "system_events", "data_quality_events", "model_change_log", "access_log", "prediction_log",
    ]
    with tiny_db.connect() as conn:
        names = {r[0] for r in conn.execute(sa.text("select name from sqlite_master where type='table'"))}
    missing = [t for t in required if t not in names]
    assert not missing, f"missing tables: {missing}"
    assert len(ALL_TABLES) >= len(required) - 1


def test_raw_store_append_only_and_chain(tmp_path):
    from imie_swing.db import init_db, seed_sources
    from imie_swing.providers.rawstore import RawStore
    eng = init_db(path=str(tmp_path / "r.sqlite"))
    seed_sources(eng)
    store = RawStore(eng)
    ts = "2026-12-15T10:00:00+00:00"
    for i in range(3):
        store.record_call(provider_name="p", provider_version="1", tool_name="quote",
                          arguments={"symbol": f"S{i}"}, source="tsetmc_cdn", success=True,
                          request_timestamp=ts, received_timestamp=ts, latency_ms=5,
                          payload={"i": i})
    assert store.count() == 3
    assert store.verify_chain()["ok"] is True
    # tamper with a stored payload -> chain verification must fail (detects unauthorized change)
    with eng.begin() as conn:
        conn.execute(sa.update(raw_market_data).where(raw_market_data.c.id == 2).values(raw_payload_hash="0" * 64))
    v = store.verify_chain()
    assert v["ok"] is False and v["first_break_id"] == 2


def test_raw_store_records_failures_with_error(tmp_path):
    from imie_swing.db import init_db, seed_sources
    from imie_swing.providers.rawstore import RawStore
    eng = init_db(path=str(tmp_path / "r2.sqlite"))
    seed_sources(eng)
    store = RawStore(eng)
    ts = "2026-12-15T10:00:00+00:00"
    rid = store.record_call(provider_name="p", provider_version="1", tool_name="quote",
                            arguments={}, source="tsetmc_cdn", success=False,
                            request_timestamp=ts, received_timestamp=ts, latency_ms=None,
                            payload=None, error_message="TLS handshake closed")
    row = store.get(rid)
    assert row["success"] in (0, False)
    assert "TLS handshake closed" in row["error_message"]
    assert row["raw_payload_json"] is None
