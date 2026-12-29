# CLAUDE.md

How to work in netmonX. The [README](README.md) covers what it does, setup for users and the preview contract;
[RELEASING.md](RELEASING.md) covers images, channels and releases; [ARCHITECTURE.md](ARCHITECTURE.md) the components,
where state lives and the boundaries. This file is the short version for contributors.

## Install, run, test

Needs `uv` (Python 3.12) and, for the stack, Docker or podman.

```sh
./dev.sh check     # what CI's "check" job runs: ruff (collector/ and .preview/; scripts/ lint only),
                   # mypy, pytest, dashboards up to date, shellcheck, promtool,
                   # actionlint (each skipped if not installed), compose config
./dev.sh fake      # containers + collector on this machine against the fake router (no hardware)
./dev.sh           # same, against the real router from .env (secrets/router_key)
```

`./dev.sh` creates `collector/.venv` and installs `.[dev]` itself. By hand:

```sh
uv venv --python 3.12 collector/.venv
cd collector && VIRTUAL_ENV=.venv uv pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q
```

CI (`.github/workflows/ci.yml`) also builds each image and runs `scripts/smoke-test.sh`, Trivy, an end-to-end run
(`scripts/dev-up.sh`, all images from the checkout against the fake router) and gitleaks. `ci passed` is the
required check.

## Layout

- `collector/netmon_collector/`: the collector (asyncssh, prometheus-client).
  - `commands.py`: every shell command allowed on a router. Only this module builds `Command` objects.
  - `parsers.py`: pure functions from router output to data. `poller.py`: poll loops, turns parsed data into samples.
  - `metrics.py`: the `METRICS` table (name -> type, help) and the sample store. `config.py`: env vars.
  - `sd.py` (Prometheus HTTP SD), `presence.py`, `mqtt.py`, `digest.py`, `watchdog.py`, `selfmetrics.py`.
  - `preview/`: fakes, made-up history model and seed for PR previews (refuse to run unless `PREVIEW_PROFILE=demo`).
- `collector/tests/`: pytest, `test_<module>.py` named after the module under test; router output samples in
  `tests/fixtures/`.
- `config/`: Prometheus (scrape config, recording rules + promtool tests in `config/prometheus/tests/`), blackbox,
  Grafana provisioning and alert rules (`config/grafana/provisioning/alerting/rules.yml`). Built into the images.
- `dashboards/`: **generated** by `scripts/build_dashboards.py`. Never edit the JSON by hand.
- `images/`: Dockerfiles for netmonx-grafana, -prometheus, -blackbox (build context: repo root).
  `collector/Dockerfile` builds netmonx-collector (context: `collector/`).
- `scripts/`: setup, backup/restore, diagnose, release, dashboards generator, smoke and e2e helpers.
- `dev/`: fake router (`dev/fake-router`) and compose overrides for `dev.sh` / `scripts/dev-up.sh`.
- `.preview/`: per-PR preview contract (`preview.toml`, `compose.yaml`, e2e smoke suite).

## Conventions

- Ruff: line length 120, rules `E F W I B UP` (`collector/pyproject.toml`). Format with `ruff format`.
  Modules use `from __future__ import annotations`.
- **Read-only on the router.** New router commands go in `commands.py`, with every interpolated value passed through
  a validator (`safe_iface`, `safe_host`, ...). `test_commands_are_read_only` (`tests/test_parsers.py`) must keep
  passing; never add anything that writes nvram, files or settings.
- Parsers return `None` or empty results on bad input instead of raising (`except ValueError` around conversions).
  A failed poll is caught in `NodePoller`, logged as a warning, and its sample group is dropped so Prometheus never
  sees stale values; `asus_up` goes to 0.
- New router metric: add it to `METRICS` in `metrics.py` (names start with `asus_`) and produce it in a `*_samples`
  function in `poller.py`. The collector's own metrics are `netmonx_collector_*` (`selfmetrics.py`); recording
  rules are `netmonx:*` / `netmonx_recommendation`.
- Tests: parser tests read fixtures with `fixture("name.txt")`; poller tests use a `FakeConn` returning canned
  output. No test touches the network or a real router.
- New setting: read it in `config.py` and document it in `.env.example` (placeholder or default only).
- User-visible changes get a line under **Unreleased** in `CHANGELOG.md`.

## Gotchas

- After editing `scripts/build_dashboards.py`, run `python3 scripts/build_dashboards.py`; `./dev.sh check` fails if
  `dashboards/` differs. The committed JSON keeps `@@NETALERTX_URL@@` / `@@SPEEDTEST_APP_URL@@` placeholders that
  the Grafana image fills in at startup.
- Changing services, env vars or health checks in `docker-compose.yml` means changing `.preview/compose.yaml` too.
- A new alert or recording rule: update the tables in the README and add promtool tests for recording rules.
- `.env`, `secrets/*`, `recon/`, `config/collector/devices.yml` and `manuf` are git-ignored and may hold LAN data
  or keys. Don't commit them or paste their contents.
- `./dev.sh` reads `.env` line by line (not `source`) and creates it from `.env.example` if missing; it generates
  `SPEEDTEST_APP_KEY` when empty.
- `scripts/dev-up.sh` uses the compose project `netmonx`: don't run it where the real stack runs.
- The full pytest run takes about 12 s.
