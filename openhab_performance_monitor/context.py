"""
The context of a measurement: what else was going on while the clock was running.

A thread samples CPU, memory, garbage collection, threads and queues once per second.
"""
import threading
import time
import urllib.request
from urllib.parse import urlsplit

import psutil

from .prometheus import parse_metrics, total
from .stats import calculate_statistics

MB = 1024 * 1024
#: name -> (unit, description); the order is the order of the reports
FIELDS = {
    "system_cpu": ("%", "CPU of the openHAB machine"),
    "openhab_cpu": ("%", "CPU of the openHAB process"),
    "load1": ("", "Load average, 1 minute"),
    "ram_available": ("MB", "Available memory of the machine"),
    "heap_used": ("MB", "Used Java heap"),
    "gc_time": ("ms/s", "Garbage collection per second"),
    "threads": ("", "Java threads"),
    "queued": ("", "Tasks waiting in thread pools"),
    "events": ("1/s", "Events on the event bus"),
    "client_cpu": ("%", "CPU of the measuring process (one core = 100)"),
}
#: Pools whose queue only holds timers for later, not work that is waiting now
TIMER_POOLS = ("mdns-addon-suggestion-finder", "discovery", "thingManager", "common",
               "audio-pcm-websocket", "scheduler")


def is_local(url):
    return urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1")


class ContextSampler:
    """
    with ContextSampler("http://openhab:8080") as context:
        ...                       # measure
    context.summary()
    """

    def __init__(self, url, interval=1.0, items=None, reader=None):
        self.url = url.rstrip("/") + "/rest/metrics/prometheus"
        self.interval = interval
        self.local = is_local(url)
        self.items = items or {}             # e.g. {"ram_available": "OH_Perf_RAM_Free"}
        self.reader = reader                 # function(item name) -> float
        self.samples = []
        self.missing = None                  # why the metrics service gave nothing
        self._last = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._process = psutil.Process()

    def __enter__(self):
        self._start = time.perf_counter()
        self._process.cpu_percent()
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=15)

    def _run(self):
        while True:
            self.samples.append(self.sample())
            if self._stop.wait(self.interval):
                return

    def sample(self):
        now = time.perf_counter()
        row = {"t": round(now - self._start, 2)}
        try:
            with urllib.request.urlopen(self.url, timeout=10) as response:
                metrics = parse_metrics(response.read().decode())
            row.update(self._from_metrics(metrics, now))
        except (OSError, ValueError) as error:
            self.missing = str(error)
        if self.local:
            row["ram_available"] = psutil.virtual_memory().available / MB
        for name, item in self.items.items():
            row[name] = self.reader(item)
        if self.samples:                     # the first interval is too short to be true
            row["client_cpu"] = self._process.cpu_percent()
        return row

    def _from_metrics(self, m, now):
        def percent(name):
            value = total(m, name)
            return None if value is None or value < 0 else value * 100

        heap = total(m, "jvm_memory_used_bytes", area="heap")
        row = {
            "system_cpu": percent("system_cpu_usage"),
            "openhab_cpu": percent("process_cpu_usage"),
            "load1": total(m, "system_load_average_1m"),
            "heap_used": heap / MB if heap is not None else None,
            "threads": total(m, "jvm_threads_live_threads"),
            "queued": sum(v for n, labels, v in m if n == "executor_queued_tasks"
                          and labels.get("name") not in TIMER_POOLS),
        }
        # Counters only become meaningful as the difference between two samples
        counters = {"gc_time": (total(m, "jvm_gc_pause_seconds_sum") or 0) * 1000,
                    "events": total(m, "event_count_total") or 0}
        if self._last:
            last_time, last = self._last
            for name, value in counters.items():
                row[name] = max(0.0, value - last[name]) / (now - last_time)
        self._last = (now, counters)
        return row

    def summary(self):
        """name -> mean and maximum (for available memory: the minimum) of each value."""
        result = {}
        for name in FIELDS:
            values = [s[name] for s in self.samples if s.get(name) is not None]
            if values:
                stats = calculate_statistics(values)
                worst = "min" if name == "ram_available" else "max"
                result[name] = {"mean": stats["mean"], "worst": stats[worst]}
        return result
