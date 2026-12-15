"""Determinism, gate, factor and scoring tests."""
import numpy as np
import pytest


def test_factor_weights_total_90_not_renormalized():
    from imie_swing.analytics.factors import WEIGHTS, WEIGHT_TOTAL
    assert WEIGHTS == {"F_NCF": 25.0, "F_DEMAND": 20.0, "F_TECH": 20.0, "F_RS": 10.0, "F_RISK": 15.0}
    assert WEIGHT_TOTAL == 90.0          # intentionally NOT 100


def test_gates_are_deterministic(small_panel, cfg):
    from imie_swing.analytics.gates import GateRules, evaluate_gates
    rules = GateRules.from_config(cfg)
    o1 = evaluate_gates(small_panel, 70, rules)
    o2 = evaluate_gates(small_panel, 70, rules)
    for code in ("G01", "G02", "G03", "G04", "G05", "G06"):
        assert np.array_equal(o1.gates[code], o2.gates[code])
    assert np.array_equal(o1.passed, o2.passed)


def test_factors_deterministic_and_weights_scale(small_panel, cfg):
    from imie_swing.analytics.factors import compute_factors, score_cross_section
    from imie_swing.analytics.gates import GateRules, evaluate_gates
    g = evaluate_gates(small_panel, 70, GateRules.from_config(cfg))
    f1 = compute_factors(small_panel, 70, g.passed)
    f2 = compute_factors(small_panel, 70, g.passed)
    for k in f1.raw:
        assert np.allclose(f1.raw[k], f2.raw[k], equal_nan=True)
    s1 = score_cross_section(f1)
    s2 = score_cross_section(f2)
    assert np.allclose(s1["total"], s2["total"], equal_nan=True)
    # weighted contributions never exceed the declared weights; total <= 90
    for code, contrib in s1["contributions"].items():
        finite = contrib[np.isfinite(contrib)]
        if len(finite):
            assert finite.max() <= 25.0 + 1e-9
    finite_tot = s1["total"][np.isfinite(s1["total"])]
    if len(finite_tot):
        assert finite_tot.max() <= 90.0 + 1e-9


def test_no_lookahead_future_prices_do_not_change_past_signal(small_panel, cfg):
    """Changing data after date t must NOT change gates/factors/scores computed at t."""
    from imie_swing.analytics.factors import compute_factors, score_cross_section
    from imie_swing.analytics.gates import GateRules, evaluate_gates
    rules = GateRules.from_config(cfg)
    t = 50
    g_before = evaluate_gates(small_panel, t, rules)
    f_before = compute_factors(small_panel, t, g_before.passed)
    s_before = score_cross_section(f_before)

    # mutate every price/volume/value/NCF strictly AFTER t
    p = small_panel
    saved = (p.close.copy(), p.high.copy(), p.low.copy(), p.open_.copy(), p.volume.copy(), p.value.copy(), p.ncf.copy())
    p.close[t + 1:] *= 1.37
    p.high[t + 1:] *= 1.37
    p.low[t + 1:] *= 0.71
    p.open_[t + 1:] *= 0.88
    p.volume[t + 1:] *= 3.1
    p.value[t + 1:] *= 5.5
    p.ncf[t + 1:] = -0.9
    try:
        g_after = evaluate_gates(p, t, rules)
        f_after = compute_factors(p, t, g_after.passed)
        s_after = score_cross_section(f_after)
        for code in ("G01", "G02", "G03", "G04", "G05", "G06"):
            assert np.array_equal(g_before.gates[code], g_after.gates[code])
        for k in f_before.raw:
            assert np.allclose(f_before.raw[k], f_after.raw[k], equal_nan=True), f"look-ahead in {k}"
        assert np.allclose(s_before["total"], s_after["total"], equal_nan=True)
    finally:
        (p.close, p.high, p.low, p.open_, p.volume, p.value, p.ncf) = saved


def test_t1_entry_is_not_t_close():
    """The entry model must use T+1 open, never T close (spec 11.3)."""
    from imie_swing.analytics.backtest import CostModel, ExecConfig, simulate_trade
    from imie_swing.analytics.panel import Panel
    import numpy as np
    n_d, n_s = 30, 1
    close = np.full((n_d, n_s), 1000.0)
    close[11:, :] = 1100.0            # huge gap-up on T+1
    open_ = close.copy()
    open_[11, 0] = 1050.0
    p = Panel(dates=[f"d{i:02d}" for i in range(n_d)], date_index={f"d{i:02d}": i for i in range(n_d)},
              symbols=["I0"], symbol_index={"I0": 0}, close=close, open_=open_, high=close * 1.01,
              low=close * 0.99, last=close.copy(), volume=np.full((n_d, n_s), 1e5),
              value=close * 1e5, trades=np.full((n_d, n_s), 100.0), ncf=np.zeros((n_d, n_s)),
              queue_state=np.full((n_d, n_s), "", dtype=object), status=np.full((n_d, n_s), "TRADING", dtype=object))
    p.meta = {"symbol": ["S0"], "name": ["c"], "market": ["TSE"], "industry": ["I"], "board": ["b"]}
    tr = simulate_trade(p, 0, 10, CostModel("c", 0, 0, 0, 0), ExecConfig("e"))
    assert tr["outcome"] == "CLOSED"
    assert tr["detail"]["raw_open"] == pytest.approx(1050.0)   # T+1 open, not T close (1000)
    assert tr["entry_date"] == "d11"


def test_locked_buy_queue_blocks_entry():
    from imie_swing.analytics.backtest import CostModel, ExecConfig, simulate_trade
    from imie_swing.analytics.panel import Panel
    import numpy as np
    n_d = 30
    close = np.full((n_d, 1), 1000.0)
    p = Panel(dates=[f"d{i:02d}" for i in range(n_d)], date_index={f"d{i:02d}": i for i in range(n_d)},
              symbols=["I0"], symbol_index={"I0": 0}, close=close, open_=close.copy(), high=close,
              low=close, last=close.copy(), volume=np.full((n_d, 1), 1e5), value=close * 1e5,
              trades=np.full((n_d, 1), 100.0), ncf=np.zeros((n_d, 1)),
              queue_state=np.full((n_d, 1), "", dtype=object), status=np.full((n_d, 1), "TRADING", dtype=object))
    p.meta = {"symbol": ["S0"], "name": ["c"], "market": ["TSE"], "industry": ["I"], "board": ["b"]}
    p.queue_state[11, 0] = "buy_queue"
    tr = simulate_trade(p, 0, 10, CostModel("c", 0, 0, 0, 0), ExecConfig("e"))
    assert tr["outcome"] == "ENTRY_FAILED"


def test_censored_locked_exit_is_recorded_not_dropped():
    from imie_swing.analytics.backtest import CostModel, ExecConfig, simulate_trade
    from imie_swing.analytics.panel import Panel
    import numpy as np
    n_d = 40
    close = np.full((n_d, 1), 1000.0)
    vol = np.full((n_d, 1), 1e5)
    vol[15:, 0] = 0.0                 # no trading from index 15 onward -> exit never executable
    p = Panel(dates=[f"d{i:02d}" for i in range(n_d)], date_index={f"d{i:02d}": i for i in range(n_d)},
              symbols=["I0"], symbol_index={"I0": 0}, close=close, open_=close.copy(), high=close,
              low=close, last=close.copy(), volume=vol, value=close * vol,
              trades=np.full((n_d, 1), 100.0), ncf=np.zeros((n_d, 1)),
              queue_state=np.full((n_d, 1), "", dtype=object), status=np.full((n_d, 1), "TRADING", dtype=object))
    p.meta = {"symbol": ["S0"], "name": ["c"], "market": ["TSE"], "industry": ["I"], "board": ["b"]}
    tr = simulate_trade(p, 0, 10, CostModel("c", 0, 0, 0, 0), ExecConfig("e", max_exit_delay_days=5))
    assert tr["outcome"] == "CENSORED_LOCKED"
    assert tr["locked_days"] >= 1


def test_gate_rejection_cannot_be_restored_by_score(small_panel, cfg):
    from imie_swing.analytics.gates import GateRules, evaluate_gates
    # make symbol 0 fail G03 by collapsing its traded value
    p = small_panel
    saved = p.value[:, 0].copy()
    p.value[:, 0] = 1.0
    try:
        g = evaluate_gates(p, 70, GateRules.from_config(cfg))
        assert not g.gates["G03"][0]
        assert not g.passed[0]
    finally:
        p.value[:, 0] = saved


def test_statuses_vocabulary_exact():
    from imie_swing.analytics.screening import STATUSES
    assert set(STATUSES) == {"RESEARCH_WATCHLIST", "ENTRY_REVIEW", "REJECTED",
                             "INSUFFICIENT_DATA", "EXECUTION_BLOCKED", "RISK_BLOCKED"}
