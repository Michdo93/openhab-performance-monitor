"""Compares two results and checks results against limits."""
from .stats import bootstrap_ratio, is_reliable

CONTEXT_LIMITS = ("system_cpu", "openhab_cpu", "heap_used", "gc_time", "threads", "queued")


def compare_results(before, after, tolerance=0.10, percentiles=(50, 95)):
    """
    One dict per percentile. ``verdict`` is "slower" or "faster" only if the change is
    larger than the tolerance AND larger than chance explains; otherwise "same".
    """
    rows = []
    old, new = before.values(), after.values()
    for p in percentiles:
        ratio, low, high = bootstrap_ratio(old, new, p)
        verdict = "same"
        if low > 1 and ratio > 1 + tolerance:
            verdict = "slower"
        elif high < 1 and ratio < 1 - tolerance:
            verdict = "faster"
        if not (is_reliable(len(old), p) and is_reliable(len(new), p)):
            verdict = "too few values"
        rows.append({"name": f"p{p}", "before": before.statistics().get(f"p{p}"),
                     "after": after.statistics().get(f"p{p}"),
                     "ratio": ratio, "low": low, "high": high, "verdict": verdict})
    return rows


def check_limits(result, limits):
    """Names, values and limits of everything that is above its limit."""
    stats = result.statistics()
    found = []
    for name, limit in limits.items():
        if name in CONTEXT_LIMITS:
            value = result.context.get(name, {}).get("mean")
        else:
            value = stats.get(name)
        if value is None:
            if name not in stats and name not in CONTEXT_LIMITS:
                raise ValueError(f"Unknown limit {name!r}")
            continue
        if value > limit:
            found.append((name, value, limit))
    return found
