"""
What a load test does with every arrival. A target is a context manager with
``call(index) -> dict of extra values``; it raises an exception on failure.

    rest:/rest/items         GET request
    update:Perf_Echo         item update, measured until it returns on the event bus
    update:Perf_In:Perf_Out  the same, but the answer comes from another item, e.g.
                             because a rule writes it
    command:Perf_In:Perf_Out with a command instead of an update
    rule:js:1000             run of a benchmark rule (engine, amount of work)
    tcp:hue-bridge:80        TCP handshake
"""
import http.client
import ssl
import threading
import time
import uuid
from urllib.parse import urlsplit

from openhab import ItemEvents, OpenHABClient
from openhab.SSE import iterSSEEvents

from .probes import measure_tcp_connect

#: Only items with these prefixes may be written, so that no test switches a real device
SAFE_PREFIXES = ("Perf_", "OH_Perf_")
ENGINES = ("dsl", "js", "py")


class TargetError(Exception):
    pass


class Connections:
    """
    A pool of keep-alive connections, as light as the standard library allows.

    openHAB closes a connection after 30 s of silence. The pool therefore hands out the
    connection used last and throws away those that have been idle for too long;
    otherwise a slow test would report errors that no real client ever sees.
    """
    MAX_IDLE = 15

    def __init__(self, settings):
        self.parts = urlsplit(settings.url)
        self.timeout, self.verify = settings.timeout, settings.verify
        self.headers = ({"Authorization": f"Bearer {settings.token}"}
                        if settings.token else {})
        self.idle = []                       # (last use, connection); append/pop are atomic

    def _take(self):
        while self.idle:
            try:
                used, connection = self.idle.pop()
            except IndexError:
                break
            if time.monotonic() - used < self.MAX_IDLE:
                return connection
            connection.close()
        if self.parts.scheme == "https":
            context = ssl.create_default_context()
            if not self.verify:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            return http.client.HTTPSConnection(self.parts.netloc, timeout=self.timeout,
                                               context=context)
        return http.client.HTTPConnection(self.parts.netloc, timeout=self.timeout)

    def request(self, method, path, body=None):
        connection = self._take()
        headers = dict(self.headers)
        if body is not None:
            headers["Content-Type"] = "text/plain"
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            raise TargetError(type(error).__name__) from error
        self.idle.append((time.monotonic(), connection))
        if response.status >= 400:
            raise TargetError(f"HTTP {response.status}")
        return data


class RestTarget:
    def __init__(self, settings, path):
        self.path = path
        self.connection = Connections(settings)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def call(self, index):
        return {"size": len(self.connection.request("GET", self.path))}


class TcpTarget(RestTarget):
    def __init__(self, settings, address):
        host, _, port = address.rpartition(":")
        self.address = (host, int(port), settings.timeout)

    def call(self, index):
        try:
            measure_tcp_connect(*self.address)
        except OSError as error:
            raise TargetError(type(error).__name__) from error
        return {}


class EventTarget:
    """Writes to one item and waits until the answer appears on another one."""

    def __init__(self, settings, write, listen=None, command=False):
        listen = listen or write
        for item in (write, listen):
            if not item.startswith(SAFE_PREFIXES) and item not in settings.allow_items:
                raise ValueError(f"{item} is not a test item. Use one that starts with "
                                 f"{' or '.join(SAFE_PREFIXES)} or add it to allow_items.")
        self.settings, self.write, self.listen = settings, write, listen
        self.command = command
        self.connection = Connections(settings)
        self.run = uuid.uuid4().hex[:6]      # keeps answers of earlier runs apart
        self.waiting, self.stream = {}, None

    def __enter__(self):
        client = OpenHABClient(self.settings.url, token=self.settings.token,
                               verify=self.settings.verify)
        self.stream = ItemEvents(client).ItemStateEvent(self.listen)
        if isinstance(self.stream, dict):
            raise TargetError(f"No event stream: {self.stream['error']}")
        threading.Thread(target=self._read, daemon=True).start()
        time.sleep(0.5)                      # let openHAB register the stream
        return self

    def __exit__(self, *exc):
        self.stream.close()

    def _read(self):
        try:
            for event in iterSSEEvents(self.stream):
                now = time.perf_counter()
                value = str(event["payload"].get("value", ""))
                waiter = self.waiting.get(self.key(value))
                if waiter:
                    waiter[1:] = [now, value]
                    waiter[0].set()
        except Exception:                    # the stream ends when the test is over
            pass

    def body(self, ident):
        return ident

    def key(self, value):
        return value

    def extra(self, value):
        return {}

    def call(self, index):
        ident = f"{self.run}-{index}"
        waiter = self.waiting[ident] = [threading.Event(), None, None]
        try:
            self.send(self.body(ident))
            if not waiter[0].wait(self.settings.timeout):
                raise TargetError("no answer on the event bus")
            return {**self.extra(waiter[2]), "_end": waiter[1]}
        finally:
            del self.waiting[ident]

    def send(self, body):
        if self.command:
            self.connection.request("POST", f"/rest/items/{self.write}", body)
        else:
            self.connection.request("PUT", f"/rest/items/{self.write}/state", body)


class RuleTarget(EventTarget):
    """
    Runs a benchmark rule through the dispatcher. The rule reports how long it waited
    for its start and how long it ran, both on the monotonic clock of the JVM.
    """

    def __init__(self, settings, engine, work=1000):
        if engine not in ENGINES:
            raise ValueError(f"Unknown engine {engine!r}, choose from {', '.join(ENGINES)}")
        super().__init__(settings, "Perf_Start", "Perf_Result", command=True)
        self.engine, self.work = engine, int(work)

    def body(self, ident):
        return f"{self.engine};{ident};{self.work}"

    def key(self, value):
        parts = value.split(";")
        return parts[1] if len(parts) == 4 else None

    def extra(self, value):
        _, _, waited, ran = value.split(";")
        waited, ran = int(waited) / 1e6, int(ran) / 1e6
        return {"trigger_to_start": waited, "execution": ran, "rule_total": waited + ran}


def create_target(settings, spec):
    """Creates the target for a description such as ``rest:/rest/items``.

    An object of your own with ``call(index)`` and the methods of a context manager is
    used as it is.
    """
    if hasattr(spec, "call"):
        return spec
    kind, _, rest = spec.partition(":")
    if kind == "rest":
        return RestTarget(settings, rest if rest.startswith("/") else "/" + rest)
    if kind in ("update", "command"):
        return EventTarget(settings, *rest.split(":")[:2], command=kind == "command")
    if kind == "rule":
        return RuleTarget(settings, *rest.split(":"))
    if kind == "tcp":
        return TcpTarget(settings, rest)
    raise ValueError(f"Unknown target {spec!r}: use rest:PATH, update:ITEM[:ANSWER], "
                     "command:ITEM[:ANSWER], "
                     "rule:ENGINE[:WORK] or tcp:HOST:PORT")
