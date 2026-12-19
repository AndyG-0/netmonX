"""Preview copies (claude-queue demo profile): the made-up model, the stand-ins and the history seed."""

import json
import os
import stat
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from prometheus_client.openmetrics.parser import text_string_to_metric_families
from prometheus_client.parser import text_string_to_metric_families as text_families

from netmon_collector.preview import NotDemo, fakes, model, require_demo, seed

T0 = 1_765_000_000.0  # a fixed moment, so every test sees the same curves
DOC_NETS = ("192.0.2.", "198.51.100.", "203.0.113.")


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setenv("PREVIEW_PROFILE", "demo")


def an_outage_time() -> float:
    t = T0
    while not model.outage(t):
        t += 60
    return t


# --- the demo-only guard -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("profile", [None, "", "live", "DEMO"])
def test_refuses_to_run_outside_the_demo_profile(monkeypatch, profile):
    if profile is None:
        monkeypatch.delenv("PREVIEW_PROFILE", raising=False)
    else:
        monkeypatch.setenv("PREVIEW_PROFILE", profile)
    with pytest.raises(NotDemo):
        require_demo()
    with pytest.raises(NotDemo):
        seed.main(["--data-dir", "/nonexistent"])
    with pytest.raises(NotDemo):
        fakes.main(["blackbox", "--port", "0"])


def test_runs_in_the_demo_profile(demo):
    require_demo()


# --- the model ---------------------------------------------------------------------------------------------------


def test_model_is_deterministic_and_plausible():
    assert model.rtt_ms("1.1.1.1", T0) == model.rtt_ms("1.1.1.1", T0)
    week = [T0 + i * 300 for i in range(7 * 288)]
    assert {round(model.busy(t), 6) for t in week} <= {round(x / 1e6, 6) for x in range(0, 1_000_001)}
    assert min(model.busy(t) for t in week) < 0.1 and max(model.busy(t) for t in week) > 0.95
    rtts = [r for t in week if (r := model.rtt_ms("8.8.8.8", t)) is not None]
    assert 10 < min(rtts) and max(rtts) < 120
    assert sum(r is None for r in (model.rtt_ms("8.8.8.8", t) for t in week)) < len(week) * 0.05


def test_outages_are_short_and_only_cut_the_internet():
    days = [model.outage(T0 + i * 60) for i in range(30 * 1440)]
    runs, n = [], 0
    for down in days:
        if down:
            n += 1
        elif n:
            runs.append(n)
            n = 0
    assert 5 <= len(runs) <= 20  # about one day in three
    assert all(4 <= r <= 21 for r in runs)  # 4 to 20 minutes
    t = an_outage_time()
    assert model.rtt_ms("1.1.1.1", t) is None and model.loss_ratio(t) == 1.0
    assert model.rtt_ms("router", t) is not None and model.loss_ratio(t, lan=True) == 0.0
    assert model.wan_rx_bytes_per_s(t) == 0.0


@pytest.mark.parametrize(
    ("target", "host"),
    [
        ("1.1.1.1:53", "1.1.1.1"),
        ("https://www.example.com/x", "www.example.com"),
        ("router", "router"),
        ("2001:db8::1", "2001:db8::1"),
    ],
)
def test_host_of_probe_targets(target, host):
    assert model.host_of(target) == host


def test_speed_tests_stay_under_the_plan():
    for slot in range(model.speedtest_slot(T0), model.speedtest_slot(T0) + 84):
        r = model.speedtest_result(slot)
        assert 0.4 * model.PLAN_DOWN_BITS < r["download_bits"] <= model.PLAN_DOWN_BITS
        assert 0.6 * model.PLAN_UP_BITS < r["upload_bits"] <= model.PLAN_UP_BITS
        assert r["ping_ms"] < r["download_latency_iqm_ms"] and r["ping_ms"] < r["upload_latency_iqm_ms"]


# --- the stand-ins -----------------------------------------------------------------------------------------------


def samples(text: str) -> dict[str, float]:
    out = {}
    for fam in text_families(text):
        for s in fam.samples:
            out[s.name + json.dumps(s.labels, sort_keys=True)] = s.value
    return out


def test_blackbox_probes_answer_without_probing():
    up = fakes.blackbox_probe("dns_lookup", "1.1.1.1:53", T0 + 1)
    assert "probe_success 1" in up and "probe_dns_lookup_time_seconds" in up
    icmp = samples(fakes.blackbox_probe("icmp", "router", T0))
    assert icmp['probe_icmp_duration_seconds{"phase": "rtt"}'] < 0.002 and icmp["probe_success{}"] == 1
    http = samples(fakes.blackbox_probe("http_2xx", "https://www.example.com", T0 + 7))
    assert http["probe_http_status_code{}"] in (200, 0)
    down = an_outage_time()
    assert "probe_success 0" in fakes.blackbox_probe("dns_lookup", "8.8.8.8:53", down)
    assert "probe_success 1" in fakes.blackbox_probe("icmp", "192.0.2.1", down)  # the LAN still answers
    assert "probe_success 0" in fakes.blackbox_probe("tcp_connect", "x", T0)


def test_smokeping_counters_advance_one_ping_a_second():
    sp = fakes.Smokeping(["1.1.1.1", "8.8.8.8"], T0)
    first = samples(sp.render(T0 + 30))
    later = samples(sp.render(T0 + 90))
    sent = 'smokeping_requests_total{"host": "1.1.1.1", "ip": "1.1.1.1", "source": ""}'
    assert first[sent] == 30 and later[sent] == 90
    lab = '{"host": "8.8.8.8", "ip": "8.8.8.8", "le": "%s", "source": ""}'
    buckets = [later["smokeping_response_duration_seconds_bucket" + lab % repr(le)] for le in fakes.SMOKEPING_BUCKETS]
    inf = later["smokeping_response_duration_seconds_bucket" + lab % "+Inf"]
    assert buckets == sorted(buckets) and buckets[-1] == inf
    assert inf == later['smokeping_response_duration_seconds_count{"host": "8.8.8.8", "ip": "8.8.8.8", "source": ""}']
    assert 80 <= inf <= 90


def test_speedtest_metrics():
    got = samples(fakes.speedtest_metrics(T0))
    names = {k.split("{")[0] for k in got}
    assert {
        "speedtest_tracker_download_bits",
        "speedtest_tracker_upload_bits",
        "speedtest_tracker_ping_ms",
        "speedtest_tracker_result_id",
    } <= names


def test_stand_in_http_server(demo):
    server = ThreadingHTTPServer(("127.0.0.1", 0), fakes.make_handler("blackbox", None))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        assert urllib.request.urlopen(base + "/healthz").read() == b"ok\n"
        body = urllib.request.urlopen(base + "/probe?module=icmp&target=router").read().decode()
        assert "probe_success 1" in body
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/metrics/nope")
    finally:
        server.shutdown()


def test_drop_root_is_a_no_op_for_other_users(monkeypatch):
    calls = []
    monkeypatch.setattr(fakes.os, "getuid", lambda: 1000)
    monkeypatch.setattr(fakes.os, "setuid", calls.append)
    fakes.drop_root()
    assert calls == []
    monkeypatch.setattr(fakes.os, "getuid", lambda: 0)
    monkeypatch.setattr(fakes.os, "setgroups", lambda g: calls.append(("groups", g)))
    monkeypatch.setattr(fakes.os, "setgid", lambda g: calls.append(("gid", g)))
    fakes.drop_root()
    assert calls == [("groups", []), ("gid", 65534), 65534]


# --- the seed ----------------------------------------------------------------------------------------------------

S = seed.Series
ASUS = {"job": "asus", "instance": "asus-collector:9877", "node": "router"}
CURRENT = [
    S("up", {"job": "asus", "instance": "asus-collector:9877"}, 1),
    S("asus_up", ASUS, 1),
    S("asus_wan_up", {**ASUS, "wan": "0"}, 1),
    S("asus_wan_receive_bytes_total", {**ASUS, "wan": "0"}, 5e5),
    S("asus_ping_rtt_avg_ms", {**ASUS, "target": "8.8.8.8", "role": "internet"}, 15),
    S("asus_ping_packets_sent_total", {**ASUS, "target": "8.8.8.8", "role": "internet"}, 1e9),
    S("asus_router_uptime_seconds", ASUS, 3600),
    S("asus_client_info", {**ASUS, "mac": "AA:00:00:00:00:01", "hostname": 'Kid\'s "tablet"'}, 1),
    S("asus_client_last_seen_timestamp_seconds", {**ASUS, "mac": "AA:00:00:00:00:01"}, T0),
    S("probe_success", {"job": "dns", "instance": "1.1.1.1:53", "resolver": "cloudflare"}, 1),
    S("probe_duration_seconds", {"job": "dns", "instance": "1.1.1.1:53", "resolver": "cloudflare"}, 0.012),
    S("smokeping_requests_total", {"job": "smokeping", "host": "1.1.1.1", "ip": "1.1.1.1", "source": ""}, 60),
    *(
        S("smokeping_response_duration_seconds_bucket", {"job": "smokeping", "host": "1.1.1.1", "le": le}, 0)
        for le in ("0.0064", "0.0256", "+Inf")
    ),
    S("speedtest_tracker_download_bits", {"job": "speedtest"}, 9e8),
    S("speedtest_tracker_result_id", {"job": "speedtest"}, 3),
    S("python_gc_objects_collected_total", {"job": "asus"}, 5),
    S("scrape_duration_seconds", {"job": "asus"}, 0.01),
]


def history(days: float = 1.0) -> tuple[seed.Plan, dict[str, list[tuple[float, float]]]]:
    plan = seed.build_plan(CURRENT, now=T0, days=days, live_start=T0 - 30)
    text = "".join(seed.openmetrics(plan))
    out: dict[str, list[tuple[float, float]]] = {}
    for fam in text_string_to_metric_families(text):  # the strict OpenMetrics parser
        for s in fam.samples:
            out.setdefault(s.name + json.dumps(s.labels, sort_keys=True), []).append((float(s.timestamp), s.value))
    return plan, out


def series(out, name, **labels):
    keys = [k for k in out if k.split("{")[0] == name and labels.items() <= json.loads(k[len(name) :]).items()]
    assert len(keys) == 1, keys
    return out[keys[0]]


def test_history_covers_the_days_before_the_live_data():
    plan, out = history()
    assert plan.end < T0 - 30 and plan.end - plan.start == model.DAY and plan.end % seed.STEP_S == 0
    # Labels are kept as Prometheus reported them (job, instance, quotes in values); scrape and Python
    # internals get no history.
    assert len(series(out, "asus_client_info", hostname='Kid\'s "tablet"')) == model.DAY // (60 * 4) + 1
    assert not any(k.startswith(("python_", "scrape_")) for k in out)
    for points in out.values():
        times = [t for t, _ in points]
        assert times == sorted(times) and plan.start <= times[0] and times[-1] <= plan.end


def test_history_shapes():
    _, out = history(days=7)
    points = series(out, "asus_wan_receive_bytes_total")
    gaps = {b[0] - a[0] for a, b in zip(points, points[1:], strict=False)}
    assert gaps == {seed.STEP_S, 2 * seed.STEP_S}  # two points a minute in the last day, one before
    assert points[-1][0] - points[-2][0] == seed.STEP_S and points[1][0] - points[0][0] == 2 * seed.STEP_S
    rx = [v for _, v in points]
    assert all(b >= a for a, b in zip(rx, rx[1:], strict=False))  # a counter: only grows
    assert rx[-1] > 5e5  # more than the live value: the live collector's counter reads as a restart
    sent = [v for _, v in series(out, "asus_ping_packets_sent_total")]
    assert sent[-1] <= 1e9 and sent[-1] > sent[0]  # ends at the live value when it's big enough
    rtt = series(out, "asus_ping_rtt_avg_ms")
    wan = series(out, "asus_wan_up")
    assert {v for _, v in wan} == {0.0, 1.0}  # an outage or two in a week
    down = {t for t, v in wan if v == 0}
    assert not down & {t for t, _ in rtt}  # no ping results while the WAN is down
    assert {v for t, v in series(out, "probe_success") if t in down} == {0.0}
    seen = series(out, "asus_client_last_seen_timestamp_seconds")
    assert all(t == v for t, v in seen)
    up = series(out, "asus_router_uptime_seconds")
    assert up[-1][1] == pytest.approx(3600 - (T0 - up[-1][0]))  # meets the live value
    assert sum(b[1] < a[1] for a, b in zip(up, up[1:], strict=False)) == 1  # the reboot that live value implies
    ids = [v for _, v in series(out, "speedtest_tracker_result_id")]
    assert len(set(ids)) >= 80 and ids == sorted(ids)


def test_smokeping_history_is_a_valid_histogram():
    _, out = history()
    sent = series(out, "smokeping_requests_total")
    b = {le: series(out, "smokeping_response_duration_seconds_bucket", le=le) for le in ("0.0064", "0.0256", "+Inf")}
    assert sent[1][1] - sent[0][1] == seed.STEP_S  # one ping a second
    for i in range(len(sent)):
        assert b["0.0064"][i][1] <= b["0.0256"][i][1] <= b["+Inf"][i][1] <= sent[i][1]
    assert b["+Inf"][-1][1] > 0.95 * sent[-1][1]


class FakePrometheus(BaseHTTPRequestHandler):
    """Answers the seed's queries: everything is ready, and these are the current series."""

    def do_GET(self):  # noqa: N802
        q = parse_qs(urlparse(self.path).query).get("query", [""])[0]
        if q.startswith("{job=~"):
            result = [{"metric": {"__name__": s.name, **s.labels}, "value": [T0, str(s.value)]} for s in CURRENT]
        elif q.startswith("min_over_time"):
            result = [{"metric": {}, "value": [T0, str(T0 - 120)]}]
        else:
            result = [{"metric": {}, "value": [T0, "1"]}]
        body = json.dumps({"status": "success", "data": {"resultType": "vector", "result": result}}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_seed_writes_history_once(demo, tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakePrometheus)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    calls = tmp_path / "promtool-calls"
    promtool = tmp_path / "promtool"
    # Records its arguments and how much OpenMetrics it was given.
    promtool.write_text(f'#!/bin/sh\necho "$@" >> {calls}\nwc -l < "$5" >> {calls}\n')
    promtool.chmod(promtool.stat().st_mode | stat.S_IEXEC)
    data = tmp_path / "prometheus"
    data.mkdir()
    args = [
        "--days",
        "0.5",
        "--prometheus",
        f"http://127.0.0.1:{server.server_address[1]}",
        "--data-dir",
        str(data),
        "--promtool",
        str(promtool),
        "--wait",
        "5",
    ]
    try:
        assert seed.main(args) == 0
        lines = calls.read_text().splitlines()
        assert lines[0].startswith("tsdb create-blocks-from openmetrics --max-block-duration=24h ")
        assert lines[0].endswith(f" {data}") and int(lines[1]) > 1000
        assert (data / seed.MARKER).exists()
        # Again (the runner re-seeds when live keys change; a restart might too): nothing is written.
        assert seed.main(args) == 0
        assert len(calls.read_text().splitlines()) == 2
    finally:
        server.shutdown()


def test_seed_gives_up_when_the_stack_never_gets_ready(demo, tmp_path):
    with pytest.raises(SystemExit, match="gave up waiting"):
        seed.main(["--prometheus", "http://127.0.0.1:9", "--data-dir", str(tmp_path), "--wait", "0"])
    assert not (tmp_path / seed.MARKER).exists()


def test_fake_router_data_uses_documentation_addresses():
    """dev/fake-router is the preview's router too: no real-looking LAN addresses in it."""
    import re

    root = os.path.join(os.path.dirname(__file__), "..", "..", "dev", "fake-router")
    for name in ("entrypoint.sh", "nvram", "wl", "ping", "traceroute"):
        with open(os.path.join(root, name)) as f:
            text = f.read()
        for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
            assert ip.startswith(DOC_NETS) or ip in ("1.1.1.1", "8.8.8.8", "3.0.0.4"), (name, ip)  # 3.0.0.4: firmware
