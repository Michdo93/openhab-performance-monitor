"""Reads and writes the Prometheus text format."""
import re

_LINE = re.compile(r'^([a-zA-Z_:][\w:]*)(?:\{(.*)\})?\s+(\S+)')
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


def parse_metrics(text):
    """Text format -> list of (name, labels, value)."""
    samples = []
    for line in text.splitlines():
        match = None if line.startswith("#") else _LINE.match(line)
        if match:
            name, labels, value = match.groups()
            samples.append((name, dict(_LABEL.findall(labels or "")), float(value)))
    return samples


def total(samples, name, **labels):
    """Sum of all series of a metric that carry the given labels; None if there is none."""
    found = [v for n, ls, v in samples
             if n == name and all(ls.get(k) == w for k, w in labels.items())]
    return sum(found) if found else None


def _escape(value):
    return str(value).replace("\\", r"\\").replace('"', r'\"').replace("\n", r"\n")


def export_prometheus_metrics(values):
    """
    Writes gauges in the text format.

    ``values``: list of (name, help text, labels, value); None values are left out.
    """
    lines, seen = [], set()
    for name, text, labels, value in sorted(values, key=lambda v: v[0]):
        if value is None:
            continue
        if name not in seen:
            seen.add(name)
            lines += [f"# HELP {name} {text}", f"# TYPE {name} gauge"]
        label = ",".join(f'{k}="{_escape(v)}"' for k, v in labels.items())
        lines.append(f"{name}{{{label}}} {value}" if label else f"{name} {value}")
    return "\n".join(lines) + "\n"
