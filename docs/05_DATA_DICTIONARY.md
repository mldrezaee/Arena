# 05 — Data Dictionary

Conventions
- **Prices:** Rial (IRR). **Volumes:** shares. **Values:** IRR. **Returns/NCF:** fractions unless marked `_pct`.
- **Timestamps:** UTC ISO-8601 strings. **Market dates:** Gregorian `YYYY-MM-DD` (provider converts Jalali).
- **Missing:** stored as `NULL` (never zero). `NaN` in the panel is the numeric analogue.

## Lineage columns (on every fact table — spec §5.2)

| Column | Meaning |
|---|---|
| `fact_id` | deterministic id of the normalized fact |
| `instrument_id` | stable instrument id (provider `ins_code`) |
| `source_id` | FK to `data_sources` |
| `provider_name` / `provider_version` | MCP provider + version |
| `tool_name` | provider tool that produced the fact |
| `request_timestamp` / `received_timestamp` / `source_timestamp` | call timing + provider's own time |
| `market_date` | trading session date |
| `unit` | declared unit of the fact |
| `validation_status` / `verification_status` | RAW / NORMALIZED / VALIDATED / VERIFIED / UNVERIFIED … |
| `confidence` | reserved (population-level confidence lives on screening results) |
| `raw_payload_hash` | SHA-256 of the source row |
| `schema_version` | normalization schema version |

## Core data tables

### `instruments`
`instrument_id` (PK, stable), `symbol`, `name`, `name_en`, `isin`, `market` (TSE/IFB/…), `market_raw` (provider value preserved), `board`, `instrument_kind`, `sector`, `sector_code`, `sub_sector`, `listing_date`, `delisting_date`, `trading_status`, `active`, `raw_payload_hash`, `first_seen_at`, `last_seen_at`.

### `market_quotes` (from `quote`)
`last_price`, `close_price`, `yesterday_close`, `open_price`, `high_price`, `low_price`, `volume`, `value`, `trades`, `vwap`, `upper_limit`, `lower_limit`, `at_upper_limit`, `at_lower_limit`, `avg_volume`, `shares_outstanding`, `market_cap`, `status_code`, `status_title`, `units`.

### `price_history` (from `price_history`; raw `adjusted=False` and back-adjusted `adjusted=True` kept separate)
`market_date`, `adjusted`, `open`, `high`, `low`, `close`, `last`, `volume`, `value`, `trades`, `change_pct`. Unique on `(instrument_id, market_date, adjusted, provider_name)`.

### `investor_activity` (from `real_legal_flow`)
`real_buy_value`, `real_sell_value`, `real_buy_count`, `real_sell_count`, `total_trade_value`, `ncf`, `real_buyer_power`, `denominator_source` ∈ {`closing_info_value`, `sum_sides_real_only`, `zero_activity`, `MISSING`}.
**NCF formula:** `(real_buy_value − real_sell_value) / total_trade_value`. Distinguishes zero activity (`zero_activity`, ncf NULL) from missing data (`MISSING`, ncf NULL) — spec §9.3.

### `orderbook_snapshots` (from `order_book`)
`best_bid`, `best_ask`, `spread`, `spread_pct`, `total_bid_volume`, `total_ask_volume`, `imbalance`, `queue_state` (buy_queue/sell_queue/NULL), `queue_volume`, `queue_value`, `upper_limit`, `lower_limit`, `levels_json` (full 5-level book).

### `orderbook_states` (from `order_book_history`)
Provider-reconstructed timeline: `state_time`, `best_bid`, `best_ask`, `queue_state`, `queue_volume`, `levels_json`, `reconstruction_version`, `reconstruction_ok`. Labelled as provider reconstruction, not independent.

### `orderbook_events`
Raw delta events (when a delta feed is captured): `event_ref`, `event_time`, `side`, `level`, `price`, `volume`, `orders`. Used for T07 independent reconstruction (currently empty → T07 NOT_TESTABLE).

### `trade_ticks` (from `trades`)
`tick_time`, `tick_index`, `price`, `volume`, `value`, `is_cancelled`.

### `codal_filings`
`tracing_no`, `symbol`, `company`, `title`, `letter_code`, `published_jalali`, `sent_jalali`, `under_supervision`, `url_page`, `url_pdf`.

### `raw_market_data` (append-only, immutable)
Every provider call (success or failure): `provider_name`, `provider_version`, `tool_name`, `arguments_json`, `request_timestamp`, `received_timestamp`, `latency_ms`, `success`, `error_message`, `raw_payload_json`, `raw_payload_hash`, `prev_chain_hash`, `chain_hash`.

### `validation_tests`
`validation_id`, `test_code` (T01–T10), `run_label`, `status` (PASS/FAIL/NOT_TESTABLE/NOT_APPLICABLE), `summary`, `n_checked`, `n_failed`, `evidence_json`, `dataset_label`, `rule_version`.

### `source_reconciliation`
`instrument_id`, `field`, `market_date`, `provider_a/b`, `value_a/b`, `unit_a/b`, `abs_diff`, `rel_diff`, `tolerance_rel`, `outcome` (MATCH/MISMATCH/UNIT_MISMATCH/ONE_SIDED), `detail`.

### `universe_versions` / `universe_membership`
`version`, `effective_date`, `selection_version`, `criteria_json`, `included_count`, `excluded_count`, `calibration_status`; membership rows carry `included`, `exclusion_reason`, `metrics_json`.

## Analytical tables

### `factor_definitions`
`factor_code`, `name`, `family`, `formula_text`, `unit`, `lookback_days`, `missing_data_rule`, `normalization`, `benchmark`, `weight`, `version`.

### Factor model (initial, total 90 — NOT renormalized)
| Code | Name | Weight | Formula (deterministic) | Missing rule |
|---|---|---|---|---|
| `F_NCF` | Net ownership transfer | 25 | mean NCF over last 5 sessions | NO_SCORE if <3 of 5 days reported |
| `F_DEMAND` | Demand quality | 20 | 0.5·z(rel_vol₅/₆₀) + 0.3·z(sign(Δ)·min(rel_vol,5)) + 0.2·z(consistency) | NO_SCORE if <20 rel-vol obs |
| `F_TECH` | Technical structure | 20 | mean percentile of {mom5, close-in-range, trend consistency, breakout vs 20-day high} | NO_SCORE if <2 parts |
| `F_RS` | Relative strength | 10 | mom5 − equal-weighted eligible-universe mom5 | NO_SCORE if mom5 unavailable |
| `F_RISK` | Supply & event risk (higher=safer) | 15 | −[0.6·pct(lock_probability) + 0.4·spike_flag] | NO_SCORE if lock window empty |

### `factor_values`
Per (run, instrument, factor): `raw_value`, `normalized_score` (cross-sectional percentile), `weighted_contribution` (= score × weight), `missing_data`.

### `screening_runs` / `screening_results` / `gate_results`
- Run: `run_id`, `decision_timestamp`, `market_date`, `universe_version`, `rule_version`, `model_version`, `gate_rule_version`, `data_quality_status`, counts, `mode` (`demo_synthetic`/`live_provider`), `evidence_hash`.
- Result: `rank`, `total_score`, `score_components_json`, `raw_factor_values_json`, `gate_passed`, `confidence`, `final_status`, `status_reason`.
- Gate: `gate_code` G01–G06, `passed`, `reason`, `inputs_json`, `rule_version`, `gate_timestamp`.

### `prediction_log`
Immutable per-candidate record: `run_id`, `decision_timestamp`, `market_date`, `universe_version`, `source_versions_json`, `data_snapshot_refs_json`, `data_quality_status`, `gate_results_json`, `factor_values_json`, `factor_weights_json`, `scores_json`, `rank`, `instrument_id`, `symbol`, `candidate_status`, `risk_results_json`, `rule_version`, `model_version`, `llm_interpretation_version`, `evidence_hash`, `prev_chain_hash`, `chain_hash`.

## Testing / pilot tables
`experiment_registry`, `test_protocol_versions`, `backtest_runs`, `backtest_trades`, `backtest_metrics`, `benchmark_results`, `statistical_tests`, `confidence_intervals`, `paper_portfolios`, `paper_positions`, `paper_orders` (simulated only), `execution_events`, `locked_positions`, `portfolio_risk_snapshots`, `risk_events`.

## Audit tables
`system_events` (chained), `data_quality_events`, `model_change_log`, `access_log`, `prediction_log`.
