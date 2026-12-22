"""Statistics for deciding whether a PR is really slower than main.

Everything here is pure stdlib so the tool runs on any CI image.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, asdict
from functools import lru_cache
from typing import List, Optional, Sequence


def median(xs: Sequence[float]) -> float:
    s = sorted(xs)
    n = len(s)
    if n == 0:
        raise ValueError("median of empty sequence")
    mid = n // 2
    return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2.0


def _percentile(sorted_xs: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile, q in [0, 1]."""
    if not sorted_xs:
        raise ValueError("percentile of empty sequence")
    pos = q * (len(sorted_xs) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    frac = pos - lo
    return sorted_xs[lo] * (1 - frac) + sorted_xs[hi] * frac


# --------------------------------------------------------------------------- #
# Bootstrap confidence interval for the ratio median(PR) / median(main)
# --------------------------------------------------------------------------- #
@dataclass
class BootstrapResult:
    ratio: float      # point estimate, e.g. 1.18 means PR is 18% slower
    low: float        # lower CI bound on the ratio
    high: float       # upper CI bound on the ratio
    confidence: float
    resamples: int


def bootstrap_ratio_ci(
    main: Sequence[float],
    pr: Sequence[float],
    confidence: float = 0.95,
    resamples: int = 10000,
    seed: Optional[int] = 0,
) -> BootstrapResult:
    """Percentile bootstrap CI on median(pr)/median(main).

    Each group is resampled independently with replacement; the spread of
    the resulting ratios tells us how much the ratio could move by chance.
    """
    if len(main) < 2 or len(pr) < 2:
        raise ValueError("need at least 2 trials per version")
    if min(main) <= 0:
        raise ValueError("main latencies must be positive")
    rng = random.Random(seed)
    nm, np_ = len(main), len(pr)
    ratios: List[float] = []
    for _ in range(resamples):
        m = median([main[rng.randrange(nm)] for _ in range(nm)])
        p = median([pr[rng.randrange(np_)] for _ in range(np_)])
        ratios.append(p / m)
    ratios.sort()
    tail = (1 - confidence) / 2
    return BootstrapResult(
        ratio=median(pr) / median(main),
        low=_percentile(ratios, tail),
        high=_percentile(ratios, 1 - tail),
        confidence=confidence,
        resamples=resamples,
    )


# --------------------------------------------------------------------------- #
# Mann-Whitney U (one-sided: is PR stochastically greater than main?)
# --------------------------------------------------------------------------- #
@dataclass
class MannWhitneyResult:
    u: float          # U statistic for the PR sample
    p_value: float    # one-sided p-value for "PR is slower"
    method: str       # "exact" or "normal"


def _rank(values: Sequence[float]) -> List[float]:
    """Average ranks (1-based), ties share the mean of their positions."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


@lru_cache(maxsize=None)
def _u_count(n1: int, n2: int, u: int) -> int:
    """Number of arrangements of n1 x's and n2 y's giving U_x == u."""
    if u < 0 or u > n1 * n2:
        return 0
    if n1 == 0 or n2 == 0:
        return 1 if u == 0 else 0
    # Largest element is either an x (beats all n2 y's) or a y.
    return _u_count(n1 - 1, n2, u - n2) + _u_count(n1, n2 - 1, u)


def mann_whitney_u(pr: Sequence[float], main: Sequence[float]) -> MannWhitneyResult:
    n1, n2 = len(pr), len(main)
    if n1 == 0 or n2 == 0:
        raise ValueError("need samples in both groups")
    combined = list(pr) + list(main)
    ranks = _rank(combined)
    r1 = sum(ranks[:n1])
    u1 = r1 - n1 * (n1 + 1) / 2.0
    has_ties = len(set(combined)) != len(combined)

    if not has_ties and n1 * n2 <= 2500:
        total = math.comb(n1 + n2, n1)
        u_int = int(round(u1))
        tail = sum(_u_count(n1, n2, k) for k in range(u_int, n1 * n2 + 1))
        return MannWhitneyResult(u=u1, p_value=tail / total, method="exact")

    # Normal approximation with tie correction + continuity correction.
    n = n1 + n2
    mu = n1 * n2 / 2.0
    counts = {}
    for v in combined:
        counts[v] = counts.get(v, 0) + 1
    tie_term = sum(t ** 3 - t for t in counts.values())
    var = n1 * n2 / 12.0 * ((n + 1) - tie_term / (n * (n - 1)))
    if var <= 0:
        return MannWhitneyResult(u=u1, p_value=1.0, method="normal")
    z = (u1 - mu - 0.5) / math.sqrt(var)
    p = 0.5 * math.erfc(z / math.sqrt(2))
    return MannWhitneyResult(u=u1, p_value=min(max(p, 0.0), 1.0), method="normal")


# --------------------------------------------------------------------------- #
# Verdict
# --------------------------------------------------------------------------- #
METHODS = ("bootstrap", "mannwhitney", "both")


@dataclass
class Verdict:
    regression: bool
    improvement: bool
    significant: bool
    large_enough: bool
    change: float          # ratio - 1, e.g. 0.18 = 18% slower
    ci_low: float          # change at lower CI bound
    ci_high: float         # change at upper CI bound
    p_value: float
    threshold: float
    alpha: float
    method: str
    main_median: float
    pr_median: float
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


def decide(
    main: Sequence[float],
    pr: Sequence[float],
    threshold: float = 0.10,
    alpha: float = 0.05,
    method: str = "bootstrap",
    resamples: int = 10000,
    seed: Optional[int] = 0,
) -> Verdict:
    """Fail only if the slowdown is BOTH statistically real AND large enough."""
    if method not in METHODS:
        raise ValueError(f"method must be one of {METHODS}")
    bs = bootstrap_ratio_ci(main, pr, confidence=1 - alpha, resamples=resamples, seed=seed)
    mw = mann_whitney_u(pr, main)

    sig_bs = bs.low > 1.0
    sig_mw = mw.p_value < alpha
    significant = {"bootstrap": sig_bs, "mannwhitney": sig_mw, "both": sig_bs and sig_mw}[method]
    change = bs.ratio - 1.0
    large = change > threshold
    regression = significant and large
    improvement = bs.high < 1.0 and (method == "bootstrap" or mw.p_value > 1 - alpha)

    pct = f"{change:+.1%}"
    if regression:
        reason = f"{pct} is statistically significant and above the {threshold:.0%} threshold"
    elif significant and change > 0:
        reason = f"{pct} is real but below the {threshold:.0%} threshold"
    elif change > threshold:
        reason = f"{pct} looks large, but the confidence interval includes no change (likely noise)"
    elif improvement:
        reason = f"{pct}: PR is significantly faster"
    else:
        reason = f"{pct} is within noise"

    return Verdict(
        regression=regression,
        improvement=improvement,
        significant=significant,
        large_enough=large,
        change=change,
        ci_low=bs.low - 1.0,
        ci_high=bs.high - 1.0,
        p_value=mw.p_value,
        threshold=threshold,
        alpha=alpha,
        method=method,
        main_median=median(main),
        pr_median=median(pr),
        reason=reason,
    )
