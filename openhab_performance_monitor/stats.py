"""Statistics for measured values: percentiles, confidence, comparison, trend."""
import math
import random

PERCENTILES = (50, 90, 95, 99)


def percentile(values, p):
    """Percentile with linear interpolation (same definition as numpy's default)."""
    data = sorted(values)
    if not data:
        return math.nan
    pos = (len(data) - 1) * p / 100
    low = math.floor(pos)
    high = min(low + 1, len(data) - 1)
    return data[low] + (data[high] - data[low]) * (pos - low)


def is_reliable(n, p):
    """A percentile needs values beyond it: at least five, otherwise it is an anecdote."""
    return n * (100 - p) / 100 >= 5


def calculate_statistics(values, errors=0):
    """Key figures of a series. ``errors`` counts attempts that gave no value."""
    data = sorted(values)
    n = len(data)
    total = n + errors
    result = {"n": n, "errors": errors, "error_rate": errors / total if total else 0.0}
    if not n:
        return result
    mean = math.fsum(data) / n
    variance = math.fsum((v - mean) ** 2 for v in data) / (n - 1) if n > 1 else 0.0
    result.update(min=data[0], max=data[-1], mean=mean, variance=variance,
                  stdev=math.sqrt(variance))
    for p in PERCENTILES:
        result[f"p{p}"] = percentile(data, p)
    result["unreliable"] = [f"p{p}" for p in PERCENTILES if not is_reliable(n, p)]
    return result


def jitter(values):
    """Mean absolute difference between consecutive values."""
    values = list(values)
    if len(values) < 2:
        return 0.0
    return sum(abs(b - a) for a, b in zip(values, values[1:])) / (len(values) - 1)


def bootstrap_ratio(before, after, p=50, rounds=1000, seed=1):
    """
    How much did a percentile change? Returns (ratio, low, high).

    low and high enclose 95 % of the ratios seen when both series are drawn again and
    again from themselves. If 1.0 lies outside, chance alone hardly explains the change.
    """
    rng = random.Random(seed)
    before, after = list(before), list(after)
    base = percentile(before, p)
    if not base or not after:
        return math.nan, math.nan, math.nan
    ratios = []
    for _ in range(rounds):
        a = percentile(rng.choices(before, k=len(before)), p)
        b = percentile(rng.choices(after, k=len(after)), p)
        if a:
            ratios.append(b / a)
    return percentile(after, p) / base, percentile(ratios, 2.5), percentile(ratios, 97.5)


def trend(points):
    """
    Slope per hour of (seconds, value) pairs after Theil and Sen: the median of the
    slopes between pairs of points. A few outliers do not bend it.
    """
    points = [(t, v) for t, v in points if v is not None]
    if len(points) > 300:                       # 300 points give 45 000 pairs - enough
        step = len(points) / 300
        points = [points[int(i * step)] for i in range(300)]
    slopes = [(v2 - v1) / (t2 - t1)
              for i, (t1, v1) in enumerate(points)
              for t2, v2 in points[i + 1:] if t2 != t1]
    return percentile(slopes, 50) * 3600 if slopes else 0.0
