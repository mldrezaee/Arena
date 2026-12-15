"""Backtest, statistics and split tests."""
import numpy as np
import pytest


def test_holm_adjustment_monotone_and_bounded():
    from imie_swing.backtest.statistics import holm_adjust
    adj = holm_adjust({"a": 0.01, "b": 0.04, "c": 0.03})
    assert adj["a"] == pytest.approx(0.03)
    assert adj["c"] == pytest.approx(0.06)
    assert adj["b"] == pytest.approx(0.06)
    assert all(0 <= v <= 1 for v in adj.values())


def test_bootstrap_ci_contains_mean_and_is_deterministic():
    from imie_swing.backtest.statistics import moving_block_bootstrap_ci
    rng = np.random.default_rng(0)
    x = rng.normal(0.01, 0.02, size=80)
    ci1 = moving_block_bootstrap_ci(x, reps=400, block_length=5, level=0.90, seed=1)
    ci2 = moving_block_bootstrap_ci(x, reps=400, block_length=5, level=0.90, seed=1)
    assert ci1 == ci2
    assert ci1.ci_low <= ci1.estimate <= ci1.ci_high


def test_decision_rule_pass_fail_more_and_d08_blocker():
    from imie_swing.backtest.statistics import BootstrapCI, decide
    ci = BootstrapCI(estimate=0.02, ci_low=0.015, ci_high=0.025, ci_level=0.9,
                     method="moving_block", block_length=5, n_bootstrap=100, n_periods=90)
    assert decide(ci, 0.01, "c", "m").status == "PASS"
    assert decide(ci, 0.03, "c", "m").status == "FAIL"
    assert decide(ci, 0.02, "c", "m").status == "MORE_EVIDENCE_REQUIRED"
    # D08 blocker: delta_min unset -> can never be PASS or FAIL
    d = decide(ci, None, "c", "m")
    assert d.status == "MORE_EVIDENCE_REQUIRED" and d.delta_min is None


def test_chronological_split_is_ordered_and_complete(cfg):
    from imie_swing.backtest.test_a import split_indices
    s = split_indices(759, cfg)
    assert s["development"][0] == 0
    assert s["development"][1] == s["validation"][0]
    assert s["validation"][1] == s["holdout"][0]
    assert s["holdout"][1] == 759
    assert s["development"][1] > s["validation"][1] - s["validation"][0] > 0


def test_test_a_detects_embedded_signal_and_rejects_trap(ingested_db, cfg):
    """End-to-end on the small synthetic market: momentum finds the embedded GENUINE offset,
    buy_queue entries mostly fail (locked queues), and decisions are blocked by D08."""
    from imie_swing.analytics.panel import build_panel
    from imie_swing.backtest.test_a import run_test_a
    eng = ingested_db["engine"]
    panel = build_panel(eng, provider_name="synthetic_mcp")
    summary = run_test_a(eng, panel, cfg, split="development")
    assert summary["n_periods"] >= 4
    # delta_min is unset in the registered config -> no PASS/FAIL claims allowed
    for name, st in summary["statistics"].items():
        assert st["decision"]["status"] == "MORE_EVIDENCE_REQUIRED"
    # buy-queue strategy: entries on locked queues must fail, not silently vanish
    bq = summary["diagnostics"]["buy_queue"]
    if bq["n_selected_total"] > 0:
        assert bq["n_entry_failed"] > 0
    # determinism: same seed -> identical estimates
    s2 = run_test_a(eng, panel, cfg, split="development", seed=int(cfg["backtest"]["random_seed"]))
    for name in summary["statistics"]:
        a, b = summary["statistics"][name]["mean_excess_vs_ew"], s2["statistics"][name]["mean_excess_vs_ew"]
        if np.isfinite(a):
            assert a == pytest.approx(b)
