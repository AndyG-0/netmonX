"""Smoke tests for a demo preview of netmonX (claude-queue's e2e gate; see "Preview copies" in README.md).

    GRAFANA_URL=http://host:port PROMETHEUS_URL=http://host:port [PREVIEW_ID=...] python3 smoke.py

GRAFANA_ADMIN_PASSWORD_FILE (default /run/secrets/GRAFANA_ADMIN_PASSWORD) is the preview's generated admin password.
Talks to the preview the way a browser does, at its published Grafana and Prometheus addresses, and only reads:
it checks the stack is up, the fake router is being read, the seeded week of history is there, every dashboard's
every panel query runs without an error, and the admin login with the generated password works. Safe to run again
and again on the same preview (no counts that earlier runs or a longer-lived preview would change). Standard
library only.
Prints one line per check; exits 1 if any check failed.
"""

from __future__ import annotations

import base64
import http.cookiejar
import ipaddress
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

GRAFANA = os.environ.get("GRAFANA_URL", "http://localhost:3000").rstrip("/")
PROMETHEUS = os.environ.get("PROMETHEUS_URL", "http://localhost:9090").rstrip("/")
PREVIEW_ID = os.environ.get("PREVIEW_ID", "")
DEMO_USER = "admin"
# The preview's generated admin password (preview.toml [generated]): the same file Grafana reads it from.
PASSWORD_FILE = os.environ.get("GRAFANA_ADMIN_PASSWORD_FILE", "/run/secrets/GRAFANA_ADMIN_PASSWORD")
OLD_FIXED_PASSWORD = "netmonx-demo"  # what previews used before the password was generated; must not be it
DASHBOARDS = {
    "netmonx-overview",
    "netmonx-isp",
    "netmonx-isp-report",
    "netmonx-status",
    "netmonx-clients",
    "netmonx-router",
    "netmonx-device",
}
JOBS = {"asus", "smokeping", "dns", "http", "lan_icmp", "speedtest", "prometheus"}
FAKE_WAN = ipaddress.ip_network("203.0.113.0/24")  # dev/fake-router's FAKE_NETWORK address
# Panels may legitimately show nothing in a demo (see the PR / README), but most must have data.
MIN_PANELS_WITH_DATA = 0.6

results: list[tuple[bool, str, str]] = []


def check(name: str):
    def wrap(fn):
        def run():
            t = time.monotonic()
            try:
                detail = fn() or ""
                ok = True
            except AssertionError as e:
                ok, detail = False, str(e) or "assertion failed"
            except (OSError, ValueError, KeyError) as e:
                ok, detail = False, f"{type(e).__name__}: {e}"
            results.append((ok, name, detail))
            print(f"{'ok  ' if ok else 'FAIL'} {name} ({time.monotonic() - t:.1f}s){': ' + detail if detail else ''}")
            sys.stdout.flush()

        run.__name__ = fn.__name__
        CHECKS.append(run)
        return run

    return wrap


CHECKS: list = []


def get_json(url: str, headers: dict | None = None, data: bytes | None = None, opener=None) -> Any:
    """The parsed JSON body. Typed Any: callers know whether the endpoint answers with an object or a list."""
    req = urllib.request.Request(url, data=data, headers={"Accept": "application/json", **(headers or {})})
    with (opener or urllib.request.build_opener()).open(req, timeout=30) as r:
        return json.load(r)


def prom(query: str) -> list[dict]:
    r = get_json(f"{PROMETHEUS}/api/v1/query?" + urllib.parse.urlencode({"query": query}))
    assert r["status"] == "success", r
    return r["data"]["result"]


def scalar(query: str) -> float:
    r = prom(query)
    assert r, f"no result for {query}"
    return float(r[0]["value"][1])


def eventually(fn, timeout: float = 60, every: float = 5):
    """Retry fn while it raises AssertionError (service discovery refreshes once a minute)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fn()
        except AssertionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(every)


# --- the checks ----------------------------------------------------------------------------------------------


@check("grafana is healthy")
def grafana_health():
    h = get_json(f"{GRAFANA}/api/health")
    assert h.get("database") == "ok", h
    return f"Grafana {h.get('version', '?')}"


@check("dashboards are listed without logging in")
def dashboards_listed():
    found = {d["uid"] for d in get_json(f"{GRAFANA}/api/search?type=dash-db")}
    missing = DASHBOARDS - found
    assert not missing, f"missing: {sorted(missing)}"
    return f"{len(found)} dashboards"


@check("every scrape target is up (all answered by the fakes)")
def targets_up():
    def run():
        active = get_json(f"{PROMETHEUS}/api/v1/targets?state=active")["data"]["activeTargets"]
        down = [
            f"{t['labels']['job']}/{t['labels'].get('instance')}: {t['health']} {t['lastError']}".rstrip()
            for t in active
            if t["health"] != "up" and t["labels"]["job"] != "pushgateway"
        ]
        jobs = {t["labels"]["job"] for t in active}
        assert JOBS <= jobs, f"jobs missing: {sorted(JOBS - jobs)}"
        assert not down, "; ".join(down)
        return f"{len(active)} targets"

    # The router's dns and lan_icmp targets come from the collector's HTTP SD, which Prometheus fetches once a
    # minute: if the first fetch ran before the collector was up, they appear up to 60 s later and stay "unknown"
    # until their first scrape (scrape_interval 15 s). Wait for one more refresh and scrape than that.
    return eventually(run, timeout=150)


@check("the collector reads the fake router")
def collector_reads_router():
    assert scalar("max(asus_up)") == 1, "asus_up is not 1"
    wan = prom("asus_wan_info")
    assert wan, "no asus_wan_info"
    ip = wan[0]["metric"].get("ip", "")
    assert ipaddress.ip_address(ip) in FAKE_WAN, f"WAN IP {ip} is not the fake router's: is this a real router?"
    clients = scalar("count(asus_client_info)")
    assert clients >= 3, f"only {clients:g} clients"
    return f"WAN {ip}, {clients:g} devices"


@check("the seeded week of history is there")
def history_seeded():
    assert scalar("count(asus_up offset 6d)") > 0, "no collector data 6 days ago"
    uptime = scalar("avg_over_time(max(asus_wan_up)[7d:5m])")
    assert 0.9 < uptime <= 1, f"WAN uptime over 7 days is {uptime:.3f}"
    tests = scalar("changes(max(speedtest_tracker_result_id)[7d:5m])")
    assert tests >= 50, f"only {tests:g} speed tests in 7 days"
    assert scalar("count(smokeping_requests_total offset 3d)") > 0, "no smokeping history"
    return f"WAN up {uptime:.2%} over 7 days, {tests:g} speed tests"


def panels(dashboard: dict):
    for p in dashboard.get("panels", []):
        yield p
        yield from p.get("panels", [])  # collapsed rows


def variable_values(dashboard: dict) -> dict[str, str]:
    """A value for each dashboard variable, as a viewer opening the dashboard would get."""
    out = {}
    for v in dashboard.get("templating", {}).get("list", []):
        name = v["name"]
        current = (v.get("current") or {}).get("value")
        if isinstance(current, list):
            current = current[0] if current else ""
        if v.get("includeAll"):
            out[name] = ".*"
        elif v.get("type") in ("custom", "textbox", "interval", "constant"):
            out[name] = current if current not in (None, "$__all") else ""
        else:  # a query variable: the first value Prometheus has for the label of the same name
            # For a device (mac), one on Wi-Fi, so the Device dashboard's signal and rate panels are tested too.
            match = "&match[]=asus_wifi_client_rssi_dbm" if name == "mac" else ""
            values = get_json(f"{PROMETHEUS}/api/v1/label/{name}/values?{match}")["data"]
            out[name] = values[0] if values else ""
    return out


def expand(expr: str, values: dict[str, str]) -> str:
    def sub(m: re.Match) -> str:
        name = m.group(1) or m.group(2) or m.group(3)
        if name.startswith("__"):
            return m.group(0)  # $__range and friends: Grafana fills them in
        return values.get(name, m.group(0))

    return re.sub(r"\$\{(\w+)(?::\w+)?\}|\[\[(\w+)\]\]|\$(\w+)", sub, expr)


@check("every panel query on every dashboard runs without an error")
def panel_queries():
    errors, empty, total = [], [], 0
    for uid in sorted(DASHBOARDS):
        d = get_json(f"{GRAFANA}/api/dashboards/uid/{uid}")["dashboard"]
        values = variable_values(d)
        for p in panels(d):
            queries = [t for t in p.get("targets", []) if t.get("expr")]
            if not queries:
                continue
            total += 1
            body = {
                "queries": [
                    {
                        "refId": t.get("refId", "A"),
                        "datasource": {"uid": "prometheus"},
                        "expr": expand(t["expr"], values),
                        "instant": bool(t.get("instant")),
                        "range": not t.get("instant"),
                        "intervalMs": 60000,
                        "maxDataPoints": 300,
                    }
                    for t in queries
                ],
                "from": "now-24h",
                "to": "now",
            }
            where = f"{uid} / {p.get('title') or p.get('id')}"
            try:
                r = get_json(f"{GRAFANA}/api/ds/query", {"Content-Type": "application/json"}, json.dumps(body).encode())
            except urllib.error.HTTPError as e:
                errors.append(f"{where}: HTTP {e.code} {e.read()[:200]!r}")
                continue
            res = r.get("results", {})
            errs = [x.get("error") for x in res.values() if x.get("error")]
            if errs:
                errors.append(f"{where}: {errs[0][:200]}")
            elif not any(
                f.get("data", {}).get("values") and any(f["data"]["values"])
                for x in res.values()
                for f in x.get("frames", [])
            ):
                empty.append(where)
    assert not errors, f"{len(errors)} of {total} panels failed: " + " | ".join(errors[:10])
    with_data = 1 - len(empty) / total
    assert with_data >= MIN_PANELS_WITH_DATA, f"only {with_data:.0%} of {total} panels have data; empty: {empty}"
    return f"{total} panels, {total - len(empty)} with data" + (f"; empty: {', '.join(empty)}" if empty else "")


@check("the admin login works with the generated password, with this preview's own session cookie")
def demo_login():
    # Grafana's /run.sh reads the file with shell command substitution, which drops trailing newlines; do the same.
    with open(PASSWORD_FILE, encoding="utf-8") as f:
        password = f.read().rstrip("\n")
    assert password, f"{PASSWORD_FILE} is empty"
    assert password != OLD_FIXED_PASSWORD, "the admin password is the old fixed one from git, not a generated one"
    auth = base64.b64encode(f"{DEMO_USER}:{password}".encode()).decode()
    user = get_json(f"{GRAFANA}/api/user", {"Authorization": f"Basic {auth}"})
    assert user.get("login") == DEMO_USER and user.get("isGrafanaAdmin"), user
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    body = json.dumps({"user": DEMO_USER, "password": password}).encode()
    get_json(f"{GRAFANA}/login", {"Content-Type": "application/json"}, body, opener)
    names = {c.name for c in jar if c.name.startswith("grafana_session") and not c.name.endswith("_expiry")}
    want = f"grafana_session_{PREVIEW_ID}" if PREVIEW_ID else None
    assert names, "no session cookie"
    assert "grafana_session" not in names, "the default cookie name would clash with other previews and netmonX"
    assert want is None or want in names, f"cookie {sorted(names)}, want {want}"
    return f"cookie {sorted(names)[0]}"


def main() -> int:
    print(f"netmonX preview smoke tests: Grafana {GRAFANA}, Prometheus {PROMETHEUS}")
    for run in CHECKS:
        run()
    failed = [name for ok, name, _ in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed" + (f": {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
