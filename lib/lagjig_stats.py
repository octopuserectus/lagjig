"""Statistics for the lagjig tools, without scipy.

The jig is analysed on whatever machine read the log, and requiring a scientific
stack to look at a text file is a good way to have nobody look at it. Everything
here is closed form or resampled; nothing needs a table.
"""

import math
import random
import statistics


# ---------------------------------------------------------------------------
# Chi-square, via the incomplete gamma function

def _gamma_p(a, x):
    """Regularised lower incomplete gamma P(a, x). Numerical Recipes 6.2."""
    if x < 0.0 or a <= 0.0:
        raise ValueError("domain")
    if x == 0.0:
        return 0.0
    lead = math.exp(-x + a * math.log(x) - math.lgamma(a))
    if x < a + 1.0:
        # Series representation; converges fast on this side of the peak.
        ap, term, total = a, 1.0 / a, 1.0 / a
        for _ in range(1000):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        return total * lead
    # Continued fraction for Q(a, x), the complement.
    tiny = 1e-300
    b, c = x + 1.0 - a, 1.0 / tiny
    d = 1.0 / b if b != 0.0 else 1.0 / tiny
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return 1.0 - lead * h


def chi2_sf(x, df):
    """P(chi2_df > x)."""
    if x <= 0.0:
        return 1.0
    return 1.0 - _gamma_p(df / 2.0, x / 2.0)


def normal_sf2(z):
    """Two-sided normal tail, P(|Z| > |z|)."""
    return math.erfc(abs(z) / math.sqrt(2.0))


# ---------------------------------------------------------------------------
# Resampling

def bootstrap_ci(values, estimator, iterations, seed, level=95.0):
    """Percentile bootstrap interval. Returns (estimate, lo, hi).

    Used wherever the quantity is a fitted or robust one -- an offset read off a
    median, a difference of two of them -- because the standard error printed
    beside a mean is the mean's and belongs to nothing else. Resampling assumes
    no shape, which matters precisely here: whether the shape is right is the
    question being asked elsewhere in the report.
    """
    if len(values) < 2 or iterations <= 0:
        return estimator(values), float("nan"), float("nan")
    rng = random.Random(seed)
    n = len(values)
    boots = sorted(estimator(rng.choices(values, k=n))
                   for _ in range(iterations))
    tail = (100.0 - level) / 2.0
    return estimator(values), _pctl(boots, tail), _pctl(boots, 100.0 - tail)


def bootstrap_diff_ci(a, b, estimator, iterations, seed, level=95.0):
    """Interval on estimator(b) - estimator(a) for two INDEPENDENT samples.

    Each is resampled on its own, which is the correct structure here: two
    captures are two separate runs of the rig, not a before/after on the same
    trials, so there is nothing to pair and a paired interval would be too
    narrow.
    """
    if len(a) < 2 or len(b) < 2 or iterations <= 0:
        return estimator(b) - estimator(a), float("nan"), float("nan")
    rng = random.Random(seed)
    na, nb = len(a), len(b)
    boots = []
    for _ in range(iterations):
        boots.append(estimator(rng.choices(b, k=nb))
                     - estimator(rng.choices(a, k=na)))
    boots.sort()
    tail = (100.0 - level) / 2.0
    return (estimator(b) - estimator(a),
            _pctl(boots, tail), _pctl(boots, 100.0 - tail))


def _pctl(srt, p):
    if not srt:
        return float("nan")
    if len(srt) == 1:
        return float(srt[0])
    pos = (p / 100.0) * (len(srt) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(srt) - 1)
    return srt[lo] + (srt[hi] - srt[lo]) * (pos - lo)


# ---------------------------------------------------------------------------
# Temporal structure -- is a run one machine state, or several?

def lag1_correlation(values):
    """Pearson r between each trial and the one after it, in log order."""
    if len(values) < 3:
        return float("nan")
    x, y = values[:-1], values[1:]
    mx, my = statistics.fmean(x), statistics.fmean(y)
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = math.sqrt(sum((a - mx) ** 2 for a in x))
    dy = math.sqrt(sum((b - my) ** 2 for b in y))
    return num / (dx * dy) if dx and dy else float("nan")


def runs_test(values):
    """Wald-Wolfowitz runs test on values above/below the median.

    Catches what a correlation coefficient misses: a run that was fast for four
    minutes and slow for the next four has a near-zero lag-1 correlation and an
    obvious block structure. Returns (z, two-sided p).
    """
    if len(values) < 20:
        return float("nan"), float("nan")
    med = statistics.median(values)
    signs = [v >= med for v in values if v != med]   # drop ties at the median
    n1 = sum(signs)
    n2 = len(signs) - n1
    if n1 == 0 or n2 == 0:
        return float("nan"), float("nan")
    runs = 1 + sum(signs[i] != signs[i - 1] for i in range(1, len(signs)))
    expect = 1.0 + 2.0 * n1 * n2 / (n1 + n2)
    var = (2.0 * n1 * n2 * (2.0 * n1 * n2 - n1 - n2)
           / (((n1 + n2) ** 2) * (n1 + n2 - 1)))
    if var <= 0.0:
        return float("nan"), float("nan")
    z = (runs - expect) / math.sqrt(var)
    return z, normal_sf2(z)


def stability(values, tick):
    """(lag-1 r, runs z, runs p, half-to-half drift, is it stable) for a run in
    log order. The thresholds live here so report and compare cannot differ."""
    r = lag1_correlation(values)
    z, p = runs_test(values)
    mid = len(values) // 2
    drift = statistics.median(values[mid:]) - statistics.median(values[:mid])
    stable = (abs(r) < 0.10 and not p < 0.01 and abs(drift) < tick / 4.0)
    return r, z, p, drift, stable


# ---------------------------------------------------------------------------
# Two-sample comparison

def mannwhitney(a, b):
    """Mann-Whitney U on two independent samples, normal approximation with a
    tie correction. Returns (z, two-sided p) for `b` shifted against `a`.

    Rank-based on purpose. Latency distributions are trapezoids with a hard
    floor and an occasional stutter three ticks out; a t-test on that is a
    statement about means that the tail can move on its own.
    """
    na, nb = len(a), len(b)
    if na < 3 or nb < 3:
        return float("nan"), float("nan")
    merged = sorted([(v, 0) for v in a] + [(v, 1) for v in b])
    ranks = [0.0] * len(merged)
    ties = 0.0
    i = 0
    while i < len(merged):
        j = i
        while j + 1 < len(merged) and merged[j + 1][0] == merged[i][0]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[k] = avg
        t = j - i + 1
        if t > 1:
            ties += t ** 3 - t
        i = j + 1

    rank_a = sum(r for r, (_, grp) in zip(ranks, merged) if grp == 0)
    u_a = rank_a - na * (na + 1) / 2.0
    mu = na * nb / 2.0
    n = na + nb
    var = na * nb / 12.0 * ((n + 1) - ties / (n * (n - 1.0)))
    if var <= 0.0:
        return float("nan"), float("nan")
    # b - a, so flip the sign of the A-based deviation.
    z = -(u_a - mu) / math.sqrt(var)
    return z, normal_sf2(z)


def ks_2samp(a, b):
    """Two-sample Kolmogorov-Smirnov. Returns (D, approximate p).

    Answers a different question from Mann-Whitney, and the pair is the point: U
    asks whether one run is SHIFTED, KS asks whether the two have the same SHAPE
    at all. Two programs whose latency differs by a constant should move U and
    leave D small; a program that is merely more erratic does the opposite.
    """
    na, nb = len(a), len(b)
    if na < 3 or nb < 3:
        return float("nan"), float("nan")
    sa, sb = sorted(a), sorted(b)
    i = j = 0
    d = 0.0
    while i < na and j < nb:
        if sa[i] <= sb[j]:
            i += 1
        else:
            j += 1
        d = max(d, abs(i / na - j / nb))
    ne = math.sqrt(na * nb / (na + nb))
    lam = (ne + 0.12 + 0.11 / ne) * d
    # Kolmogorov limiting distribution, Q(lam) = 2 sum (-1)^(k-1) e^(-2 k^2 l^2)
    total, sign = 0.0, 1.0
    for k in range(1, 101):
        term = sign * math.exp(-2.0 * k * k * lam * lam)
        total += term
        if abs(term) < 1e-12:
            break
        sign = -sign
    return d, max(0.0, min(1.0, 2.0 * total))
