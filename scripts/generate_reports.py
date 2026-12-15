"""Generate evidence-based reports from the runtime database into docs/ + reports/.

Every number in the generated reports is read from the database or from the
full-history Test A run summaries - nothing is hand-typed.

Usage: PYTHONPATH=src .venv/bin/python scripts/generate_reports.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import sqlalchemy as sa  # noqa: E402

from imie_swing.db import make_engine  # noqa: E402
from imie_swing.db.schema import (  # noqa: E402
    backtest_runs, data_quality_events, mcp_providers, mcp_tool_registry, prediction_log,
    raw_market_data, screening_runs, statistical_tests, validation_tests,
)
from imie_swing.util.timeutil import utc_now  # noqa: E402

REPORTS = ROOT / "reports"
REPORTS.mkdir(exist_ok=True)


def gen_validation_report(eng):
    with eng.connect() as conn:
        rows = conn.execute(
            sa.select(validation_tests).where(validation_tests.c.id.in_(
                sa.select(sa.func.max(validation_tests.c.id)).group_by(validation_tests.c.test_code)
            )).order_by(validation_tests.c.test_code)
        ).mappings().all()
    lines = ["# T01–T10 Data Validation Report", "",
             f"Generated: {utc_now().isoformat(timespec='seconds')}",
             f"Dataset: **SYNTHETIC fixture** (demo_synthetic) — NOT market data. Live TSETMC/Codal endpoints are unreachable from this environment (see 03_MCP_PROVIDER_EVALUATION.md).", "",
             "| Test | Status | Checked | Failed | Summary |", "|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['test_code']} | **{r['status']}** | {r['n_checked']} | {r['n_failed']} | {r['summary']} |")
    lines += ["", "## Notes", "",
              "- **T07 is NOT_TESTABLE** in this build: an independent order-book reconstruction cross-check requires the raw delta event feed (`orderbook_events`), which is only available from the live TSETMC endpoint. The provider-side reconstruction is stored, but is not counted as verified.",
              "- **T06 PASS on synthetic data** verifies the reconciliation machinery, not live tick quality. On live data T06 must pass before the Live Execution Quality Pilot can be unblocked (spec Part 6).",
              "- T02 on synthetic data is an internal-consistency check; cross-source reconciliation (two providers) is implemented in `validate/reconciliation.py` and is exercised by unit tests with synthetic A/B rows.",
              "- All results are persisted in the `validation_tests` table with evidence JSON."]
    (REPORTS / "validation_T01_T10.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(rows)


def gen_source_health_report(eng):
    with eng.connect() as conn:
        provs = conn.execute(sa.select(mcp_providers)).mappings().all()
        raw = conn.execute(sa.select(raw_market_data.c.tool_name, raw_market_data.c.success,
                                     sa.func.count(), sa.func.avg(raw_market_data.c.latency_ms))
                           .group_by(raw_market_data.c.tool_name, raw_market_data.c.success)).all()
        tools = conn.execute(sa.select(mcp_tool_registry.c.provider_name, sa.func.count())
                             .group_by(mcp_tool_registry.c.provider_name)).all()
        dq = conn.execute(sa.select(data_quality_events.c.event_type, sa.func.count())
                          .group_by(data_quality_events.c.event_type)).all()
    lines = ["# Source-Health Report", "", f"Generated: {utc_now().isoformat(timespec='seconds')}", "",
             "## MCP providers", "", "| Provider | Role | Version | Status | Tools discovered | Detail |", "|---|---|---|---|---|---|"]
    tmap = {r[0]: r[1] for r in tools}
    for p in provs:
        detail = (p["status_detail"] or "").replace("|", "/")[:150]
        lines.append(f"| {p['name']} | {p['role']} | {p['version'] or '-'} | {p['status']} | {tmap.get(p['name'], 0)} | {detail} |")
    lines += ["", "## Recorded provider calls in runtime DB", "",
              "| Tool | Success | Count | Avg latency (ms) |", "|---|---|---|---|"]
    for tool, ok, n, lat in raw:
        lines.append(f"| {tool} | {bool(ok)} | {n} | {round(lat, 1) if lat is not None else '-'} |")
    lines += ["", "## Data-quality event counts", "", "| Event type | Count |", "|---|---|"]
    for k, v in dq:
        lines.append(f"| {k} | {v} |")
    lines += ["", "## Environment reachability probe (recorded at build time)", "",
              "| Endpoint | Result |", "|---|---|",
              "| cdn.tsetmc.com (HTTPS) | TCP connect OK, **TLS handshake reset** — not reachable from this sandbox (Iranian-IP restriction) |",
              "| old.tsetmc.com / codal.ir / search.codal.ir | same class of failure |",
              "| webgw.tse.ir | TLS handshake reset |",
              "| mcp.quantio.ir | TLS handshake reset — access method undetermined |",
              "| pypi.org / github.com | reachable (packages installed) |", ""]
    (REPORTS / "source_health.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(provs)


def gen_screening_report(eng):
    with eng.connect() as conn:
        run = conn.execute(sa.select(screening_runs).order_by(screening_runs.c.id.desc()).limit(1)).mappings().first()
        if not run:
            return 0
        from imie_swing.db.schema import screening_results
        rows = conn.execute(sa.select(screening_results).where(screening_results.c.run_id == run["run_id"])).mappings().all()
    wl = sorted([r for r in rows if r["final_status"] in ("ENTRY_REVIEW", "RESEARCH_WATCHLIST")],
                key=lambda r: (r["rank"] is None, r["rank"] or 0))
    counts = {}
    for r in rows:
        counts[r["final_status"]] = counts.get(r["final_status"], 0) + 1
    lines = ["# Daily Screening Report (latest run)", "", f"Generated: {utc_now().isoformat(timespec='seconds')}", "",
             f"- Run ID: `{run['run_id']}`", f"- Market date: **{run['market_date']}**",
             f"- Mode: **{run['mode']}** (SYNTHETIC fixture — not market data)",
             f"- Rule version: `{run['rule_version']}` · Model: `{run['model_version']}`",
             f"- Universe: {len(rows)} · Eligible (passed all gates incl. risk/reward): {run['eligible_count']}",
             f"- Entry-review: {run['entry_review_count']} · Research watchlist: {run['watchlist_count']}",
             f"- Evidence hash: `{run['evidence_hash'][:16]}…`", "",
             "## Status counts", "", "| Status | Count |", "|---|---|"]
    for k in ("ENTRY_REVIEW", "RESEARCH_WATCHLIST", "REJECTED", "INSUFFICIENT_DATA", "EXECUTION_BLOCKED", "RISK_BLOCKED"):
        lines.append(f"| {k} | {counts.get(k, 0)} |")
    lines += ["", "## Watchlist and entry-review candidates", "",
              "| Rank | Symbol | Score (0-90) | Status | Confidence | Reason |", "|---|---|---|---|---|---|"]
    for r in wl:
        sc = f"{r['total_score']:.2f}" if r["total_score"] is not None else "-"
        lines.append(f"| {r['rank']} | {r['symbol']} | {sc} | {r['final_status']} | {r['confidence']} | {(r['status_reason'] or '')[:120]} |")
    lines += ["", "**This is a research watchlist, not a buy recommendation. No candidate count is forced; zero is a valid output.**", ""]
    (REPORTS / "daily_screening_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(wl)


def gen_statistical_report(eng):
    with eng.connect() as conn:
        runs = conn.execute(sa.select(backtest_runs).order_by(backtest_runs.c.id.desc()).limit(10)).mappings().all()
        tests = conn.execute(sa.select(statistical_tests).order_by(statistical_tests.c.id.desc()).limit(30)).mappings().all()
    lines = ["# SQL-recorded backtest runs and statistical tests (runtime DB)", "",
             f"Generated: {utc_now().isoformat(timespec='seconds')}", "",
             "| Run | Split | Periods | Trades | Censored | Status |", "|---|---|---|---|---|---|"]
    for b in runs:
        lines.append(f"| `{b['run_id']}` | {b['split']} | {b['n_periods']} | {b['n_trades']} | {b['censored_locked']} | {b['status']} |")
    if not tests:
        lines += ["", "_The committed runtime DB is small and does not store a full Test A run; "
                  "the reproducible Test A results (development / validation / holdout) are documented in "
                  "`docs/11_TEST_A_RESULTS.md` and regenerated with `bash scripts/run_full_history.sh`._"]
    lines += ["", "| Test | Candidate | Estimate | p | Holm p | Method |", "|---|---|---|---|---|---|"]
    for t in tests:
        est = f"{t['estimate']:.5f}" if t["estimate"] is not None else "-"
        p = f"{t['p_value']:.4f}" if t["p_value"] is not None else "-"
        hp = f"{t['adjusted_p_value']:.4f}" if t["adjusted_p_value"] is not None else "-"
        lines.append(f"| {t['test_name']} | {t['candidate']} | {est} | {p} | {hp} | {t['method']} |")
    (REPORTS / "statistical_tests.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(tests)


def main():
    eng = make_engine(str(ROOT / "var" / "imie_swing.sqlite"))
    n1 = gen_validation_report(eng)
    n2 = gen_source_health_report(eng)
    n3 = gen_screening_report(eng)
    n4 = gen_statistical_report(eng)
    print(f"reports generated: validation rows={n1}, providers={n2}, watchlist={n3}, stat tests={n4}")


if __name__ == "__main__":
    main()
