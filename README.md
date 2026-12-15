# IMIE Short-Term Swing

Research, screening and paper-trading **decision-support** module for the Tehran Stock Exchange (TSE) and Iran Fara Bourse (IFB), 1–5 day horizon (primary: 5 trading days).

> **Not investment advice. Research watchlist only. No automated trading. No order-placement capability exists in this codebase. Initial pilot = simulation / paper only.**

## Status at a glance

| Item | State |
|---|---|
| IMIE reuse | IMIE codebase not present in this checkout (see `docs/01_IMIE_INSPECTION_REPORT.md`) |
| MCP providers | `iran-bourse-mcp` 0.6.0 (47 tools) ∥ `tsetmc-mcp` 0.2.3 (8 tools) — installed & enumerated |
| Live market data | **BLOCKED** — TSETMC/Codal TLS-reset from this environment (Iranian-IP restriction). No live data fabricated. |
| Pipeline validation | Full pipeline run on a **clearly-labelled SYNTHETIC** market (T01–T06,T08–T10 PASS; T07 NOT_TESTABLE) |
| Historical Test A | Run on 3 chronological splits on synthetic data (see `docs/11_TEST_A_RESULTS.md`) |
| Economic verdict | **None possible yet** — δ_min (D08) unset ⇒ every decision is `MORE_EVIDENCE_REQUIRED` |
| Release classification | `DATA_PILOT_READY` on synthetic data only — **not** PAPER_EXECUTION_READY |

## Quick start

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install uv && uv pip install -r requirements.txt
# build the synthetic demo DB (reproducible, seed 42) and run everything
PYTHONPATH=src .venv/bin/python scripts/build_demo.py
PYTHONPATH=src .venv/bin/python -m imie_swing.cli status
PYTHONPATH=src .venv/bin/python -m imie_swing.cli dashboard --host 0.0.0.0 --port 8080
PYTHONPATH=src .venv/bin/python -m pytest -q          # 33 tests
```

## CLI (Phase commands)

| Command | Purpose |
|---|---|
| `init-db` | create schema + seed data sources |
| `diagnose` | provider doctor + tool discovery → `mcp_providers`, `mcp_tool_registry` |
| `validate` | run T01–T10 → `validation_tests` |
| `demo-ingest` | build the SYNTHETIC demo dataset |
| `screen` | deterministic screening → watchlist + prediction log |
| `test-a` | Historical Test A on a split |
| `portfolio` | Track C integrated portfolio simulation |
| `dashboard` | read-only operator dashboard |
| `status` | compact status report |

## Architecture

```
Sources → Adapters → Immutable Raw (hash-chained) → Normalize → Validate (T01–T10) → Reconcile
       → Panel → Gates G01–G06 (+risk/reward) → Factors → Scoring/Ranking → Risk Engine
       → Candidate Selection → LLM Interpretation/Red Team → Watchlist + Dashboard
```
See `docs/02_ARCHITECTURE.md`, `docs/05_DATA_DICTIONARY.md`, `docs/12_TEST_REGISTRATION.md`.

## Guarantees encoded in code (and tested)
- No order placement capability (`test_no_trading_capability_exists`).
- Look-ahead guard: mutating future data leaves past signals unchanged.
- Deterministic factors/gates/scores; same input + rule version ⇒ identical result.
- Missing data stored as NULL, never zero-filled.
- Append-only raw store with SHA-256 hash chain (tamper > verification fails).
- δ_min (D08) unset ⇒ cannot emit PASS or FAIL.

## Documents
- `docs/01_IMIE_INSPECTION_REPORT.md` — Phase 0 inventory (what existed, what didn't)
- `docs/02_ARCHITECTURE.md` — target architecture + reuse boundary
- `docs/03_MCP_PROVIDER_EVALUATION.md` — provider comparison, install results, exact commands
- `docs/04_DECISION_REGISTER.md` — D01–D10 status
- `docs/05_DATA_DICTIONARY.md` — tables, fields, factor formulas
- `docs/11_TEST_A_RESULTS.md` — synthetic Test A results (dev/val/holdout)
- `docs/12_TEST_REGISTRATION.md` — pre-registration
- `docs/13_RUNBOOK_INSTALL_OPERATE.md` — install/operate/backup/recovery
- `docs/14_RED_TEAM_REVIEW.md` — Red Team findings
- `docs/15_PILOT_AND_OPERATIONS.md` — pilot/safety/paper design
- `docs/16_RELEASE_READINESS_AND_MANAGEMENT_SUMMARY.md` — release readiness + management Q&A
- `reports/` — generated evidence reports (validation, source health, screening, statistical tests)
