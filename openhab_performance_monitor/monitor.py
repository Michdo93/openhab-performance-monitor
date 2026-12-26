"""Continuous monitoring: a few gentle probes, for Prometheus and for openHAB items."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from openhab import Items

from .load import measure_rule_execution
from .probes import (measure_dns_lookup, measure_ping, measure_rest_request,
                     measure_tcp_connect)
from .prometheus import export_prometheus_metrics
from .targets import SAFE_PREFIXES, TargetError


def collect(settings):
    """One round of all configured probes -> list of (name, help, labels, value)."""
    m, values = settings.monitor, []

    def add(name, text, value, **labels):
        values.append((f"ohperf_{name}", text, labels, value))

    for path in m.get("rest", ["/rest/"]):
        r = measure_rest_request(settings.url + path, settings.token, settings.timeout,
                                 settings.verify)
        ok = 200 <= r["status"] < 400
        add("rest_up", "1 if the endpoint answered without an error", int(ok), path=path)
        if ok:
            add("rest_ttfb_ms", "Time to first byte", r["ttfb"], path=path)
            add("rest_total_ms", "Complete response time", r["total"], path=path)
            add("rest_size_bytes", "Size of the response", r["size"], path=path)
    for host in m.get("ping", []):
        r = measure_ping(host, count=m.get("ping_count", 5))
        add("ping_rtt_ms", "Median round-trip time", r["rtt"].get("p50"), host=host)
        add("ping_jitter_ms", "Jitter of the round-trip time", r["jitter"], host=host)
        add("ping_loss_ratio", "Share of lost packets", r["loss"], host=host)
    for target in m.get("tcp", []):
        host, _, port = target.rpartition(":")
        try:
            duration = measure_tcp_connect(host, int(port))
        except OSError:
            duration = None
        add("tcp_up", "1 if the port accepts connections", int(duration is not None),
            target=target)
        add("tcp_connect_ms", "Duration of the TCP handshake", duration, target=target)
    for host in m.get("dns", []):
        try:
            duration = measure_dns_lookup(host)
        except OSError:
            duration = None
        add("dns_lookup_ms", "Duration of the name resolution", duration, host=host)
    for engine in m.get("rules", []):
        try:
            result = measure_rule_execution(settings, engine, m.get("rule_work", 100),
                                            count=5, rate=2)
        except (TargetError, ValueError) as error:
            print(f"rule probe {engine}: {error}")
            continue
        add("rule_up", "1 if the benchmark rule answered",
            int(result.statistics()["errors"] == 0), engine=engine)
        for key in ("trigger_to_start", "execution"):
            add(f"rule_{key}_ms", "Median of the benchmark rule",
                result.statistics(key=key).get("p50"), engine=engine)
    return values


def find(values, name):
    """Looks up ``rest_total_ms`` or ``rest_total_ms{/rest/items}``."""
    name, _, label = name.partition("{")
    label = label.rstrip("}")
    for metric, _, labels, value in values:
        if metric == f"ohperf_{name}" and (not label or label in labels.values()):
            return value
    return None


class Monitor:
    """Measures in a fixed rhythm, serves /metrics and updates openHAB items."""

    def __init__(self, settings):
        self.settings = settings
        self.interval = settings.monitor.get("interval", 60)
        self.mapping = settings.monitor.get("items", {})
        for item in self.mapping.values():
            if not item.startswith(SAFE_PREFIXES) and item not in settings.allow_items:
                raise ValueError(f"{item} is not a performance item; see allow_items")
        self.values = []
        self.stop = threading.Event()

    def round(self):
        self.values = collect(self.settings)
        if self.mapping:
            items = Items(self.settings.client())
            for name, item in self.mapping.items():
                value = find(self.values, name)
                items.postUpdate(item, "UNDEF" if value is None else f"{value:.3f}")
        return self.values

    def run(self):
        while not self.stop.is_set():
            start = time.monotonic()
            self.round()
            self.stop.wait(max(1.0, self.interval - (time.monotonic() - start)))

    def serve(self, port):
        monitor = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                found = self.path == "/metrics"
                body = export_prometheus_metrics(monitor.values).encode() if found else b""
                self.send_response(200 if found else 404)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("", port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
