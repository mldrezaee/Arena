"""IMIE Swing database schema (SQLAlchemy Core metadata).

Entity coverage follows the specification Part 17 (17.1-17.6). All timestamps are
stored as ISO-8601 strings in UTC so they sort lexicographically; market dates are
Gregorian ISO dates (YYYY-MM-DD) exactly as delivered by the provider.
"""
from __future__ import annotations

import sqlalchemy as sa

metadata = sa.MetaData()

# --------------------------------------------------------------------------- helpers

def _ts(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.String(40), nullable=nullable)


def _lineage() -> list[sa.Column]:
    """Mandatory lineage columns (spec 5.2) attached to every fact table."""
    return [
        sa.Column("fact_id", sa.String(64), nullable=False),
        sa.Column("instrument_id", sa.String(64)),
        sa.Column("source_id", sa.Integer, nullable=False),
        sa.Column("provider_name", sa.String(64), nullable=False),
        sa.Column("provider_version", sa.String(32)),
        sa.Column("tool_name", sa.String(64), nullable=False),
        _ts("request_timestamp", nullable=False),
        _ts("source_timestamp"),
        _ts("received_timestamp", nullable=False),
        sa.Column("market_date", sa.String(10)),
        sa.Column("unit", sa.String(16)),
        sa.Column("validation_status", sa.String(20), nullable=False, server_default="RAW"),
        sa.Column("verification_status", sa.String(20), nullable=False, server_default="UNVERIFIED"),
        sa.Column("confidence", sa.Float),
        sa.Column("raw_payload_hash", sa.String(64), nullable=False),
        sa.Column("schema_version", sa.String(20), nullable=False, server_default="v1"),
    ]


def _pk():
    return sa.Column("id", sa.Integer, primary_key=True, autoincrement=True)


# ===========================================================================
# 17.1 Source and instrument entities
# ===========================================================================

data_sources = sa.Table(
    "data_sources", metadata, _pk(),
    sa.Column("name", sa.String(64), nullable=False, unique=True),        # tsetmc_cdn, codal_search, tse_gateway
    sa.Column("kind", sa.String(32), nullable=False),                     # exchange_api | regulator_portal | provider_mcp
    sa.Column("base_url", sa.String(256)),
    sa.Column("license_note", sa.String(512)),
    sa.Column("retention_note", sa.String(512)),
    sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("1")),
    _ts("created_at", nullable=False),
)

mcp_providers = sa.Table(
    "mcp_providers", metadata, _pk(),
    sa.Column("name", sa.String(64), nullable=False, unique=True),
    sa.Column("package_name", sa.String(96)),
    sa.Column("version", sa.String(32)),
    sa.Column("repository_url", sa.String(256)),
    sa.Column("role", sa.String(32), nullable=False),                     # PRIMARY | SECONDARY_COMPARISON | OPTIONAL
    sa.Column("license", sa.String(32)),
    sa.Column("server_name", sa.String(64)),
    sa.Column("status", sa.String(32), nullable=False),                   # INSTALLED | INSTALLATION_FAILED | TOOLS_ENUMERATED | UNREACHABLE
    sa.Column("status_detail", sa.Text),
    sa.Column("diagnostics_json", sa.Text),                               # doctor output, import errors, ...
    sa.Column("install_command", sa.String(256)),
    _ts("first_seen_at", nullable=False),
    _ts("last_checked_at", nullable=False),
)

mcp_tool_registry = sa.Table(
    "mcp_tool_registry", metadata, _pk(),
    sa.Column("provider_name", sa.String(64), nullable=False),
    sa.Column("provider_version", sa.String(32)),
    sa.Column("tool_name", sa.String(96), nullable=False),
    sa.Column("description", sa.Text),
    sa.Column("input_schema_json", sa.Text),
    sa.Column("required_params_json", sa.Text),
    sa.Column("available", sa.Boolean, nullable=False, server_default=sa.text("1")),
    _ts("discovered_at", nullable=False),
    sa.UniqueConstraint("provider_name", "provider_version", "tool_name", name="uq_tool_registry"),
)

instruments = sa.Table(
    "instruments", metadata,
    sa.Column("instrument_id", sa.String(64), primary_key=True),          # stable id: ins_code (provider-stable)
    sa.Column("symbol", sa.String(64), nullable=False),
    sa.Column("name", sa.String(256)),
    sa.Column("name_en", sa.String(256)),
    sa.Column("isin", sa.String(32)),
    sa.Column("market", sa.String(32)),                                   # TSE | IFB (normalized from provider)
    sa.Column("market_raw", sa.String(64)),                               # provider's own value preserved
    sa.Column("board", sa.String(64)),
    sa.Column("instrument_kind", sa.String(32)),                          # stock | fund_unit | right | ...
    sa.Column("sector", sa.String(128)),
    sa.Column("sector_code", sa.String(32)),
    sa.Column("sub_sector", sa.String(128)),
    sa.Column("listing_date", sa.String(10)),
    sa.Column("delisting_date", sa.String(10)),
    sa.Column("trading_status", sa.String(32)),                           # TRADING | SUSPENDED | UNKNOWN
    sa.Column("status_detail", sa.String(256)),
    sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("1")),
    sa.Column("source_id", sa.Integer),
    sa.Column("raw_payload_hash", sa.String(64)),
    _ts("first_seen_at", nullable=False),
    _ts("last_seen_at", nullable=False),
    sa.Index("ix_instruments_symbol", "symbol"),
)

instrument_history = sa.Table(
    "instrument_history", metadata, _pk(),
    sa.Column("instrument_id", sa.String(64), nullable=False, index=True),
    sa.Column("field", sa.String(48), nullable=False),
    sa.Column("old_value", sa.Text),
    sa.Column("new_value", sa.Text),
    sa.Column("effective_date", sa.String(10)),
    sa.Column("source_id", sa.Integer),
    sa.Column("raw_payload_hash", sa.String(64)),
    _ts("recorded_at", nullable=False),
)

market_calendar = sa.Table(
    "market_calendar", metadata, _pk(),
    sa.Column("market_date", sa.String(10), nullable=False, index=True),
    sa.Column("is_trading_day", sa.Boolean, nullable=False),
    sa.Column("session_open", sa.String(8)),
    sa.Column("session_close", sa.String(8)),
    sa.Column("source_id", sa.Integer),
    sa.Column("evidence", sa.String(256)),                                # e.g. 'rows_present_in_market_snapshot'
    _ts("recorded_at", nullable=False),
    sa.UniqueConstraint("market_date", "source_id", name="uq_calendar_date_source"),
)

universe_versions = sa.Table(
    "universe_versions", metadata, _pk(),
    sa.Column("version", sa.String(48), nullable=False, unique=True),     # e.g. U2026-02-01-v0.1.0
    sa.Column("effective_date", sa.String(10), nullable=False),
    sa.Column("selection_version", sa.String(48), nullable=False),
    sa.Column("criteria_json", sa.Text, nullable=False),
    sa.Column("included_count", sa.Integer, nullable=False),
    sa.Column("excluded_count", sa.Integer, nullable=False),
    sa.Column("data_source", sa.String(64), nullable=False),
    sa.Column("calculation_version", sa.String(32), nullable=False),
    sa.Column("calibration_status", sa.String(32), nullable=False),
    sa.Column("notes", sa.Text),
    _ts("created_at", nullable=False),
)

universe_membership = sa.Table(
    "universe_membership", metadata, _pk(),
    sa.Column("universe_version", sa.String(48), nullable=False, index=True),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("included", sa.Boolean, nullable=False),
    sa.Column("exclusion_reason", sa.String(256)),
    sa.Column("metrics_json", sa.Text),                                   # liquidity metrics used for the decision
    _ts("created_at", nullable=False),
)

# ===========================================================================
# 17.2 Data entities
# ===========================================================================

# Append-only raw response store with hash chain. NEVER updated or deleted.
raw_market_data = sa.Table(
    "raw_market_data", metadata, _pk(),
    sa.Column("fact_id", sa.String(64), nullable=False, unique=True),
    sa.Column("provider_name", sa.String(64), nullable=False),
    sa.Column("provider_version", sa.String(32)),
    sa.Column("tool_name", sa.String(64), nullable=False),
    sa.Column("arguments_json", sa.Text, nullable=False),
    sa.Column("source_id", sa.Integer, nullable=False),
    sa.Column("instrument_id", sa.String(64)),
    sa.Column("market_date", sa.String(10)),
    _ts("request_timestamp", nullable=False),
    _ts("received_timestamp", nullable=False),
    _ts("source_timestamp"),
    sa.Column("latency_ms", sa.Integer),
    sa.Column("success", sa.Boolean, nullable=False),
    sa.Column("error_message", sa.Text),
    sa.Column("raw_payload_json", sa.Text),
    sa.Column("raw_payload_hash", sa.String(64), nullable=False),
    sa.Column("prev_chain_hash", sa.String(64)),
    sa.Column("chain_hash", sa.String(64), nullable=False),
    sa.Column("schema_version", sa.String(20), nullable=False, server_default="v1"),
    sa.Index("ix_raw_tool_time", "tool_name", "received_timestamp"),
)

# Generic normalized facts with lineage (5.2). Field-level long table.
normalized_market_data = sa.Table(
    "normalized_market_data", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False, index=True),
    sa.Column("field", sa.String(64), nullable=False),
    sa.Column("raw_value", sa.Text),
    sa.Column("normalized_value", sa.Float),
    sa.Column("normalized_text", sa.Text),
    sa.Index("ix_norm_inst_field_date", "instrument_id", "field", "market_date"),
)

validated_market_data = sa.Table(
    "validated_market_data", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer),
    sa.Column("field", sa.String(64), nullable=False),
    sa.Column("value", sa.Float),
    sa.Column("value_text", sa.Text),
    sa.Column("checks_json", sa.Text),                                    # which checks ran and their outcome
    sa.Index("ix_val_inst_field_date", "instrument_id", "field", "market_date"),
)

source_reconciliation = sa.Table(
    "source_reconciliation", metadata, _pk(),
    sa.Column("instrument_id", sa.String(64)),
    sa.Column("field", sa.String(48), nullable=False),
    sa.Column("market_date", sa.String(10)),
    sa.Column("provider_a", sa.String(64), nullable=False),
    sa.Column("provider_b", sa.String(64), nullable=False),
    sa.Column("value_a", sa.Float),
    sa.Column("value_b", sa.Float),
    sa.Column("unit_a", sa.String(16)),
    sa.Column("unit_b", sa.String(16)),
    sa.Column("abs_diff", sa.Float),
    sa.Column("rel_diff", sa.Float),
    sa.Column("tolerance_rel", sa.Float, nullable=False),
    sa.Column("outcome", sa.String(24), nullable=False),                  # MATCH | MISMATCH | UNIT_MISMATCH | ONE_SIDED
    sa.Column("detail", sa.Text),
    _ts("created_at", nullable=False),
)

market_quotes = sa.Table(
    "market_quotes", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("last_price", sa.Float),
    sa.Column("close_price", sa.Float),
    sa.Column("yesterday_close", sa.Float),
    sa.Column("open_price", sa.Float),
    sa.Column("high_price", sa.Float),
    sa.Column("low_price", sa.Float),
    sa.Column("volume", sa.Float),
    sa.Column("value", sa.Float),
    sa.Column("trades", sa.Float),
    sa.Column("vwap", sa.Float),
    sa.Column("upper_limit", sa.Float),
    sa.Column("lower_limit", sa.Float),
    sa.Column("at_upper_limit", sa.Boolean),
    sa.Column("at_lower_limit", sa.Boolean),
    sa.Column("avg_volume", sa.Float),
    sa.Column("shares_outstanding", sa.Float),
    sa.Column("market_cap", sa.Float),
    sa.Column("status_code", sa.String(16)),
    sa.Column("status_title", sa.String(128)),
    sa.Column("units", sa.String(64)),
    sa.Index("ix_quotes_inst_date", "instrument_id", "market_date"),
)

price_history = sa.Table(
    "price_history", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("adjusted", sa.Boolean, nullable=False, server_default=sa.text("0")),
    sa.Column("open", sa.Float),
    sa.Column("high", sa.Float),
    sa.Column("low", sa.Float),
    sa.Column("close", sa.Float),
    sa.Column("last", sa.Float),
    sa.Column("volume", sa.Float),
    sa.Column("value", sa.Float),
    sa.Column("trades", sa.Float),
    sa.Column("change_pct", sa.Float),
    sa.UniqueConstraint("instrument_id", "market_date", "adjusted", "provider_name", name="uq_price_day"),
)

trade_ticks = sa.Table(
    "trade_ticks", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("tick_time", sa.String(16)),                                # HH:MM:SS Tehran
    sa.Column("tick_index", sa.Integer),
    sa.Column("price", sa.Float),
    sa.Column("volume", sa.Float),
    sa.Column("value", sa.Float),
    sa.Column("is_cancelled", sa.Boolean),
    sa.Index("ix_ticks_inst_date", "instrument_id", "market_date"),
)

orderbook_snapshots = sa.Table(
    "orderbook_snapshots", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("snapshot_time", sa.String(16)),
    sa.Column("best_bid", sa.Float),
    sa.Column("best_ask", sa.Float),
    sa.Column("spread", sa.Float),
    sa.Column("spread_pct", sa.Float),
    sa.Column("total_bid_volume", sa.Float),
    sa.Column("total_ask_volume", sa.Float),
    sa.Column("imbalance", sa.Float),
    sa.Column("queue_state", sa.String(24)),                              # buy_queue | sell_queue | None
    sa.Column("queue_volume", sa.Float),
    sa.Column("queue_value", sa.Float),
    sa.Column("upper_limit", sa.Float),
    sa.Column("lower_limit", sa.Float),
    sa.Column("levels_json", sa.Text),                                    # full 5-level bid/ask structure
    sa.Index("ix_book_inst_date", "instrument_id", "market_date"),
)

orderbook_events = sa.Table(
    "orderbook_events", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("event_ref", sa.Integer),                                   # provider refID (delta group)
    sa.Column("event_time", sa.String(16)),
    sa.Column("side", sa.String(8)),                                      # bid | ask
    sa.Column("level", sa.Integer),
    sa.Column("price", sa.Float),
    sa.Column("volume", sa.Float),
    sa.Column("orders", sa.Float),
    sa.Index("ix_bookev_inst_date", "instrument_id", "market_date"),
)

orderbook_states = sa.Table(
    "orderbook_states", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("reconstruction_version", sa.String(24), nullable=False),
    sa.Column("state_time", sa.String(16)),
    sa.Column("n_events_applied", sa.Integer),
    sa.Column("best_bid", sa.Float),
    sa.Column("best_ask", sa.Float),
    sa.Column("queue_state", sa.String(24)),
    sa.Column("queue_volume", sa.Float),
    sa.Column("levels_json", sa.Text),
    sa.Column("reconstruction_ok", sa.Boolean, nullable=False),
    sa.Column("reconstruction_error", sa.Text),
    sa.Index("ix_bookstate_inst_date", "instrument_id", "market_date"),
)

investor_activity = sa.Table(
    "investor_activity", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("real_buy_volume", sa.Float),
    sa.Column("real_buy_value", sa.Float),
    sa.Column("real_buy_count", sa.Float),
    sa.Column("real_sell_volume", sa.Float),
    sa.Column("real_sell_value", sa.Float),
    sa.Column("real_sell_count", sa.Float),
    sa.Column("legal_buy_volume", sa.Float),
    sa.Column("legal_buy_value", sa.Float),
    sa.Column("legal_buy_count", sa.Float),
    sa.Column("legal_sell_volume", sa.Float),
    sa.Column("legal_sell_value", sa.Float),
    sa.Column("legal_sell_count", sa.Float),
    sa.Column("total_trade_value", sa.Float),
    sa.Column("ncf", sa.Float),                                           # (real_buy_value - real_sell_value) / total_trade_value
    sa.Column("real_buyer_power", sa.Float),
    sa.Column("denominator_source", sa.String(32)),                       # 'closing_info_value' | 'sum_sides' | 'MISSING'
    sa.UniqueConstraint("instrument_id", "market_date", "provider_name", name="uq_investor_day"),
)

codal_filings = sa.Table(
    "codal_filings", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("tracing_no", sa.String(32)),
    sa.Column("symbol", sa.String(64)),
    sa.Column("company", sa.String(256)),
    sa.Column("title", sa.Text),
    sa.Column("letter_code", sa.String(32)),
    sa.Column("published_jalali", sa.String(32)),
    sa.Column("sent_jalali", sa.String(32)),
    sa.Column("under_supervision", sa.Boolean),
    sa.Column("url_page", sa.String(512)),
    sa.Column("url_pdf", sa.String(512)),
    sa.UniqueConstraint("tracing_no", "provider_name", name="uq_codal_trace"),
)

corporate_actions = sa.Table(
    "corporate_actions", metadata, _pk(),
    *_lineage(),
    sa.Column("raw_id", sa.Integer, nullable=False),
    sa.Column("action_type", sa.String(32)),
    sa.Column("effective_date", sa.String(10)),
    sa.Column("factor", sa.Float),
    sa.Column("detail_json", sa.Text),
)

# ===========================================================================
# 17.3 Analytical entities
# ===========================================================================

factor_definitions = sa.Table(
    "factor_definitions", metadata, _pk(),
    sa.Column("factor_code", sa.String(48), nullable=False, unique=True),
    sa.Column("name", sa.String(96), nullable=False),
    sa.Column("family", sa.String(48), nullable=False),                   # NCF | DEMAND | TECHNICAL | RELSTr | RISK
    sa.Column("description", sa.Text),
    sa.Column("formula_text", sa.Text),
    sa.Column("input_fields_json", sa.Text),
    sa.Column("unit", sa.String(24)),
    sa.Column("lookback_days", sa.Integer),
    sa.Column("missing_data_rule", sa.String(128)),
    sa.Column("normalization", sa.String(48)),
    sa.Column("benchmark", sa.String(64)),
    sa.Column("weight", sa.Float),
    sa.Column("version", sa.String(24), nullable=False),
    _ts("created_at", nullable=False),
)

factor_versions = sa.Table(
    "factor_versions", metadata, _pk(),
    sa.Column("version", sa.String(24), nullable=False, unique=True),
    sa.Column("status", sa.String(24), nullable=False),                   # DRAFT | FROZEN
    sa.Column("spec_json", sa.Text, nullable=False),
    sa.Column("spec_hash", sa.String(64), nullable=False),
    _ts("created_at", nullable=False),
)

scoring_versions = sa.Table(
    "scoring_versions", metadata, _pk(),
    sa.Column("version", sa.String(24), nullable=False, unique=True),
    sa.Column("status", sa.String(24), nullable=False),
    sa.Column("weights_json", sa.Text, nullable=False),
    sa.Column("weights_total", sa.Float, nullable=False),                 # 90 initially, intentionally NOT renormalized
    sa.Column("normalization_method", sa.String(64), nullable=False),
    sa.Column("spec_hash", sa.String(64), nullable=False),
    _ts("created_at", nullable=False),
)

screening_runs = sa.Table(
    "screening_runs", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, unique=True),
    sa.Column("decision_timestamp", sa.String(40), nullable=False),
    sa.Column("market_date", sa.String(10), nullable=False),
    sa.Column("universe_version", sa.String(48)),
    sa.Column("rule_version", sa.String(48), nullable=False),
    sa.Column("model_version", sa.String(48), nullable=False),
    sa.Column("gate_rule_version", sa.String(48)),
    sa.Column("data_quality_status", sa.String(32)),
    sa.Column("eligible_count", sa.Integer),
    sa.Column("watchlist_count", sa.Integer),
    sa.Column("entry_review_count", sa.Integer),
    sa.Column("mode", sa.String(24), nullable=False),                     # demo_synthetic | live_provider
    sa.Column("inputs_json", sa.Text),                                    # data snapshot references
    sa.Column("evidence_hash", sa.String(64), nullable=False),
    _ts("created_at", nullable=False),
)

screening_results = sa.Table(
    "screening_results", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("symbol", sa.String(64)),
    sa.Column("rank", sa.Integer),
    sa.Column("total_score", sa.Float),
    sa.Column("score_components_json", sa.Text),                          # normalized scores + weighted contributions
    sa.Column("raw_factor_values_json", sa.Text),
    sa.Column("gate_passed", sa.Boolean, nullable=False),
    sa.Column("data_quality_status", sa.String(32)),
    sa.Column("confidence", sa.String(24)),
    sa.Column("final_status", sa.String(32), nullable=False),             # RESEARCH_WATCHLIST | ENTRY_REVIEW | REJECTED | INSUFFICIENT_DATA | EXECUTION_BLOCKED | RISK_BLOCKED
    sa.Column("status_reason", sa.Text),
)

gate_results = sa.Table(
    "gate_results", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("gate_code", sa.String(8), nullable=False),                 # G01..G06
    sa.Column("passed", sa.Boolean, nullable=False),
    sa.Column("reason", sa.Text),
    sa.Column("inputs_json", sa.Text),
    sa.Column("rule_version", sa.String(48), nullable=False),
    _ts("gate_timestamp", nullable=False),
)

candidate_evidence = sa.Table(
    "candidate_evidence", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("evidence_type", sa.String(48), nullable=False),            # factor_input | gate_input | redteam_note | interpretation
    sa.Column("payload_json", sa.Text, nullable=False),
    sa.Column("evidence_hash", sa.String(64), nullable=False),
    _ts("created_at", nullable=False),
)

# ===========================================================================
# 17.4 Research and testing entities
# ===========================================================================

experiment_registry = sa.Table(
    "experiment_registry", metadata, _pk(),
    sa.Column("experiment_id", sa.String(64), nullable=False, unique=True),
    sa.Column("name", sa.String(128), nullable=False),
    sa.Column("kind", sa.String(48), nullable=False),                     # historical_test_a | pilot | calibration
    sa.Column("status", sa.String(24), nullable=False),                   # REGISTERED | RUNNING | COMPLETED | AMENDED
    sa.Column("protocol_version", sa.String(32)),
    sa.Column("description", sa.Text),
    sa.Column("params_json", sa.Text),
    _ts("registered_at", nullable=False),
)

test_protocol_versions = sa.Table(
    "test_protocol_versions", metadata, _pk(),
    sa.Column("protocol_version", sa.String(32), nullable=False, unique=True),
    sa.Column("status", sa.String(24), nullable=False),                   # DRAFT | REGISTERED | AMENDED
    sa.Column("registration_json", sa.Text, nullable=False),              # full pre-registration (12.8)
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("amendment_note", sa.Text),
    _ts("registered_at", nullable=False),
)

backtest_runs = sa.Table(
    "backtest_runs", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, unique=True),
    sa.Column("experiment_id", sa.String(64)),
    sa.Column("strategy", sa.String(48), nullable=False),                 # momentum | buy_queue | random | benchmark_ew | benchmark_random
    sa.Column("split", sa.String(16), nullable=False),                    # development | validation | holdout | full
    sa.Column("protocol_version", sa.String(32)),
    sa.Column("model_version", sa.String(48)),
    sa.Column("rule_version", sa.String(48)),
    sa.Column("data_version", sa.String(64)),
    sa.Column("params_json", sa.Text),
    sa.Column("start_date", sa.String(10)),
    sa.Column("end_date", sa.String(10)),
    sa.Column("n_periods", sa.Integer),
    sa.Column("n_trades", sa.Integer),
    sa.Column("censored_locked", sa.Integer),
    sa.Column("status", sa.String(24), nullable=False),
    sa.Column("result_hash", sa.String(64)),
    _ts("created_at", nullable=False),
)

backtest_trades = sa.Table(
    "backtest_trades", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("symbol", sa.String(64)),
    sa.Column("signal_date", sa.String(10), nullable=False),
    sa.Column("entry_date", sa.String(10)),
    sa.Column("entry_price", sa.Float),
    sa.Column("exit_date", sa.String(10)),
    sa.Column("exit_price", sa.Float),
    sa.Column("gross_return", sa.Float),
    sa.Column("entry_cost", sa.Float),
    sa.Column("exit_cost", sa.Float),
    sa.Column("slippage_cost", sa.Float),
    sa.Column("net_return", sa.Float),
    sa.Column("holding_days", sa.Integer),
    sa.Column("locked_days", sa.Integer),
    sa.Column("outcome", sa.String(24)),                                  # CLOSED | CENSORED_LOCKED | ENTRY_FAILED
    sa.Column("detail_json", sa.Text),
)

backtest_metrics = sa.Table(
    "backtest_metrics", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("metric", sa.String(64), nullable=False),
    sa.Column("value", sa.Float),
    sa.Column("unit", sa.String(16)),
    sa.Column("detail_json", sa.Text),
)

benchmark_results = sa.Table(
    "benchmark_results", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, index=True),
    sa.Column("benchmark", sa.String(48), nullable=False),
    sa.Column("period_start", sa.String(10)),
    sa.Column("period_end", sa.String(10)),
    sa.Column("period_return_net", sa.Float),
    sa.Column("n_symbols", sa.Integer),
    sa.Column("detail_json", sa.Text),
)

statistical_tests = sa.Table(
    "statistical_tests", metadata, _pk(),
    sa.Column("test_id", sa.String(64), nullable=False, unique=True),
    sa.Column("experiment_id", sa.String(64)),
    sa.Column("run_id", sa.String(64)),
    sa.Column("test_name", sa.String(64), nullable=False),                # ic_ttest_block | holm_adjusted | vs_benchmark | iut
    sa.Column("candidate", sa.String(48)),
    sa.Column("comparator", sa.String(48)),
    sa.Column("metric", sa.String(48)),
    sa.Column("estimate", sa.Float),
    sa.Column("statistic", sa.Float),
    sa.Column("p_value", sa.Float),
    sa.Column("adjusted_p_value", sa.Float),
    sa.Column("n_observations", sa.Integer),
    sa.Column("n_effective", sa.Float),
    sa.Column("method", sa.String(64)),
    sa.Column("detail_json", sa.Text),
    _ts("created_at", nullable=False),
)

confidence_intervals = sa.Table(
    "confidence_intervals", metadata, _pk(),
    sa.Column("test_id", sa.String(64), nullable=False, index=True),
    sa.Column("metric", sa.String(48), nullable=False),
    sa.Column("estimate", sa.Float),
    sa.Column("ci_low", sa.Float),
    sa.Column("ci_high", sa.Float),
    sa.Column("ci_level", sa.Float),
    sa.Column("method", sa.String(64)),
    sa.Column("block_length", sa.Integer),
    sa.Column("n_bootstrap", sa.Integer),
    sa.Column("detail_json", sa.Text),
)

# ===========================================================================
# 17.5 Pilot and risk entities
# ===========================================================================

paper_portfolios = sa.Table(
    "paper_portfolios", metadata, _pk(),
    sa.Column("portfolio_id", sa.String(64), nullable=False, unique=True),
    sa.Column("name", sa.String(96), nullable=False),
    sa.Column("mode", sa.String(24), nullable=False),                     # PAPER | SIMULATION
    sa.Column("initial_capital", sa.Float, nullable=False),
    sa.Column("cash", sa.Float, nullable=False),
    sa.Column("currency", sa.String(8), nullable=False, server_default="IRR"),
    sa.Column("rule_version", sa.String(48)),
    sa.Column("created_at_date", sa.String(10)),
    _ts("created_at", nullable=False),
)

paper_positions = sa.Table(
    "paper_positions", metadata, _pk(),
    sa.Column("portfolio_id", sa.String(64), nullable=False, index=True),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("symbol", sa.String(64)),
    sa.Column("signal_date", sa.String(10)),
    sa.Column("entry_date", sa.String(10)),
    sa.Column("entry_price", sa.Float),
    sa.Column("quantity", sa.Float),
    sa.Column("target_exit_date", sa.String(10)),
    sa.Column("exit_date", sa.String(10)),
    sa.Column("exit_price", sa.Float),
    sa.Column("status", sa.String(24), nullable=False),                   # OPEN | CLOSED | LOCKED | CENSORED_LOCKED
    sa.Column("locked_days", sa.Integer, nullable=False, server_default=sa.text("0")),
    sa.Column("net_return", sa.Float),
    sa.Column("detail_json", sa.Text),
)

paper_orders = sa.Table(
    "paper_orders", metadata, _pk(),
    sa.Column("order_id", sa.String(64), nullable=False, unique=True),
    sa.Column("portfolio_id", sa.String(64), nullable=False),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("side", sa.String(8), nullable=False),
    sa.Column("order_type", sa.String(24), nullable=False),               # PAPER_SIMULATED only
    sa.Column("quantity", sa.Float),
    sa.Column("limit_price", sa.Float),
    sa.Column("status", sa.String(24), nullable=False),                   # SIMULATED_FILLED | SIMULATED_UNFILLED | BLOCKED_BY_RULE | EXECUTION_BLOCKED
    sa.Column("filled_price", sa.Float),
    sa.Column("simulated", sa.Boolean, nullable=False, server_default=sa.text("1")),
    sa.Column("detail_json", sa.Text),
    _ts("created_at", nullable=False),
)

execution_events = sa.Table(
    "execution_events", metadata, _pk(),
    sa.Column("event_id", sa.String(64), nullable=False, unique=True),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("event_type", sa.String(32), nullable=False),               # ENTRY_FILL_SIM | ENTRY_FAILED | EXIT_FILL_SIM | EXIT_LOCKED | QUEUE_CHANGE
    sa.Column("market_date", sa.String(10)),
    sa.Column("detail_json", sa.Text),
    _ts("created_at", nullable=False),
)

locked_positions = sa.Table(
    "locked_positions", metadata, _pk(),
    sa.Column("portfolio_id", sa.String(64), nullable=False),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("lock_start_date", sa.String(10)),
    sa.Column("lock_end_date", sa.String(10)),
    sa.Column("locked_days", sa.Integer),
    sa.Column("last_executable_price", sa.Float),
    sa.Column("price_limit_floor", sa.Float),
    sa.Column("worst_case_value", sa.Float),
    sa.Column("censored", sa.Boolean, nullable=False, server_default=sa.text("0")),
    sa.Column("detail_json", sa.Text),
)

portfolio_risk_snapshots = sa.Table(
    "portfolio_risk_snapshots", metadata, _pk(),
    sa.Column("portfolio_id", sa.String(64), nullable=False, index=True),
    sa.Column("market_date", sa.String(10), nullable=False),
    sa.Column("cash", sa.Float),
    sa.Column("invested", sa.Float),
    sa.Column("open_positions", sa.Integer),
    sa.Column("locked_positions", sa.Integer),
    sa.Column("exposure_pct", sa.Float),
    sa.Column("max_drawdown_pct", sa.Float),
    sa.Column("concentration_json", sa.Text),
    _ts("created_at", nullable=False),
)

risk_events = sa.Table(
    "risk_events", metadata, _pk(),
    sa.Column("portfolio_id", sa.String(64)),
    sa.Column("instrument_id", sa.String(64)),
    sa.Column("event_type", sa.String(48), nullable=False),               # LOCKED_EXIT | CONCENTRATION_BREACH | CASH_BREACH | GAP_RISK
    sa.Column("severity", sa.String(16), nullable=False),
    sa.Column("detail_json", sa.Text),
    _ts("created_at", nullable=False),
)

# ===========================================================================
# 17.6 Audit entities
# ===========================================================================

system_events = sa.Table(
    "system_events", metadata, _pk(),
    sa.Column("prev_chain_hash", sa.String(64)),
    sa.Column("chain_hash", sa.String(64), nullable=False),
    sa.Column("event_type", sa.String(48), nullable=False),
    sa.Column("severity", sa.String(16), nullable=False),
    sa.Column("component", sa.String(48)),
    sa.Column("message", sa.Text),
    sa.Column("payload_json", sa.Text),
    _ts("created_at", nullable=False),
)

data_quality_events = sa.Table(
    "data_quality_events", metadata, _pk(),
    sa.Column("run_id", sa.String(64)),
    sa.Column("provider_name", sa.String(64)),
    sa.Column("tool_name", sa.String(64)),
    sa.Column("instrument_id", sa.String(64)),
    sa.Column("event_type", sa.String(48), nullable=False),               # MISSING_FIELD | INVALID_VALUE | STALE | UNIT_ANOMALY | TICK_RECONCILIATION | RECONSTRUCTION_ERROR | SOURCE_MISMATCH | REQUEST_FAILED
    sa.Column("severity", sa.String(16), nullable=False),
    sa.Column("detail", sa.Text),
    _ts("created_at", nullable=False),
)

model_change_log = sa.Table(
    "model_change_log", metadata, _pk(),
    sa.Column("component", sa.String(48), nullable=False),                # factor | scoring | gate | cost | protocol
    sa.Column("version_from", sa.String(48)),
    sa.Column("version_to", sa.String(48), nullable=False),
    sa.Column("change_description", sa.Text, nullable=False),
    sa.Column("changed_by", sa.String(64)),
    sa.Column("approved_by", sa.String(64)),
    sa.Column("evidence_hash", sa.String(64)),
    _ts("changed_at", nullable=False),
)

access_log = sa.Table(
    "access_log", metadata, _pk(),
    sa.Column("actor", sa.String(64)),
    sa.Column("action", sa.String(64), nullable=False),
    sa.Column("resource", sa.String(128)),
    sa.Column("result", sa.String(24)),
    _ts("created_at", nullable=False),
)

prediction_log = sa.Table(
    "prediction_log", metadata, _pk(),
    sa.Column("run_id", sa.String(64), nullable=False, unique=True),
    sa.Column("decision_timestamp", sa.String(40), nullable=False),
    sa.Column("market_date", sa.String(10), nullable=False),
    sa.Column("universe_version", sa.String(48)),
    sa.Column("source_versions_json", sa.Text),
    sa.Column("data_snapshot_refs_json", sa.Text),
    sa.Column("data_quality_status", sa.String(32)),
    sa.Column("gate_results_json", sa.Text),
    sa.Column("factor_values_json", sa.Text),
    sa.Column("factor_weights_json", sa.Text),
    sa.Column("scores_json", sa.Text),
    sa.Column("rank", sa.Integer),
    sa.Column("instrument_id", sa.String(64), nullable=False),
    sa.Column("symbol", sa.String(64)),
    sa.Column("candidate_status", sa.String(32), nullable=False),
    sa.Column("risk_results_json", sa.Text),
    sa.Column("rule_version", sa.String(48), nullable=False),
    sa.Column("model_version", sa.String(48), nullable=False),
    sa.Column("llm_interpretation_version", sa.String(48)),
    sa.Column("evidence_hash", sa.String(64), nullable=False),
    sa.Column("prev_chain_hash", sa.String(64)),
    sa.Column("chain_hash", sa.String(64), nullable=False),
    _ts("created_at", nullable=False),
)

factor_values = sa.Table(
    "factor_values", metadata, _pk(),
    *_lineage(),
    sa.Column("run_id", sa.String(64), index=True),
    sa.Column("factor_code", sa.String(48), nullable=False),
    sa.Column("factor_version", sa.String(24), nullable=False),
    sa.Column("raw_value", sa.Float),
    sa.Column("normalized_score", sa.Float),
    sa.Column("weighted_contribution", sa.Float),
    sa.Column("missing_data", sa.Boolean, nullable=False, server_default=sa.text("0")),
    sa.Column("detail_json", sa.Text),
)

ALL_TABLES = [
    data_sources, mcp_providers, mcp_tool_registry, instruments, instrument_history, market_calendar,
    universe_versions, universe_membership,
    raw_market_data, normalized_market_data, validated_market_data, source_reconciliation,
    market_quotes, price_history, trade_ticks, orderbook_snapshots, orderbook_events, orderbook_states,
    investor_activity, codal_filings, corporate_actions,
    factor_definitions, factor_values, factor_versions, scoring_versions, screening_runs, screening_results, gate_results, candidate_evidence,
    experiment_registry, test_protocol_versions, backtest_runs, backtest_trades, backtest_metrics,
    benchmark_results, statistical_tests, confidence_intervals,
    paper_portfolios, paper_positions, paper_orders, execution_events, locked_positions,
    portfolio_risk_snapshots, risk_events,
    system_events, data_quality_events, model_change_log, access_log, prediction_log,
]

# Validation test ledger (T01-T10 results, spec Part 6)
validation_tests = sa.Table(
    "validation_tests", metadata, _pk(),
    sa.Column("validation_id", sa.String(64), nullable=False, unique=True),
    sa.Column("test_code", sa.String(8), nullable=False),                 # T01..T10
    sa.Column("run_label", sa.String(64), nullable=False),                # scope label for the run
    sa.Column("status", sa.String(24), nullable=False),                   # PASS | FAIL | NOT_TESTABLE | NOT_APPLICABLE
    sa.Column("summary", sa.Text),
    sa.Column("n_checked", sa.Integer),
    sa.Column("n_failed", sa.Integer),
    sa.Column("evidence_json", sa.Text),
    sa.Column("dataset_label", sa.String(32), nullable=False),            # SYNTHETIC | LIVE
    sa.Column("rule_version", sa.String(32), nullable=False),
    _ts("created_at", nullable=False),
)
ALL_TABLES.append(validation_tests)
