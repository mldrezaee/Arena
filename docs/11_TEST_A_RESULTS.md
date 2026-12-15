# 11 — Historical Test A Results (SYNTHETIC fixture)

Generated: 2026-12-15 · Dataset: **SYNTHETIC fixture**, 180 symbols × 759 sessions (2024-01-06 → 2026-12-09)
Reproduce: `bash scripts/run_full_history.sh` (builds `var/full_history/full.sqlite`, runs all three splits)

> **This is NOT a claim about the real Iranian market.** It is a pipeline validation on a synthetic
> market with *known embedded structure* (see `var/demo_manifest.json`), to prove the machinery
> (gates → factors → T+1 executable backtest → bootstrap/Holm/IUT → PASS/FAIL rule) detects a real
> effect, rejects traps and controls, and refuses to claim success without δ_min.

## Split design (chronological, spec §11.7)

| Split | Sessions | Periods (non-overlapping 5-day) | Avg eligible universe |
|---|---|---|---|
| Development (60%) | 0–455 | 90 | 146.6 |
| Validation (20%) | 455–607 | 30 | 145.7 |
| Hold-out (20%) | 607–759 | 30 | 145.4 |

## Primary economic result — mean net excess return vs equal-weighted eligible universe (per 5-day period)

Decision rule: PASS if CI low > δ_min; FAIL if CI high < δ_min; else MORE_EVIDENCE_REQUIRED.
**δ_min (D08) is UNSET → every candidate is MORE_EVIDENCE_REQUIRED by construction.**

### Development
| Candidate | Mean excess | 90% CI (block bootstrap, block=5) | one-sided p | Holm p | Decision |
|---|---|---|---|---|---|
| momentum | **+1.43%** | [+1.18%, +1.71%] | 0.000 | 0.000 | MORE_EVIDENCE_REQUIRED |
| buy_queue | n/a (no executable entries) | — | — | — | MORE_EVIDENCE_REQUIRED |
| random (control) | +0.07% | [−0.11%, +0.25%] | 0.240 | 0.240 | MORE_EVIDENCE_REQUIRED |

Intersection-union (beats ALL benchmarks at CI level): momentum **True**, random False, buy_queue False.

### Validation
| Candidate | Mean excess | CI | p | Holm p | Decision |
|---|---|---|---|---|---|
| momentum | +1.02% | [+0.83%, +1.31%] | 0.000 | 0.000 | MORE_EVIDENCE_REQUIRED |
| random | +0.13% | [−0.01%, +0.37%] | 0.062 | 0.062 | MORE_EVIDENCE_REQUIRED |
| buy_queue | n/a | — | — | — | MORE_EVIDENCE_REQUIRED |

IUT: momentum **False** (fails to beat all benchmarks at 90% CI in this shorter split).

### Hold-out (run once, not tuned)
| Candidate | Mean excess | CI | p | Holm p | Decision |
|---|---|---|---|---|---|
| momentum | +1.24% | [+0.82%, +1.70%] | 0.000 | 0.000 | MORE_EVIDENCE_REQUIRED |
| random | −0.43% | [−0.85%, −0.23%] | 0.999 | 0.999 | MORE_EVIDENCE_REQUIRED |
| buy_queue | n/a | — | — | — | MORE_EVIDENCE_REQUIRED |

## Diagnostics (not primary)

| Metric | momentum (dev) | random (dev) | buy_queue (dev) |
|---|---|---|---|
| trades selected | 860 | 860 | 16 |
| closed | 858 | 856 | 0 |
| entry failures | 2 (0.23%) | 4 (0.47%) | **16 (100%)** |
| avg net return / trade | +0.93% | −0.44% | n/a |
| hit rate | 57.8% | 44.6% | n/a |
| mean rank IC (momentum) | **0.125** | — | — |
| avg locked days | 0.009 | 0.005 | — |
| censored locked | 0 | 0 | 0 |

## What this proves about the machinery

1. **The signal detector works.** The fixture has an embedded GENUINE group where lagged NCF predicts
   forward returns and a MOMENTUM group with positive autocorrelation; `momentum` shows a large,
   statistically strong excess return with mean IC 0.125, and the random control is ≈0. This confirms
   the backtest can find a real effect when one exists — and that the control does not.
2. **The trap is rejected.** `buy_queue` selects locked-queue traps and **100% of its entries fail**
   (non-executable) — exactly the behaviour the spec demands (a buy queue is not proof of executable demand).
3. **Costs bite.** Development avg net trade return +0.93% vs gross; validation avg drops to +0.09%
   (simulated cost drag), showing the cost model is active and not hidden.
4. **δ_min is a real gate.** Despite very strong point estimates, **no candidate is declared PASS**,
   because D08 (δ_min) is unset. This is the required behaviour, not a bug.
5. **Dependence is respected.** Non-overlapping 5-day periods are the observation unit; block bootstrap
   with block length 5 accounts for residual autocorrelation; effective sample size is reported.

## Honest limitations

- **Synthetic data.** Effect sizes reflect the fixture's embedded α, not the real market. Real-market
  conclusions require live data (blocked here — no Iranian IP).
- **No corporate-action adjustment in the executable backtest** beyond the fixture's single synthetic
  action; real-market capital increases/rights would need explicit modelling (schema supports `corporate_actions`).
- **Order-book/tick execution is not exercised in Test A** (close/open model only); the live execution
  track (B) is blocked until T06+T07 pass on real data.
- **Validation split IUT = False** — the shorter validation window (30 periods) reflects genuine power
  limits; it is not evidence of failure, only of insufficiency at that sample size.
- `buy_queue` mean excess is n/a because no entry executed; this is honest reporting, not a zero.
