"""Settings from ohperf.toml, environment variables and the command line."""
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from openhab import Items, OpenHABClient

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


@dataclass
class Settings:
    url: str = "http://localhost:8080"
    token: str = None
    verify: bool = True
    timeout: float = 10
    workers: int = 100
    allow_items: list = field(default_factory=list)
    max_errors: float = 0.5              # share of failed attempts that stops a test
    max_cpu: float = 95                  # percent ...
    max_cpu_seconds: int = 10            # ... for so long stops a test
    context_interval: float = 1.0
    context_items: dict = field(default_factory=dict)
    limits: dict = field(default_factory=dict)
    monitor: dict = field(default_factory=dict)
    profiles: dict = field(default_factory=dict)

    def client(self):
        return OpenHABClient(self.url, token=self.token, timeout=self.timeout,
                             verify=self.verify)

    def read_item(self, name):
        """State of an item as a number; None if it has none."""
        if not hasattr(self, "_items"):
            self._items = Items(self.client())
        state = self._items.getItemState(name)
        try:
            return float(str(state).split()[0])
        except (ValueError, IndexError):
            return None


SECTIONS = {
    "openhab": ("url", "token", "verify"),
    "test": ("timeout", "workers", "allow_items"),
    "guard": ("max_errors", "max_cpu", "max_cpu_seconds"),
}


def load_settings(path=None, **overrides):
    """
    Reads ``path`` or ./ohperf.toml if it exists. OPENHAB_URL and OPENHAB_TOKEN win over
    the file, arguments win over both.
    """
    values, data = {}, {}
    if path or Path("ohperf.toml").exists():
        data = tomllib.loads(Path(path or "ohperf.toml").read_text(encoding="utf-8"))
    known = {*SECTIONS, "context", "limits", "monitor", "profiles"}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown section [{min(unknown)}] in the configuration")
    for section, names in SECTIONS.items():
        for name, value in data.get(section, {}).items():
            if name not in names:
                raise ValueError(f"Unknown setting {name!r} in section [{section}]")
            values[name] = value
    context = data.get("context", {})
    values["context_interval"] = context.get("interval", 1.0)
    values["context_items"] = context.get("items", {})
    for section in ("limits", "monitor", "profiles"):
        values[section] = data.get(section, {})
    for name in ("url", "token"):
        if os.environ.get(f"OPENHAB_{name.upper()}"):
            values[name] = os.environ[f"OPENHAB_{name.upper()}"]
    values.update({k: v for k, v in overrides.items() if v is not None})
    settings = Settings(**values)
    settings.url = settings.url.rstrip("/")
    return settings
