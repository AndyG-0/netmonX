# Changelog

All notable changes to netmonX are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

Add entries under **Unreleased** as you work. GitHub release notes are generated from the merged PRs
(see RELEASING.md); this file is kept by hand.

## [Unreleased]

**Releases are now promotions.** `main` publishes the `edge` images and moves the git tag `edge`; the **Promote**
workflow retags those same images as `test` (`vX.Y.Z-rc.N`) and then `stable` (`vX.Y.Z`, `latest`), without a
rebuild. Pushing a `v*` tag no longer builds anything, and the `X.Y` / `X` image tags are no longer made: pin a
full version (with the leading `v` from the next release on; releases up to `0.3.2` keep their tags without it)
or use `stable`. `sha-` image tags now have 12 hex digits.

### Changed
- **Prometheus is published on `127.0.0.1` only** (new `PROMETHEUS_BIND`, default `127.0.0.1`). It has no login,
  so on the LAN it bypassed Grafana's. Open `http://localhost:9090` on the host or through an SSH tunnel; set
  `PROMETHEUS_BIND=0.0.0.0` to get the old behaviour.
- New `PUSHGATEWAY_BIND` (default `0.0.0.0`, as before) sets the host address the Pushgateway (iperf3 profile)
  listens on. It has no login; it stays on every interface because `scripts/lan-speed.sh` pushes from other
  machines. The README's LAN speed test section now spells out the risk.
- **Prometheus now keeps only `netmonx_lan_speed_*` series with `job="lan_speed"` from the Pushgateway.** Other
  metrics pushed to it (for example spoofed `asus_*` series) and Pushgateway's own `go_*`/`process_*`/`push_*`
  metrics are dropped before storage.
- Every base image is pinned by digest (Dependabot keeps the digests current), and `netmonx-blackbox` runs as
  `nobody` (group 0) instead of root; its ICMP probes use unprivileged ping sockets.
- `netmonx-grafana` refuses to start when `GF_SECURITY_ADMIN_PASSWORD__FILE` is set but the file is missing,
  unreadable, empty or blank, instead of letting Grafana create the admin account with its default password.
- The `dev/fake-router` test double now runs as non-root (`10001:0`, user `router`) on port `2222`.

**Upgrading from a repository copy:** netmonX now runs from four images, and `docker-compose.yml` no longer
mounts `config/`, `dashboards/` or `scripts/`. Take the new `docker-compose.yml`, then in `.env`:
- if you edited `config/smokeping/config.yml`, put those hosts in `SMOKEPING_LOCAL` (router, mesh nodes, ISP hop)
  and `SMOKEPING_INTERNET`;
- if you used `config/grafana/provisioning/alerting/contact-points.yml` for ntfy, set `ALERT_NTFY_URL` instead;
- no more `python3 scripts/build_dashboards.py` after changing `NETALERTX_URL` or `SPEEDTEST_APP_URL`: Grafana
  fills them in when it starts.

**Upgrading: router host key checking.** The collector now checks the router's and mesh nodes' SSH host keys
against `secrets/known_hosts`. Take the new `docker-compose.yml` (it mounts all of `secrets/` at `/run/secrets`), run
`docker compose up -d`, then run `scripts/setup.sh` again or create the file by hand (README, *Router SSH* step 4)
and restart the collector. Until the file exists the collector works as before and logs a warning.

### Added
- The collector verifies the router's and mesh nodes' SSH host keys. `scripts/setup.sh` saves them in
  `secrets/known_hosts` after showing their fingerprints, and `ROUTER_KNOWN_HOSTS` now defaults to that file
  (`/run/secrets/known_hosts`). A wrong key fails the poll (`asus_up` 0, `Host key is not trusted` in the log).
- Per-PR preview copies (`.preview/`, claude-queue's contract): the branch's collector, Prometheus and Grafana against the
  fake router and stand-ins, with a week of made-up history, anonymous Viewer access and an admin login whose
  password is generated for each preview (never in git). Nothing real is probed. The fake router
  now uses documentation-range addresses and can fake `ping`/`traceroute` (`FAKE_NETWORK=1`).
- An e2e smoke suite for those previews (`.preview/e2e/smoke.py`), run by the runner after the seed.
- Images `netmonx-grafana` (dashboards, alert rules, datasource), `netmonx-prometheus` (scrape config, recording
  rules) and `netmonx-blackbox` (probe modules), built and tagged with the collector. An install is now
  `docker-compose.yml` plus `.env`; both are attached to each GitHub Release (`env.example`).
- Release channels: `edge` is rebuilt every night with fresh base images and upstream updates (plus `edge-<date>`
  tags), stable releases tag `X.Y.Z`, `X.Y`, `latest` and `stable`, and release candidates `X.Y.Z-rc.N`.
  `latest`/`stable` move only for the highest stable version. See RELEASING.md.
- Dependabot checks the images' base versions daily; patch and minor updates merge by themselves once CI passes
  (majors wait for review). A weekly scan of the stable images opens an issue when a patch release is due.
- CI builds, smoke tests (`scripts/smoke-test.sh`) and scans all four images, and the end-to-end test runs
  Prometheus, Grafana, blackbox and smokeping against the fake router. One required check: **ci passed**.
- `ALERT_NTFY_URL`: send every Grafana alert to an ntfy topic.
- `SMOKEPING_INTERNET` and `SMOKEPING_LOCAL` set the smokeping targets (`scripts/setup.sh` fills in
  `SMOKEPING_LOCAL`).

### Changed
- The netmonX images use `pull_policy: always`, so `up` always runs the newest build of the chosen channel.
  podman-compose doesn't recreate containers for a new image: use `up -d --force-recreate`.
- The committed dashboards are templates: their NetAlertX and Speedtest links are filled in by `netmonx-grafana`
  at startup, from `.env`. `scripts/build_dashboards.py` no longer reads `.env` (pass `--netalertx-url` and
  `--speedtest-url` for ready-made dashboards).
- The weekly digest runs from the collector image (`python3 -m netmon_collector.digest`); `scripts/digest.py`
  still runs it by hand.
- `docker-compose.podman.yml` needs no files from the repository (the Prometheus image has a pasta config).
- `scripts/release.sh` checks that the release commit has the new version before it tags.

### Fixed
- The **WAN IP address changed** alert used `asus_wan_ip_changes` instead of `asus_wan_ip_changes_total`, so it evaluated to no data and never fired.

## [0.3.2] - 2026-12-10

### Fixed
- "Ethernet port linked slower than before" never evaluated in 0.3.1: a comment at the start of its query turned the whole query into a comment.

## [0.3.1] - 2026-12-10

### Added
- What's plugged into each Ethernet port (`asus_port_neighbor_info`, `asus_port_devices`, from each node's bridge MAC table): a Plugged in column on Router & Mesh, "Wired to" on the Device dashboard, and the device's name in the port alerts.
- Channel scan from the router's channel picker (`acs_cli2 dump`): overlapping networks and airtime per channel (`asus_wifi_channel_neighbors`, `asus_wifi_channel_obss_percent`, `asus_wifi_channel_free_percent`) and the quietest channel (`asus_wifi_channel_suggested`), with a Channel advice table and per-channel bar charts.
- Recommendations: `netmonx_recommendation` recording rules (crowded or overlapping channel, busy or noisy radio, port below gigabit, sticky and 2.4 GHz clients), a table on Overview and Router & Mesh, and an info-level "Recommendation" alert. `slow_link_ok` in devices.yml hides devices that only do 100 Mbit/s.
- Clients: top 10 Wi-Fi devices by download and upload, and a data-use table, over a Period picker (1h to 30d).
- Clients: a Search box that filters the device tables by IP, name or MAC; the Device picker shows "name · IP" so typing an IP finds the device.

### Changed
- Router & Mesh: the Channel timeline pages 6 radios at a time and labels them by node and band.
- Clients: LAN speed tests moved up under Wi-Fi link details; the hint says to run lan-speed.sh when the profile is already on.
- All devices table: columns in the intended order (Name, IP, Mesh node, ...).

### Fixed
- "Ethernet port linked slower than before" failed to evaluate after a node's name changed during the day (duplicate series in the 1-day max).
- v0.3.0 was tagged without its version bump, so it was never published. 0.3.1 is the first release with these changes.

## [0.2.0] - 2026-12-07

### Added
- First public release: read-only SSH collector for stock Asuswrt routers and AiMesh nodes,
  Prometheus, Grafana dashboards and alerts, smokeping, blackbox, Speedtest Tracker and NetAlertX.
- Collector image published to `ghcr.io/andyg-0/netmonx-collector` for amd64 and arm64.
- `netmonx_collector_build_info` metric with the running version.
- GitHub Actions CI, image publishing and release workflows; `scripts/release.sh` for semver releases.
- Collector self-metrics: SSH command duration histogram, command errors, connects and parse failures, with a "Collector" row on the Router & Mesh dashboard.
- Device presence: online gauge, first/last seen and new-device flag, kept across restarts in the `collector_state` volume.
- Roaming history: roams counter per device, the latest roam's from/to node and band, and a Presence & roaming row on the Clients dashboard.
- Vendor label on `asus_client_info`: private (random) MACs always, maker names from an optional OUI file (`scripts/update-oui.sh`).
- `devices.yml`: names, owners, types and per-device offline alerts by MAC.
- Nine more alerts: node rebooted, temperature over 85 °C, connection table over 80%, memory under 10%, WAN IP changed, DHCP pool almost full (new `asus_dhcp_pool_size`), collector data stale, new device, known device offline.
- Per-radio channel, width, DFS flag and noise floor, plus client SNR; Wi-Fi radios row on the Router & Mesh dashboard.
- `asus_wifi_channel_changes_total`: channel or width changes per radio.
- Channel utilization from `wl chanim_stats` (`asus_wifi_airtime_percent`).
- Firmware update check: `asus_firmware_update_available`, a Nodes table column and an alert.
- Dual WAN: per-WAN state and addressing, failover alert.
- IPv6: settings info and `ping6` from the router when IPv6 is on (`ROUTER_PING6_TARGETS`).
- Security exposure: WAN admin access, UPnP, WPS, port forwards and UPnP mappings, with alerts and a Security & VPN dashboard row.
- VPN clients per server (OpenVPN status file, WireGuard handshakes).
- Per-device LAN pings (opt-in `LAN_CLIENT_PING`) through the collector's `/sd/clients` service discovery.
- Blackbox ICMP job for the router, mesh nodes and ISP gateway, discovered from the collector.
- Dashboard annotations for WAN outages, reboots and WAN IP changes.
- Status dashboard for wall displays; optional anonymous viewing with `GRAFANA_ANONYMOUS=true`.
- Config drift: alert when the router's settings change (hash computed on the router).
- Wi-Fi experience score per device, node and network; per-client retry counters.
- Sticky and misplaced (2.4 GHz but 5 GHz capable) client tables.
- Device dashboard: one device's signal, link rate, traffic, attachment history and lease; open it from a MAC on Clients.
- Topology Node Graph on Router & Mesh: router, mesh nodes and the devices on each.
- ISP report card dashboard and 30-day recording rules; ISP_PLAN_DOWN/UP compare speed tests with your plan.
- Bufferbloat grade (A+ to F) from Speedtest Tracker's loaded latency.
- Per-hop traceroute loss and latency (3 probes per hop).
- Router log events (logins, WAN, Wi-Fi, OOM) as counters, with failed-login and out-of-memory alerts.
- `scripts/backup.sh` / `scripts/restore.sh` for the data volumes (Prometheus, Grafana, Speedtest Tracker sqlite, collector state, NetAlertX).
- `scripts/setup.sh` setup wizard: writes .env, makes the router key, checks the login and fills in router/mesh IPs.
- Weekly digest to ntfy (`scripts/digest.py`, `digest` compose profile).
- `iperf3` profile and `scripts/lan-speed.sh` for LAN speed tests, graphed on the Clients dashboard.
- Publish-only MQTT bridge (WAN state, device presence, Home Assistant discovery), off unless `MQTT_URL` is set.
- Ethernet port link speed for every node (`asus_port_*`, from the router's diag file), a Router & Mesh panel and two alerts.
- Collector watchdog: when a poll loop or the event loop stops making progress, it writes a crash report (`crash-*.txt` in the `collector_state` volume, with every thread and task stack) and exits, so the container restarts. `WATCHDOG=false` turns it off.
- `/healthz` on the collector (the image healthcheck uses it), plus process, GC, event-loop-lag, task-count and per-loop heartbeat metrics.
- `kill -s USR1` / `USR2` print thread or asyncio task stacks to the collector log, for a live collector.
- Alerts: *Collector restarted* and *Collector memory high*.
- `mem_limit: 256m` and `pids_limit: 128` on the collector. `scripts/setup.sh` warns when Podman won't start the containers after a reboot (`podman-restart.service`, linger).
- README: "When the collector stops".
- `scripts/diagnose.sh`: one command that collects the collector's state, logs, crash reports, health, metrics, kernel OOM kills and reboot settings into `diagnostics/netmonx-diag-<date>.txt`.

### Changed
- `asus_wan_up`, `asus_wan_link_up` and `asus_wan_info` have a `wan` label ("0", and "1" with dual WAN). The WAN-down alert fires only when every WAN is down.
- The `dns` job finds the router's DNS from `ROUTER_HOST` instead of a hard-coded IP.
- Mesh node names: every series with a `node` label also gets `node_name`, e.g. "Office (192.168.50.147)", from each node's AiMesh location name (`cfg_alias`, read on the main router with `grep`). Dashboards, the Router `$node` picker, alert summaries and the digest show it. Existing series start over once under the new label set.
- Clients: the Online timeline shows 20 devices per page with a pager instead of squeezing them all in, and reads Online/Offline.
- Device dashboard opens on a named device (unnamed ones are listed as "unnamed <MAC>").
- Device ping and LAN speed panels say how to switch them on instead of "No data".
- `./dev.sh` also starts the optional services in `COMPOSE_PROFILES` (iperf3, digest; netalertx only on Linux).
- Speedtest Prometheus job moved to `config/prometheus/speedtest/bridge.yml`, loaded through `scrape_config_files`.

### Fixed
- NetAlertX didn't start under Podman ("unknown mount option uid=20211"); its /tmp now uses only `mode=1777`.
- Security updates in the collector image: asyncssh 2.23.1 (CVE-2026-54591), cryptography 50.0.0
  (CVE-2026-69247, CVE-2026-69249, bundled OpenSSL) and Debian packages (zlib). `OPENSSL_armcap=0`
  keeps the new OpenSSL from crashing on ARM VMs such as podman on Apple Silicon.
- Alert summaries never rendered: the rules used `$$labels`, which this Grafana doesn't unescape, so every summary failed with "bad character U+0024". They use `$labels` now.
- Collector could stay broken until restarted:
  - an SSH error of an unexpected type kept the broken connection in use;
  - a late failure on an old SSH connection closed the new one;
  - the slow Wi-Fi and settings-hash commands hit the 20 s timeout on busy nodes and failed the whole slow poll; they get 60 s now;
  - a mesh node that changed IP or left kept a poller failing forever (and `asus_up` 0), and a mesh poller that crashed was never restarted;
  - a stuck MQTT broker connection blocked the bridge, and an old MQTT reader could drop a newer connection.
- A failed fast-poll command now cancels the other commands of that poll instead of leaving them running.
- `./dev.sh`: Prometheus couldn't reach the collector's service discovery URLs, so the DNS, LAN ping and per-device ping jobs had no targets in local development.
- Presence: a wired device that AiMesh reports under a different node no longer counts as a roam.
- Rootless podman 4.x: speed test uploads capped by slirp4netns (90–650 Mbps on a 1 Gbps line). New `docker-compose.podman.yml` runs Speedtest Tracker on pasta (940 Mbps).

[Unreleased]: https://github.com/AndyG-0/netmonX/compare/v0.3.2...HEAD
[0.3.2]: https://github.com/AndyG-0/netmonX/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/AndyG-0/netmonX/compare/v0.2.0...v0.3.1
[0.2.0]: https://github.com/AndyG-0/netmonX/releases/tag/v0.2.0
