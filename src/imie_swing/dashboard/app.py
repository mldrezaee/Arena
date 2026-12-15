"""Read-only operator dashboard (spec Part 19).

Serves:
  /                main dashboard (market status, data freshness, universe, watchlist, pilot status)
  /candidates      candidate table with all required columns
  /candidate/<id>  candidate detail (factors, gates, evidence, interpretation, red-team)
  /health          system health (providers, latency, validation, reconciliation, tick/order-book status)
  /api/*           JSON endpoints (read-only)

The dashboard is strictly read-only: it NEVER places or simulates orders, and it never
mutates scoring/gate/ranking tables. Every number is read from the database.
"""
from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from flask import Flask, jsonify, render_template, request

from ..db.schema import (
    backtest_runs, data_quality_events, mcp_providers, mcp_tool_registry, prediction_log,
    raw_market_data, screening_results, screening_runs, statistical_tests, validation_tests,
)

PILOT_STATUSES = ["NOT_READY", "DATA_PILOT_READY", "HISTORICAL_TEST_READY",
                  "PAPER_EXECUTION_READY", "INTEGRATED_PILOT_READY"]


def create_app(engine: sa.Engine) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")

    def _rows(conn, table, **where):
        q = sa.select(table)
        for k, v in where.items():
            q = q.where(getattr(table.c, k) == v)
        return [dict(r) for r in conn.execute(q).mappings().all()]

    def _latest_run(conn):
        return conn.execute(sa.select(screening_runs).order_by(screening_runs.c.id.desc()).limit(1)).mappings().first()

    # ------------------------------------------------------------------ pages
    @app.get("/")
    def index():
        with engine.connect() as conn:
            run = _latest_run(conn)
            ctx: dict[str, Any] = {"run": dict(run) if run else None}
            if run:
                res = _rows(conn, screening_results, run_id=run["run_id"])
                wl = [r for r in res if r["final_status"] in ("ENTRY_REVIEW", "RESEARCH_WATCHLIST")]
                wl.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0))
                ctx["watchlist"] = wl
                ctx["status_counts"] = {s: sum(1 for r in res if r["final_status"] == s)
                                        for s in ("ENTRY_REVIEW", "RESEARCH_WATCHLIST", "REJECTED",
                                                  "INSUFFICIENT_DATA", "EXECUTION_BLOCKED", "RISK_BLOCKED")}
            prov = _rows(conn, mcp_providers)
            ctx["providers"] = prov
            ctx["validation"] = conn.execute(
                sa.select(validation_tests).order_by(validation_tests.c.id.desc()).limit(10)
            ).mappings().all()
            ctx["pilot_status"] = _pilot_status(conn)
            ctx["freshness"] = _freshness(conn)
        return render_template("index.html", **ctx)

    @app.get("/candidates")
    def candidates():
        with engine.connect() as conn:
            run = _latest_run(conn)
            rows = _rows(conn, screening_results, run_id=run["run_id"]) if run else []
            rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 10**6, r["symbol"] or ""))
            return render_template("candidates.html", run=dict(run) if run else None, rows=rows)

    @app.get("/candidate/<instrument_id>")
    def candidate_detail(instrument_id: str):
        from ..llm.interpreter import interpret_candidate, red_team_candidate
        with engine.connect() as conn:
            run = _latest_run(conn)
            rows = _rows(conn, screening_results, run_id=run["run_id"]) if run else []
            row = next((r for r in rows if r["instrument_id"] == instrument_id), None)
            if row is None:
                return "candidate not found", 404
            row = dict(row)
            row["raw_factors"] = json.loads(row["raw_factor_values_json"] or "{}")
            comp = json.loads(row["score_components_json"] or "{}")
            row["scores"] = comp.get("scores", {})
            row["contributions"] = comp.get("contributions", {})
            # reconstruct gate detail from gate_results
            from ..db.schema import gate_results
            g = _rows(conn, gate_results, run_id=run["run_id"], instrument_id=instrument_id)
            row["gate_detail"] = {x["gate_code"]: {"passed": bool(x["passed"]), "reason": x["reason"]} for x in g}
            row["metrics"] = json.loads(g[0]["inputs_json"]) if g and g[0]["inputs_json"] else {}
            row["rr"] = {}
            interp = interpret_candidate(row)
            rt = red_team_candidate(row)
            return render_template("candidate.html", row=row, interp=interp, redteam=rt, run=dict(run) if run else None)

    @app.get("/health")
    def health():
        with engine.connect() as conn:
            ctx = {"providers": _rows(conn, mcp_providers),
                   "tool_counts": _tool_counts(conn),
                   "validation": conn.execute(
                       sa.select(validation_tests).order_by(validation_tests.c.id.desc()).limit(20)).mappings().all(),
                   "dq_events": conn.execute(
                       sa.select(data_quality_events).order_by(data_quality_events.c.id.desc()).limit(30)).mappings().all(),
                   "dq_counts": _dq_counts(conn),
                   "raw_counts": _raw_counts(conn),
                   "reconciliation": _recon_counts(conn),
                   "backtests": conn.execute(
                       sa.select(backtest_runs).order_by(backtest_runs.c.id.desc()).limit(10)).mappings().all(),
                   "tests": conn.execute(
                       sa.select(statistical_tests).order_by(statistical_tests.c.id.desc()).limit(12)).mappings().all(),
                   "pilot_status": _pilot_status(conn)}
        return render_template("health.html", **ctx)

    # ------------------------------------------------------------------ API
    @app.get("/api/latest-run")
    def api_latest_run():
        with engine.connect() as conn:
            run = _latest_run(conn)
            if not run:
                return jsonify({"error": "no screening run has been recorded"}), 404
            res = _rows(conn, screening_results, run_id=run["run_id"])
            wl = [r for r in res if r["final_status"] in ("ENTRY_REVIEW", "RESEARCH_WATCHLIST")]
            return jsonify({"run": dict(run), "watchlist": wl,
                            "counts": {s: sum(1 for r in res if r["final_status"] == s) for s in
                                       {r["final_status"] for r in res}}})
    @app.get("/api/providers")
    def api_providers():
        with engine.connect() as conn:
            return jsonify(_rows(conn, mcp_providers))
    @app.get("/api/pilot-status")
    def api_pilot_status():
        with engine.connect() as conn:
            return jsonify(_pilot_status(conn))
    @app.get("/api/health")
    def api_health():
        with engine.connect() as conn:
            return jsonify({"raw_counts": _raw_counts(conn), "dq_counts": _dq_counts(conn),
                            "reconciliation": _recon_counts(conn), "pilot_status": _pilot_status(conn)})

    return app


# ------------------------------------------------------------------ aggregation helpers
def _freshness(conn) -> dict:
    row = conn.execute(sa.select(sa.func.max(raw_market_data.c.received_timestamp),
                                 sa.func.max(raw_market_data.c.market_date))).first()
    return {"last_raw_received": row[0] if row else None, "latest_market_date": row[1] if row else None}


def _pilot_status(conn) -> dict:
    """Compute release classification strictly from recorded evidence (spec 22.6).

    T06/T07 must PASS on LIVE data (dataset_label='LIVE') to reach PAPER_EXECUTION_READY;
    PASS results on SYNTHETIC data never unlock the live execution pilot."""
    rows = conn.execute(
        sa.select(validation_tests.c.test_code, validation_tests.c.status, validation_tests.c.dataset_label)
        .where(validation_tests.c.id.in_(
            sa.select(sa.func.max(validation_tests.c.id)).group_by(validation_tests.c.test_code)))
    ).all()
    by_code = {r[0]: r[1] for r in rows}
    by_label = {r[0]: (r[2] or "UNKNOWN") for r in rows}
    live_t06 = by_code.get("T06") == "PASS" and by_label.get("T06") == "LIVE"
    live_t07 = by_code.get("T07") == "PASS" and by_label.get("T07") == "LIVE"
    provs = {r.name: r.status for r in conn.execute(sa.select(mcp_providers)).all()}
    live_provider_ok = any(v == "TOOLS_ENUMERATED" and n == "iran-bourse-mcp" for n, v in provs.items())
    reasons = []
    if not live_provider_ok:
        reasons.append("primary MCP provider not enumerated")
    if not live_t06:
        reasons.append("T06 tick reconciliation not PASS on LIVE data")
    if not live_t07:
        reasons.append("T07 order-book reconstruction not PASS on LIVE data")
    level = "NOT_READY"
    if live_t06 and live_t07 and live_provider_ok:
        level = "PAPER_EXECUTION_READY"
    elif by_code.get("T01") == "PASS" and live_provider_ok:
        level = "DATA_PILOT_READY"
    return {"classification": level,
            "basis": {"T06": by_code.get("T06"), "T06_dataset": by_label.get("T06"),
                      "T07": by_code.get("T07"), "T07_dataset": by_label.get("T07"),
                      "validation": by_code, "providers": provs},
            "blocking_reasons": reasons,
            "note": "Classification reflects recorded evidence only; synthetic PASS never unlocks the live "
                    "execution pilot; it is independent of whether the strategy is profitable."}


def _tool_counts(conn) -> dict:
    rows = conn.execute(sa.select(mcp_tool_registry.c.provider_name, sa.func.count())
                        .group_by(mcp_tool_registry.c.provider_name)).all()
    return {r[0]: int(r[1]) for r in rows}


def _raw_counts(conn) -> dict:
    rows = conn.execute(sa.select(raw_market_data.c.tool_name, raw_market_data.c.success, sa.func.count())
                        .group_by(raw_market_data.c.tool_name, raw_market_data.c.success)).all()
    out: dict[str, dict] = {}
    for tool, ok, n in rows:
        d = out.setdefault(tool, {"ok": 0, "failed": 0})
        d["ok" if ok else "failed"] += int(n)
    return out


def _dq_counts(conn) -> dict:
    rows = conn.execute(sa.select(data_quality_events.c.event_type, sa.func.count())
                        .group_by(data_quality_events.c.event_type)).all()
    return {r[0]: int(r[1]) for r in rows}


def _recon_counts(conn) -> dict:
    from ..db.schema import source_reconciliation
    rows = conn.execute(sa.select(source_reconciliation.c.outcome, sa.func.count())
                        .group_by(source_reconciliation.c.outcome)).all()
    return {r[0]: int(r[1]) for r in rows}
