"""Stand-ins for the services a preview can't run for real, answering from `model` (preview copies only).

    python -m netmon_collector.preview.fakes smokeping|blackbox|speedtest [--port N]

- smokeping (9374): smokeping_prober's /metrics, as if it pinged SMOKEPING_HOSTS once a second.
- blackbox (9115): blackbox_exporter's /probe for netmonX's modules (dns_lookup, http_2xx, icmp).
- speedtest (80): Speedtest Tracker's /prometheus, with a new result every 2 hours.

Nothing is sent to any target. Every mode also answers /healthz for the compose health check.
"""

from __future__ import annotations

import argparse
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import model, require_demo

log = logging.getLogger("netmonx.preview.fakes")

# smokeping_prober's default histogram buckets (seconds).
SMOKEPING_BUCKETS = [5e-05 * 2**i for i in range(20)]
DEFAULT_PORTS = {"smokeping": 9374, "blackbox": 9115, "speedtest": 80}


def _labels(**labels: str) -> str:
    inner = ",".join(f'{k}="{v}"' for k, v in labels.items())
    return "{" + inner + "}" if inner else ""


def _fmt(v: float) -> str:
    return repr(float(v))


class Smokeping:
    """Counters that advance one ping per host per second from the moment the stand-in started."""

    def __init__(self, hosts: list[str], start: float) -> None:
        self.hosts = hosts
        self.lock = threading.Lock()
        self.t = float(int(start))
        self.sent = dict.fromkeys(hosts, 0)
        self.buckets = {h: [0] * len(SMOKEPING_BUCKETS) for h in hosts}
        self.count = dict.fromkeys(hosts, 0)
        self.sum = dict.fromkeys(hosts, 0.0)

    def advance(self, now: float) -> None:
        with self.lock:
            # A day at most, so a long pause (a suspended host) can't stall a scrape.
            self.t = max(self.t, now - model.DAY)
            while self.t + 1 <= now:
                self.t += 1
                for h in self.hosts:
                    self.sent[h] += 1
                    ms = model.rtt_ms(h, self.t, step=1)
                    if ms is None:
                        continue
                    s = ms / 1000
                    self.count[h] += 1
                    self.sum[h] += s
                    for i, le in enumerate(SMOKEPING_BUCKETS):
                        if s <= le:
                            self.buckets[h][i] += 1

    def render(self, now: float) -> str:
        self.advance(now)
        out = [
            "# HELP smokeping_requests_total Counter of pings sent.",
            "# TYPE smokeping_requests_total counter",
        ]
        with self.lock:
            for h in self.hosts:
                out.append(f"smokeping_requests_total{_labels(host=h, ip=h, source='')} {self.sent[h]}")
            out += [
                "# HELP smokeping_response_duration_seconds A histogram of latencies for ping responses.",
                "# TYPE smokeping_response_duration_seconds histogram",
            ]
            for h in self.hosts:
                for le, n in zip(SMOKEPING_BUCKETS, self.buckets[h], strict=True):
                    out.append(
                        f"smokeping_response_duration_seconds_bucket{_labels(host=h, ip=h, source='', le=repr(le))} {n}"
                    )
                lab = _labels(host=h, ip=h, source="")
                out.append(f'smokeping_response_duration_seconds_bucket{lab[:-1]},le="+Inf"}} {self.count[h]}')
                out.append(f"smokeping_response_duration_seconds_sum{lab} {_fmt(self.sum[h])}")
                out.append(f"smokeping_response_duration_seconds_count{lab} {self.count[h]}")
        return "\n".join(out) + "\n"


def blackbox_probe(module: str, target: str, now: float) -> str:
    """What blackbox_exporter's /probe returns for netmonX's modules, without sending anything."""
    ms = model.rtt_ms(target, now)
    ok = ms is not None
    secs = (ms or 0.0) / 1000
    lines: list[str] = []
    if module == "dns_lookup":
        lines += [f"probe_dns_lookup_time_seconds {_fmt(secs)}", f"probe_dns_answer_rrs {1 if ok else 0}"]
        duration = secs + 0.0004
    elif module == "icmp":
        lines += [
            f'probe_icmp_duration_seconds{{phase="resolve"}} {_fmt(2e-05)}',
            f'probe_icmp_duration_seconds{{phase="setup"}} {_fmt(9e-05)}',
            f'probe_icmp_duration_seconds{{phase="rtt"}} {_fmt(secs)}',
        ]
        if ok:
            lines.append("probe_icmp_reply_hop_limit 57")
        duration = secs + 0.0002
    elif module == "http_2xx":
        # An HTTPS page: DNS, connect and TLS each cost a round trip or so, then the page itself.
        rtt = secs
        phases = {"resolve": rtt, "connect": rtt, "tls": 2 * rtt, "processing": 3 * rtt + 0.02, "transfer": 0.004}
        for phase, v in phases.items():
            lines.append(f'probe_http_duration_seconds{{phase="{phase}"}} {_fmt(v if ok else 0)}')
        lines += [f"probe_http_status_code {200 if ok else 0}", f"probe_http_ssl {1 if ok else 0}"]
        duration = sum(phases.values()) if ok else 10.0
    else:
        return f"# unknown module {module!r}\nprobe_success 0\n"
    lines += [f"probe_duration_seconds {_fmt(duration if ok else 3.0)}", f"probe_success {1 if ok else 0}"]
    return "\n".join(lines) + "\n"


def speedtest_metrics(now: float) -> str:
    slot = model.speedtest_slot(now)
    r = model.speedtest_result(slot)
    lab = _labels(server_name="Example Fiber Speedtest", isp="Example Fiber")
    out = [f"speedtest_tracker_result_id{lab} {slot}"]
    for key, value in r.items():
        out.append(f"speedtest_tracker_{key}{lab} {_fmt(value)}")
    return "\n".join(out) + "\n"


def make_handler(mode: str, smokeping: Smokeping | None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server's name)
            url = urlparse(self.path)
            now = time.time()
            if url.path in ("/healthz", "/-/healthy", "/api/healthcheck"):
                body = "ok\n"
            elif mode == "smokeping" and smokeping is not None and url.path == "/metrics":
                body = smokeping.render(now)
            elif mode == "blackbox" and url.path == "/probe":
                q = parse_qs(url.query)
                body = blackbox_probe(q.get("module", [""])[0], q.get("target", [""])[0], now)
            elif mode == "blackbox" and url.path == "/metrics":
                body = "blackbox_exporter_config_last_reload_successful 1\n"
            elif mode == "speedtest" and url.path == "/prometheus":
                body = speedtest_metrics(now)
            else:
                self.send_error(404)
                return
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt: str, *args) -> None:
            log.debug("%s " + fmt, self.address_string(), *args)

    return Handler


def drop_root(uid: int = 65534, gid: int = 65534) -> None:
    """After binding: started as root only to listen on port 80 (Speedtest Tracker's port), carry on as nobody."""
    if os.getuid() == 0:
        os.setgroups([])
        os.setgid(gid)
        os.setuid(uid)


def main(argv: list[str] | None = None) -> None:
    require_demo()
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("mode", choices=sorted(DEFAULT_PORTS))
    p.add_argument("--port", type=int)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    smokeping = None
    if args.mode == "smokeping":
        hosts = os.environ.get("SMOKEPING_HOSTS", "1.1.1.1 8.8.8.8 9.9.9.9").split()
        smokeping = Smokeping(hosts, time.time())
    port = args.port or DEFAULT_PORTS[args.mode]
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(args.mode, smokeping))
    drop_root()
    log.info("demo %s stand-in on :%d (made-up data; nothing is probed)", args.mode, port)
    server.serve_forever()


if __name__ == "__main__":
    main()
