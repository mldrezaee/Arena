"""LLM interpretation layer (spec Part 15) - deterministic template implementation.

The LLM is permitted to explain verified signals, summarise evidence, list conflicts,
challenge assumptions and identify event risk. It is FORBIDDEN to calculate or alter
factor values, gates, rankings, sizing or limits, invent numbers, or submit orders.

This module is therefore a deterministic template renderer over database rows:
  * every number it prints is read from the DB/engine output (no arithmetic inventing values);
  * every statement is tagged VERIFIED_FACT | CALCULATED_METRIC | HYPOTHESIS | INTERPRETATION | UNKNOWN;
  * it never writes back to any scoring/gate/ranking table.

Swapping in a real LLM later must keep this contract: the model may only rewrite prose
around a fixed evidence bundle, and the output must retain the tagged structure.
"""
from __future__ import annotations

from typing import Any

INTERPRETATION_VERSION = "template-v0.1.0"


def _tag(kind: str, text: str) -> str:
    return f"[{kind}] {text}"


def interpret_candidate(row: dict, *, run: dict | None = None) -> dict:
    """Produce the required 9-section interpretation for one candidate (spec 15.3)."""
    sym = row.get("symbol") or row.get("instrument_id")
    status = row.get("status") or row.get("final_status")
    factors = row.get("raw_factors", {})
    scores = row.get("scores", {})
    contrib = row.get("contributions", {})
    gates = row.get("gate_detail", {})
    rr = row.get("rr", {}) or {}
    metrics = row.get("metrics", {})
    rank = row.get("rank")

    def pct(x):
        return "n/a" if x is None else f"{x * 100:.1f}%"

    def num(x, d=3):
        return "n/a" if x is None else f"{x:.{d}f}"

    failed = [c for c, v in gates.items() if isinstance(v, dict) and not v.get("passed", True)]

    sections = {
        "1_what_engine_found": _tag(
            "CALCULATED_METRIC",
            f"{sym}: status={status}, rank={rank}, total_score={num(row.get('total_score'), 2)} "
            f"(scale 0-90, weights not renormalized). Weighted contributions: "
            + ", ".join(f"{k}={num(v, 2)}" for k, v in contrib.items() if v is not None)
        ),
        "2_supporting_evidence": [_tag("CALCULATED_METRIC", f"{k} raw={num(v, 4)} score={num(scores.get(k), 3)}")
                                   for k, v in factors.items() if v is not None],
        "3_contradictory_evidence": [_tag("INTERPRETATION", f"{k} is unfavourable (raw={num(v, 4)}, contribution={num(contrib.get(k), 2)})")
                                      for k, v in factors.items() if v is not None and contrib.get(k) is not None and contrib[k] < 5.0]
                                      or [_tag("INTERPRETATION", "no strongly unfavourable factor contribution detected in this cross-section")],
        "4_data_quality_limitations": _tag("VERIFIED_FACT",
                                           f"confidence={row.get('confidence')}, missing_factors={row.get('n_missing_factors')}; "
                                           f"median_daily_value={num(metrics.get('median_daily_value'), 0)} rial, "
                                           f"trading_frequency={pct(metrics.get('trading_frequency'))}, "
                                           f"lock_probability={pct(metrics.get('lock_probability'))}"),
        "5_execution_concerns": _tag("INTERPRETATION",
                                     "entry at T+1 modeled at open with slippage; locked buy queues block entry (G04). "
                                     + ("Failed gates: " + ", ".join(failed) if failed else "No gate failed at decision time.")),
        "6_downside_scenarios": _tag("CALCULATED_METRIC",
                                     f"risk/reward estimate: reward_net={num(rr.get('reward_net'), 4)}, "
                                     f"downside_total={num(rr.get('downside_total'), 4)}, ratio={num(rr.get('ratio'), 2)}; "
                                     "a locked sell queue is modeled as non-executable (CENSORED_LOCKED after max delay)."),
        "7_invalidation": _tag("HYPOTHESIS",
                               "Signal invalidated by: change in NCF sign, loss of liquidity below gate threshold, "
                               "appearance of a locked buy/sell queue at close, or unresolved price anomaly."),
        "8_why_ranked_above": _tag("CALCULATED_METRIC",
                                    f"rank {rank} reflects weighted score across five factor families; "
                                    "liquidity and risk/reward are gates, not scored factors."),
        "9_unknowns": _tag("UNKNOWN",
                           "Intraday queue persistence, order cancellation behavior, and unobserved corporate actions "
                           "are not available in the historical panel and remain unknown."),
    }
    return {"instrument_id": row.get("instrument_id"), "symbol": sym, "status": status,
            "interpretation_version": INTERPRETATION_VERSION, "sections": sections,
            "note": "Deterministic template rendering. No numerical value is generated or altered by a model."}


def red_team_candidate(row: dict) -> list[dict]:
    """Deterministic Red Team challenges for a candidate (spec Part 16)."""
    issues = []
    f = row.get("raw_factors", {})
    m = row.get("metrics", {}) or {}
    gates = row.get("gate_detail", {})
    rr = row.get("rr", {}) or {}

    def _add(sev, issue, evidence, impact, action):
        issues.append({"severity": sev, "issue": issue, "evidence": evidence,
                       "impact": impact, "action": action})

    if m.get("lock_probability") is not None and m["lock_probability"] > 0.10:
        _add("HIGH", "Elevated historical price-limit lock probability",
             f"lock_probability={m['lock_probability']:.2%} over trailing window",
             "Entry or exit may be non-executable despite a favourable score",
             "Verify against order-book history before any paper entry")
    if f.get("F_NCF") is not None and (f.get("F_TECH") or 0) > 0.6 and f["F_NCF"] < 0:
        _add("MEDIUM", "Momentum without ownership-transfer support",
             f"F_TECH high ({f.get('F_TECH'):.3f}) but F_NCF negative ({f['F_NCF']:.3f})",
             "Genuine demand not confirmed; signal may be noise-driven",
             "Require independent demand-quality confirmation or reduce size")
    if rr and rr.get("reward_net") is not None and rr["reward_net"] <= 0:
        _add("HIGH", "Net reward non-positive after costs", f"reward_net={rr['reward_net']:.4f}",
             "Expected edge consumed by transaction costs", "Reject unless costs fall or reward rises")
    if row.get("n_missing_factors", 0) > 0:
        _add("MEDIUM", "Missing factor inputs", f"{row['n_missing_factors']} factor(s) unavailable",
             "Score relies on partial information", "Treat as INSUFFICIENT_DATA, not a candidate")
    for c, v in gates.items():
        if isinstance(v, dict) and not v.get("passed", True):
            _add("HIGH", f"Gate {c} failed", v.get("reason", ""), "Symbol not eligible", "Exclude from ranking")
    if not issues:
        issues.append({"severity": "LOW", "issue": "No deterministic red-team flag triggered",
                       "evidence": "all automatic checks passed", "impact": "residual model/look-ahead risk remains",
                       "action": "Keep in research watchlist only; monitor out-of-sample"})
    return issues


def red_team_report(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        for it in red_team_candidate(r):
            out.append({"symbol": r.get("symbol"), "instrument_id": r.get("instrument_id"), **it})
    return out
