"""Command line: ohperf <command> [options]"""
import argparse
import shutil
import sys
from pathlib import Path

from openhab import Items, Rules

from . import __version__
from .compare import check_limits, compare_results
from .config import load_settings
from .load import (measure_rule_execution, run_burst_test, run_load_test, run_soak_test,
                   run_spike_test, run_stress_test)
from .monitor import Monitor
from .probes import measure_dns_lookup, measure_ping, measure_rest_request
from .prometheus import export_prometheus_metrics
from .report import _number, html_report, text_comparison, text_report
from .result import Result
from .targets import TargetError

OPENHAB_FILES = Path(__file__).parent / "openhab"
BENCH_ITEMS = ("Perf_Start", "Perf_Dsl", "Perf_Js", "Perf_Py", "Perf_Result", "Perf_Echo")


def parser():
    p = argparse.ArgumentParser(prog="ohperf", description="Measure the performance of "
                                "openHAB, always together with its context.")
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-c", "--config", help="configuration file (default: ./ohperf.toml)")
    p.add_argument("--url", help="address of openHAB, e.g. http://openhab:8080")
    p.add_argument("--token-file", help="file with the API token")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="is everything ready for measuring?")
    s = sub.add_parser("setup", help="copy the benchmark items and rules")
    s.add_argument("--conf", required=True, help="openHAB folder, e.g. /etc/openhab")
    s.add_argument("--engines", default="dsl,js,py", help="default: dsl,js,py")

    s = sub.add_parser("probe", help="measure one or more REST endpoints once")
    s.add_argument("paths", nargs="*", default=["/rest/"])
    s = sub.add_parser("ping", help="round-trip time, jitter and loss")
    s.add_argument("hosts", nargs="+")
    s.add_argument("-n", "--count", type=int, default=20)
    s.add_argument("--port", type=int, help="measure the TCP handshake to this port")
    s = sub.add_parser("dns", help="duration of name lookups")
    s.add_argument("hosts", nargs="+")

    def test(name, text, target="rest:/rest/items", **defaults):
        s = sub.add_parser(name, help=text)
        if target:
            s.add_argument("target", nargs="?", default=target,
                           help="rest:PATH, update:ITEM[:ANSWER], "
                                "command:ITEM[:ANSWER], rule:ENGINE[:WORK] or tcp:HOST:PORT")
        for option, value in defaults.items():
            kind = str if isinstance(value, str) else type(value)
            s.add_argument("--" + option, type=kind, default=value,
                           help=f"default: {value}")
        s.add_argument("-o", "--output", help="save the result (.json or .html)")
        return s

    test("baseline", "low constant load: the normal state", rate=1.0, seconds=60.0)
    test("load", "constant load", rate=10.0, seconds=60.0)
    test("stress", "load that rises step by step", rates="5,10,25,50", seconds=20.0)
    test("spike", "sudden peak and recovery", rate=5.0, spike=50.0, before=20.0,
         seconds=5.0, after=30.0)
    test("recovery", "like spike, with a long observation afterwards", rate=5.0,
         spike=100.0, before=20.0, seconds=10.0, after=120.0)
    test("burst", "many requests at the same moment", size=20, bursts=5, pause=5.0)
    test("soak", "constant load over hours", rate=5.0, hours=2.0)
    s = test("rule", "latency and duration of a benchmark rule", None, work=1000, count=100,
             rate=5.0)
    s.add_argument("engine", nargs="?", default="js", choices=("dsl", "js", "py"))
    s = sub.add_parser("run", help="run a profile from the configuration")
    s.add_argument("profile")
    s.add_argument("-o", "--output", help="save the result (.json or .html)")

    s = sub.add_parser("report", help="show a saved result")
    s.add_argument("result")
    s.add_argument("-o", "--output", help="write an HTML page")
    s = sub.add_parser("compare", help="compare two saved results")
    s.add_argument("before")
    s.add_argument("after")
    s.add_argument("--tolerance", type=float, default=0.10, help="default: 0.10")
    s = sub.add_parser("monitor", help="measure permanently for Prometheus and openHAB")
    s.add_argument("--once", action="store_true", help="one round, print the metrics")
    s.add_argument("--port", type=int)
    return p


def _progress(now, total, count):
    if sys.stderr.isatty():
        end = "\n" if now >= total else "\r"
        print(f"  {now:5.0f} / {total:.0f} s, {count} answers ", end=end, file=sys.stderr)


def _save(result, path):
    if path and path.endswith(".html"):
        Path(path).write_text(html_report(result), encoding="utf-8")
    elif path:
        result.save(path)


def run_named(settings, kind, target, o):
    """Starts a test type with its options (from the command line or a profile)."""
    options = {"progress": _progress}
    if kind in ("baseline", "load"):
        return run_load_test(settings, target, o["rate"], o["seconds"], name=kind, **options)
    if kind == "stress":
        rates = o["rates"]
        if isinstance(rates, str):
            rates = [float(r) for r in rates.split(",")]
        return run_stress_test(settings, target, rates, o["seconds"], **options)
    if kind in ("spike", "recovery"):
        return run_spike_test(settings, target, o["rate"], o["spike"], o["before"],
                              o["seconds"], o["after"], name=kind, **options)
    if kind == "burst":
        return run_burst_test(settings, target, o["size"], o["bursts"], o["pause"],
                              **options)
    if kind == "soak":
        return run_soak_test(settings, target, o["rate"], o["hours"], **options)
    if kind == "rule":
        return measure_rule_execution(settings, o["engine"], o["work"], o["count"],
                                      o["rate"], **options)
    raise ValueError(f"Unknown test type {kind!r}")


def command_check(settings):
    client, problems = settings.client(), 0

    def show(ok, text, fix=""):
        nonlocal problems
        problems += not ok
        print(f"  {'ok     ' if ok else 'MISSING'}  {text}" + (f"  -> {fix}" if not ok else ""))

    show(client.isLoggedIn, f"openHAB at {settings.url}", "check address and token")
    if not client.isLoggedIn:
        return 3
    show(measure_rest_request(settings.url + "/rest/metrics/prometheus")["status"] == 200,
         "metrics service", "install the add-on 'Metrics service'")
    show(bool(settings.token), "API token", "set OPENHAB_TOKEN")
    names = {i["name"] for i in Items(client).getItems(fields="name")}
    missing = [i for i in BENCH_ITEMS if i not in names]
    show(not missing, "benchmark items", f"ohperf setup; missing: {', '.join(missing)}")
    if settings.token:
        rules = {r["name"]: r["status"]["status"]
                 for r in Rules(client).getRules(summary=False)}
        for name in ("Perf Dispatcher", "Perf Stoppuhr DSL", "Perf Stoppuhr JS",
                     "Perf Stoppuhr Python"):
            show(rules.get(name) in ("IDLE", "RUNNING"), f"rule {name}",
                 "ohperf setup; is the scripting add-on installed?")
    return 1 if problems else 0


def command_setup(args):
    conf = Path(args.conf)
    if not (conf / "items").is_dir():
        raise ValueError(f"{conf} does not look like an openHAB configuration folder")
    engines = args.engines.split(",")
    files = ["items/performance.items", "rules/perf_dispatcher.rules"]
    files += [name for engine, name in (("dsl", "rules/perf_dsl.rules"),
                                        ("js", "automation/js/perf_js.js"),
                                        ("py", "automation/python/perf_py.py"))
              if engine in engines]
    for name in files:
        target = conf / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(OPENHAB_FILES / name, target)
        print(f"  {target}")
    return 0


def command_probe(settings, paths):
    print(f"  {'Endpoint':<32}{'HTTP':>5}{'DNS':>7}{'TCP':>7}{'TTFB':>8}{'total':>8} ms"
          f"{'size':>8} kB")
    failed = 0
    for path in paths:
        r = measure_rest_request(settings.url + path, settings.token, settings.timeout,
                                 settings.verify)
        failed += r["status"] != 200
        print(f"  {path:<32}{r['status']:>5}{_number(r.get('dns')):>7}"
              f"{_number(r.get('tcp')):>7}{_number(r.get('ttfb')):>8}"
              f"{_number(r['total']):>8}{r['size'] / 1000:>11.1f}"
              + (f"  {r['error']}" if r["error"] else ""))
    return 1 if failed else 0


def command_ping(args):
    print(f"  {'Host':<24}{'method':>10}{'min':>8}{'p50':>8}{'max':>8}{'jitter':>8}  ms"
          f"{'loss':>7}")
    lost = 0
    for host in args.hosts:
        r = measure_ping(host, args.count, port=args.port)
        rtt = [f"{r['rtt'][k]:.2f}" if r["rtt"]["n"] else "-" for k in ("min", "p50", "max")]
        lost += r["loss"] == 1
        print(f"  {host:<24}{r['method']:>10}{rtt[0]:>8}{rtt[1]:>8}{rtt[2]:>8}"
              f"{r['jitter']:>8.2f}{r['loss'] * 100:>9.0f} %")
    return 1 if lost else 0


def command_monitor(settings, args):
    monitor = Monitor(settings)
    if args.once:
        print(export_prometheus_metrics(monitor.round()), end="")
        return 0
    port = args.port or settings.monitor.get("port", 9109)
    monitor.serve(port)
    print(f"Measuring every {monitor.interval} s, metrics on port {port}", flush=True)
    monitor.run()
    return 0


def command_test(settings, args):
    if args.command == "run":
        if args.profile not in settings.profiles:
            raise ValueError(f"No profile {args.profile!r}. Known: "
                             + (", ".join(settings.profiles) or "none"))
        options = dict(settings.profiles[args.profile])
        kind = options.pop("type")
        # defaults of the command line also apply to profiles
        target = [options.pop("target")] if "target" in options else []
        values = vars(parser().parse_args([kind, *target])) | options
    else:
        kind, values = args.command, vars(args)
    result = run_named(settings, kind, values.get("target"), values)
    _save(result, args.output)
    print(text_report(result))
    broken = check_limits(result, settings.limits)
    for name, value, limit in broken:
        print(f"  LIMIT {name}: {_number(value)} > {_number(limit)}")
    return 1 if broken or result.aborted else 0


def run(args):
    if args.command == "setup":
        return command_setup(args)
    if args.command == "report":
        result = Result.load(args.result)
        if args.output:
            _save(result, args.output)
        else:
            print(text_report(result))
        return 0
    if args.command == "compare":
        rows = compare_results(Result.load(args.before), Result.load(args.after),
                               args.tolerance)
        print(text_comparison(rows))
        return 1 if any(r["verdict"] == "slower" for r in rows) else 0
    if args.command == "ping":
        return command_ping(args)
    if args.command == "dns":
        for host in args.hosts:
            print(f"  {host:<34}{measure_dns_lookup(host):>8.2f} ms")
        return 0
    token = Path(args.token_file).read_text().strip() if args.token_file else None
    settings = load_settings(args.config, url=args.url, token=token)
    if args.command == "check":
        return command_check(settings)
    if args.command == "probe":
        return command_probe(settings, args.paths)
    if args.command == "monitor":
        return command_monitor(settings, args)
    return command_test(settings, args)


def main(argv=None):
    """Exit codes: 0 fine, 1 limit exceeded or slower, 2 wrong usage, 3 no openHAB."""
    args = parser().parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        return 130
    except TargetError as error:
        print(f"ohperf: {error}", file=sys.stderr)
        return 3
    except (OSError, ValueError, KeyError) as error:
        print(f"ohperf: {error}", file=sys.stderr)
        return 2
