# 04 — Decision Register D01–D10 (spec Part 21)

Status legend: **OPEN** (must be decided/approved by owner) · **PROVISIONAL** (implemented with documented default pending calibration/approval) · **REGISTERED** (recorded, not yet frozen).

> Nothing here is "approved" just because it appears in the spec. Each row shows what the implementation currently assumes and what evidence is required.

| ID | Decision | Status | Current implementation / assumption | Evidence required to close | Owner |
|---|---|---|---|---|---|
| D01 | Existing IMIE architecture & reuse boundaries | **OPEN** | IMIE not present in checkout (see 01). Module is self-contained; reuse seams documented in 02. | Supply IMIE repo/DB/schema for merge assessment. | Project owner |
| D02 | Primary & secondary data providers | **PROVISIONAL** | Primary = `iran-bourse-mcp` 0.6.0; Secondary = `tsetmc-mcp` 0.2.3; Quantio unused. | Live data comparison (needs Iranian IP/proxy) and license review of tsetmc-mcp. | Data Engineer + owner |
| D03 | Data licensing, access & retention | **OPEN** | Raw payloads retained append-only for audit; licenses recorded | Confirm permitted use/retention of TSETMC (unofficial API) and Codal; resolve tsetmc-mcp NOASSERTION license. | Legal/owner |
| D04 | Historical universe definition | **REGISTERED** | Point-in-time universe built from G01–G06 gates at each decision date; versioned `U<date>-v0.1.0`; exclusion reasons stored | Freeze universe criteria; verify against real historical listings/delistings. | Quant + Data |
| D05 | Eligibility gates & execution rules | **PROVISIONAL** | G01–G06 + risk/reward gate with provisional thresholds (all labelled `PROVISIONAL_UNCALIBRATED`); T+1 open entry, T+5 exit, locked → CENSORED_LOCKED | Empirical calibration on development data (liquidity thresholds, lock probability, RR threshold 0.5). | Quant + Risk |
| D06 | Actual data-source reliability & availability | **OPEN (first-week priority)** | Provider reachability recorded (blocked from sandbox); `doctor` output captured | Run a live week: success rate, latency, tick reconciliation, order-book reconstruction quality. | Data Engineer |
| D07 | Cost model & execution assumptions | **PROVISIONAL** | entry cost 0.40%, exit cost 0.50%, slippage entry 0.20%, exit 0.25% (config `[costs]`) | Validate against historical TSE/IFB commission + tax schedules by period; validate slippage from real fills. | Quant + Risk |
| D08 | Minimum economic effect δ_min | **OPEN — REGISTRATION BLOCKER** | `delta_min_net_return` empty in config → all economic decisions return **MORE_EVIDENCE_REQUIRED** (never PASS/FAIL) | Owner sets δ_min (net return terms) before freezing test registration. | Owner + Quant |
| D09 | Statistical protocol & multiple testing | **REGISTERED** | Non-overlapping 5-day periods; moving-block bootstrap (block=5, 1000 reps, 90% CI); Holm m=3; intersection-union vs benchmarks; α=0.05; PASS/FAIL/MORE rule | Confirm α and CI level; confirm δ_min ties to D08. | Statistical Validation |
| D10 | Pilot acceptance & release criteria | **OPEN** | Release classification computed from evidence (`NOT_READY` until T06+T07 PASS + live provider enumerated) | Approve acceptance gates; sign off each readiness level (see 16). | Owner |

## Decision-record template (for each future decision)

```
Decision ID / version / date:
Owner:
Evidence:
Alternatives considered:
Selected option:
Reason:
Risks:
Revisit conditions:
```

## Notes
- **D08 is the single hard blocker** for issuing any PASS/FAIL economic claim. The implementation enforces this in code (`decide()` returns MORE_EVIDENCE_REQUIRED whenever δ_min is unset), verified by `test_decision_rule_pass_fail_more_and_d08_blocker`.
- D02/D05/D07 are **provisional** and must be revisited with live/development evidence; changing them requires a versioned amendment (recorded in `model_change_log`).
