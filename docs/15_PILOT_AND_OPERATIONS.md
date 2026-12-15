# 15 — Pilot Plan, Safety Controls & Paper-Trading Design

## Operating modes (config `[system]`)
- `research_pilot` (default): deterministic screening + evidence reports; no orders.
- `paper`: paper trading only — simulated fills against recorded order-book/queue data.
- `historical_backtest`: Test A runner on the panel.

**Trading automation is disabled. No order-placement symbol exists in the package (enforced by test).**

## Track structure (spec Part 2.2) — kept independent
- **Track A — Historical Signal Quality:** done on synthetic data (see 11); real run pending live data.
- **Track B — Live Execution Quality Pilot:** **BLOCKED** — needs live order-book/tick access; requires T06 & T07 PASS first.
- **Track C — Integrated Portfolio Simulation:** implemented (`backtest/portfolio.py`); synthetic run in `var/demo_build_summary.json`.

Results of A, B, C are reported separately; a positive in one never implies another.

## Daily pilot loop (once live data is available)
1. Collect quotes, order book (5-level), real/legal flow, ticks (bounded, rate-limited via `collection.py`).
2. Run `validate` (T01–T10) → store; any critical data error suspends affected signals.
3. Run `screen` → watchlist ≤10, entry-review ≤3, statuses, prediction log.
4. Capture order-book snapshots/events for candidates; measure queue persistence, depth, slippage vs model.
5. Paper-simulate intended orders; record fills/failures/locked exits; compare estimated vs observed.
6. Daily source-health + weekly red-team report; monthly blind operational review at month 6.

## Paper-trading records
`paper_portfolios`, `paper_positions`, `paper_orders` (simulated/blocked only), `execution_events`, `locked_positions`, `portfolio_risk_snapshots`, `risk_events`.

## Safety controls
- `min_candidates = 0` — zero candidates is valid and expected.
- Candidate caps: watchlist ≤10, entry-review ≤3.
- Position sizing deterministic (risk budget / stop distance, capped by max weight & cash reserve).
- Industry concentration cap; cash reserve; locked-position tracking; CENSORED_LOCKED handling.
- Statuses restricted to: RESEARCH_WATCHLIST, ENTRY_REVIEW, REJECTED, INSUFFICIENT_DATA, EXECUTION_BLOCKED, RISK_BLOCKED.

## Go-live gates (must all pass)
T06 PASS + T07 PASS on live data; live reconciliation run; δ_min (D08) set; cost model (D07) validated; release classification advanced to PAPER_EXECUTION_READY / INTEGRATED_PILOT_READY by owner (D10).
