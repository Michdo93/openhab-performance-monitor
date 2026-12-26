"""Reports as text for the terminal and as a self-contained HTML page."""
import html

from .context import FIELDS
from .stats import trend

COLUMNS = ("min", "p50", "p95", "p99", "max")


def _number(value):
    if value is None:
        return "-"
    return f"{value:.0f}" if abs(value) >= 100 else f"{value:.1f}"


def _row(label, stats):
    cells = "".join(
        f"{_number(stats.get(c)) + ('*' if c in stats.get('unreliable', ()) else ' '):>9}"
        for c in COLUMNS)
    return f"  {label:<18}{stats['n']:>6}{stats['errors']:>5} {cells}"


def text_report(result):
    """Key figures, stages, context and - for long tests - trends."""
    out = [f"{result.name} · {result.target} · {result.duration:.0f} s"]
    if result.aborted:
        out.append(f"ABORTED: {result.aborted}")
    out += ["", f"  {'Response time':<18}{'n':>6}{'err':>5} "
            + "".join(f"{c + ' ':>9}" for c in COLUMNS) + "  ms"]
    names = list(dict.fromkeys(s["name"] for s in result.stages))
    if len(names) > 1:
        out += [_row(name, result.statistics(name)) for name in names]
    overall = result.statistics()
    out.append(_row("all", overall))
    service = result.statistics(key="service_ms")
    if overall["n"] and overall["p95"] > 1.2 * service["p95"] + 1:
        out.append(_row("without waiting", service))
    for key, label in (("trigger_to_start", "trigger to start"),
                       ("execution", "execution"), ("rule_total", "both in openHAB")):
        stats = result.statistics(key=key)
        if stats["n"]:
            out.append(_row(label, stats))
    if overall.get("unreliable"):
        out.append("  * fewer than five values beyond this percentile")
    if overall["errors"]:
        errors = {}
        for sample in result.samples:
            if not sample.ok:
                errors[sample.error] = errors.get(sample.error, 0) + 1
        out.append("  Errors: " + ", ".join(f"{n} x {e}" for e, n in errors.items()))
    out.append(f"  Throughput {result.throughput:.1f}/s")
    if result.name in ("spike", "recovery"):
        out.append("  Recovery: " + ("not within the test" if result.recovery_seconds is None
                                     else f"{result.recovery_seconds:.0f} s"))
    out += ["", f"  {'Context':<50}{'mean':>9}{'worst':>9}"]
    for name, value in result.context.items():
        unit, label = FIELDS[name]
        out.append(f"  {label + (f' [{unit}]' if unit else ''):<50.50}"
                   f"{_number(value['mean']):>9}{_number(value['worst']):>9}")
    if "context_missing" in result.environment:
        out.append("  ! No data from openHAB. Is the metrics add-on installed?")
    if result.duration >= 600:
        out += ["", "  Trend per hour"]
        out += [f"  {label:<50}{value:>+9.1f} {unit}"
                for label, value, unit in trends(result)]
    return "\n".join(out)


def trends(result):
    """Slopes per hour of response time, heap and threads."""
    rows = [("Response time", trend([(s.t, s.ms) for s in result.samples if s.ok]), "ms")]
    for name in ("heap_used", "threads", "openhab_cpu"):
        points = [(s["t"], s.get(name)) for s in result.context_samples]
        if name == "heap_used":              # the floor of the sawtooth, not its teeth
            points = _floor(points)
        rows.append((FIELDS[name][1], trend(points), FIELDS[name][0]))
    return rows


def _floor(points, window=60):
    lowest = {}
    for t, value in points:
        if value is not None:
            key = int(t // window)
            if key not in lowest or value < lowest[key][1]:
                lowest[key] = (t, value)
    return list(lowest.values())


def text_comparison(rows):
    out = [f"  {'':<6}{'before':>9}{'after':>9}{'change':>9}   95 % interval"]
    for r in rows:
        out.append(f"  {r['name']:<6}{_number(r['before']):>9}{_number(r['after']):>9}"
                   f"{(r['ratio'] - 1) * 100:>+8.0f}%   "
                   f"{(r['low'] - 1) * 100:+.0f} ... {(r['high'] - 1) * 100:+.0f} %"
                   f"   {r['verdict']}")
    return "\n".join(out)


# ---------------------------------------------------------------- HTML
WIDTH, HEIGHT, LEFT = 860, 190, 52


def _chart(title, unit, series, end):
    """One small diagram; series: list of (label, color, points, dots?)."""
    points = [v for _, _, data, _ in series for _, v in data]
    if not points or not end:
        return ""
    top = max(points) * 1.08 or 1

    def xy(t, v):
        return (f"{LEFT + t / end * (WIDTH - LEFT - 8):.1f},"
                f"{HEIGHT - 22 - v / top * (HEIGHT - 34):.1f}")

    body = []
    for i in range(5):
        value = top * i / 4
        y = xy(0, value).split(",")[1]
        body.append(f'<line x1="{LEFT}" x2="{WIDTH - 8}" y1="{y}" y2="{y}" class="grid"/>'
                    f'<text x="{LEFT - 6}" y="{float(y) + 4}" class="tick">'
                    f'{_number(value)}</text>')
    for i in range(6):
        x = xy(end * i / 5, 0).split(",")[0]
        body.append(f'<text x="{x}" y="{HEIGHT - 6}" class="tick x">'
                    f'{end * i / 5:.0f} s</text>')
    for _, color, data, dots in series:
        if dots:
            step = max(1, len(data) // 4000)
            body += ['<circle r="1.8" fill="{}" cx="{}" cy="{}"/>'.format(
                color, *xy(t, v).split(",")) for t, v in data[::step]]
        else:
            body.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" '
                        f'points="{" ".join(xy(t, v) for t, v in data)}"/>')
    legend = " ".join(f'<span style="color:{c}">■</span> {html.escape(label)}'
                      for label, c, data, _ in series if data)
    return (f"<h2>{html.escape(title)} <small>{unit}</small></h2><p>{legend}</p>"
            f'<svg viewBox="0 0 {WIDTH} {HEIGHT}" role="img" '
            f'aria-label="{html.escape(title)}">{"".join(body)}</svg>')


def html_report(result):
    """A page without external files: figures above, response times and context below."""
    end = result.duration
    samples = [s for s in result.samples if s.ok]

    def line(name):
        return [(s["t"], s[name]) for s in result.context_samples
                if s.get(name) is not None and s["t"] <= end]

    charts = [
        _chart("Response time", "ms",
               [("each attempt", "#E65C00", [(s.t, s.ms) for s in samples], True)], end),
        _chart("CPU", "%", [("machine", "#2E6DA4", line("system_cpu"), False),
                            ("openHAB", "#D9822B", line("openhab_cpu"), False)], end),
        _chart("Java heap", "MB", [("used", "#3A8A4F", line("heap_used"), False)], end),
        _chart("Events on the event bus", "1/s",
               [("events", "#6A4C93", line("events"), False)], end),
    ]
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(result.name)} - {html.escape(result.target)}</title>
<style>
body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 900px; margin: 2rem auto;
       padding: 0 1rem; color: #2b2b2b; background: #fff }}
h1 {{ border-top: 4px solid #f60; padding-top: .6rem; font-size: 1.6rem }}
h2 {{ font-size: 1.1rem; margin: 1.6rem 0 0 }} h2 small {{ color: #6e6e6e }}
p {{ margin: .2rem 0 }} svg {{ width: 100%; height: auto }}
pre {{ background: #25282c; color: #e6e6e6; padding: 1rem; overflow-x: auto }}
.grid {{ stroke: #ddd }} .tick {{ font-size: 11px; fill: #6e6e6e; text-anchor: end }}
.x {{ text-anchor: middle }}
</style></head><body>
<h1>{html.escape(result.name)}</h1>
<p>{html.escape(result.target)} · {html.escape(result.started)}</p>
<pre>{html.escape(text_report(result))}</pre>
{"".join(charts)}
</body></html>
"""
