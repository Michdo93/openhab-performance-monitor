# openhab-performance-monitor

**How fast is your openHAB - and why?** `ohperf` measures response times, rule latency, the event
bus and the network, runs load, spike, stress and soak tests, and always records the *context*:
CPU, memory, Java heap, garbage collection, threads and events during the measurement.

A latency without context is half a measurement. "480 ms" means one thing with the CPU at 100 % and
something entirely different with the CPU at 5 %.

```
spike · rest:/rest/items · 70 s

  Response time          n  err      min      p50      p95      p99      max   ms
  before               100    0      ...
  spike               1500    0      ...
  after                200    0      ...
  Recovery: 2 s

  Context                                                mean    worst
  CPU of the openHAB machine [%]                          ...
```

## Installation

```bash
pip install openhab-performance-monitor
```

Python ≥ 3.9. It builds on
[python-openhab-rest-client](https://github.com/Michdo93/python-openhab-rest-client). In openHAB,
install the add-on **Metrics service** (*Add-on Store → Other Add-ons*); it delivers the context.

```bash
export OPENHAB_URL=http://openhab:8080
export OPENHAB_TOKEN=oh.ohperf.xxxxxxxx        # Main UI -> your user -> Create new API token

ohperf setup --conf /etc/openhab                # benchmark items and rules (on the openHAB machine)
ohperf check                                    # is everything ready?
```

`setup` copies only virtual items whose names start with `Perf_`, and benchmark rules for Rules DSL,
JavaScript and Python (`--engines js` for only one of them).

## Measuring

```bash
ohperf probe /rest/ /rest/items                 # one request, split into DNS, TCP, TTFB, total
ohperf ping openhab hue-bridge                  # round-trip time, jitter, loss
ohperf rule js                                  # trigger -> start -> end of a rule
ohperf baseline -o before.json                  # the normal state
ohperf load rest:/rest/items --rate 20
ohperf stress rest:/rest/items --rates 5,10,25,50
ohperf spike rest:/rest/items --rate 5 --spike 100
ohperf burst rule:js:1000 --size 20
ohperf soak update:Perf_Echo --rate 5 --hours 8
ohperf compare before.json after.json           # changed, or just chance?
ohperf report before.json -o before.html        # page with diagrams
```

| Target | What is measured |
|---|---|
| `rest:/rest/items` | a GET request |
| `update:Perf_Echo` | an item update until it comes back on the event bus |
| `command:Perf_In:Perf_Out` | a command until another item answers, e.g. through your rule |
| `rule:js:1000` | a benchmark rule: engine (`dsl`, `js`, `py`) and amount of work |
| `tcp:hue-bridge:80` | a TCP handshake with any device |

### What makes the numbers trustworthy

* **Open workload.** Requests start by timetable and do not wait for the previous answer. Response
  times count from the *planned* start, so waiting is not hidden ("coordinated omission").
* **One clock.** Rule latency is taken on the monotonic clock of the JVM; the clocks of two
  computers never have to agree.
* **Honest percentiles.** A `*` marks percentiles with fewer than five values beyond them.
* **Comparison with confidence.** `compare` reports a change only if it exceeds the tolerance *and*
  the 95 % bootstrap interval.

### What protects your home

* Only items starting with `Perf_` or `OH_Perf_` are written, unless you list others in
  `allow_items`.
* A test stops when more than half of the last 50 attempts fail or the CPU stays above 95 % for 10 s.

Still: a load test is a load. Do not run it while the house depends on openHAB.

## Configuration

`ohperf.toml` in the current folder, or `-c FILE`. Everything is optional.

```toml
[openhab]
url = "http://openhab:8080"          # the token belongs into OPENHAB_TOKEN

[guard]
max_errors = 0.5
max_cpu = 95
max_cpu_seconds = 10

[context.items]                       # values from your own items (Systeminfo binding)
ram_available = "OH_Perf_RAM_Free"

[limits]                              # exceeded -> exit code 1
p95 = 200
error_rate = 0.01
system_cpu = 80

[profiles.evening]                    # ohperf run evening
type = "spike"
target = "rest:/rest/items"
rate = 5
spike = 80

[monitor]                             # ohperf monitor
interval = 60
port = 9109
rest = ["/rest/", "/rest/items"]
ping = ["openhab"]
tcp = ["hue-bridge:80"]
rules = ["js"]

[monitor.items]                       # also write values to openHAB
"rest_total_ms{/rest/items}" = "OH_Perf_REST_Total"
```

`ohperf monitor` measures gently and permanently and serves the values for Prometheus.

Exit codes: 0 fine · 1 limit exceeded, slower or test aborted · 2 wrong usage · 3 openHAB unreachable
or something missing.

## From Python

```python
from openhab_performance_monitor import load_settings, run_spike_test, text_report

result = run_spike_test(load_settings(), "rest:/rest/items", rate=5, spike=80)
print(result.statistics("spike")["p95"], result.context["system_cpu"]["worst"])
print(text_report(result))
```

Also available: `measure_rest_request`, `measure_ping`, `measure_dns_lookup`,
`measure_rule_execution`, `run_load_test`, `run_stress_test`, `run_burst_test`, `run_soak_test`,
`calculate_statistics`, `compare_results`, `export_prometheus_metrics`.

## Book

The German book *openHAB Performance Testing* explains the method and the tool. Its examples,
including a ready-made Prometheus and Grafana stack, are in
[openHAB-Performance-Testing-Examples](https://github.com/Michdo93/openHAB-Performance-Testing-Examples).

## Development

```bash
pip install -e .[test]
pytest
```

<a href="https://www.buymeacoffee.com/Michdo93">☕ Buy me a coffee</a>

MIT License
