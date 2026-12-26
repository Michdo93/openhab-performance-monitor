"""Unit tests without openHAB: a small HTTP server stands in for the REST API."""
import json
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from openhab_performance_monitor import (Result, Sample, Settings, Stage, bootstrap_ratio,
                                         calculate_statistics, check_limits,
                                         compare_results, export_prometheus_metrics,
                                         html_report, load_settings, measure_ping,
                                         measure_rest_request, parse_metrics, percentile,
                                         run_burst_test, run_spike_test, run_test,
                                         text_report, trend)
from openhab_performance_monitor.cli import main
from openhab_performance_monitor.load import timetable
from openhab_performance_monitor.prometheus import total
from openhab_performance_monitor.targets import EventTarget, create_target

METRICS = """# HELP system_cpu_usage x
system_cpu_usage{metric="a"} 0.25
process_cpu_usage 0.2
jvm_memory_used_bytes{area="heap",id="Eden"} 1048576
jvm_memory_used_bytes{area="heap",id="Old"} 1048576
jvm_memory_used_bytes{area="nonheap",id="Meta \\"x\\""} 7
jvm_threads_live_threads 42
jvm_gc_pause_seconds_sum{gc="G1"} 1.5E-1
event_count_total{topic="openhab/items/A/state"} 10
"""


class Server:
    """Answers after ``delay`` seconds; ``serial`` allows one request at a time."""

    def __init__(self):
        self.delay, self.serial, self.fail = 0, False, False
        lock, outer = threading.Lock(), self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if "metrics" in self.path:
                    return self.answer(200, METRICS.encode())
                if outer.serial:
                    with lock:
                        time.sleep(outer.delay)
                else:
                    time.sleep(outer.delay)
                self.answer(500 if outer.fail else 200, b"x" * 1000)

            def answer(self, status, body):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.http.shutdown()


# ---------------------------------------------------------------- statistics
def test_percentiles_interpolate_linearly():
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile(range(101), 95) == 95
    assert math.isnan(percentile([], 50))


def test_statistics_count_errors_and_mark_small_samples():
    s = calculate_statistics([10] * 98 + [500, 500], errors=100)
    assert s["mean"] == pytest.approx(19.8)
    assert s["p50"] == 10 and s["max"] == 500
    assert s["error_rate"] == 0.5
    assert s["unreliable"] == ["p99"]
    assert calculate_statistics([])["n"] == 0


def test_trend_ignores_outliers():
    points = [(t, t / 3600 * 7 + (1000 if t % 700 == 0 else 0)) for t in range(0, 7200, 10)]
    assert trend(points) == pytest.approx(7, rel=0.01)


def test_bootstrap_interval_encloses_the_ratio():
    ratio, low, high = bootstrap_ratio(range(100, 200), range(200, 400, 2))
    assert ratio == pytest.approx(2, rel=0.01) and low < ratio < high


# ---------------------------------------------------------------- Prometheus
def test_parse_and_export_round_trip():
    samples = parse_metrics(METRICS)
    assert total(samples, "jvm_memory_used_bytes", area="heap") == 2 * 1048576
    assert total(samples, "missing") is None
    text = export_prometheus_metrics([("a_ms", "help", {"p": 'x"y'}, 1.5),
                                      ("b", "none", {}, None)])
    assert text == '# HELP a_ms help\n# TYPE a_ms gauge\na_ms{p="x\\"y"} 1.5\n'


# ---------------------------------------------------------------- probes
def test_rest_request_phases_are_ordered(server):
    server.delay = 0.05
    r = measure_rest_request(server.url + "/rest/")
    assert r["status"] == 200 and r["size"] == 1000
    assert r["dns"] <= r["tcp"] <= r["ttfb"] <= r["total"]
    assert r["ttfb"] >= 50


def test_rest_request_reports_errors():
    r = measure_rest_request("http://127.0.0.1:1/")
    assert r["status"] == 0 and "ConnectionRefused" in r["error"]


def test_ping_falls_back_to_tcp(server):
    port = server.http.server_port
    r = measure_ping("127.0.0.1", 3, 0.01, port=port)
    assert r["method"] == f"tcp:{port}" and r["loss"] == 0
    assert measure_ping("127.0.0.1", 2, 0.01, port=1)["loss"] == 1


# ---------------------------------------------------------------- load engine
def test_timetable():
    plan, duration = timetable([Stage("a", 2, 2), Stage("b", 1, burst=3)])
    assert plan == [(0, "a"), (0.5, "a"), (1, "a"), (1.5, "a")] + [(2, "b")] * 3
    assert duration == 3


def test_waiting_counts_as_response_time(server):
    """One worker, 50 ms per answer, 40/s: requests queue up, a naive timer hides it."""
    server.delay = 0.05
    r = run_test(Settings(server.url, workers=1), "rest:/x", [Stage("s", 1, 40)])
    assert r.statistics()["n"] == 40
    assert r.statistics(key="service_ms")["p95"] < 100
    assert r.statistics()["p95"] > 500
    assert r.context["system_cpu"]["mean"] == 25
    assert r.context["heap_used"]["mean"] == 2


def test_burst_against_a_serial_server(server):
    server.delay, server.serial = 0.03, True
    r = run_burst_test(Settings(server.url), "rest:/x", size=10, bursts=1, pause=0.5)
    assert r.statistics()["max"] > 280
    assert len(r.samples) == 10


def test_spike_measures_recovery(server):
    server.delay, server.serial = 0.01, True
    r = run_spike_test(Settings(server.url), "rest:/x", rate=10, spike=200, before=2,
                       seconds=1, after=6)
    assert 0 < r.recovery_seconds <= 4
    assert "Recovery" in text_report(r)


def test_guard_stops_a_failing_test(server):
    server.fail = True
    r = run_test(Settings(server.url), "rest:/x", [Stage("s", 30, 50)])
    assert "failed" in r.aborted and r.duration < 5
    assert r.samples[0].error == "HTTP 500"


def test_only_test_items_may_be_written():
    with pytest.raises(ValueError, match="not a test item"):
        EventTarget(Settings(), "Wohnzimmer_Licht")
    EventTarget(Settings(allow_items=["Wohnzimmer_Licht"]), "Wohnzimmer_Licht")
    for wrong in ("ftp:x", "rule:perl"):
        with pytest.raises(ValueError):
            create_target(Settings(), wrong)


# ---------------------------------------------------------------- results
def result(values, **more):
    return Result("load", "rest:/x", [{"name": "load", "seconds": 1, "rate": 1}],
                  [Sample(i, v, v, stage="load") for i, v in enumerate(values)],
                  duration=len(values), **more)


def test_save_and_load(tmp_path):
    r = result([1, 2, 3], context={"system_cpu": {"mean": 5, "worst": 9}})
    r.save(tmp_path / "r.json")
    assert Result.load(tmp_path / "r.json") == r


def test_compare_needs_size_and_significance():
    base = result([100 + i % 20 for i in range(400)])
    assert [r["verdict"] for r in compare_results(base, base)] == ["same", "same"]
    slower = result([150 + i % 20 for i in range(400)])
    assert compare_results(base, slower)[0]["verdict"] == "slower"
    assert compare_results(slower, base)[0]["verdict"] == "faster"
    few = compare_results(base, result([500] * 20))
    assert few[1]["verdict"] == "too few values"


def test_limits():
    r = result([100] * 10, context={"system_cpu": {"mean": 80, "worst": 99}})
    assert check_limits(r, {"p95": 50, "system_cpu": 90}) == [("p95", 100, 50)]
    with pytest.raises(ValueError):
        check_limits(r, {"p42": 1})


def test_html_report_is_self_contained():
    r = result([1, 5, 9], context_samples=[{"t": 0, "system_cpu": 1}, {"t": 1, "system_cpu": 3}])
    page = html_report(r)
    assert "<svg" in page and "http" not in page.replace("http-equiv", "")


# ---------------------------------------------------------------- configuration, CLI
def test_configuration(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENHAB_URL", raising=False)
    monkeypatch.delenv("OPENHAB_TOKEN", raising=False)
    file = tmp_path / "ohperf.toml"
    file.write_text('[openhab]\nurl = "http://a:8080/"\n[limits]\np95 = 5\n'
                    '[context]\ninterval = 2\n')
    s = load_settings(file)
    assert (s.url, s.limits, s.context_interval) == ("http://a:8080", {"p95": 5}, 2)
    monkeypatch.setenv("OPENHAB_URL", "http://b:8080")
    assert load_settings(file).url == "http://b:8080"
    assert load_settings(file, url="http://c").url == "http://c"
    file.write_text("[tets]\n")
    with pytest.raises(ValueError, match="tets"):
        load_settings(file)


def test_cli_load_profile_and_compare(server, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("OPENHAB_URL", server.url)
    config = tmp_path / "c.toml"
    config.write_text('[limits]\np50 = 0.001\n[profiles.short]\ntype = "burst"\n'
                      'target = "rest:/x"\nsize = 3\nbursts = 1\npause = 0.2\n')
    out = str(tmp_path / "r.json")
    assert main(["-c", str(config), "run", "short", "-o", out]) == 1
    assert "LIMIT p50" in capsys.readouterr().out
    assert len(json.load(open(out))["samples"]) == 3
    assert main(["load", "rest:/x", "--rate", "50", "--seconds", "1", "-o", out]) == 0
    assert main(["compare", out, out]) == 0
    assert main(["report", out, "-o", str(tmp_path / "r.html")]) == 0
    assert main(["load", "bogus:/x"]) == 2


def test_idle_connections_are_replaced(server):
    from openhab_performance_monitor.targets import Connections
    pool = Connections(Settings(server.url))
    pool.request("GET", "/x")
    first = pool.idle[0][1]
    pool.request("GET", "/x")
    assert pool.idle[0][1] is first
    pool.idle[0] = (time.monotonic() - 20, first)
    pool.request("GET", "/x")
    assert pool.idle[0][1] is not first
