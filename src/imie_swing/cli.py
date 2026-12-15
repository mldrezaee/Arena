"""Command-line entry point for the IMIE Short-Term Swing module.

Phase commands mirror the specification's implementation plan:
  init-db        create schema + seed data sources
  diagnose       Phase 0/1 provider diagnostics -> mcp_providers / mcp_tool_registry
  validate       run T01-T10 against the current database
  demo-ingest    build the SYNTHETIC demo dataset (clearly labelled; NOT market data)
  test-a         run Historical Test A on a split (development by default)
  portfolio      run Track C integrated portfolio simulation
  screen         run a deterministic screening -> watchlist + prediction log
  dashboard      serve the read-only operator dashboard
  status         compact text status report

No command can place, submit or simulate a real order. Trading automation is disabled.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .util.config import load_config, db_path, rel_to_root


def _engine(cfg: dict, path: str | None = None):
    from .db import init_db, make_engine, seed_sources
    p = path or str(db_path(cfg))
    eng = make_engine(p)
    init_db(eng)
    seed_sources(eng)
    return eng


def cmd_init_db(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .db.schema import ALL_TABLES
    print(f"initialised database at {args.db or db_path(cfg)} with {len(ALL_TABLES)} tables")
    return 0


def cmd_diagnose(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .providers import registry
    out = {}
    out["iran_bourse"] = registry.diagnose_iran_bourse(eng, cfg)
    try:
        out["tsetmc_mcp"] = registry.diagnose_tsetmc_mcp(eng, cfg)
    except Exception as exc:  # noqa: BLE001
        out["tsetmc_mcp"] = {"status": "DIAGNOSE_ERROR", "error": f"{type(exc).__name__}: {exc}"}
    out["quantio"] = registry.record_quantio_unreachable(eng)
    for k, v in out.items():
        print(f"{k}: status={v.get('status')} installed={v.get('installed')} version={v.get('version')} tools={v.get('tools_count')}")
    return 0


def cmd_validate(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .validate import engine as val
    res = val.run_all(eng, run_label=args.label or "manual", dataset_label=args.dataset or "UNKNOWN")
    ok = True
    for r in res:
        print(f"{r.test_code} {r.status:<14} {r.summary}")
    return 0 if ok else 1


def cmd_demo_ingest(args):
    """Build the SYNTHETIC demo dataset. Requires the fixture provider (no network)."""
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .providers.adapters import Adapter
    from .providers.fixture_provider import FixtureClient, SyntheticMarket
    from .providers import collection
    from .validate import engine as val
    m = SyntheticMarket(seed=args.seed, n_symbols=args.symbols)
    ad = Adapter(eng, FixtureClient(market=m), "synthetic_mcp", provider_version="fixture-1.0")
    syms = collection.symbols_from_market_watch(ad)
    stats = collection.collect_symbol_history(ad, syms, history_limit=5000, real_legal_days=0,
                                              with_ticks_last_day=True)
    qstats = collection.collect_queue_history(ad, m.dates)
    res = val.run_all(eng, run_label="demo-ingest", dataset_label="SYNTHETIC")
    man_path = Path(rel_to_root("var")) / "demo_manifest.json"
    man_path.parent.mkdir(parents=True, exist_ok=True)
    man_path.write_text(json.dumps(m.manifest(), ensure_ascii=False, indent=1))
    print(f"SYNTHETIC demo dataset: {stats['symbols']} symbols, {stats['price_rows']} price rows, "
          f"{stats['investor_rows']} investor rows, {stats['ticks']} ticks, {qstats['buy_queue_rows']}+{qstats['sell_queue_rows']} queue rows")
    print("validation:", ", ".join(f"{r.test_code}={r.status}" for r in res))
    print(f"manifest (ground truth, NOT market data): {man_path}")
    return 0


def cmd_test_a(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .analytics.panel import build_panel
    from .backtest.test_a import run_test_a
    panel = build_panel(eng, provider_name=args.provider)
    summary = run_test_a(eng, panel, cfg, split=args.split, seed=args.seed)
    print(f"Test A [{args.split}] periods={summary['n_periods']} avg_eligible={summary['mean_eligible_universe']:.1f}")
    for name, st in summary["statistics"].items():
        print(f"  {name:10s} excess_vs_ew={st['mean_excess_vs_ew']:+.5f} CI[{st['ci_low']:+.5f},{st['ci_high']:+.5f}] "
              f"p={st['p_one_sided']:.4f} holm={st.get('p_holm')} -> {st['decision']['status']}")
    print("  IUT beats-all:", {k: v["beats_all_benchmarks_at_ci_level"] for k, v in summary["iut"].items()})
    out = Path(rel_to_root("var")) / f"test_a_{args.split}.json"
    out.write_text(json.dumps({k: v for k, v in summary.items() if k != "series"}, default=str, indent=1))
    print(f"  summary written to {out}")
    return 0


def cmd_portfolio(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .analytics.panel import build_panel
    from .backtest.portfolio import PortfolioConfig, simulate_portfolio
    panel = build_panel(eng, provider_name=args.provider)
    res = simulate_portfolio(panel, cfg, pconf=PortfolioConfig(), write=True, engine=eng)
    print(f"Track C portfolio: total_return={res['total_return']:+.2%} max_drawdown={res['max_drawdown']:.2%} "
          f"trades={res['n_trades_closed']} censored={res['n_censored_locked']} hit_rate={res['hit_rate']}")
    out = Path(rel_to_root("var")) / "portfolio_sim.json"
    out.write_text(json.dumps({k: v for k, v in res.items() if k != "equity_curve"}, default=str, indent=1))
    print(f"  summary written to {out}")
    return 0


def cmd_screen(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .analytics.panel import build_panel
    from .analytics.screening import run_screening
    panel = build_panel(eng, provider_name=args.provider)
    out = run_screening(eng, panel, cfg, t=args.t, mode=args.mode)
    print(f"screening {out['run_id']} date={out['market_date']} universe={out['universe_size']} eligible={out['eligible_count']}")
    print("  status counts:", out["status_counts"])
    for r in out["watchlist"]:
        print(f"  [{r['status']}] rank={r['rank']} {r['symbol']} score={r['total_score']:.2f}" if r["total_score"] is not None
              else f"  [{r['status']}] {r['symbol']}")
    if not out["watchlist"]:
        print("  no candidate qualified (valid output)")
    return 0


def cmd_status(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    import sqlalchemy as sa
    from .db.schema import mcp_providers, raw_market_data, screening_runs, validation_tests, prediction_log
    with eng.connect() as conn:
        provs = [(r.name, r.status, r.version) for r in conn.execute(sa.select(mcp_providers)).all()]
        n_raw = conn.execute(sa.select(sa.func.count()).select_from(raw_market_data)).scalar()
        runs = conn.execute(sa.select(screening_runs).order_by(screening_runs.c.id.desc()).limit(1)).mappings().first()
        vals = conn.execute(sa.select(validation_tests.c.test_code, validation_tests.c.status)
                            .where(validation_tests.c.id.in_(
                                sa.select(sa.func.max(validation_tests.c.id)).group_by(validation_tests.c.test_code)))).all()
        n_pred = conn.execute(sa.select(sa.func.count()).select_from(prediction_log)).scalar()
    print("providers:", provs)
    print("raw payloads:", n_raw, "| prediction log entries:", n_pred)
    print("validation:", {c: s for c, s in vals})
    if runs:
        print(f"latest screening: {runs['run_id']} date={runs['market_date']} eligible={runs['eligible_count']} "
              f"watchlist={runs['watchlist_count']} entry_review={runs['entry_review_count']}")
    else:
        print("no screening run yet")
    return 0


def cmd_dashboard(args):
    cfg = load_config()
    eng = _engine(cfg, args.db)
    from .dashboard.app import create_app
    app = create_app(eng)
    print(f"serving read-only dashboard on http://{args.host}:{args.port}")
    app.run(host=args.host, port=args.port, debug=False, use_reloader=False)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="imie-swing", description="IMIE Short-Term Swing research module (research/paper only; no order placement)")
    p.add_argument("--db", default=None, help="database path override")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-db").set_defaults(func=cmd_init_db)
    sub.add_parser("diagnose").set_defaults(func=cmd_diagnose)

    v = sub.add_parser("validate"); v.add_argument("--label", default=None); v.add_argument("--dataset", default=None)
    v.set_defaults(func=cmd_validate)

    d = sub.add_parser("demo-ingest"); d.add_argument("--seed", type=int, default=42); d.add_argument("--symbols", type=int, default=180)
    d.set_defaults(func=cmd_demo_ingest)

    t = sub.add_parser("test-a"); t.add_argument("--split", default="development"); t.add_argument("--seed", type=int, default=None)
    t.add_argument("--provider", default="synthetic_mcp"); t.set_defaults(func=cmd_test_a)

    pf = sub.add_parser("portfolio"); pf.add_argument("--provider", default="synthetic_mcp"); pf.set_defaults(func=cmd_portfolio)

    s = sub.add_parser("screen"); s.add_argument("--provider", default="synthetic_mcp"); s.add_argument("--t", type=int, default=None)
    s.add_argument("--mode", default="demo_synthetic"); s.set_defaults(func=cmd_screen)

    sub.add_parser("status").set_defaults(func=cmd_status)

    dash = sub.add_parser("dashboard"); dash.add_argument("--host", default="0.0.0.0"); dash.add_argument("--port", type=int, default=8080)
    dash.set_defaults(func=cmd_dashboard)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except BrokenPipeError:
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        if "--debug" in sys.argv:
            raise
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
