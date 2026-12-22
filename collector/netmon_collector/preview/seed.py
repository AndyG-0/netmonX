"""Backfill a week of made-up history into a preview's Prometheus (preview copies only).

    python -m netmon_collector.preview.seed [--days 7] [--prometheus URL] [--data-dir /prometheus]

A fresh preview's dashboards would show minutes of data. This asks the running Prometheus which series the stack
exports right now (from the PR's own collector against the fake router, and the stand-ins), then writes history
for exactly those series and labels, ending where the live data starts, with `promtool tsdb
create-blocks-from openmetrics` straight into Prometheus's data directory. Prometheus picks the new blocks up on
its own within a minute or two; the seed waits for that so the preview opens with its history.

The values come from `model` (latency, loss, outages, traffic, speed tests); series it has no shape for keep
their current value. Safe to re-run: a marker in the data directory makes later runs do nothing, so history is
written once per fresh preview volume and nothing in the app is overwritten.
"""

from __future__ import annotations

import argparse
import bisect
import itertools
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from . import model, require_demo
from .fakes import SMOKEPING_BUCKETS

MARKER = ".netmonx-demo-history"
# Counters get a sample every STEP_S: two per minute, so rate() over Grafana's shortest window ($__rate_interval,
# 1 minute at a 15 s scrape) has two points. Gauges every GAUGE_EVERY steps, unchanging series every CONSTANT_EVERY
# steps (still within Prometheus's 5-minute lookback). That keeps a week to a few hundred MB of text.
STEP_S = 30
GAUGE_EVERY = 2
CONSTANT_EVERY = 8
RECENT_S = 26 * 3600  # dashboards default to the last 24 hours
# The scrape jobs whose series get history (prometheus.yml), and series that only describe the scrape itself.
JOBS = ("asus", "smokeping", "dns", "http", "lan_icmp", "speedtest")
SKIP = re.compile(r"^(scrape_|python_|process_|netmonx_collector_)")
# Wait for these before reading the series list: every job scraped, and the collector's slow poll done.
READY_QUERIES = [*(f'up{{job="{j}"}} == 1' for j in JOBS), "asus_client_info", "asus_router_info"]

Shape = Callable[[float], float | None]


@dataclass
class Series:
    name: str
    labels: dict[str, str]
    value: float

    @property
    def key(self) -> str:
        return self.name + json.dumps(self.labels, sort_keys=True)


@dataclass
class Plan:
    """What to write: series and their shapes, from `start` to `end` every `step` seconds."""

    start: float
    end: float
    step: int = STEP_S
    series: list[tuple[Series, Shape]] = field(default_factory=list)


# --- shapes ---------------------------------------------------------------------------------------------------


def _counter(rate: Callable[[float], float], end_value: float, start: float, end: float, step: int) -> Shape:
    """A counter growing at rate(t) per second that reaches end_value at `end` (or starts at 0 if it would go
    negative, which reads as a counter reset, as after a restart)."""
    ts = list(_times(start, end, step))
    total, acc = 0.0, []
    for t in ts:
        total += rate(t) * step
        acc.append(total)
    offset = end_value - total if end_value >= total else 0.0
    table = dict(zip(ts, (offset + a for a in acc), strict=True))
    return _dense(table.get)


def _dense(shape: Shape) -> Shape:
    """Mark a counter: written at every step (see STEP_S)."""
    return _Dense(shape)


class _Dense:
    def __init__(self, shape: Shape) -> None:
        self.shape = shape

    def __call__(self, t: float) -> float | None:
        return self.shape(t)


class Constant:
    """A series that keeps its current value (most are info and config values). Written every CONSTANT_EVERY steps."""

    def __init__(self, value: float) -> None:
        self.value = value

    def __call__(self, t: float) -> float:
        return self.value


def _wobble(key: str, value: float, spread: float) -> Shape:
    return lambda t: value * (1 + spread * (model.noise(key, t, 300) - 0.5) * 2)


def _target(s: Series) -> str:
    return s.labels.get("target") or s.labels.get("host") or s.labels.get("instance", "")


def shape_for(s: Series, plan: Plan, now: float) -> Shape:
    """How series s looked in the past. Unknown series keep their current value."""
    n, v, lab, key = s.name, s.value, s.labels, s.key
    job = lab.get("job", "")
    start, end, step = plan.start, plan.end, plan.step
    internet = job in ("dns", "http") or lab.get("role") in ("internet", "isp_gateway")

    if n == "asus_wan_up":
        return lambda t: 0.0 if model.outage(t) else 1.0
    if n == "asus_ping_loss_ratio":
        return lambda t: model.loss_ratio(t, lan=model.is_lan(_target(s)))
    if n in ("asus_ping_rtt_avg_ms", "asus_ping_rtt_min_ms", "asus_ping_rtt_max_ms"):
        factor = {"asus_ping_rtt_avg_ms": 1.0, "asus_ping_rtt_min_ms": 0.85, "asus_ping_rtt_max_ms": 1.35}[n]
        target = _target(s)
        return lambda t: None if model.outage(t) else factor * (model.rtt_ms(target, t) or model.base_rtt_ms(target))
    if n == "asus_ping_jitter_ms":
        return lambda t: None if model.outage(t) else model.jitter_ms(_target(s), t)
    if n in ("asus_ping_packets_sent_total", "asus_ping_packets_received_total"):
        lan = model.is_lan(_target(s))
        sent = 5 / 15  # PING_COUNT pings every FAST_INTERVAL
        if n.endswith("sent_total"):
            return _counter(lambda t: sent, v, start, end, step)
        return _counter(lambda t: sent * (1 - model.loss_ratio(t, lan=lan)), v, start, end, step)
    if n in (
        "asus_wan_receive_bytes_total",
        "asus_wan_transmit_bytes_total",
        "asus_net_receive_bytes_total",
        "asus_net_transmit_bytes_total",
    ):
        # The fake router has one interface, its WAN, so interface traffic is WAN traffic.
        rate = model.wan_rx_bytes_per_s if "receive" in n else model.wan_tx_bytes_per_s
        return _counter(rate, v, start, end, step)
    if n in ("asus_wifi_client_transmit_bytes_total", "asus_wifi_client_receive_bytes_total"):
        # Each device gets a fixed share of the household's traffic (the router's transmit is the device's download).
        share = 0.02 + 0.3 * model.noise("share|" + lab.get("mac", key), 0, 1)
        rate = model.wan_rx_bytes_per_s if "transmit" in n else model.wan_tx_bytes_per_s
        return _counter(lambda t: share * rate(t), v, start, end, step)
    if n == "asus_router_cpu_seconds_total":
        mode = lab.get("mode", "")
        # CPU seconds per second in each mode on a 4-core router: mostly idle, busier with traffic.
        used = {"user": (0.04, 0.25), "system": (0.03, 0.2), "softirq": (0.02, 0.35)}
        if mode == "idle":
            return _counter(lambda t: 3.9 - 0.8 * model.busy(t), v, start, end, step)
        quiet, extra = used.get(mode, (0.002, 0.0))
        return _counter(lambda t: quiet + extra * model.busy(t), v, start, end, step)
    if n == "asus_router_uptime_seconds":
        boot = now - v  # live uptime: the fake router's container; earlier, a reboot a fortnight before
        return lambda t: t - boot if t >= boot else t - (boot - 14 * model.DAY)
    if n in ("asus_router_temperature_celsius", "asus_wifi_temperature_celsius"):
        return lambda t: v - 1.5 + 3 * model.busy(t) + model.noise(key, t, 300)
    if n == "asus_router_load1":
        return lambda t: 0.15 + 1.2 * model.busy(t) + 0.3 * model.noise(key, t)
    if n == "asus_router_memory_available_bytes":
        return lambda t: v * (1.03 - 0.08 * model.busy(t))
    if n == "asus_router_conntrack_entries":
        return lambda t: 150 + 1400 * model.busy(t) * (0.8 + 0.4 * model.noise(key, t, 300))
    if n.endswith("_rssi_dbm"):
        return lambda t: v + (model.noise(key, t, 300) - 0.5) * 8
    if n.endswith("last_seen_timestamp_seconds"):
        return lambda t: t
    if n == "probe_success":
        return lambda t: 0.0 if internet and model.outage(t) else 1.0
    if n.startswith("probe_") and n.endswith("_seconds") and v > 0:
        # Every probe timing scales with the target's latency curve.
        target, ref = _target(s), model.load(now)
        if model.is_lan(target):
            return _wobble(key, v, 0.3)
        return lambda t: None if model.outage(t) else v * model.load(t) / ref * (0.85 + 0.3 * model.noise(key, t))
    if n.startswith("speedtest_tracker_"):
        field_ = n.removeprefix("speedtest_tracker_")
        if field_ == "result_id":
            return lambda t: float(model.speedtest_slot(t))
        if field_ in model.speedtest_result(0):
            return lambda t: model.speedtest_result(model.speedtest_slot(t))[field_]
    return Constant(v)


# --- smokeping histograms --------------------------------------------------------------------------------------


class SmokepingHistory:
    """Per host, cumulative ping counts and latency buckets at each step, as if pinged once a second."""

    def __init__(self, start: float, end: float, step: int) -> None:
        self.start, self.end, self.step = start, end, step
        self.cache: dict[str, dict[float, tuple[int, int, float, list[int]]]] = {}

    def table(self, host: str) -> dict[float, tuple[int, int, float, list[int]]]:
        if host not in self.cache:
            sent = got = 0
            total = 0.0
            per_bucket = [0] * (len(SMOKEPING_BUCKETS) + 1)  # the last one: above every bucket
            lan = model.is_lan(host)
            out = {}
            for t in _times(self.start, self.end, self.step):
                # Pings within one step share its latency curve; per-ping spread from a seeded generator.
                rng = random.Random(f"{host}|{t}")
                down = not lan and model.outage(t)
                loss = model.loss_ratio(t, lan=lan)
                base = model.rtt_ms(host, t, self.step) or model.base_rtt_ms(host) * model.load(t)
                for _ in range(self.step):
                    sent += 1
                    if down or rng.random() < loss:
                        continue
                    s = base * (0.9 + 0.2 * rng.random()) / 1000
                    got += 1
                    total += s
                    per_bucket[bisect.bisect_left(SMOKEPING_BUCKETS, s)] += 1
                out[t] = (sent, got, total, list(itertools.accumulate(per_bucket[:-1])))
            self.cache[host] = out
        return self.cache[host]

    def shape(self, s: Series) -> Shape | None:
        host = s.labels.get("host")
        if not host:
            return None
        return _dense(shape) if (shape := self._shape(s, host)) else None

    def _shape(self, s: Series, host: str) -> Shape | None:
        get = self.table(host).get
        if s.name == "smokeping_requests_total":
            return lambda t: (get(t) or (None,))[0]
        if s.name == "smokeping_response_duration_seconds_count":
            return lambda t: (get(t) or (None, None))[1]
        if s.name == "smokeping_response_duration_seconds_sum":
            return lambda t: (get(t) or (None, None, None))[2]
        if s.name == "smokeping_response_duration_seconds_bucket":
            le = s.labels.get("le", "")
            if le == "+Inf":
                return lambda t: (get(t) or (None, None))[1]
            try:
                i = min(range(len(SMOKEPING_BUCKETS)), key=lambda j: abs(SMOKEPING_BUCKETS[j] - float(le)))
            except ValueError:
                return None
            return lambda t: None if (row := get(t)) is None else row[3][i]
        return None


# --- writing ---------------------------------------------------------------------------------------------------


def _times(start: float, end: float, step: int) -> Iterator[float]:
    t = start
    while t <= end:
        yield t
        t += step


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def every_steps(shape: Shape) -> int:
    if isinstance(shape, _Dense):
        return 1
    return CONSTANT_EVERY if isinstance(shape, Constant) else GAUGE_EVERY


def openmetrics(plan: Plan) -> Iterator[str]:
    """The plan as OpenMetrics text: one `unknown` family per metric name (types don't matter to the TSDB)."""
    by_name: dict[str, list[tuple[Series, Shape]]] = {}
    for s, shape in plan.series:
        by_name.setdefault(s.name, []).append((s, shape))
    for name in sorted(by_name):
        yield f"# TYPE {name} unknown\n"
        for s, shape in by_name[name]:
            lab = ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(s.labels.items()) if k != "__name__")
            head = f"{name}{{{lab}}}" if lab else name
            base = every_steps(shape)
            for i, t in enumerate(_times(plan.start, plan.end, plan.step)):
                # Older than RECENT_S, only views of two days or more show it: half as many points do.
                every = base if base == CONSTANT_EVERY or t > plan.end - RECENT_S else 2 * base
                if i % every:
                    continue
                v = shape(t)
                if v is None or math.isnan(v):
                    continue
                yield f"{head} {v!r} {int(t)}\n"
    yield "# EOF\n"


def build_plan(current: Iterable[Series], now: float, days: float, live_start: float, step: int = STEP_S) -> Plan:
    """History for every current series, from `days` before the live data to just before it starts."""
    end = math.floor((live_start - step) / step) * step
    plan = Plan(start=end - days * model.DAY, end=end, step=step)
    smoke = SmokepingHistory(plan.start, plan.end, step)
    for s in current:
        if SKIP.match(s.name):
            continue
        shape = smoke.shape(s) if s.name.startswith("smokeping_") else None
        plan.series.append((s, shape or shape_for(s, plan, now)))
    return plan


# --- Prometheus ------------------------------------------------------------------------------------------------


def _get(url: str, timeout: float = 10) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:  # noqa: S310 (the preview's own Prometheus)
        return json.load(r)


def query(prom: str, q: str) -> list[dict]:
    return _get(f"{prom}/api/v1/query?" + urllib.parse.urlencode({"query": q}))["data"]["result"]


def wait_until(what: str, ok: Callable[[], bool], timeout: float, every: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if ok():
                return
        except OSError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"seed: gave up waiting for {what} after {timeout:.0f}s")
        time.sleep(every)


def current_series(prom: str) -> list[Series]:
    jobs = "|".join(JOBS)
    out = []
    for r in query(prom, f'{{job=~"{jobs}"}}'):
        labels = dict(r["metric"])
        name = labels.pop("__name__", "")
        if name:
            out.append(Series(name, labels, float(r["value"][1])))
    return out


def live_start(prom: str, now: float) -> float:
    """When the live data starts: the oldest sample Prometheus holds for the collector."""
    r = query(prom, 'min_over_time(timestamp(up{job="asus"})[3h:15s])')
    return min((float(x["value"][1]) for x in r), default=now)


def main(argv: list[str] | None = None) -> int:
    require_demo()
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--days", type=float, default=float(os.environ.get("DEMO_HISTORY_DAYS", "7")))
    p.add_argument("--prometheus", default=os.environ.get("PROMETHEUS_URL", "http://prometheus:9090"))
    p.add_argument("--data-dir", default=os.environ.get("PROMETHEUS_DATA_DIR", "/prometheus"))
    p.add_argument("--promtool", default=shutil.which("promtool") or "promtool")
    p.add_argument("--wait", type=float, default=240, help="seconds to wait for the stack, and again for the reload")
    args = p.parse_args(argv)
    prom, data = args.prometheus.rstrip("/"), args.data_dir

    marker = os.path.join(data, MARKER)
    if os.path.exists(marker):
        print(f"seed: history is already there ({marker}); nothing to do")
        return 0

    print(f"seed: waiting for every scrape job and the collector's first full poll ({prom})")
    wait_until("the stack's first scrapes", lambda: all(query(prom, q) for q in READY_QUERIES), args.wait)
    now = time.time()
    series = current_series(prom)
    plan = build_plan(series, now, args.days, live_start(prom, now))
    print(f"seed: writing {args.days:g} days of history for {len(plan.series)} series")

    with tempfile.TemporaryDirectory(prefix="netmonx-seed-") as tmp:
        src = os.path.join(tmp, "history.om")
        with open(src, "w") as f:
            f.writelines(openmetrics(plan))
        print(f"seed: {os.path.getsize(src) / 1e6:.0f} MB of OpenMetrics; building TSDB blocks with promtool")
        subprocess.run(
            [args.promtool, "tsdb", "create-blocks-from", "openmetrics", "--max-block-duration=24h", src, data],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    with open(marker, "w") as f:
        f.write(f"demo history: {args.days:g} days up to {int(plan.end)}\n")

    probe = f"count(asus_up offset {int(min(args.days, 2) * 12)}h)"
    print("seed: waiting for Prometheus to load the history")
    wait_until("Prometheus to load the new blocks", lambda: bool(query(prom, probe)), args.wait, every=5)
    print("seed: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
