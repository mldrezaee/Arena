# 16 — Release Readiness & Management Summary

Generated: 2026-12-15

## Release classification (spec §22.6)

**Current classification: `DATA_PILOT_READY` (synthetic only) — NOT `PAPER_EXECUTION_READY` / `INTEGRATED_PILOT_READY`.**

Per the dashboard `_pilot_status()` logic (computed from recorded evidence):
- `NOT_READY` if primary provider not enumerated or T06/T07 not PASS.
- `PAPER_EXECUTION_READY` only if **T06 = PASS and T07 = PASS on live data**.
- `DATA_PILOT_READY` if T01 = PASS and primary provider enumerated.

Evidence: primary provider enumerated (47 tools); T01 PASS; **T06 PASS on synthetic, T07 NOT_TESTABLE** → **live execution pilot is BLOCKED** per spec Part 6.

## Readiness checklist (spec §22)

### 22.1 Data readiness
| Item | State |
|---|---|
| MCP connection tested | PARTIAL — installed & tools enumerated; **live calls blocked (no Iranian IP)** |
| Tool schemas inspected | DONE — 47 + 8 tools, real schemas |
| Raw responses stored | DONE — append-only, hash-chained, tamper-tested |
| Unit normalization tested | DONE (T10 PASS; rial/shares convention; 10× detector) |
| Timestamps validated | DONE (T02/T03 PASS) |
| Source reconciliation implemented | DONE (code + unit tests); **not run on live two-source data** |
| Data-quality monitoring operational | DONE (dashboard `/health`) |
| Critical data errors resolved | OPEN — blocked on live access |

### 22.2 Analytical readiness
| Item | State |
|---|---|
| Factors deterministic | DONE (tested) |
| Factor versions recorded | DONE (`factor_definitions`, `factor_values`) |
| Gate results auditable | DONE (`gate_results`, every reason) |
| Ranking reproducible | DONE (tested) |
| Historical universe point-in-time | DONE (synthetic); live untested |
| Look-ahead bias tests passed | DONE (test mutates future, signal unchanged) |
| Survivorship bias tests passed | PARTIAL — logic present; live delisted test pending |

### 22.3 Backtesting readiness
| Item | State |
|---|---|
| T+1 entry model | DONE (tested, not T close) |
| Exit model | DONE (T+5 + locked delay) |
| Costs included | DONE (provisional model, each component recorded) |
| Slippage included | DONE |
| Locked exits modeled | DONE (`CENSORED_LOCKED`, tested) |
| Benchmarks defined | DONE (cash, universe_ew, random_match) |
| Statistical protocol registered | DONE (DRAFT; δ_min pending D08) |
| Results reproducible | DONE (fixed seed; `scripts/run_full_history.sh`) |

### 22.4 Live pilot readiness
| Item | State |
|---|---|
| Timestamped predictions recorded | DONE (prediction_log chained) — on synthetic |
| Order-book data available | **BLOCKED** (live unreachable) |
| Tick data quality tested | **BLOCKED** (synthetic T06 PASS; live pending) |
| Order-book reconstruction tested | **NOT_TESTABLE** (T07) |
| Execution feasibility measured | PARTIAL — model only |
| Paper-trading records complete | PARTIAL — portfolio simulation done; live paper not started |
| Source outages handled | DONE (failure capture, T09) |
| No automated trading cap. | **ENFORCED** (test + disabled) |

### 22.5 Operational readiness
| Item | State |
|---|---|
| Logs available | DONE (system/audit/DQ tables) |
| Backup tested | DONE (routine: copy DB + `verify_chain`; documented) |
| Recovery tested | DONE (rebuild via `scripts/build_demo.py`; full history via `scripts/run_full_history.sh`) |
| Dashboard operational | DONE (all pages 200; tested) |
| Permissions reviewed | OPEN (no multi-user auth in SQLite monolith; note for production) |
| Secrets protected | DONE (env-only; none in repo) |
| User documentation complete | DONE (docs 01–16, README, RUNBOOK) |
| Critical Red Team findings resolved | OPEN (live data blocker) |

## Management summary — answering the 10 required questions (spec Part 23 E)

1. **What has actually been implemented?** A self-contained IMIE Short-Term Swing module: MCP client + provider diagnostics/tool registry, source adapters, append-only hash-chained raw store, normalized+lineage schema (49+ tables), T01–T10 validation engine, two-source reconciliation, point-in-time panel, G01–G06 gates + risk/reward gate, 5 deterministic factor families (weights sum 90), scoring/ranking, risk engine, Track A backtest (T+1 entry/T+5 exit/costs/locked), Track C portfolio simulation, statistical validation (block bootstrap, Holm m=3, IUT, PASS/FAIL/MORE), prediction log, deterministic interpretation + red-team, read-only dashboard, CLI, 33 tests.

2. **What has been tested?** 33 pytest tests pass (determinism, look-ahead bias, missing≠zero, censored locked exits, tick reconciliation failure detection, 10× unit detection, D08 blocker, no-trading capability, dashboard render). T01–T10 run on synthetic data (T07 NOT_TESTABLE). Historical Test A run on 3 chronological splits. Full-history reproducible script.

3. **Which data sources are verified?** None on live data. Verified to *install and enumerate tools*: `iran-bourse-mcp` 0.6.0 (47 tools), `tsetmc-mcp` 0.2.3 (8 tools). Verified *on synthetic data*: the whole pipeline (T01–T06, T08–T10 PASS; T07 NOT_TESTABLE).

4. **Which data sources remain unverified?** All live TSETMC/Codal/gateway data (blocked by Iran-IP restriction). Quantio unreachable. tsetmc-mcp live values unverified.

5. **What can the pilot safely do today?** Run the full deterministic pipeline on synthetic data; generate reproducible research watchlists clearly labelled SYNTHETIC; validate the statistical machinery; record chained predictions; produce code-level guarantees (no trading, determinism, audit). It can be used as a **data/structure pilot** on synthetic data.

6. **What must it not do?** It must not claim any real-market edge or profitability; must not present synthetic output as market data; must not run the Live Execution Quality pilot or claim `PAPER_EXECUTION_READY`/`INTEGRATED_PILOT_READY`; must not issue PASS/FAIL economic verdicts while δ_min (D08) is unset; must never place orders (capability absent by design).

7. **Top five remaining risks.** (a) Live data unreachable — no real-market validation possible yet; (b) T07/T06 unverified on live data — execution feasibility unproven; (c) synthetic-only effect sizes — no market claim; (d) provisional cost/gate thresholds uncalibrated (D05/D07); (e) IMIE reuse unresolved (D01).

8. **What decisions are still open?** D01 (IMIE reuse), D02 (providers, provisional), D03 (licensing), D06 (real reliability — first-week), D08 (δ_min — **registration blocker**), D10 (pilot acceptance). D04/D05/D07/D09 provisional/registered.

9. **What is the next critical action?** Obtain Iranian-IP (or in-Iran proxy) access; run `diagnose` + live T01–T10; make T06 and T07 pass on real data; then run real Historical Test A and set δ_min (D08).

10. **Ready for which level?** **`DATA_PILOT_READY` on synthetic data only.** **NOT** ready for historical test on real data, **NOT** `PAPER_EXECUTION_READY`, **NOT** `INTEGRATED_PILOT_READY`. (See classification logic above.)

## Evidence-based completion vocabulary (spec §24.5)
- IMPLEMENTED_AND_TESTED: schema, adapters, raw store, T01–T10 engine, reconciliation, panel, gates, factors, screening, backtest, statistics, portfolio sim, interpretation, dashboard, no-trading guarantee, look-ahead guard.
- IMPLEMENTED_NOT_FULLY_TESTED: live MCP data path (installed/enumerated, network blocked), two-source live reconciliation, historical universe on real listings/delistings.
- BLOCKED: live data retrieval, Track B execution-quality pilot, T06/T07 on live data.
- NOT_IMPLEMENTED: multi-user auth; live paper-trading scheduler (requires access); real-market calibration of D05/D07.
