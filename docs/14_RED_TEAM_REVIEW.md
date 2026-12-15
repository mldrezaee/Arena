# 14 — Red Team Review (spec Part 16)

Generated: 2026-12-15 · Reviewer: independent review role (attempts to disprove the system)

Severity: Critical / High / Medium / Low. **Critical blocks release.**

## 16.1 Data Red Team

| Issue | Severity | Evidence | Impact | Required action | Owner |
|---|---|---|---|---|---|
| Live TSETMC/Codal unreachable from this environment | **Critical** | `doctor` 4/4 FAIL (TLS reset); `cdn.tsetmc.com` handshake reset | No live data; Track B (live execution) cannot start; only synthetic data validated | Run on Iranian IP / in-Iran proxy; re-run `diagnose` + T01–T10 live | Data Engineer |
| T07 (order-book reconstruction) NOT_TESTABLE | **High** | `orderbook_events` empty; only provider reconstruction stored | Order-book reliability unproven; **Live Execution Quality Pilot stays blocked** (spec Part 6) | Capture raw delta feed; implement independent reconstruction cross-check | Microstructure |
| T06 PASS only on synthetic ticks | **High** | `validation_tests` T06 on SYNTHETIC | Real tick quality unverified | Run T06 on live ticks; keep pilot blocked until PASS | Data Engineer |
| No live two-source reconciliation executed | **High** | `source_reconciliation` only unit-tested | Provider discrepancies unseen | Reconcile iran-bourse-mcp vs tsetmc-mcp on overlapping symbols once reachable | Data Engineer |
| Unit 10× (rial/toman) confusion risk | Medium | reconciliation `UNIT_MISMATCH` detector unit-tested | Silent 10× error | Enforce `UNIT_MISMATCH` → suspend signal until resolved; never auto-correct | Data Engineer |

## 16.2 Quant Red Team

| Issue | Severity | Evidence | Impact | Required action | Owner |
|---|---|---|---|---|---|
| Results are on synthetic data | **Critical** | `mode=demo_synthetic` everywhere | No real-market edge claim is supportable | Real historical test on live data before any economic claim | Quant |
| Suvivorship bias in live universe | **High** | Historical universe uses point-in-time gates, but delisted/suspended handling untested on real data | Could overstate real returns | Test historical universe against real listings/delistings (schema supports) | Quant |
| Factor weights are unvalidated hypotheses (sum 90) | Medium | `factors.py` WEIGHTS, `calibration_status=PROVISIONAL` | Scoring not calibrated | Freeze weights only after development-data calibration | Quant |
| Multiple testing | Medium | Holm m=3 applied; IUT applied | Family-wise error controlled | Keep Holm; confirm α | Statistical Validation |
| Regime dependence | Medium | Validation split IUT=False | Edge may be regime-specific | Analyse split stability; do not tune on hold-out | Quant |
| Risk/reward gate double-count risk | Low | RR is a gate, not in technical score | None if kept separate | Keep gate-only | Quant |

## 16.3 Execution Red Team

| Issue | Severity | Evidence | Impact | Required action | Owner |
|---|---|---|---|---|---|
| Buy-queue entries non-executable | **High** | buy_queue 100% entry failure (dev) | Queue-based selection cannot be entered | Exclude locked buy queue at entry (G04) — already enforced for momentum | Microstructure |
| Locked-exit capital lock-up | Medium | `CENSORED_LOCKED` path tested (`test_censored_locked_exit_is_recorded_not_dropped`) | Capital trapped | Track lock-up in portfolio sim; model simultaneous lock-ups | Risk |
| Cost/slippage assumptions provisional | Medium | `cost-v0.1.0-PROVISIONAL` | Net returns uncertain | Validate against real commission/tax + fills (D07) | Risk/Quant |
| Intraday queue persistence not modeled in Test A | Medium | close/open model only | Execution optimism possible | Add live order-book persistence from Track B | Microstructure |

## 16.4 Business / Operational Red Team

| Issue | Severity | Evidence | Impact | Required action | Owner |
|---|---|---|---|---|---|
| Dashboard could be mistaken for recommendations | Medium | banner + statuses enforced; test asserts disclaimer present | Misuse risk | Keep disclaimer; statuses only from allowed set | Product |
| Auditability | Low | prediction_log chained; raw store hash-chained + tamper test | Good | Preserve chain; periodic chain verification | Eng |
| Complexity vs data availability | Medium | live data blocked | Cannot run live pilot yet | Resolve D06 access first | Owner |
| IMIE reuse unresolved (D01) | Medium | IMIE absent | Integration path unknown | Provide IMIE materials | Owner |

## Critical findings summary

1. **Live data unreachable** — blocks all live/real-market claims and Track B.
2. **Synthetic-only results** — no real-market economic claim is possible until the real historical test runs.

Both are **environmental/owner dependencies**, not code defects, and are honestly reported. **No release beyond `NOT_READY`/`DATA_PILOT_READY` on synthetic data is justified** until live data flows and T06+T07 pass on real data.

## System-level strengths observed (for balance)
- `test_no_trading_capability_exists` guarantees no order path exists.
- Look-ahead guard test passes (mutating future data leaves signals unchanged).
- Determinism verified (factors/gates/scores reproduce exactly; backtest reproduces with fixed seed).
- D08 blocker enforced in code (cannot emit PASS/FAIL without δ_min).
- Missing-data never zero-filled (adapter + test).
