"""Screening / candidate selection engine (Phase 3 + 5, spec Parts 10, 14, 18).

A screening run at decision date index t:
  1. builds / versions the investable universe (point-in-time),
  2. runs eligibility gates G01-G06 (every result + reason recorded),
  3. computes deterministic factors + cross-sectional scores + weighted contributions,
  4. applies the risk/reward gate (Part 14.4) - a gate, never double-counted in technical score,
  5. ranks eligible candidates, selects <=10 watchlist and <=3 entry-review,
  6. assigns one of the six operational statuses,
  7. writes an immutable prediction log entry per candidate with chained hash.

The engine may return zero candidates. It never fabricates a candidate.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import numpy as np
import sqlalchemy as sa

from ..db.schema import (candidate_evidence, factor_definitions, factor_values, gate_results,
                         prediction_log, screening_results, screening_runs, universe_membership,
                         universe_versions)
from ..util.hashing import chain_hash, payload_hash, safe_json
from ..util.timeutil import utc_now_iso
from .backtest import CostModel
from .factors import FACTOR_DEFINITIONS, FACTOR_VERSION, WEIGHTS, WEIGHT_TOTAL, compute_factors, score_cross_section
from .gates import GATE_CODES, GateRules, evaluate_gates
from .panel import Panel

STATUSES = ["RESEARCH_WATCHLIST", "ENTRY_REVIEW", "REJECTED", "INSUFFICIENT_DATA", "EXECUTION_BLOCKED", "RISK_BLOCKED"]


def _confidence(missing_factors: int, gate_ok: bool, n_obs: int) -> str:
    if not gate_ok:
        return "LOW"
    if missing_factors == 0 and n_obs >= 40:
        return "HIGH"
    if missing_factors <= 1 and n_obs >= 20:
        return "MEDIUM"
    return "LOW"


def risk_reward_estimate(panel: Panel, t: int, j: int, costs: CostModel) -> dict:
    """Symmetric deterministic reward/downside estimate using only data <= t (Part 14.4).

      reward  = mean 5-day return over the last 60 sessions conditioned on positive outcomes
      downside= mean |5-day return| conditioned on negative outcomes, floored by the worst
                single-day gap (gap risk) and the 95th-percentile 5-day loss
      both sides carry the round-trip cost fraction (entry+exit commission/fees+slippage)
      ratio   = reward_net / downside_total   (reward_net = reward - cost; downside = risk + cost)
    """
    rt_cost = costs.entry_cost + costs.exit_cost + costs.slippage_entry + costs.slippage_exit
    if t < 60:
        return {"passed": False, "reason": "insufficient history for risk/reward estimation"}
    closes = panel.close[t - 60: t + 1, j]
    finite = closes[np.isfinite(closes)]
    if len(finite) < 40:
        return {"passed": False, "reason": "insufficient observations for risk/reward estimation"}
    rets5 = finite[5:] / finite[:-5] - 1.0
    rets1 = finite[1:] / finite[:-1] - 1.0
    if len(rets5) < 10:
        return {"passed": False, "reason": "insufficient return observations"}
    pos = rets5[rets5 > 0]
    neg = rets5[rets5 < 0]
    reward = float(pos.mean()) if len(pos) else 0.0
    downside = float(-neg.mean()) if len(neg) else 0.0
    tail = float(-np.quantile(rets5, 0.05)) if len(rets5) >= 20 else float(-rets5.min())
    gap = float(-np.quantile(rets1, 0.01)) if len(rets1) >= 20 else float(-rets1.min())
    downside_risk = max(downside, tail, gap)
    reward_net = reward - rt_cost
    downside_total = downside_risk + rt_cost
    ratio = reward_net / downside_total if downside_total > 0 else 0.0
    return {"reward_gross": reward, "reward_net": reward_net, "downside_risk": downside_risk,
            "downside_total": downside_total, "ratio": ratio, "round_trip_cost": rt_cost,
            "n_obs_5d": int(len(rets5))}


def _risk_reward_gate(panel: Panel, t: int, j: int, costs: CostModel, rr_min: float = 0.5) -> dict:
    est = risk_reward_estimate(panel, t, j, costs)
    if "ratio" not in est:
        return {"passed": False, "reason": est.get("reason", "unavailable")}
    passed = est["ratio"] >= rr_min and est["reward_net"] > 0
    return {**est, "passed": bool(passed), "threshold": rr_min,
            "reason": "" if passed else (
                f"risk/reward ratio {est['ratio']:.2f} below {rr_min} "
                f"(reward_net={est['reward_net']:.4f}, downside={est['downside_total']:.4f})")}


def run_screening(engine: sa.Engine, panel: Panel, cfg: dict, *, t: int | None = None,
                  mode: str = "demo_synthetic", top_watchlist: int = 10, top_entry_review: int = 3,
                  write: bool = True) -> dict:
    """Execute one deterministic screening run at decision date index t (default: last date)."""
    if t is None:
        t = panel.n_dates - 1
    market_date = panel.dates[t]
    rules = GateRules.from_config(cfg)
    costs = CostModel.from_config(cfg)
    run_id = f"screen-{market_date}-{mode}-{uuid.uuid4().hex[:8]}"
    decision_ts = utc_now_iso()
    now = utc_now_iso()

    gates = evaluate_gates(panel, t, rules)
    eligible = gates.passed.copy()
    factors = compute_factors(panel, t, eligible)
    scoring = score_cross_section(factors)

    n = panel.n_symbols
    results = []
    # ---------------- per-symbol status ladder
    for j in range(n):
        inst = panel.symbols[j]
        sym = panel.meta["symbol"][j]
        passed_all = bool(eligible[j])
        gate_detail = gates.summary(j)
        failed_gates = [c for c in GATE_CODES if not gates.gates[c][j]]
        n_missing_factors = int(sum(bool(factors.missing[k][j]) for k in WEIGHTS))

        status: str
        reason: str
        rr: dict = {}
        if not gates.gates["G01"][j]:
            status, reason = "REJECTED", "G01 trading status: " + gates.reasons["G01"][j]
        elif not gates.gates["G02"][j]:
            status, reason = "INSUFFICIENT_DATA", "G02 data quality: " + gates.reasons["G02"][j]
        elif not gates.gates["G03"][j]:
            status, reason = "REJECTED", "G03 liquidity: " + gates.reasons["G03"][j]
        elif not gates.gates["G04"][j]:
            status, reason = "EXECUTION_BLOCKED", "G04 execution feasibility: " + gates.reasons["G04"][j]
        elif not gates.gates["G05"][j]:
            status, reason = "RISK_BLOCKED", "G05 supply/event risk: " + gates.reasons["G05"][j]
        elif not gates.gates["G06"][j]:
            status, reason = "RISK_BLOCKED", "G06 price-limit lock risk: " + gates.reasons["G06"][j]
        elif n_missing_factors > 0:
            status, reason = "INSUFFICIENT_DATA", f"missing factor inputs: {n_missing_factors} factor(s) unavailable"
        else:
            rr = _risk_reward_gate(panel, t, j, costs, rr_min=float(cfg["gates"].get("rr_min_ratio", 0.5)))
            if not rr["passed"]:
                status, reason = "RISK_BLOCKED", "risk/reward gate: " + rr["reason"]
            else:
                status, reason = "ELIGIBLE", "passed all gates"
        total_score = float(scoring["total"][j]) if np.isfinite(scoring["total"][j]) else None
        results.append({
            "instrument_id": inst, "symbol": sym, "rank": None, "total_score": total_score,
            "status": status, "reason": reason,
            "gate_passed": passed_all, "failed_gates": failed_gates, "gate_detail": gate_detail,
            "rr": rr, "n_missing_factors": n_missing_factors,
            "confidence": _confidence(n_missing_factors, passed_all, 60),
            "scores": {k: (float(v[j]) if np.isfinite(v[j]) else None) for k, v in scoring["scores"].items()},
            "contributions": {k: (float(v[j]) if np.isfinite(v[j]) else None) for k, v in scoring["contributions"].items()},
            "raw_factors": {k: (float(v[j]) if np.isfinite(v[j]) else None) for k, v in factors.raw.items()},
            "metrics": {k: (float(v[j]) if np.isfinite(v[j]) else None) for k, v in gates.metrics.items()},
        })

    # ---------------- ranking among ELIGIBLE only
    eligible_rows = [r for r in results if r["status"] == "ELIGIBLE" and r["total_score"] is not None]
    eligible_rows.sort(key=lambda r: -r["total_score"])
    for rank, r in enumerate(eligible_rows, start=1):
        r["rank"] = rank
        if rank <= top_entry_review:
            r["status"] = "ENTRY_REVIEW"
            r["reason"] = f"rank {rank} of {len(eligible_rows)} eligible by weighted score (provisional scoring v0.1.0)"
        elif rank <= top_watchlist:
            r["status"] = "RESEARCH_WATCHLIST"
            r["reason"] = f"rank {rank} of {len(eligible_rows)} eligible (watchlist, no entry review)"
        else:
            r["status"] = "REJECTED"
            r["reason"] = f"rank {rank} of {len(eligible_rows)} eligible - outside top {top_watchlist}"

    # ---------------- evidence hash over the full deterministic outcome
    evidence_bundle = [{"i": r["instrument_id"], "s": r["status"], "sc": r["total_score"],
                        "g": r["gate_passed"]} for r in results]
    evidence_hash = payload_hash({"run": run_id, "date": market_date, "bundle": evidence_bundle})

    watchlist = [r for r in results if r["status"] in ("ENTRY_REVIEW", "RESEARCH_WATCHLIST")]
    watchlist.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0))
    out = {
        "run_id": run_id, "decision_timestamp": decision_ts, "market_date": market_date, "mode": mode,
        "rule_version": rules.rule_version, "model_version": FACTOR_VERSION,
        "scoring_version": "scoring-v0.1.0-PROVISIONAL", "gate_rule_version": rules.rule_version,
        "universe_size": n, "eligible_count": len(eligible_rows),
        "watchlist_count": sum(1 for r in watchlist if r["status"] == "RESEARCH_WATCHLIST"),
        "entry_review_count": sum(1 for r in watchlist if r["status"] == "ENTRY_REVIEW"),
        "status_counts": {s: sum(1 for r in results if r["status"] == s) for s in STATUSES + ["ELIGIBLE"]},
        "watchlist": watchlist, "results": results, "evidence_hash": evidence_hash,
        "calibration_status": rules.calibration_status,
        "weights": WEIGHTS, "weights_total": WEIGHT_TOTAL,
    }
    if write:
        _persist(engine, out, panel, t)
    return out


def _persist(engine: sa.Engine, out: dict, panel: Panel, t: int) -> None:
    now = utc_now_iso()
    run_id = out["run_id"]
    with engine.begin() as conn:
        # ensure factor definitions / scoring spec rows exist
        for fd in FACTOR_DEFINITIONS:
            ex = conn.execute(sa.select(factor_definitions.c.id).where(
                factor_definitions.c.factor_code == fd["code"])).first()
            vals = {"name": fd["name"], "family": fd["family"], "description": fd["formula"],
                    "formula_text": fd["formula"], "input_fields_json": safe_json({}),
                    "unit": fd["unit"], "lookback_days": fd["lookback_days"],
                    "missing_data_rule": fd["missing_data_rule"], "normalization": fd["normalization"],
                    "benchmark": fd["benchmark"], "weight": fd["weight"], "version": FACTOR_VERSION}
            if ex:
                conn.execute(factor_definitions.update().where(factor_definitions.c.id == ex[0]).values(**vals))
            else:
                conn.execute(factor_definitions.insert().values(factor_code=fd["code"], created_at=now, **vals))
        # universe version for this date
        uv = f"U{out['market_date']}-v0.1.0"
        ex_u = conn.execute(sa.select(universe_versions.c.id).where(universe_versions.c.version == uv)).first()
        included = sum(1 for r in out["results"] if r["gate_passed"])
        excluded = len(out["results"]) - included
        if not ex_u:
            conn.execute(universe_versions.insert().values(
                version=uv, effective_date=out["market_date"], selection_version="universe-v0.1.0-PROVISIONAL",
                criteria_json=safe_json({"gates": GATE_CODES, "calibration": out["calibration_status"]}),
                included_count=included, excluded_count=excluded, data_source=out["mode"],
                calculation_version="calc-v0.1.0", calibration_status=out["calibration_status"],
                notes="point-in-time universe for decision date; provisional criteria", created_at=now))
            for r in out["results"]:
                conn.execute(universe_membership.insert().values(
                    universe_version=uv, instrument_id=r["instrument_id"], included=bool(r["gate_passed"]),
                    exclusion_reason=(None if r["gate_passed"] else r["reason"][:250]),
                    metrics_json=safe_json(r["metrics"]), created_at=now))
        conn.execute(screening_runs.insert().values(
            run_id=run_id, decision_timestamp=out["decision_timestamp"], market_date=out["market_date"],
            universe_version=uv, rule_version=out["rule_version"], model_version=out["model_version"],
            gate_rule_version=out["gate_rule_version"], data_quality_status=out["calibration_status"],
            eligible_count=out["eligible_count"], watchlist_count=out["watchlist_count"],
            entry_review_count=out["entry_review_count"], mode=out["mode"],
            inputs_json=safe_json({"panel_dates": [panel.dates[0], panel.dates[-1]], "t_index": t}),
            evidence_hash=out["evidence_hash"], created_at=now))

        prev = conn.execute(sa.select(prediction_log.c.chain_hash).order_by(
            prediction_log.c.id.desc()).limit(1)).first()
        prev_hash = prev[0] if prev else None
        for r in out["results"]:
            conn.execute(screening_results.insert().values(
                run_id=run_id, instrument_id=r["instrument_id"], symbol=r["symbol"], rank=r["rank"],
                total_score=r["total_score"], score_components_json=safe_json({"scores": r["scores"], "contributions": r["contributions"]}),
                raw_factor_values_json=safe_json(r["raw_factors"]), gate_passed=r["gate_passed"],
                data_quality_status=r["confidence"], confidence=r["confidence"], final_status=r["status"],
                status_reason=r["reason"]))
            for code in GATE_CODES:
                conn.execute(gate_results.insert().values(
                    run_id=run_id, instrument_id=r["instrument_id"], gate_code=code,
                    passed=bool(r["gate_detail"][code]["passed"]), reason=r["gate_detail"][code]["reason"],
                    inputs_json=safe_json(r["metrics"]), rule_version=out["gate_rule_version"],
                    gate_timestamp=out["decision_timestamp"]))
            for code in WEIGHTS:
                fv = r["raw_factors"].get(code)
                conn.execute(factor_values.insert().values(
                    fact_id=payload_hash({"fv": run_id, "i": r["instrument_id"], "f": code})[:32],
                    instrument_id=r["instrument_id"], source_id=1, provider_name="engine",
                    provider_version="v0.1.0", tool_name="factor_engine",
                    request_timestamp=out["decision_timestamp"], received_timestamp=out["decision_timestamp"],
                    market_date=out["market_date"], unit="factor", validation_status="VALIDATED",
                    verification_status="VERIFIED", raw_payload_hash=payload_hash({"v": fv}),
                    schema_version="v1", run_id=run_id, factor_code=code, factor_version=FACTOR_VERSION,
                    raw_value=fv, normalized_score=r["scores"].get(code),
                    weighted_contribution=r["contributions"].get(code),
                    missing_data=(fv is None), detail_json=safe_json({"weight": WEIGHTS[code]})))
            # prediction log entry only for ranked/watchlist candidates (audit trail of decisions)
            if r["status"] in ("ENTRY_REVIEW", "RESEARCH_WATCHLIST"):
                body = {"run": run_id, "i": r["instrument_id"], "s": r["status"], "sc": r["total_score"],
                        "rank": r["rank"], "gates": r["gate_detail"]}
                ch = chain_hash(prev_hash, body)
                conn.execute(prediction_log.insert().values(
                    run_id=f"{run_id}:{r['instrument_id']}", decision_timestamp=out["decision_timestamp"],
                    market_date=out["market_date"], universe_version=f"U{out['market_date']}-v0.1.0",
                    source_versions_json=safe_json({"factors": FACTOR_VERSION, "gates": out["gate_rule_version"]}),
                    data_snapshot_refs_json=safe_json({"panel_end": panel.dates[-1]}),
                    data_quality_status=r["confidence"], gate_results_json=safe_json(r["gate_detail"]),
                    factor_values_json=safe_json(r["raw_factors"]), factor_weights_json=safe_json(WEIGHTS),
                    scores_json=safe_json({"total": r["total_score"], "scores": r["scores"], "contributions": r["contributions"]}),
                    rank=r["rank"], instrument_id=r["instrument_id"], symbol=r["symbol"],
                    candidate_status=r["status"], risk_results_json=safe_json(r["rr"]),
                    rule_version=out["rule_version"], model_version=out["model_version"],
                    llm_interpretation_version=None, evidence_hash=payload_hash(body),
                    prev_chain_hash=prev_hash, chain_hash=ch, created_at=now))
                prev_hash = ch
                conn.execute(candidate_evidence.insert().values(
                    run_id=run_id, instrument_id=r["instrument_id"], evidence_type="factor_input",
                    payload_json=safe_json({"raw": r["raw_factors"], "metrics": r["metrics"]}),
                    evidence_hash=payload_hash(r["raw_factors"]), created_at=now))
