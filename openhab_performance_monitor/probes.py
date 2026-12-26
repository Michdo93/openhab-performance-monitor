"""Single measurements: HTTP request with its phases, DNS lookup, TCP connect, ping."""
import http.client
import os
import re
import socket
import ssl
import subprocess
import time
from urllib.parse import urlsplit

from .stats import calculate_statistics, jitter


def _ms(start):
    return (time.perf_counter() - start) * 1000


def measure_dns_lookup(host, port=80):
    """Duration of a name resolution in ms (including the cache of the operating system)."""
    start = time.perf_counter()
    socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return _ms(start)


def measure_tcp_connect(host, port, timeout=5):
    """Duration of a TCP handshake in ms, without name resolution."""
    family, _, _, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        start = time.perf_counter()
        sock.connect(address)
        return _ms(start)


def measure_rest_request(url, token=None, timeout=10, verify=True):
    """
    One GET request over a fresh connection, split into its phases.

    Returns a dict with status, size (bytes) and dns, tcp, tls, ttfb, total in ms.
    All times count from the start of the request, like curl's ``-w`` variables.
    On failure ``error`` is set and status is 0.
    """
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    port = parts.port or (443 if secure else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    result = {"url": url, "status": 0, "size": 0, "error": None}
    sock = None
    start = time.perf_counter()
    try:
        family, _, _, _, address = socket.getaddrinfo(
            parts.hostname, port, type=socket.SOCK_STREAM)[0]
        result["dns"] = _ms(start)
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(address)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        result["tcp"] = _ms(start)
        if secure:
            context = ssl.create_default_context()
            if not verify:
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            sock = context.wrap_socket(sock, server_hostname=parts.hostname)
            result["tls"] = _ms(start)
        connection = http.client.HTTPConnection(parts.hostname, port)
        connection.sock = sock
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()          # status line and headers are here
        result["ttfb"] = _ms(start)
        result["size"] = len(response.read())
        result["status"] = response.status
    except (OSError, http.client.HTTPException) as error:
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        if sock:
            sock.close()
    result["total"] = _ms(start)
    return result


def measure_ping(host, count=10, interval=0.2, port=None, timeout=2):
    """
    Round-trip time, jitter and packet loss.

    Uses the ping command. Without it, or if ``port`` is given, the TCP handshake is
    measured instead: it takes exactly one round trip as well.
    """
    times, method = None, "icmp"
    if port is None:
        times = _icmp(host, count, interval, timeout)
    if times is None:
        method, times = f"tcp:{port or 8080}", []
        for i in range(count):
            if i:
                time.sleep(interval)
            try:
                times.append(measure_tcp_connect(host, port or 8080, timeout))
            except OSError:
                pass
    stats = calculate_statistics(times, errors=count - len(times))
    return {"host": host, "method": method, "loss": stats["error_rate"],
            "jitter": jitter(times), "rtt": stats}


def _icmp(host, count, interval, timeout):
    if os.name == "nt":
        command = ["ping", "-n", str(count), "-w", str(timeout * 1000), host]
    else:
        command = ["ping", "-n", "-c", str(count), "-i", str(interval),
                   "-W", str(timeout), host]
    try:
        output = subprocess.run(command, capture_output=True, text=True, errors="replace",
                                timeout=count * (interval + timeout) + 10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    # "time=0.42 ms" on Linux, "time<1ms" or "Zeit=3ms" on Windows
    return [float(value.replace(",", "."))
            for value in re.findall(r"(?:time|Zeit)[=<]([\d.,]+)\s*ms", output)]
