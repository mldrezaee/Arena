"""Screening, prediction log, portfolio simulation, LLM contract, no-trading and dashboard tests."""
import json

import numpy as np
import pytest
import sqlalchemy as sa


def test_screening_run_persists_and_is_auditable(ingested_db, cfg):
    from imie_swing.analytics.panel import build_panel
    from imie_swing.analytics.screening import run_screening
    from imie_swing.db.schema import (factor_values, gate_results, prediction_log, screening_results,
                                       screening_runs)
    eng = ingested_db["engine"]
    panel = build_panel(eng, provider_name="synthetic_mcp")
    out = run_screening(eng, panel, cfg, t=panel.n_dates - 1, mode="demo_synthetic")
    with eng.connect() as conn:
        run = conn.execute(sa.select(screening_runs).where(screening_runs.c.run_id == out["run_id"])).mappings().first()
        assert run is not None and run["evidence_hash"] == out["evidence_hash"]
        res = conn.execute(sa.select(screening_results).where(screening_results.c.run_id == out["run_id"])).mappings().all()
        assert len(res) == panel.n_symbols
        gates = conn.execute(sa.select(gate_results).where(gate_results.c.run_id == out["run_id"])).mappings().all()
        assert len(gates) == panel.n_symbols * 6
        fvs = conn.execute(sa.select(factor_values).where(factor_values.c.run_id == out["run_id"])).mappings().all()
        assert len(fvs) == panel.n_symbols * 5
        pl = conn.execute(sa.select(prediction_log).where(prediction_log.c.run_id.like(out["run_id"] + "%"))).mappings().all()
    wl = out["watchlist"]
    assert len(pl) == len(wl), "one prediction-log entry per watchlist/entry-review candidate"
    # prediction log chain integrity
    prev = None
    for row in pl:
        assert row["prev_chain_hash"] == prev
        prev = row["chain_hash"]
    # every excluded symbol carries a reason
    for r in out["results"]:
        if r["status"] != "ENTRY_REVIEW":
            assert r["reason"]
    # selection limits
    assert out["entry_review_count"] <= 3 and out["watchlist_count"] <= 10
    assert out["entry_review_count"] + out["watchlist_count"] <= 10


def test_screening_can_return_zero_candidates(small_panel, cfg, tiny_db):
    """If nothing passes the gates, the system returns zero candidates (never forces one)."""
    from imie_swing.analytics.screening import run_screening
    p = small_panel
    saved = (p.value.copy(), p.volume.copy())
    p.value[:, :] = 1.0        # collapse liquidity for every symbol -> G03 fails everywhere
    p.volume[:, :] = 0.0
    try:
        out = run_screening(tiny_db, p, cfg, t=p.n_dates - 1, mode="demo_synthetic", write=False)
        assert out["watchlist"] == []
        assert out["entry_review_count"] == 0 and out["watchlist_count"] == 0
        assert out["eligible_count"] == 0
    finally:
        p.value, p.volume = saved


def test_llm_interpreter_never_calculates_or_alters(ingested_db, cfg):
    from imie_swing.analytics.panel import build_panel
    from imie_swing.analytics.screening import run_screening
    from imie_swing.llm.interpreter import INTERPRETATION_VERSION, interpret_candidate, red_team_candidate
    eng = ingested_db["engine"]
    panel = build_panel(eng, provider_name="synthetic_mcp")
    out = run_screening(eng, panel, cfg, t=panel.n_dates - 1, write=False)
    row = out["watchlist"][0]
    interp = interpret_candidate(row)
    assert interp["interpretation_version"] == INTERPRETATION_VERSION
    assert len(interp["sections"]) == 9
    # tags must be from the allowed vocabulary
    blob = json.dumps(interp)
    for tag in ("VERIFIED_FACT", "CALCULATED_METRIC", "HYPOTHESIS", "INTERPRETATION", "UNKNOWN"):
        assert tag in blob
    # the interpretation must echo the engine's own score, not a different one
    assert f"{row['total_score']:.2f}" in interp["sections"]["1_what_engine_found"]
    rt = red_team_candidate(row)
    assert rt and all("severity" in x for x in rt)


def test_portfolio_simulation_records_locked_and_drawdown(ingested_db, cfg):
    from imie_swing.analytics.panel import build_panel
    from imie_swing.backtest.portfolio import PortfolioConfig, simulate_portfolio
    eng = ingested_db["engine"]
    panel = build_panel(eng, provider_name="synthetic_mcp")
    res = simulate_portfolio(panel, cfg, t_start=0, t_end=panel.n_dates - 1,
                             pconf=PortfolioConfig(), write=True, engine=eng)
    assert res["n_trades_closed"] >= 0
    assert res["max_drawdown"] <= 0
    assert len(res["equity_curve"]) == panel.n_dates
    # exposure never exceeds capital + mark-up: cash is never negative
    assert all(e["cash"] >= -1e-6 for e in res["equity_curve"])
    assert res["n_positions_open_at_end"] >= 0


def test_no_trading_capability_exists():
    """Hard guarantee: no order-placement code path exists anywhere in the package."""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "imie_swing"
    forbidden = ["place_order", "submit_order", "send_order", "create_order(", "OrderSide.BUY", "broker_api"]
    hits = []
    for f in root.rglob("*.py"):
        text = f.read_text(encoding="utf-8", errors="ignore").lower()
        for word in forbidden:
            if word.lower() in text:
                hits.append((str(f), word))
    assert not hits, f"forbidden trading capability referenced: {hits}"


def test_paper_orders_are_simulation_only(ingested_db):
    """If any paper_orders rows exist, they must be simulated or blocked - never live."""
    from imie_swing.db.schema import paper_orders
    with ingested_db["engine"].connect() as conn:
        rows = conn.execute(sa.select(paper_orders)).mappings().all()
    for r in rows:
        assert r["simulated"] in (1, True)
        assert r["status"] in ("SIMULATED_FILLED", "SIMULATED_UNFILLED", "BLOCKED_BY_RULE", "EXECUTION_BLOCKED")


def test_dashboard_renders_all_pages(ingested_db, cfg):
    from imie_swing.analytics.panel import build_panel
    from imie_swing.analytics.screening import run_screening
    from imie_swing.dashboard.app import create_app
    eng = ingested_db["engine"]
    panel = build_panel(eng, provider_name="synthetic_mcp")
    run_screening(eng, panel, cfg, t=panel.n_dates - 1, write=True)
    app = create_app(eng)
    c = app.test_client()
    for path in ("/", "/candidates", "/health", "/api/latest-run", "/api/pilot-status"):
        r = c.get(path)
        assert r.status_code == 200, path
    with eng.connect() as conn:
        from imie_swing.db.schema import screening_results, screening_runs
        run = conn.execute(sa.select(screening_runs).order_by(screening_runs.c.id.desc()).limit(1)).mappings().first()
        row = conn.execute(sa.select(screening_results).where(
            screening_results.c.run_id == run["run_id"]).order_by(screening_results.c.rank).limit(1)).mappings().first()
    if row:
        r = c.get(f"/candidate/{row['instrument_id']}")
        assert r.status_code == 200
        html = r.data.decode()
        assert "Required interpretation" in html and "Red Team concerns" in html
    # dashboard must label itself clearly as non-advisory
    html = c.get("/").data.decode()
    assert "NOT a buy/sell recommendation" in html
