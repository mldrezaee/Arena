# 02 — Target Architecture & Reuse Boundary

## 1. Logical architecture (as implemented)

```
DATA SOURCES
  ├─ TSETMC (cdn.tsetmc.com)  ─┐
  ├─ Codal (search.codal.ir)  ─┤ unreachable from this sandbox (Iran-IP restriction)
  ├─ TSE gateway (webgw.tse.ir)┤
  └─ demo_synthetic fixture ───┘ (same payload shape; clearly labelled SYNTHETIC)
        │
        ▼
SOURCE ADAPTERS  (imie_swing/providers/)
  mcp_client.py   real MCP stdio client (official SDK; tools/list + call_tool)
  registry.py     doctor + tool discovery → mcp_providers / mcp_tool_registry
  adapters.py     provider payload → raw capture → normalized rows (lineage preserved)
  rawstore.py     append-only, SHA-256 + hash-chained raw_market_data
  fixture_provider.py  SYNTHETIC market with embedded signals/traps (tests only)
        │
        ▼
IMMUTABLE RAW DATA        raw_market_data (never updated)
        │
        ▼
NORMALIZATION             market_quotes, price_history, investor_activity,
                          orderbook_snapshots, orderbook_states, trade_ticks,
                          codal_filings, normalized_market_data (long table, field-level)
        │
        ▼
DATA VALIDATION           validate/engine.py  → T01–T10 → validation_tests + data_quality_events
        │
        ▼
VERIFICATION / RECONCILIATION   validate/reconciliation.py → source_reconciliation
        │
        ▼
ANALYTICAL ENGINES        analytics/panel.py     point-in-time dense Panel
                          analytics/gates.py     G01–G06 (gate_results)
                          analytics/factors.py   F_NCF, F_DEMAND, F_TECH, F_RS, F_RISK
                          analytics/screening.py risk/reward gate, ranking, statuses, prediction_log
                          analytics/backtest.py  T+1 entry, T+5 exit, costs, CENSORED_LOCKED
                          analytics/strategies.py momentum / buy_queue / random + benchmarks
                          backtest/statistics.py  block bootstrap, Holm(m=3), IUT, PASS/FAIL/MORE
                          backtest/portfolio.py   Track C portfolio simulation
        │
        ▼
DETERMINISTIC FACTORS → GATING → SCORING & RANKING → RISK ENGINE → CANDIDATE SELECTION
        │
        ▼
LLM INTERPRETATION / RED TEAM   llm/interpreter.py (deterministic template; no numeric invention)
        │
        ▼
WATCHLIST & DASHBOARD     dashboard/app.py (Flask, read-only)
```

## 2. Module map

| Path | Responsibility |
|---|---|
| `src/imie_swing/util/` | canonical JSON, SHA-256, hash chain, Tehran/UTC time, config loader (TOML + env, no secrets in repo) |
| `src/imie_swing/db/` | SQLAlchemy Core schema (49+ tables, spec Part 17), session helper, source seeding |
| `src/imie_swing/providers/` | MCP client, diagnostics/registry, adapters, raw store, synthetic fixture, collection driver |
| `src/imie_swing/validate/` | T01–T10 validation engine, two-source reconciliation |
| `src/imie_swing/analytics/` | panel, gates, factors, screening, backtest, strategies |
| `src/imie_swing/backtest/` | Test A runner, statistical validation, portfolio simulation |
| `src/imie_swing/llm/` | deterministic interpretation template + red-team checks |
| `src/imie_swing/dashboard/` | read-only Flask operator dashboard |
| `src/imie_swing/cli.py` | phase commands (`init-db`, `diagnose`, `validate`, `screen`, `test-a`, `portfolio`, `dashboard`, `status`) |
| `config/swing.toml` | non-secret runtime configuration; all thresholds labelled PROVISIONAL |
| `scripts/` | demo DB builder, full-history reproducible runner, report generator |
| `tests/` | 33 pytest tests incl. look-ahead bias and no-trading-capability tests |

## 3. Reuse boundary (for a future IMIE merge)

The module is built as a **modular monolith** per spec §3.3. It deliberately **does not** assume or import any IMIE internal API. When a real IMIE is supplied, the following are the intended reuse seams (data contracts, all via the shared database):

| IMIE concern | Reuse seam in this module |
|---|---|
| Source registry | `data_sources`, `mcp_providers`, `mcp_tool_registry` |
| Raw storage / lineage | `raw_market_data` (append-only, hash-chained) + `*_lineage()` columns on every fact table |
| Instrument master | `instruments` (stable `instrument_id` = provider `ins_code`, with `symbol`, `isin`, market/board/industry) |
| Market calendar | `market_calendar` (populated from observed trading days; not guessed) |
| Normalization / validation | `validate/` engine + `validated_market_data` |
| Logging / audit | `system_events`, `access_log`, `model_change_log`, `data_quality_events` |
| Backtesting | `backtest/*`, `experiment_registry`, `test_protocol_versions` |

**Not reused by design:** any longer-term fundamental/valuation scoring (spec §3.3). The 1–5 day horizon uses only short-horizon microstructure and price factors.

## 4. Non-negotiable guarantees encoded in code

- **No trading capability exists.** A test (`test_no_trading_capability_exists`) scans the package for any order-placement symbol and fails if found. `config.system.trading_automation = "DISABLED"`.
- **Determinism.** Factors, gates and scores are pure functions of `(panel, t, rules)`; a test mutates all data after `t` and asserts the signal at `t` is unchanged (look-ahead guard).
- **Missing ≠ zero.** Adapters coerce absent fields to `None`; tests assert NULLs are preserved.
- **Append-only raw store with tamper detection.** `RawStore.verify_chain()` recomputes the chain; a tampered row breaks verification (tested).

## 5. Persistence choices

- **SQLite** implemented (zero external dependency; works in this sandbox). Schema is written in SQLAlchemy Core and is portable to **PostgreSQL** (the spec's preference if part of IMIE) by changing the engine URL — types used (`Integer, Float, String, Text, Boolean`) are portable. `raw_market_data.arguments_json`/`raw_payload_json` are `Text` (JSON) for portability.
- Timestamps: UTC ISO-8601 strings. Market dates: Gregorian ISO `YYYY-MM-DD` exactly as the provider returns (provider converts Jalali).
