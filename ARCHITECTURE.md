# Architecture

How netmonX is put together, as the code is today. [README.md](README.md) covers setup and use,
[CLAUDE.md](CLAUDE.md) the conventions, [RELEASING.md](RELEASING.md) images and channels.

## The pieces

netmonX is a compose stack (`docker-compose.yml`) on one machine on the LAN. Our code is the collector; the rest
is upstream software with our configuration built in.

```
            SSH (read-only commands)
 router ◄──────────────────────────── asus-collector ──► MQTT broker (optional, publish only)
 + AiMesh nodes                        │  /metrics, /sd/*, /healthz
                                       ▼
 smokeping-prober ──► prometheus ◄── blackbox (ICMP/DNS/HTTP probes, targets from /sd/*)
 speedtest-tracker ─►    │   ◄── pushgateway (lan-speed.sh results, optional)
                         ▼
                      grafana (dashboards, alerts ──► ntfy)        digest (weekly, reads Prometheus ──► ntfy)
```

| Service | Image | What it does |
|---|---|---|
| `asus-collector` | `netmonx-collector` (`collector/`) | logs in to the router (and mesh nodes) over SSH, runs read-only commands, exposes the results as Prometheus metrics |
| `prometheus` | `netmonx-prometheus` (`images/prometheus/`, `config/prometheus/`) | scrapes everything, keeps the history, evaluates the `netmonx:*` recording rules |
| `grafana` | `netmonx-grafana` (`images/grafana/`, `dashboards/`, `config/grafana/`) | dashboards and alert rules; the entrypoint fills in dashboard links and the ntfy contact point at startup |
| `blackbox` | `netmonx-blackbox` (`images/blackbox/`, `config/blackbox/`) | ICMP, DNS and HTTP probes |
| `smokeping`, `speedtest-tracker`, `iperf3`, `pushgateway`, `netalertx` | upstream, unchanged | latency histograms, speed tests, LAN speed tests, device discovery |
| `digest` | `netmonx-collector` | `python -m netmon_collector.digest`: a weekly summary from Prometheus to ntfy |

## How they talk

- **Collector → router**: one long-lived asyncssh connection per node (`ssh.py`). The only thing that goes over it
  is a `Command` from `commands.py`.
- **Prometheus → collector**: Prometheus pulls `/metrics`. It also reads the collector's HTTP service discovery
  (`sd.py`: `/sd/nodes`, `/sd/dns`, `/sd/clients`) to know which hosts blackbox should probe, so
  `prometheus.yml` has no LAN addresses in it.
- **Prometheus → blackbox, smokeping, speedtest-tracker, pushgateway**: plain scrapes.
- **Grafana → Prometheus**: the provisioned datasource. Dashboards and alerts only read Prometheus.
- **Collector → MQTT** (`mqtt.py`, off unless `MQTT_URL`): publishes WAN state and device presence. It never
  subscribes, so nothing on MQTT reaches the collector or the router.
- **Digest → Prometheus → ntfy**: queries over HTTP, one message a week.

## Inside the collector

`main.py` wires it up: one `NodePoller` for the main router, a `MeshSupervisor` that starts and stops pollers for
AiMesh nodes, the HTTP server, the watchdog and the optional MQTT bridge, all on one asyncio loop (the HTTP server
runs in its own thread).

```
config.py (env) ─► main.py ─► NodePoller (poller.py) ─► RouterConnection (ssh.py) ─► router
                                   │  runs Command (commands.py), parses output (parsers.py)
                                   ▼
                       *_samples() ─► Store (metrics.py) ─► StoreCollector ─► /metrics
                                   │
                                   └► SharedState: ClientTracker (presence.py), mesh nodes ─► sd.py, mqtt.py
```

- `commands.py` builds every command; `parsers.py` turns output into data (pure functions); `poller.py` runs
  the fast and slow poll loops and turns parsed data into samples; `metrics.py` holds the `METRICS` table and the
  `Store`.
- The `Store` keeps one **group** of samples per node and poll kind. A successful poll replaces its group; a
  failed one drops it, so Prometheus never sees stale values, and `asus_up` goes to 0.
- `watchdog.py`: every loop beats a heartbeat; `/healthz` answers 503 when one goes stale, and the watchdog exits
  the process (the container restarts) when the loop or a poll is stuck. A router that fails is not a hang.
- `selfmetrics.py`: the collector's own `netmonx_collector_*` metrics.

## Where state lives

| Data | Where | Owner |
|---|---|---|
| Metrics history | `prometheus_data` volume | Prometheus (365 days by default) |
| Current samples | memory (`Store`) | collector; gone on restart, rebuilt by the next poll |
| Device first/last seen, attachment | memory, saved as JSON in `STATE_DIR` (`collector_state` volume) | `presence.ClientTracker` |
| Device names | `config/collector/devices.yml` (host file, read-only mount, git-ignored) | the user |
| Watchdog crash reports | `STATE_DIR` | `watchdog.py` |
| Grafana users, edits | `grafana_data` volume | Grafana; dashboards and alert rules come from the image on every start |
| Speed test results | `speedtest_data` volume (sqlite) | Speedtest Tracker |
| Router SSH key | `secrets/router_key` (host file, git-ignored) | the user |

Configuration is environment variables only (`.env`, read in `config.py`; documented in `.env.example`). The
images carry no per-install settings: Grafana's entrypoint fills in URLs at startup.

## Boundaries

- **Read-only on the router.** Only `commands.py` builds `Command` objects, and the SSH layer accepts nothing
  else. Every interpolated value goes through a validator (`safe_iface`, `safe_host`, ...).
  `test_commands_are_read_only` guards it. Nothing writes nvram, files or settings.
- **Parsers don't do I/O and don't raise** on bad input: they return `None` or empty results. Only the poll
  loops in `poller.py` run commands (`main.py` only creates the connections).
- **Metrics are declared once.** A router metric is in `METRICS` (`asus_*`) and produced in a `*_samples`
  function; nothing else registers metrics except `selfmetrics.py` and the small collectors in `metrics.py`.
- **Prometheus has no LAN addresses**: targets come from `/sd/*` or the environment.
- **Dashboards are generated** by `scripts/build_dashboards.py`; `dashboards/*.json` is never edited by hand.
- **Preview code stays in previews.** `netmon_collector/preview/` (fakes, seed, history model) refuses to run
  unless `PREVIEW_PROFILE=demo`. The collector never imports it, and the collector image doesn't install it
  (`pyproject.toml` packages only `netmon_collector`); `.preview/demo.Dockerfile` copies it.
- **No LAN data in git**: `.env`, `secrets/`, `recon/`, `devices.yml` and `manuf` are ignored.

## Why it is built this way

- **SSH and shell commands, not the router's web API or SNMP**: stock Asuswrt has no SNMP or metrics endpoint
  worth using, and SSH with a key needs no firmware change. Keeping to read-only commands means a bug in netmonX
  can't break the network.
- **A pull exporter with a sample store**, not pushing: Prometheus decides the scrape rate, and dropping a failed
  poll's group is simpler and more honest than marking values stale.
- **Configuration baked into images**: an install is `docker-compose.yml` plus `.env`, and an upgrade is a tag
  change. No bind-mounted config to drift from the version that runs.
- **A small MQTT client of our own** (`mqtt.py`) instead of a library: publish-only QoS 0 is a few hundred
  lines, and the image keeps its few runtime dependencies (asyncssh, cryptography, prometheus-client, PyYAML).
- **Unprivileged ICMP in blackbox** (nobody, group 0): no NET_RAW needed; group 0 is in podman's default
  `ping_group_range` and Docker allows every group.
- **Releases are promotions, never rebuilds** (`publish.yml` builds edge; `promote.yml` retags it): the image on
  stable is the one that ran on edge and test.
- **Previews use fakes** (`dev/fake-router`, `preview/fakes.py`): a preview runs on a shared server with no LAN
  access, so nothing real may be probed.

## Known issues

- `poller.py` (~1000 lines) and `parsers.py` (~980 lines) are large and mix many router features in one module.
- The image version label (`org.opencontainers.image.version`, `COLLECTOR_VERSION`, shown in
  `netmonx_collector_build_info`) comes from `collector/pyproject.toml` at edge build time. Promotion doesn't
  rebuild, so a promoted image still reports `<pyproject version>+edge.<sha>`, and nothing bumps `pyproject.toml`
  any more.
- `dev/fake-router` runs as root (like a real Asus login); it is a test double, published only for the edge copy.
- `pushgateway` (iperf3 profile) accepts pushes and deletes from anyone on the LAN: `scripts/lan-speed.sh` pushes
  from other machines, so it can't be on loopback by default. `PUSHGATEWAY_BIND` narrows it to one host address.
  Prometheus keeps only `netmonx_lan_speed_*` series with `job="lan_speed"` from it, dropping everything else
  (including Pushgateway's own `go_*`/`process_*`/`push_*` metrics).
