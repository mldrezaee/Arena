"""Build the committed demo runtime database `var/imie_swing.sqlite`.

Design goals:
  * Keep the repository artifact small (recent operational window, not 760 sessions x 180 symbols).
  * Still exercise every phase end-to-end: provider registry, raw capture, normalization,
    validation (T01-T10), screening at the latest date, portfolio simulation, test-A summary.
  * Full-history reproducible artifacts live in var/full_history/ (regenerable, gitignored).

What this script builds:
  1. provider diagnostics (real MCP servers, offline-safe) -> mcp_providers / mcp_tool_registry
  2. SYNTHETIC demo market: 180 symbols over the most recent ~130 sessions (enough for 60-day
     factor windows and a few non-overlapping 5-day periods)
  3. full ingest of prices, real/legal flow, ticks, order-book snapshots, historical queues
  4. T01-T10 validation
  5. screening run at the latest date
  6. Track C portfolio simulation over the window
  7. full-history Test A summary is copied from var/full_history if present (else skipped)

Run:  PYTHONPATH=src .venv/bin/python scripts/build_demo.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from imie_swing.db import init_db, make_engine, seed_sources  # noqa: E402
from imie_swing.util.config import load_config  # noqa: E402
from imie_swing.util.timeutil import utc_now_iso  # noqa: E402

DEMO_DB = ROOT / "var" / "imie_swing.sqlite"
DEMO_SESSIONS = 130
DEMO_SYMBOLS = 180
SEED = 42


def build() -> dict:
    cfg = load_config()
    if DEMO_DB.exists():
        DEMO_DB.unlink()
    for suffix in ("-wal", "-shm"):
        f = Path(str(DEMO_DB) + suffix)
        if f.exists():
            f.unlink()
    eng = make_engine(str(DEMO_DB))
    init_db(eng)
    seed_sources(eng)

    # 1. providers (real diagnostics; safe offline)
    from imie_swing.providers import registry
    prov = {}
    prov["iran_bourse"] = registry.diagnose_iran_bourse(eng, cfg)
    try:
        prov["tsetmc_mcp"] = registry.diagnose_tsetmc_mcp(eng, cfg)
    except Exception as exc:  # noqa: BLE001
        prov["tsetmc_mcp"] = {"status": "DIAGNOSE_ERROR", "error": f"{type(exc).__name__}: {exc}"}
    registry.record_quantio_unreachable(eng)

    # 2-3. synthetic demo market + ingest (recent window)
    from imie_swing.providers.adapters import Adapter
    from imie_swing.providers.fixture_provider import FixtureClient, SyntheticMarket
    from imie_swing.providers import collection
    m = SyntheticMarket(seed=SEED, n_symbols=DEMO_SYMBOLS, sessions=DEMO_SESSIONS)
    ad = Adapter(eng, FixtureClient(market=m), "synthetic_mcp", provider_version="fixture-1.0")
    syms = collection.symbols_from_market_watch(ad)
    stats = collection.collect_symbol_history(ad, syms, history_limit=5000, real_legal_days=0,
                                              with_ticks_last_day=True)
    qstats = collection.collect_queue_history(ad, m.dates)
    # order-book snapshots for a small representative set at the latest date (keeps DB small)
    for sym in syms[:25]:
        ad.ingest_order_book(sym)
        ad.ingest_order_book_history(sym)
    # quotes + codal for a representative set (so T02/T10/T08 are testable)
    for sym in syms[:60]:
        ad.ingest_quote(sym)
    ad.ingest_codal_filings(None, limit=50)

    # 4. validation T01-T10
    from imie_swing.validate import engine as val
    vres = val.run_all(eng, run_label="demo-runtime", dataset_label="SYNTHETIC")

    # 5. screening at latest date
    from imie_swing.analytics.panel import build_panel
    from imie_swing.analytics.screening import run_screening
    panel = build_panel(eng, provider_name="synthetic_mcp")
    screen = run_screening(eng, panel, cfg, t=panel.n_dates - 1, mode="demo_synthetic")

    # 6. Track C portfolio simulation over the window
    from imie_swing.backtest.portfolio import PortfolioConfig, simulate_portfolio
    port = simulate_portfolio(panel, cfg, t_start=0, t_end=panel.n_dates - 1,
                              pconf=PortfolioConfig(), write=True, engine=eng)

    # 7. record a demo experiment + protocol placeholder (D08 pending)
    import sqlalchemy as sa
    from imie_swing.db.schema import experiment_registry, test_protocol_versions
    from imie_swing.util.hashing import payload_hash, safe_json
    now = utc_now_iso()
    with eng.begin() as conn:
        conn.execute(experiment_registry.insert().values(
            experiment_id="HISTORICAL_TEST_A", name="Historical Test A (registered protocol)",
            kind="historical_test_a", status="REGISTERED",
            protocol_version="historical-test-a-protocol-v0.1.0-DRAFT",
            description="Registered chronological split: development 60% / validation 20% / holdout 20%; "
                        "delta_min (D08) pending approval; holdout protected.",
            params_json=safe_json(cfg["backtest"]), registered_at=now))
        reg = {
            "protocol_version": "historical-test-a-protocol-v0.1.0-DRAFT",
            "universe": "point-in-time eligible universe (gates G01-G06)",
            "decision_timestamp": "end of trading day T",
            "entry_model": "T+1 open with slippage, entry fails if not tradable or locked buy queue",
            "exit_model": "T+5 close, locked exits held to max delay then CENSORED_LOCKED",
            "cost_model": cfg["costs"],
            "holding_period_days": 5,
            "splits": {"development": "earliest 60%", "validation": "next 20%", "holdout": "final 20%"},
            "delta_min": None, "delta_min_status": "PENDING_APPROVAL_D08",
            "primary_metric": "net executable return excess vs equal-weighted eligible universe",
            "statistical_method": "moving-block bootstrap (block=5), Holm m=3, intersection-union vs benchmarks",
            "alpha": cfg["statistics"]["alpha"],
            "pass_fail_rule": "PASS if CI low > delta_min; FAIL if CI high < delta_min; else MORE_EVIDENCE_REQUIRED",
            "changes": "none; amendments require a versioned amendment record",
        }
        conn.execute(test_protocol_versions.insert().values(
            protocol_version=reg["protocol_version"], status="DRAFT", registration_json=safe_json(reg),
            content_hash=payload_hash(reg), amendment_note="D08 delta_min not yet approved - registration not frozen",
            registered_at=now))

    summary = {
        "built_at": utc_now_iso(), "db": str(DEMO_DB), "db_mb": round(os.path.getsize(DEMO_DB) / 1e6, 1),
        "synthetic": {"sessions": m.n_days, "symbols": len(syms), "start": m.dates[0], "end": m.dates[-1]},
        "ingest": {k: v for k, v in stats.items() if k != "failures"},
        "queues": {k: v for k, v in qstats.items() if k != "failures"},
        "validation": {r.test_code: r.status for r in vres},
        "screening": {"run_id": screen["run_id"], "market_date": screen["market_date"],
                      "eligible": screen["eligible_count"], "entry_review": screen["entry_review_count"],
                      "watchlist": screen["watchlist_count"], "status_counts": screen["status_counts"],
                      "watchlist_symbols": [(r["status"], r["symbol"], r["total_score"]) for r in screen["watchlist"]]},
        "portfolio": {"total_return": port["total_return"], "max_drawdown": port["max_drawdown"],
                      "trades_closed": port["n_trades_closed"], "censored_locked": port["n_censored_locked"],
                      "hit_rate": port["hit_rate"]},
    }
    manifest = m.manifest()
    (ROOT / "var" / "demo_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    (ROOT / "var" / "demo_build_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, default=str))
    return summary


if __name__ == "__main__":
    t0 = time.time()
    s = build()
    print(json.dumps(s, ensure_ascii=False, indent=1, default=str))
    print(f"\nbuilt in {time.time() - t0:.1f}s")
