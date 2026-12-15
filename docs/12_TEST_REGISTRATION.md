# 12 — Test Registration (pre-registration for Historical Test A, spec §12.8)

Protocol version: `historical-test-a-protocol-v0.1.0-DRAFT` · Status: **DRAFT** (not frozen)
Stored in DB: `test_protocol_versions` (content-hashed) + `experiment_registry`.

## Registered items (spec §12.8)

| Item | Registered value |
|---|---|
| Universe definition | Point-in-time instruments passing gates G01–G06 at each decision date (versioned `U<date>-v0.1.0`). |
| Universe version | `universe-v0.1.0-PROVISIONAL` |
| Eligibility gates | G01 trading status, G02 data quality, G03 liquidity, G04 execution feasibility, G05 supply/event risk, G06 price-limit/lock risk, plus risk/reward gate (Part 14.4). |
| Decision timestamp | End of trading day T (close). |
| Entry model | First executable opportunity on T+1: open price × (1 + slippage) × (1 + entry cost); FAILS and is recorded if not tradable or locked buy queue. Never T close. |
| Exit model | T+5 close (5 sessions from entry) × (1 − slippage) × (1 − exit cost); if locked/non-tradable, hold and mark; after `max_exit_delay_days` (10) → **CENSORED_LOCKED** (never dropped). |
| Cost model | `cost-v0.1.0-PROVISIONAL`: entry 0.40%, exit 0.50%, slippage entry 0.20%, exit 0.25%. Each component recorded separately per trade. |
| Holding period | 5 trading days (1–4 day horizons are secondary research only, not mixed into primary result). |
| Data-quality rules | T01–T10 validation; UNVERIFIED data cannot enter ranking as VERIFIED; missing fields are NULL. |
| Missing-data treatment | Missing factor → NO_SCORE → INSUFFICIENT_DATA status; missing price/volume → gate failure; never zero-filled. |
| Exclusion rules | Any failed mandatory gate → excluded (cannot be restored by score); every exclusion has a reason. |
| Development dates | Earliest 60% of trading sessions (computed from data span). |
| Validation dates | Next 20%. |
| Hold-out dates | Final 20% — **protected**, not touched during tuning. |
| δ_min | **UNSET** — pending approval (D08). |
| Primary metric | Net executable return of the selected portfolio/candidate set, measured as excess over the equal-weighted eligible universe. |
| Statistical method | Moving-block bootstrap (block length 5) on non-overlapping 5-day period series; 90% CI; one-sided p. |
| Alpha | 0.05. |
| Multiple-testing correction | Holm adjustment, m = 3 candidates (momentum, buy_queue, random). |
| PASS/FAIL/MORE rule | PASS if CI low > δ_min; FAIL if CI high < δ_min; else MORE_EVIDENCE_REQUIRED. If δ_min unset → always MORE_EVIDENCE_REQUIRED. |
| Permitted review frequency | Weekly (during pilot). |
| Max time/budget | TBD by owner. |
| Permitted changes | Only via a versioned amendment (`test_protocol_versions.status = AMENDED` + `amendment_note`); no silent protocol changes. |

## Candidate & benchmark set (spec §11.8–11.9)

- **Candidates:** `momentum` (5-day return top-N), `buy_queue` (confirmed buy queue at T close), `random` (seeded control).
- **Benchmarks:** `cash` (0), `universe_ew` (equal-weighted eligible universe, same execution model), `random_match` (industry × liquidity-tercile matched).
- Primary economic test is **candidate net return vs benchmarks**, not a top-minus-bottom decile spread (no short assumption).

## Estimation notes (planning, not guarantees)

- Independent observation unit = non-overlapping 5-trading-day period (~48/year; ~240 over 5 years). Overlapping stock-days are NOT treated as independent.
- Power planning (assumed IC sd 0.12, one-sided α 0.05, 80% power): IC 0.05 → ~36 periods; 0.03 → ~99; 0.02 → ~223. **Actual power must be recomputed from observed data.**
- Economic assumptions checked, not hardcoded as truth: cross-sectional 5-day return sd ~5.5%, round-trip cost ~1.25% (config).

## Amendment log
| Version | Date | Change | Note |
|---|---|---|---|
| v0.1.0-DRAFT | 2026-12-15 | initial registration | δ_min pending (D08); status DRAFT, not frozen |
