"""Statistical validation (spec Part 12) for Historical Test A.

  * Independent observation unit = non-overlapping 5-trading-day period.
  * Moving-block bootstrap for confidence intervals (respects temporal dependence).
  * Holm adjustment over the candidate family (m=3).
  * Intersection-union test for outperforming ALL benchmarks.
  * PASS / FAIL / MORE_EVIDENCE_REQUIRED against delta_min (D08).

delta_min (D08) is a mandatory registration blocker. If it is unset (empty in config),
the economic decision is reported as MORE_EVIDENCE_REQUIRED with status
'PENDING_D08' - never PASS and never FAIL.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class BootstrapCI:
    estimate: float
    ci_low: float
    ci_high: float
    ci_level: float
    method: str
    block_length: int
    n_bootstrap: int
    n_periods: int


def moving_block_bootstrap_ci(x: np.ndarray, *, reps: int = 1000, block_length: int = 5,
                              level: float = 0.90, seed: int = 42) -> BootstrapCI:
    """Moving-block bootstrap of the mean of a (possibly dependent) series.

    Resamples contiguous blocks of length `block_length` with replacement and computes the
    percentile CI of the mean statistic."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n == 0:
        return BootstrapCI(float("nan"), float("nan"), float("nan"), level, "moving_block", block_length, reps, 0)
    est = float(x.mean())
    if n < 2:
        return BootstrapCI(est, est, est, level, "moving_block", block_length, reps, n)
    bl = max(1, min(block_length, n))
    n_blocks = int(np.ceil(n / bl))
    rng = np.random.default_rng(seed)
    starts = np.arange(0, n - bl + 1)
    means = np.empty(reps)
    for r in range(reps):
        idx = rng.choice(starts, size=n_blocks, replace=True)
        sample = np.concatenate([x[s:s + bl] for s in idx])[:n]
        means[r] = sample.mean()
    lo = float(np.quantile(means, (1 - level) / 2))
    hi = float(np.quantile(means, 1 - (1 - level) / 2))
    return BootstrapCI(est, lo, hi, level, "moving_block", bl, reps, n)


def holm_adjust(p_values: dict[str, float]) -> dict[str, float]:
    """Holm step-down adjusted p-values for the candidate family."""
    items = [(k, v) for k, v in p_values.items() if v is not None and np.isfinite(v)]
    items.sort(key=lambda kv: kv[1])
    m = len(items)
    adjusted = {}
    running_max = 0.0
    for i, (k, p) in enumerate(items):
        adj = min(1.0, (m - i) * p)
        running_max = max(running_max, adj)
        adjusted[k] = running_max
    return adjusted


def one_sided_p_from_bootstrap(samples: np.ndarray, null_value: float = 0.0) -> float:
    """One-sided bootstrap p-value: fraction of bootstrap means <= null_value (for a positive edge)."""
    s = samples[np.isfinite(samples)]
    if len(s) == 0:
        return float("nan")
    return float(np.mean(s <= null_value))


def bootstrap_means(x: np.ndarray, *, reps: int = 1000, block_length: int = 5, seed: int = 42) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n == 0:
        return np.array([])
    bl = max(1, min(block_length, n))
    n_blocks = int(np.ceil(n / bl))
    rng = np.random.default_rng(seed)
    starts = np.arange(0, n - bl + 1)
    out = np.empty(reps)
    for r in range(reps):
        idx = rng.choice(starts, size=n_blocks, replace=True)
        out[r] = np.concatenate([x[s:s + bl] for s in idx])[:n].mean()
    return out


@dataclass
class Decision:
    candidate: str
    metric: str
    estimate: float
    ci_low: float
    ci_high: float
    delta_min: float | None
    status: str            # PASS | FAIL | MORE_EVIDENCE_REQUIRED
    reason: str


def decide(ci: BootstrapCI, delta_min: float | None, candidate: str, metric: str) -> Decision:
    """Apply the PASS/FAIL/MORE_EVIDENCE_REQUIRED rule of spec 12.7."""
    if delta_min is None:
        return Decision(candidate, metric, ci.estimate, ci.ci_low, ci.ci_high, None, "MORE_EVIDENCE_REQUIRED",
                        "delta_min (D08) not approved - economic validation is a registration blocker and "
                        "cannot be declared PASS or FAIL")
    if ci.ci_low > delta_min:
        return Decision(candidate, metric, ci.estimate, ci.ci_low, ci.ci_high, delta_min, "PASS",
                        f"lower CI bound {ci.ci_low:.5f} exceeds delta_min {delta_min:.5f}")
    if ci.ci_high < delta_min:
        return Decision(candidate, metric, ci.estimate, ci.ci_low, ci.ci_high, delta_min, "FAIL",
                        f"upper CI bound {ci.ci_high:.5f} below delta_min {delta_min:.5f}")
    return Decision(candidate, metric, ci.estimate, ci.ci_low, ci.ci_high, delta_min, "MORE_EVIDENCE_REQUIRED",
                    f"CI [{ci.ci_low:.5f}, {ci.ci_high:.5f}] includes delta_min {delta_min:.5f}")


def effective_sample_size(x: np.ndarray, max_lag: int = 10) -> float:
    """Rough effective sample size from the first significant autocorrelation (Newey-West style)."""
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    if n < 5:
        return float(n)
    xc = x - x.mean()
    var = np.mean(xc ** 2)
    if var <= 0:
        return float(n)
    rho_sum = 0.0
    for lag in range(1, min(max_lag, n - 1) + 1):
        rho = np.mean(xc[:-lag] * xc[lag:]) / var
        if abs(rho) < 2 / np.sqrt(n):
            break
        rho_sum += (1 - lag / n) * rho
    return float(n / max(1.0, 1 + 2 * rho_sum))
