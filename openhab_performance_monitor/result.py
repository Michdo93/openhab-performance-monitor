"""The result of a test run: all samples, the context and the key figures."""
import json
import platform
import time
from dataclasses import asdict, dataclass, field

from .stats import calculate_statistics


@dataclass
class Sample:
    t: float                 # planned start, seconds since the beginning of the test
    ms: float                # response time, counted from the PLANNED start
    service_ms: float        # time from the actual start: what a naive tool reports
    ok: bool = True
    stage: str = ""
    error: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class Result:
    name: str
    target: str
    stages: list
    samples: list = field(default_factory=list)
    context: dict = field(default_factory=dict)
    context_samples: list = field(default_factory=list)
    started: str = ""
    duration: float = 0.0
    aborted: str = ""
    environment: dict = field(default_factory=dict)
    recovery_seconds: float = None

    def __post_init__(self):
        self.started = self.started or time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self.environment = self.environment or {
            "client": platform.platform(), "python": platform.python_version()}

    def values(self, stage=None, key="ms"):
        """Measured values of successful samples; key may also be a name from ``extra``."""
        return [getattr(s, key) if hasattr(s, key) else s.extra[key]
                for s in self.samples if s.ok and stage in (None, s.stage)
                and (hasattr(s, key) or key in s.extra)]

    def statistics(self, stage=None, key="ms"):
        errors = sum(1 for s in self.samples if not s.ok and stage in (None, s.stage))
        return calculate_statistics(self.values(stage, key), errors)

    @property
    def throughput(self):
        done = [s.t + s.ms / 1000 for s in self.samples if s.ok]
        return len(done) / max(self.duration, max(done)) if done else 0.0

    def save(self, path):
        data = asdict(self)
        with open(path, "w", encoding="utf-8") as file:
            json.dump(data, file)

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as file:
            data = json.load(file)
        data["samples"] = [Sample(**s) for s in data["samples"]]
        return cls(**data)
