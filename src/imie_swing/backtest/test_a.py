"""Historical Test A runner (spec Part 11-12, Phase 4).

Runs the registered protocol over the panel, stores every trade/metric/test, and
returns a structured report. Decisions honour D08 (delta_min registration blocker).
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import numpy as np
import sqlalchemy as sa

from ..analytics.backtest import CostModel, ExecConfig
from ..analytics.gates import GateRules
from ..analytics.panel import Panel
from ..analytics.strategies import run_period
from ..db.schema import (backtest_metrics, backtest_runs, backtest_trades, benchmark_results,
                         confidence_intervals, statistical_tests)
from ..util.hashing import chain_hash, payload_hash
from ..util.timeutil import utc_now_iso
from .statistics import (bootstrap_means, decide, effective_sample_size, holm_adjust,
                         moving_block_bootstrap_ci, one_sided_p_from_bootstrap)

PROTOCOL_VERSION = "historical-test-a-protocol-v0.1.0-DRAFT"
CANDIDATES = ["momentum", "buy_queue", "random"]
BENCHMARKS = ["cash", "universe_ew", "random_match"]


def split_indices(n_dates: int, cfg: dict) -> dict[str, tuple[int, int]]:
    b = cfg["backtest"]
    f_dev, f_val = float(b["development_fraction"]), float(b["validation_fraction"])
    i_dev = int(round(n_dates * f_dev))
    i_val = int(round(n_dates * (f_dev + f_val)))
    return {"development": (0, i_dev), "validation": (i_dev, i_val), "holdout": (i_val, n_dates)}


def run_test_a(engine: sa.Engine, panel: Panel, cfg: dict, *, seed: int | None = None,
               split: str = "development", top_n: int = 10) -> dict:
    """Execute Historical Test A on one split (default: development only - holdout stays protected)."""
    seed = seed if seed is not None else int(cfg["backtest"]["random_seed"])
    period = int(cfg["backtest"]["period_days"])
    rng = np.random.default_rng(seed)
    rules = GateRules.from_config(cfg)
    costs = CostModel.from_config(cfg)
    ex = ExecConfig.from_config(cfg)
    s = float(cfg["statistics"]["alpha"])
    reps = int(cfg["statistics"]["bootstrap_reps"])
    bl = int(cfg["statistics"]["bootstrap_block_length"])
    ci_level = float(cfg["statistics"]["ci_level"])
    dm = cfg["statistics"].get("delta_min_net_return", "")
    delta_min = float(dm) if str(dm).strip() != "" else None

    lo, hi = split_indices(panel.n_dates, cfg)[split]
    # rebalance grid: every `period` sessions, strictly inside the split, leaving room for T+1..T+5
    ts = list(range(lo, hi - period - 1, period))
    run_id = f"testA-{split}-{uuid.uuid4().hex[:8]}"

    per_period = []
    for t in ts:
        per_period.append(run_period(panel, t, rules, costs, ex, rng, top_n=top_n))

    # ---------------- per-strategy period series (net portfolio returns)
    series: dict[str, np.ndarray] = {}
    for name in CANDIDATES:
        series[name] = np.array([p.portfolio.get(name, {}).get("net_return", np.nan) for p in per_period], dtype=float)
    for name in BENCHMARKS:
        series[name] = np.array([p.benchmarks.get(name, np.nan) for p in per_period], dtype=float)

    # ---------------- relative to benchmarks (primary economic metric)
    ew = series["universe_ew"]
    rel = {}
    for name in CANDIDATES:
        with np.errstate(all="ignore"):
            rel[name] = series[name] - ew

    # ---------------- IC series (momentum is a score; buy_queue has no continuous score)
    ic_series = {}
    for name in ("momentum",):
        ic_series[name] = np.array([p.ic.get(name, np.nan) for p in per_period], dtype=float)

    # ---------------- statistics per candidate: excess return vs EW universe
    stats_out: dict[str, Any] = {}
    pvals = {}
    for name in CANDIDATES:
        x = rel[name]
        ci = moving_block_bootstrap_ci(x, reps=reps, block_length=bl, level=ci_level, seed=seed)
        boots = bootstrap_means(x, reps=reps, block_length=bl, seed=seed)
        p = one_sided_p_from_bootstrap(boots, 0.0)
        pvals[name] = p
        dec = decide(ci, delta_min, name, "net_return_excess_vs_ew_universe")
        stats_out[name] = {
            "periods": ci.n_periods, "mean_net_return": float(np.nanmean(series[name])) if ci.n_periods else np.nan,
            "mean_excess_vs_ew": ci.estimate, "ci_low": ci.ci_low, "ci_high": ci.ci_high,
            "ci_level": ci_level, "method": ci.method, "block_length": bl, "n_bootstrap": reps,
            "p_one_sided": p, "effective_n": effective_sample_size(x),
            "decision": {"status": dec.status, "reason": dec.reason, "delta_min": dec.delta_min},
        }
    adjusted = holm_adjust(pvals)
    for name in CANDIDATES:
        stats_out[name]["p_holm"] = adjusted.get(name)

    # ---------------- intersection-union test: candidate beats ALL benchmarks
    iut = {}
    for name in CANDIDATES:
        ok_all = True
        detail = {}
        for bm in BENCHMARKS:
            with np.errstate(all="ignore"):
                diff = series[name] - series[bm]
            ci = moving_block_bootstrap_ci(diff, reps=reps, block_length=bl, level=ci_level, seed=seed)
            beats = (ci.ci_low > 0) if np.isfinite(ci.ci_low) else False
            detail[bm] = {"mean_diff": ci.estimate, "ci_low": ci.ci_low, "ci_high": ci.ci_high,
                          "beats_at_ci_level": bool(beats)}
            ok_all = ok_all and beats
        iut[name] = {"beats_all_benchmarks_at_ci_level": bool(ok_all), "detail": detail}

    # ---------------- diagnostics (not primary)
    diag = {}
    all_trades = {name: [tr for p in per_period for tr in p.candidates.get(name, [])] for name in CANDIDATES}
    for name in CANDIDATES:
        trs = all_trades[name]
        done = [t for t in trs if t["outcome"] in ("CLOSED", "CENSORED_LOCKED")]
        nets = [t["net_return"] for t in done if t.get("net_return") is not None and np.isfinite(t.get("net_return", np.nan))]
        sel = sum(p.portfolio.get(name, {}).get("n_selected", 0) for p in per_period)
        failed = sum(p.portfolio.get(name, {}).get("n_entry_failed", 0) for p in per_period)
        cens = sum(1 for t in trs if t.get("outcome") == "CENSORED_LOCKED")
        diag[name] = {
            "n_selected_total": int(sel), "n_closed": len(done) - cens, "n_censored": cens,
            "n_entry_failed": int(failed),
            "entry_failure_rate": float(failed / sel) if sel else np.nan,
            "avg_net_return_per_trade": float(np.mean(nets)) if nets else np.nan,
            "hit_rate_per_trade": float(np.mean(np.array(nets) > 0)) if nets else np.nan,
            "avg_locked_days": float(np.mean([t.get("locked_days", 0) for t in trs])) if trs else np.nan,
            "mean_ic": float(np.nanmean(ic_series["momentum"])) if name == "momentum" and len(ic_series["momentum"]) else np.nan,
        }
    # eligible universe size over time
    elig_counts = [p.eligible_count for p in per_period]
    summary = {
        "run_id": run_id, "split": split, "protocol_version": PROTOCOL_VERSION,
        "n_periods": len(ts), "period_days": period, "seed": seed,
        "mean_eligible_universe": float(np.mean(elig_counts)) if elig_counts else np.nan,
        "statistics": stats_out, "iut": iut, "diagnostics": diag,
        "series": {k: [None if not np.isfinite(v) else float(v) for v in arr] for k, arr in series.items()},
        "ic_series": {k: [None if not np.isfinite(v) else float(v) for v in arr] for k, arr in ic_series.items()},
        "signal_dates": [p.signal_date for p in per_period],
        "delta_min": delta_min, "delta_min_status": cfg["statistics"].get("delta_min_status"),
        "cost_model": costs.__dict__, "exec_model": ex.__dict__, "gate_rules": rules.__dict__,
        "rule_version": PROTOCOL_VERSION,
    }

    _persist(engine, summary, per_period, all_trades, panel, split)
    return summary


def _persist(engine, summary, per_period, all_trades, panel, split) -> None:
    run_id = summary["run_id"]
    now = utc_now_iso()
    with engine.begin() as conn:
        conn.execute(backtest_runs.insert().values(
            run_id=run_id, experiment_id="HISTORICAL_TEST_A", strategy="all", split=split,
            protocol_version=PROTOCOL_VERSION, model_version="factors-v0.1.0-PROVISIONAL",
            rule_version=PROTOCOL_VERSION, data_version=f"panel:{panel.dates[0]}..{panel.dates[-1]}",
            params_json=json.dumps({"seed": summary["seed"], "top_n": 10, "period_days": summary["period_days"]}),
            start_date=summary["signal_dates"][0] if summary["signal_dates"] else None,
            end_date=summary["signal_dates"][-1] if summary["signal_dates"] else None,
            n_periods=summary["n_periods"],
            n_trades=sum(len(v) for v in all_trades.values()),
            censored_locked=sum(1 for v in all_trades.values() for t in v if t.get("outcome") == "CENSORED_LOCKED"),
            status="COMPLETED", result_hash=payload_hash(summary)[:64], created_at=now))
        for name, trs in all_trades.items():
            for tr in trs:
                conn.execute(backtest_trades.insert().values(
                    run_id=run_id, instrument_id=tr.get("instrument_id"), symbol=tr.get("symbol"),
                    signal_date=tr.get("signal_date"), entry_date=tr.get("entry_date"),
                    entry_price=tr.get("entry_price"), exit_date=tr.get("exit_date"),
                    exit_price=tr.get("exit_price"), gross_return=tr.get("gross_return"),
                    entry_cost=tr.get("entry_cost"), exit_cost=tr.get("exit_cost"),
                    slippage_cost=tr.get("slippage_cost"), net_return=tr.get("net_return"),
                    holding_days=tr.get("holding_days"), locked_days=tr.get("locked_days"),
                    outcome=tr.get("outcome"), detail_json=json.dumps(tr.get("detail", {}), default=str)))
        # metrics and tests
        for name, st in summary["statistics"].items():
            smt = conn.execute(statistical_tests.insert().values(
                test_id=f"{run_id}:{name}:excess_ew", experiment_id="HISTORICAL_TEST_A", run_id=run_id,
                test_name="bootstrap_excess_return_vs_ew", candidate=name, comparator="universe_ew",
                metric="net_return_excess", estimate=st["mean_excess_vs_ew"], statistic=st["p_one_sided"],
                p_value=st["p_one_sided"], adjusted_p_value=st.get("p_holm"),
                n_observations=st["periods"], n_effective=st["effective_n"], method="moving_block_bootstrap",
                detail_json=json.dumps(st, default=str), created_at=now))
            conn.execute(confidence_intervals.insert().values(
                test_id=f"{run_id}:{name}:excess_ew", metric="net_return_excess", estimate=st["mean_excess_vs_ew"],
                ci_low=st["ci_low"], ci_high=st["ci_high"], ci_level=st["ci_level"], method=st["method"],
                block_length=st["block_length"], n_bootstrap=st["n_bootstrap"],
                detail_json=json.dumps({"decision": st["decision"]})))
            conn.execute(backtest_metrics.insert().values(run_id=run_id, metric=f"{name}.mean_excess_vs_ew",
                                                           value=st["mean_excess_vs_ew"], unit="return", detail_json=None))
            conn.execute(backtest_metrics.insert().values(run_id=run_id, metric=f"{name}.p_holm",
                                                           value=st.get("p_holm"), unit="p", detail_json=None))
        for name, dt in summary["diagnostics"].items():
            for mk, mv in dt.items():
                conn.execute(backtest_metrics.insert().values(run_id=run_id, metric=f"{name}.diag.{mk}",
                                                               value=(mv if isinstance(mv, (int, float)) and np.isfinite(mv) else None),
                                                               unit="count", detail_json=None))
        for name, d in summary["iut"].items():
            conn.execute(statistical_tests.insert().values(
                test_id=f"{run_id}:{name}:iut", experiment_id="HISTORICAL_TEST_A", run_id=run_id,
                test_name="intersection_union_vs_benchmarks", candidate=name, comparator="all_benchmarks",
                metric="net_return_diff", estimate=None, statistic=None, p_value=None, adjusted_p_value=None,
                n_observations=summary["n_periods"], n_effective=None, method="bootstrap_all", detail_json=json.dumps(d), created_at=now))
        for p in per_period:
            conn.execute(benchmark_results.insert().values(
                run_id=run_id, benchmark="universe_ew", period_start=p.signal_date, period_end=p.signal_date,
                period_return_net=(None if not np.isfinite(p.benchmarks.get("universe_ew", np.nan)) else p.benchmarks["universe_ew"]),
                n_symbols=p.eligible_count, detail_json=None))
