"""
Load tests with an open workload model: arrivals follow a timetable and do not wait
for the previous answer - like people pressing buttons and sensors sending values.
"""
import threading
import time
from dataclasses import dataclass

from .context import ContextSampler
from .result import Result, Sample
from .stats import percentile
from .targets import TargetError, create_target


@dataclass
class Stage:
    name: str
    seconds: float
    rate: float = 0          # arrivals per second
    burst: int = 0           # instead: this many arrivals at the same moment


def timetable(stages):
    """Planned starts as a list of (second, stage name)."""
    plan, begin = [], 0.0
    for stage in stages:
        if stage.burst:
            plan += [(begin, stage.name)] * stage.burst
        else:
            plan += [(begin + i / stage.rate, stage.name)
                     for i in range(int(round(stage.seconds * stage.rate)))]
        begin += stage.seconds
    return plan, begin


class Guard:
    """Stops a test before it harms the system."""

    def __init__(self, settings, context):
        self.settings, self.context = settings, context
        self.recent = []
        self.reason = ""

    def add(self, ok):
        self.recent.append(ok)
        del self.recent[:-50]

    def check(self):
        errors = self.recent.count(False)
        if len(self.recent) >= 20 and errors / len(self.recent) > self.settings.max_errors:
            self.reason = f"{errors} of the last {len(self.recent)} attempts failed"
        limit, seconds = self.settings.max_cpu, self.settings.max_cpu_seconds
        last = [s.get("system_cpu") or 0 for s in self.context.samples[-seconds:]]
        if len(last) == seconds and min(last) > limit:
            self.reason = f"CPU above {limit:g} % for {seconds} s"
        return self.reason


def run_test(settings, target, stages, name="test", progress=None):
    """Runs a target through the stages and returns a Result."""
    plan, duration = timetable(stages)
    label = target if isinstance(target, str) else type(target).__name__
    result = Result(name, label, [vars(s) for s in stages])
    lock, position, stop = threading.Lock(), iter(range(len(plan))), threading.Event()

    with create_target(settings, target) as action, \
            ContextSampler(settings.url, settings.context_interval, settings.context_items,
                           settings.read_item) as context:
        guard = Guard(settings, context)
        begin = time.perf_counter() + 0.2

        def work():
            while not stop.is_set():
                with lock:
                    index = next(position, None)
                if index is None:
                    return
                planned, stage = plan[index]
                if stop.wait(max(0.0, begin + planned - time.perf_counter())):
                    return
                start = time.perf_counter()
                extra, error = {}, ""
                try:
                    extra = action.call(index)
                except TargetError as problem:
                    error = str(problem)
                end = extra.pop("_end", None) or time.perf_counter()
                sample = Sample(round(planned, 4), (end - begin - planned) * 1000,
                                (end - start) * 1000, not error, stage, error, extra)
                with lock:
                    result.samples.append(sample)
                    guard.add(not error)

        workers = [threading.Thread(target=work, daemon=True)
                   for _ in range(min(settings.workers, len(plan)))]
        for worker in workers:
            worker.start()
        while any(w.is_alive() for w in workers) or time.perf_counter() < begin + duration:
            time.sleep(0.2)
            if progress:
                progress(min(time.perf_counter() - begin, duration), duration,
                         len(result.samples))
            if guard.check():
                result.aborted = guard.reason
                stop.set()
                break
        for worker in workers:
            worker.join(timeout=settings.timeout + 1)

    result.duration = min(duration, time.perf_counter() - begin)
    result.samples.sort(key=lambda s: s.t)
    result.context = context.summary()
    result.context_samples = context.samples
    if context.missing and not any("system_cpu" in s for s in context.samples):
        result.environment["context_missing"] = context.missing
    return result


def run_load_test(settings, target, rate=5, seconds=60, **options):
    """Constant load. With a low rate this is the baseline."""
    return run_test(settings, target, [Stage("load", seconds, rate)],
                    options.pop("name", "load"), **options)


def run_stress_test(settings, target, rates=(5, 10, 25, 50), seconds=20, **options):
    """Load that rises step by step."""
    return run_test(settings, target, [Stage(f"{r:g}/s", seconds, r) for r in rates],
                    "stress", **options)


def run_spike_test(settings, target, rate=5, spike=50, before=20, seconds=5, after=30,
                   name="spike", **options):
    """A sudden peak between two calm phases; also measures the recovery time."""
    stages = [Stage("before", before, rate), Stage("spike", seconds, spike),
              Stage("after", after, rate)]
    result = run_test(settings, target, stages, name, **options)
    result.recovery_seconds = recovery_time(result, before + seconds)
    return result


def run_burst_test(settings, target, size=20, bursts=5, pause=5, **options):
    """Many arrivals at exactly the same moment, repeated a few times."""
    return run_test(settings, target, [Stage(f"burst {i + 1}", pause, burst=size)
                                       for i in range(bursts)], "burst", **options)


def run_soak_test(settings, target, rate=5, hours=2, **options):
    """Constant load over hours; the trends show slow degradation."""
    return run_test(settings, target, [Stage("soak", hours * 3600, rate)], "soak",
                    **options)


def recovery_time(result, end_of_spike, factor=1.5, window=2.0):
    """
    Seconds from the end of the spike until the response times are normal again: the
    p95 of a window stays below ``factor`` times the p95 before. None: not reached.
    """
    before = result.values("before")
    after = [s for s in result.samples if s.stage == "after"]
    if not before or not after:
        return None
    limit = percentile(before, 95) * factor
    last_bad, end = 0.0, max(s.t for s in after)
    t = end_of_spike
    while t <= end:
        inside = [s for s in after if t <= s.t < t + window]
        if inside and (not all(s.ok for s in inside)
                       or percentile([s.ms for s in inside], 95) > limit):
            last_bad = t + window - end_of_spike
        t += window
    return None if end_of_spike + last_bad > end else last_bad


def measure_rule_execution(settings, engine="js", work=1000, count=100, rate=5, **options):
    """Runs a benchmark rule ``count`` times; see RuleTarget for the values."""
    return run_test(settings, f"rule:{engine}:{work}",
                    [Stage("rule", count / rate, rate)], "rule", **options)
