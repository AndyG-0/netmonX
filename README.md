# netmonX

[![ci](https://github.com/AndyG-0/netmonX/actions/workflows/publish.yml/badge.svg)](https://github.com/AndyG-0/netmonX/actions/workflows/publish.yml)
[![release](https://img.shields.io/github/v/release/AndyG-0/netmonX?sort=semver)](https://github.com/AndyG-0/netmonX/releases)

A home network dashboard for an Asus ZenWiFi / AiMesh network on **stock firmware**. You don't need to flash it. Everything starts with `docker compose up`.

It shows:
- ISP latency, jitter and packet loss, measured from the router itself (over SSH) and from the LAN, so you can tell ISP problems from Wi-Fi or home-network problems
- WAN throughput, WAN up/down history and WAN IP changes
- Speed test history
- DNS lookup time (router vs 1.1.1.1 vs 8.8.8.8) and website reachability
- Health of the router and each mesh node: CPU, memory, temperature, conntrack, uptime and reboots
- Every device on the mesh: which node it's on, wired or Wi-Fi, band, SSID (including guest networks) and signal strength. Also link rates, DHCP leases and new-device alerts (NetAlertX). A Search box finds a device by IP, name or MAC
- The top 10 Wi-Fi devices by download and upload over a period you pick (1 hour to 30 days)
- Every Ethernet port's link speed and what's plugged into it
- Recommendations: a crowded or overlapping Wi-Fi channel (with the quietest channel from the router's own scan), busy or noisy radios, ports below gigabit, devices stuck on a weak signal or on 2.4 GHz
- Alerts (Grafana → ntfy or email) for WAN down, packet loss, high latency, an unreachable node, slow speed tests, reboots, heat, a full connection table or DHCP pool, low memory, a new WAN IP, new devices and devices you care about going offline

| Service | What it does | Port |
|---|---|---|
| `asus-collector` (built here, `ghcr.io/andyg-0/netmonx-collector`) | Reads the router over SSH, **read-only** | 9877 (internal) |
| `smokeping` | Pings from the LAN once per second | internal |
| `blackbox` | DNS and HTTPS checks | internal |
| `speedtest-tracker` | Scheduled speed tests, with its own UI | `SPEEDTEST_PORT` (18765) |
| `prometheus` | Stores all metrics (1 year by default) | `PROMETHEUS_PORT` (9090) |
| `grafana` | Dashboards and alerts | `GRAFANA_PORT` (3000) |
| `netalertx` (optional) | Device discovery and new-device alerts | 20211 (host network) |

## What the collector does on your router

Nothing changes. The collector can only send the fixed set of commands in
`collector/netmon_collector/commands.py`: `cat` of `/proc` files and the router's client list (`/tmp/clientlist.json`), `tail` of the router log (`/tmp/syslog.log`, only event counts leave the collector), the LAN bridge's MAC table (`brctl showmacs br0`), the channel picker's stored scan results (`acs_cli2 dump`; it doesn't start a scan), `nvram get`, `nvram show` piped into `md5sum` (only the hash leaves the router), `ping`, `traceroute`, `wg show` (public keys only) and `wl` status queries. Every input (IPs, interface names) is validated before it reaches a command. The collector never runs `nvram set`/`commit`, never writes to `/jffs` and installs nothing. A test enforces this (`test_commands_are_read_only`).

To check this yourself, run `nvram show | md5sum` on the router before and after a day of running. The two hashes should match, apart from counters the firmware updates on its own. The collector does the same check for you: *Router settings changed* fires when the hash of your settings (minus keys that change on their own) moves, so you'd also see a change made by someone else.

## Setup

**Quick way:** after getting the files (step 3), run `scripts/setup.sh`. It asks a few questions, writes `.env`
(generated Grafana password and Speedtest key), makes `secrets/router_key` and shows the public key to paste into the
router, checks the login (`nvram get` only) and puts your router and mesh node IPs into `config/smokeping/config.yml`.
Then go to step 4. The manual steps below do the same thing.

### 1. Router SSH (once)

1. In the Asus web UI, go to **Administration → System**:
   - **Enable SSH: LAN only.** Do not choose "LAN & WAN". Exposing SSH on the WAN is a real risk.
   - Keep port 22, or set your own port and put it in `ROUTER_PORT`.
   - Turn off password login if you like. Key login is all this project needs.
2. **On the machine that runs netmonX** (not on the router), in this folder, make a dedicated key pair.
   Then paste the *public* half into **Authorized Keys** in the router's web UI. The private key never leaves this machine:
   ```sh
   ssh-keygen -t ed25519 -N '' -C netmonx -f secrets/router_key
   cat secrets/router_key.pub    # paste this into the router UI, then Apply
   chmod 600 secrets/router_key
   ```
   The SSH username is your router's admin login name.
3. Test it: `ssh -i secrets/router_key admin@192.168.50.1 'nvram get productid'`

### 2. Capture your router's real output (recommended)

The parser tests ship with **sample** output. To check them against your firmware, run:

```sh
scripts/router-recon.sh admin@192.168.50.1     # add ROUTER_PORT=... in front if SSH isn't on port 22
```

The script runs read-only commands and saves the output in `recon/<timestamp>/` (git-ignored). The output contains MACs, hostnames and your WAN IP, so look it over before sharing it. It also lists your mesh nodes and prints a command to check whether they accept the same key.

To use the capture as test fixtures, copy `fast_snapshot.txt`, `slow_snapshot.txt`, `wifi_snapshot.txt`, `ping_busybox.txt` and `traceroute.txt` into `collector/tests/fixtures/`. Then update the expected values in the tests and run:

```sh
cd collector && uv venv && uv pip install -e '.[dev]' && .venv/bin/pytest
```

### 3. Configure

Get the files: download `netmonx-<version>.tar.gz` from the [latest release](https://github.com/AndyG-0/netmonX/releases/latest) and unpack it, or clone the repo at a release tag (`git clone --branch v0.1.0 https://github.com/AndyG-0/netmonX`). Then:

```sh
cp .env.example .env
```

Edit `.env`:
- `NETMONX_VERSION`: the collector image version. `.env.example` pins the newest release; `latest` follows stable releases and `edge` follows the main branch.
- `HOST_UID` / `HOST_GID`: the output of `id -u` / `id -g`. The collector runs as this user so it can read the key.
- `ROUTER_HOST`, `ROUTER_USER`, `ROUTER_PORT`
- `GRAFANA_ADMIN_PASSWORD`
- `SPEEDTEST_APP_KEY`: generate it with `echo "base64:$(openssl rand -base64 32)"`
- `NETALERTX_URL`, `SPEEDTEST_APP_URL`: the addresses your browser uses to reach this host. They're used for dashboard links.
- `MESH_SSH=false` if your mesh nodes don't accept the key. They'll still be pinged from the LAN.
- Remove `netalertx` from `COMPOSE_PROFILES` if you don't want device discovery.

Next, edit `config/smokeping/config.yml`: your router and mesh node IPs. After the collector runs, add the ISP hop it found (shown in the Grafana *ISP* dashboard and as `asus_isp_hop_info`). Prometheus needs no IPs: the collector tells it the router, nodes and ISP hop to probe.

If you changed the URLs in `.env`, rebuild the dashboards:
```sh
python3 scripts/build_dashboards.py
```

### 4. Start

```sh
docker compose pull
docker compose up -d
```

The collector image comes from `ghcr.io/andyg-0/netmonx-collector` (amd64 and arm64). Nothing is built on the server.

**Rootless podman 4.x:** start it with `podman-compose -f docker-compose.yml -f docker-compose.podman.yml up -d`
instead. Podman 4 sends every container's traffic through one `slirp4netns` process, a single-threaded network stack
that caps speed tests: on a 1 Gbps line, upload came out at 90–650 Mbps instead of 940. The override runs
Speedtest Tracker on `pasta`, which tests at full speed, and Prometheus scrapes it through port 18765 on the host.
If you changed `SPEEDTEST_PORT`, change it in `config/prometheus/speedtest/pasta.yml` too. Podman 5 and Docker
don't need the override.

- Grafana: `http://<host>:3000`. The *Overview* dashboard is the home page. *ISP*, *Router & mesh* and *Clients* are in the netmonX folder. *Device* shows one device (signal, link rate, traffic, where it was attached, DHCP lease); click a MAC on *Clients* to open it. *ISP report card* is a printable summary for any time range (uptime, outages, p95 latency, loss, median speed vs. `ISP_PLAN_DOWN`/`ISP_PLAN_UP`), handy as evidence when you call your ISP. *Status* is a compact page for a wall display: open `http://<host>:3000/d/netmonx-status?kiosk`. To show it without logging in, set `GRAFANA_ANONYMOUS=true` in `.env` (anyone who can reach Grafana can then view, not edit).
- Prometheus targets: `http://<host>:9090/targets`. Every target should be UP. Speedtest stays down until you do step 5.

### 5. Turn on Speedtest Tracker's metrics

Speedtest Tracker serves its Prometheus metrics only after you enable them:
1. Open `http://<host>:18765` and log in. The default login is `admin@example.com` / `password`; change it right away.
2. Go to **Settings → Data Integration**, enable **Prometheus** and save. Leave allowed IPs empty, or add the Docker network's range.
3. Run a test once (**Speedtest → Run**) so the dashboards have a first value.

### 6. Alerts (optional)

Grafana loads 27 alert rules from `config/grafana/provisioning/alerting/rules.yml`:

| Alert | Fires when |
|---|---|
| Router or mesh node not answering SSH | `asus_up` is 0 for 2 minutes |
| WAN down | the router reports the WAN as down for 1 minute (every WAN, with dual WAN) |
| Primary WAN down, running on the second WAN | dual WAN only: WAN 0 is down for 2 minutes |
| Internet packet loss above 2% | every internet ping target loses >2% for 5 minutes |
| Internet latency over 2x normal | latency is over double its 24-hour average for 10 minutes |
| LAN host not answering pings | the router or a mesh node stops answering smokeping |
| Speed test under half of normal | the latest download is below half the 7-day median |
| Router or mesh node rebooted | a node's uptime went down |
| Router temperature above 85 °C | any sensor stays above 85 °C for 10 minutes (edit the threshold to suit your model) |
| Connection table over 80% full | conntrack entries / max > 0.8 for 5 minutes |
| Router memory below 10% | available RAM < 10% for 10 minutes |
| WAN IP address changed | the public IP changed (severity `info`) |
| DHCP pool almost full | leases > 90% of `dhcp_start`..`dhcp_end` for 15 minutes |
| Collector data stale | no finished poll for 5 minutes, or no data at all |
| Collector restarted | the collector process started again in the last 15 minutes: a crash, the watchdog, out of memory, or an upgrade |
| Collector memory high | the collector uses over 200 MB for 10 minutes (its limit is 256 MB) |
| New device on the network | the collector sees a MAC for the first time (severity `info`) |
| Firmware update available | the router's own update check found newer firmware (severity `info`) |
| Router admin open to the internet | `sshd_enable` allows WAN or `misc_http_x` (web UI from WAN) is on (severity `critical`) |
| Port forwards or UPnP mappings changed | the number of port forwards or UPnP mappings changed (severity `info`) |
| Router settings changed | the hash of the router's settings changed (severity `info`) |
| Known device offline | a device with `alert_offline_hours` in `devices.yml` has been gone that long |
| Failed logins to the router | more than 2 failed SSH, web UI or VPN logins in the router log within 15 minutes |
| Router ran out of memory | the router log shows a process killed for lack of memory, or a crash |
| Uplink port below gigabit | a node's WAN/uplink Ethernet port linked under 1000 Mbit/s for 10 minutes (it can do more) |
| Ethernet port linked slower than before | a port is slower than its best of the last day, for 15 minutes (cable going bad) |
| Recommendation | a Wi-Fi or port suggestion from the Recommendations table has held for an hour (severity `info`, see below) |

**Recommendations** come from Prometheus recording rules (`config/prometheus/rules/recommendations.yml`, series
`netmonx_recommendation`) and are listed at the top of *Network Overview* (all) and *Router & Mesh* (Wi-Fi and
ports):

| Kind | When | Notifies |
|---|---|---|
| Crowded Wi-Fi channel | neighbours used >15% of the main router's airtime over the last hour and its channel scan found a channel with 3+ fewer overlapping networks (the suggested channel) | yes |
| 2.4 GHz channel overlaps its neighbours | the main router's 2.4 GHz radio is on a channel other than 1, 6 or 11 | yes |
| Wi-Fi radio busy most of the time | a radio was busy >70% of the last hour | yes |
| High noise floor | a radio's noise floor averaged above -75 dBm for an hour | yes |
| Ethernet port below gigabit | a gigabit port linked at 10 or 100 Mbit/s, with the device on it when known (uplinks are left to *Uplink port below gigabit*) | yes |
| Device stuck on a weak signal | a Wi-Fi device below -75 dBm for an hour without roaming | no |
| 5 GHz device on 2.4 GHz | a device that has used 5 GHz is on 2.4 GHz now | no |

A device that only does 100 Mbit/s (printer, smart-home hub) can be marked `slow_link_ok: true` in `devices.yml`
so its port isn't flagged.

To get notified:

```sh
cp config/grafana/provisioning/alerting/contact-points.yml.example \
   config/grafana/provisioning/alerting/contact-points.yml
# edit the ntfy topic URL, then:
docker compose restart grafana
```

You can also set up email or other contact points in the Grafana UI.

### 7. Weekly digest (optional)

`scripts/digest.py` sums up the last 7 days in a few lines: uptime and outages, typical and p95 latency, loss,
median speed (and share of your plan), bufferbloat grade, devices online and new, node reboots and failed router
logins. Run it by hand to see it (`python3 scripts/digest.py`, with `PROMETHEUS_URL` if Prometheus isn't on
localhost:9090). To get it on your phone every week, set `NTFY_URL` (an [ntfy](https://ntfy.sh) topic, ideally on
your own server or a long random topic name) and add `digest` to `COMPOSE_PROFILES` in `.env`, then
`docker compose up -d`. `DIGEST_SCHEDULE` sets the time (default `mon 08:00`). Device names are left out unless
`DIGEST_NAMES=true`.

### 8. LAN speed tests (optional)

Add `iperf3` to `COMPOSE_PROFILES` and run `docker compose up -d`: that starts an iperf3 server (port 5201) and a
Prometheus Pushgateway (port 9091). From a laptop or desktop with `iperf3` installed, run
`scripts/lan-speed.sh <netmonx-host> "office laptop"`: it tests upload and download for 10 s each, prints them and
pushes them to the *LAN speed tests* row of the *Clients* dashboard. Phones can use any iperf3 app against the same
host and port, but those results stay on the phone. Test once on Wi-Fi and once wired, or in different rooms, to
see whether a slow connection is the Wi-Fi or the ISP. The Pushgateway has no login, so anyone on the LAN can push
numbers to it. On rootless podman 4.x, start it with the podman override (as for the rest of the stack) so iperf3
runs on pasta and slirp4netns doesn't cap the results.

### 9. Home Assistant / MQTT (optional)

Set `MQTT_URL` in `.env` (`mqtt://user:password@broker:1883`, or `mqtts://` for TLS) and restart the collector. It
publishes retained messages under `netmonx/`: `wan` (`online`/`offline`), `device/<mac without colons>`
(`home`/`not_home`) with a JSON `attributes` topic (name, node, band, last seen), and `status` (the collector's own
availability, with a last will). With `MQTT_DISCOVERY=true` (the default) Home Assistant picks up an *Internet*
connectivity sensor and a `device_tracker` per device on its own. By default only devices named in
`config/collector/devices.yml` are published; `MQTT_DEVICES=all` sends every device seen. The bridge only
publishes; it never subscribes, so nothing on MQTT can make the collector do anything.

### Upgrading

1. Read the [release notes](https://github.com/AndyG-0/netmonX/releases). Config or dashboard changes show up there.
2. If the release changed files in `config/`, `dashboards/` or `docker-compose.yml`, update them (`git pull` / `git checkout v<version>`, or unpack the new bundle over your copy; `.env` and `secrets/` aren't in the bundle).
3. Set `NETMONX_VERSION=<version>` in `.env`, then run `docker compose pull && docker compose up -d`.
4. Check the version: `netmonx_collector_build_info` in Prometheus shows what's running.

To roll back, set the previous version and run the same commands.

### Backup and restore

`scripts/backup.sh` writes `backups/netmonx-backup-<date>.tar` with the Prometheus, Grafana, Speedtest Tracker
(sqlite), collector state and NetAlertX volumes, plus `config/collector/devices.yml`. It stops the containers
while it copies (a minute or two of missed scrapes) and starts them again; `--live` skips that, but the copy may
then catch Prometheus or the sqlite database mid-write. `--with-secrets` also stores `.env` and `secrets/`, so keep
that file private. Works with docker or podman.

`scripts/restore.sh backups/netmonx-backup-<date>.tar` replaces the data in those volumes (it asks first; `--yes`
skips the question). It never overwrites an existing `.env`, router key or `devices.yml`. Before upgrading, take a backup.

### When the collector stops

**What keeps it running.**
- `restart: unless-stopped` restarts the container whenever the process exits.
- A **watchdog** thread in the collector checks every 10 s that each poll loop and the asyncio event loop are still making progress. A failing poll counts as progress; only a stuck one doesn't. If a loop is stuck (its interval plus a few minutes, or 60 s for the event loop), the watchdog:
  1. logs a `CRITICAL` line saying why;
  2. writes a crash report (`crash-<time>.txt`: the reason, every thread's stack and every asyncio task's stack) to the `collector_state` volume. It keeps the newest 5;
  3. exits with code 70, so the container restarts.

  Set `WATCHDOG=false` to turn it off.
- `/healthz` returns 200, or 503 with the stuck loops listed. The image's healthcheck uses it, so `podman ps` shows `unhealthy` for a stuck collector. Podman doesn't restart unhealthy containers by itself; the watchdog does that.
- `mem_limit: 256m` in `docker-compose.yml`: a leak ends in an OOM kill of the collector alone, which then restarts. Normal use is under 100 MB.
- **After a reboot**, Podman only starts containers again if `podman-restart.service` is enabled. With rootless Podman, it also needs linger, or the containers stop when you log out. `scripts/setup.sh` warns when either is missing:
  ```sh
  sudo loginctl enable-linger "$USER"
  systemctl --user enable podman-restart.service   # rootful: systemctl enable podman-restart.service
  ```

**Finding out what happened:** run this on the server, from the netmonX folder:

```sh
scripts/diagnose.sh            # add --stacks if the collector is up but stale; --since 24h to read less log
```

It writes `diagnostics/netmonx-diag-<date>.txt`, containing:
- the container's state, exit code, OOM flag, restart count, limits and health history;
- warnings and errors from the log, and its last lines;
- the newest crash report, `/healthz` and the process and loop metrics;
- kernel OOM kills;
- whether Podman will start the containers after a reboot.

It only reads. It leaves out the container's environment, so the MQTT password isn't in the report. The log lines still hold LAN IPs and device names, so read the report before sharing it. The same checks by hand (`docker` works the same in place of `podman`):

```sh
C=$(podman ps -a --format '{{.Names}}' | grep asus-collector)
podman inspect "$C" --format 'status={{.State.Status}} exit={{.State.ExitCode}} oom={{.State.OOMKilled}} started={{.State.StartedAt}} finished={{.State.FinishedAt}} restarts={{.RestartCount}} health={{.State.Health.Status}}'
podman logs --since 72h "$C" 2>&1 | grep -E 'WARNING|ERROR|CRITICAL|Traceback|watchdog' | tail -200
podman exec "$C" sh -c 'ls -l /var/lib/netmonx/crash-*.txt && cat "$(ls -t /var/lib/netmonx/crash-*.txt | head -1)"'
journalctl -k --since -3d | grep -iE 'oom|killed process'    # host kernel: OOM kills
podman info --format '{{.Host.LogDriver}}'                   # journald keeps logs across container recreation; k8s-file does not
```

| What you see | What it means |
|---|---|
| `exit=70` or a `crash-*.txt` file | the watchdog found a stuck loop; the report says which one and where it was waiting |
| `oom=true` or exit 137 | out of memory; check the *Collector* row and `process_resident_memory_bytes` |
| `status=exited` and `restarts=0` after a reboot | `podman-restart.service` or linger is missing (above) |
| `up{job="asus"}` is 0 in Prometheus | the process is gone and nothing restarted it |
| `up` is 1 but *Collector data stale* fires | a loop is stuck and the watchdog is off or hasn't fired yet |
| `asus_up` is 0 and the same warning repeats in the logs | the collector is fine, but the router or node keeps failing the poll |

The collector logs a warning at startup when it finds a crash report from the last 24 hours.

**Looking at a running collector** without stopping it:
- `podman kill -s USR1 "$C"` prints every thread's stack to the log;
- `podman kill -s USR2 "$C"` prints every asyncio task (what each poller is waiting on).

Useful metrics: `process_resident_memory_bytes`, `process_start_time_seconds`, `process_open_fds`, `netmonx_collector_event_loop_lag_seconds`, `netmonx_collector_asyncio_tasks` (it should stay flat), and `netmonx_collector_poll_loop_heartbeat_timestamp_seconds`, which moves even when polls fail.

## Notes and caveats

- **ISP hop:** with `ISP_HOP=auto`, the collector pings your WAN gateway. If that gateway is a private IP (the modem is in router mode), it pings the first ISP-side hop from traceroute instead. Some ISPs drop ICMP to their gateway, which looks like 100% loss. In that case, set `ISP_HOP=none` or pick a hop that answers.
- **Dual WAN and IPv6:** with dual WAN on, `asus_wan_up`, `asus_wan_link_up` and `asus_wan_info` get a series per WAN (`wan="0"`/`"1"`). With IPv6 on in the router, the collector also runs `ping6` from the router to `ROUTER_PING6_TARGETS` (role `internet_v6`). Neither is tested on real dual-WAN or IPv6 setups yet.
- **Firmware updates** come from the router's own update check (`webs_state_*` nvram). The collector never asks Asus for anything itself.
- **Mesh nodes** are found from the main router's `cfg_device_list`. Set `MESH_NODES` to a list of IPs to override this, or to `none`.
- **Radio temperatures** come from `wl phy_tempsense`. Some models report them on a different scale. Compare against the router UI.
- **Clients:** device counts, the node each device is on, and wired vs. Wi-Fi come from the main router's AiMesh client list, so they cover every node. The main router also lists devices behind a mesh node as wired; the collector counts each device once, on the node it's actually attached to. Link rate and traffic come from `wl` on each node and need `MESH_SSH=true`.
- **Device names** come from `config/collector/devices.yml` if you made one, else from the names you set in the Asus app, else from DHCP. Mesh nodes are labelled with the location you picked for each in the Asus app ("Office (192.168.50.147)"); with no location set it falls back to the app's device name, then to "Main router"/"Node" and the IP.
- **devices.yml** (optional): `cp config/collector/devices.yml.example config/collector/devices.yml` and list devices by MAC with `name`, `owner`, `type`, `alert_offline_hours` and `slow_link_ok`. The collector rereads it when it changes; a typo keeps the last good copy.
- **Presence and roaming:** the collector remembers every device it has seen for `CLIENT_RETENTION_DAYS` (default 30) in the `collector_state` volume, so *last seen*, *new device* and roam history survive restarts. The first poll after a fresh install is a baseline: those devices don't count as new. A roam is a move to another node or band while the device stays connected.
- **Vendor names:** random "private" MACs (phones) are always flagged. For maker names, run `scripts/update-oui.sh` once; it downloads Wireshark's `manuf` file to `config/collector/manuf` (not committed).
- **Service discovery:** the collector serves Prometheus HTTP SD lists next to `/metrics`: `/sd/nodes` (router, mesh nodes, ISP gateway), `/sd/dns` (the router's DNS) and `/sd/clients`. Prometheus pings the first list with blackbox (`lan_icmp` job), so new mesh nodes need no config edits, and the `dns` job follows `ROUTER_HOST`.
- **What's on each Ethernet port** comes from each node's LAN bridge MAC table, matched to ports through the interface names in the main router's port file. A port shows a mesh node ("uplink to Main router", "mesh node Office"), the one device on it, or a count when there's a switch. Mesh nodes need `MESH_SSH=true`. A device that hasn't sent anything for a few minutes drops out of the table.
- **Channel advice** reads what the router's automatic channel picker (acsd) stored from its last scan: neighbouring networks and airtime per channel. Only the main router is read, since AiMesh nodes use its channels. On 2.4 GHz only 1, 6 and 11 are suggested; on a tie the current channel wins, then a non-DFS one. Older firmware without `acs_cli2`/`acs_cli` just has no advice.
- **Top data users** count Wi-Fi traffic only: the router keeps byte counters per Wi-Fi client (`wl sta_info`) but not per wired device.
- **Per-device pings** (opt-in): set `LAN_CLIENT_PING=true` and Prometheus pings every online device on the main LAN once a minute (`lan_clients` job, at most `LAN_CLIENT_PING_MAX`, guest networks skipped). Phones in power-save answer slowly or not at all, so treat their numbers as rough.
- **"Illegal instruction" on ARM VMs** (podman on Apple Silicon): OpenSSL in `cryptography` probes ARM CPU features that some virtual CPUs misreport. The image sets `OPENSSL_armcap=0`; set it yourself if you run the collector outside the image on such a VM.
- The collector keeps one SSH session per node and reconnects after any failed command. If a poll fails, its values are dropped rather than left stale, and `asus_up` goes to 0. A router that is down never restarts the collector; only a collector that stops making progress does (see below).

## Local development (macOS or Linux)

`./dev.sh` runs the collector **on your machine** and restarts it each time you save a file in `collector/netmon_collector/`. Prometheus, Grafana, smokeping, blackbox and Speedtest Tracker run in podman or Docker. Prometheus scrapes the collector through the engine's host alias (`host.containers.internal`, or `host.docker.internal` for Docker). The collector listens on 127.0.0.1 only.

```sh
./dev.sh             # containers + collector against the real router (settings from .env, key secrets/router_key)
./dev.sh fake        # same, against a fake router container (no hardware needed)
./dev.sh collector   # only the collector (add "fake" for the fake router)
./dev.sh containers  # restart only the containers (after changing .env or dashboards)
FAST=1 ./dev.sh      # poll every 5 s / 30 s and scrape every 5 s, for quick testing
./dev.sh check       # ruff, tests, dashboards up to date, shellcheck, actionlint, compose config (CI runs this too)
./dev.sh recon       # read-only router capture into recon/
./dev.sh logs grafana | ps | stop | down
```

Notes:
- Grafana login: `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` from `.env`. On each start, `dev.sh` resets the admin password to match `.env`, because Grafana only reads that variable on its first start.
- If a host port is taken, `dev.sh` adds 10000 to it for that run and prints the new port.
- Local Grafana uses its own copy of the dashboards (`dev/.dashboards`, git-ignored). There, the Speedtest link points at localhost. Optional services from `COMPOSE_PROFILES` in `.env` start too (`iperf3` with the Pushgateway, `digest`). NetAlertX only starts when `dev.sh` runs on Linux: on macOS, host networking means the podman/Docker VM, so its ARP scan can't see your LAN and its port isn't reachable from the Mac. Grafana's own alerts need no extra container; they run inside Grafana (*Alerting → Alert rules*).
- `FAST=1` is for testing only. On the router it means a few more SSH commands per minute; they're still read-only.
- If `SPEEDTEST_APP_KEY` is empty, `dev.sh` generates it and saves it to `.env`.
- The dev containers use their own compose project, `netmonx-dev`, so their data is kept apart from a full deployment.

`scripts/dev-up.sh` is still there for testing the **collector image** itself; it builds the image from `collector/` instead of pulling it. It runs the full compose stack, collector included, against the fake router.

The fake router is an Alpine container with dropbear and stubbed `nvram` and `wl` commands. Its traceroute shows only one hop, and it has no `br0`, so "Devices online" stays empty there.

## CI and releases

GitHub Actions (`.github/workflows/`):
- **`ci.yml`** runs on every pull request: `./dev.sh check`, an image build with a smoke test and a Trivy scan (fixable HIGH/CRITICAL issues fail it), an end-to-end run against the fake router, and a gitleaks secret scan.
- **`publish.yml`** runs on pushes to `main` and on version tags. It runs the CI jobs first, then builds the image natively for amd64 and arm64 and pushes it to ghcr.io:

  | Trigger | Image tags | Also |
  |---|---|---|
  | push to `main` | `edge`, `sha-<short>` | |
  | tag `v1.2.3` | `1.2.3`, `1.2`, `1` (from 1.0.0 on), `latest` | GitHub Release with notes and a deploy bundle |
  | tag `v1.3.0-rc.1` | `1.3.0-rc.1` | GitHub prerelease |

Dependabot opens weekly grouped PRs for actions, Python, Docker and compose image updates.

### Cutting a release

Versions follow [semver](https://semver.org). The version lives in `collector/pyproject.toml`; tags are `vX.Y.Z`.

1. As you work, add notes under `## [Unreleased]` in `CHANGELOG.md`.
2. On an up-to-date, clean `main` with CI green, run:
   ```sh
   ./dev.sh release patch          # 0.1.0 -> 0.1.1   (also: minor, major, or an explicit 1.2.3)
   ./dev.sh release minor --pre rc # 0.1.1 -> 0.2.0-rc.1
   ./dev.sh release pre            # 0.2.0-rc.1 -> 0.2.0-rc.2
   ./dev.sh release --finalize     # 0.2.0-rc.2 -> 0.2.0
   ./dev.sh release patch --dry-run   # show what would change, change nothing
   ```
   The script checks the branch and tree, runs `./dev.sh check`, bumps the version (and `NETMONX_VERSION` in `.env.example` for stable releases), moves the Unreleased notes under the new version, shows the diff, and asks before it commits, tags and pushes.
3. The tag starts `publish.yml`. It fails before pushing anything if the tag and `pyproject.toml` disagree. The GitHub Release gets the CHANGELOG section, GitHub's list of merged PRs and `netmonx-<version>.tar.gz`.

Prereleases don't touch `CHANGELOG.md`; their notes come from Unreleased, and the final release moves them under its version.

## Layout

```
collector/            asus-collector image (Python 3.12, asyncssh, prometheus-client)
config/               prometheus, smokeping, blackbox, grafana provisioning + alert rules
dashboards/           generated Grafana JSON (from scripts/build_dashboards.py)
scripts/              release.sh, changelog.sh, router-recon.sh, build_dashboards.py, dev-up.sh,
                      backup.sh / restore.sh, setup.sh, digest.py, lan-speed.sh,
                      update-oui.sh, diagnose.sh
.github/              CI, publish and release workflows, Dependabot
dev.sh                local dev runner (collector on host, rest in containers)
dev/                  fake router + dev overrides
docker-compose.podman.yml  rootless podman 4.x override (Speedtest Tracker, iperf3 on pasta)
secrets/              router_key (git-ignored)
```
