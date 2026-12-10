# Releasing netmonX

netmonX ships as four images on ghcr.io, always built and tagged together:

| Image | What it is |
|---|---|
| `netmonx-collector` | the router collector (our code); also runs the weekly digest |
| `netmonx-grafana` | Grafana + datasource, alert rules and dashboards |
| `netmonx-prometheus` | Prometheus + scrape config and recording rules |
| `netmonx-blackbox` | blackbox_exporter + probe modules |

An install needs only `docker-compose.yml` and `.env`. `NETMONX_VERSION` in `.env` picks the tag for all four.

## Channels

| `NETMONX_VERSION` | What you get | Changes when |
|---|---|---|
| `0.4.0` | one stable release, pinned (recommended) | you change it |
| `0.4` | newest `0.4.x` patch release | a patch release |
| `latest` or `stable` | newest stable release | a stable release that is the highest version |
| `0.5.0-rc.1` | a release candidate | never (each candidate has its own tag) |
| `edge` | `main`, rebuilt nightly with upstream updates | every merge to `main`, and every night |
| `edge-20261210`, `sha-1a2b3c4` | one particular edge build | never |

Stable tags are built once, from the release tag, and never rebuilt in place: what you tested is what you run.
Upstream fixes reach stable through a new patch release. `edge` is the opposite: it follows `main` and upstream
closely, and it is where updates get tested before they become stable.

## How updates flow

```
upstream release (Grafana, Prometheus, Python, packages, actions)
  -> Dependabot PR (daily for images, weekly for Python and actions)
  -> CI ("ci passed": lint, tests, each image built + smoke tested + scanned, end to end against a fake router)
  -> patch/minor: merges by itself (auto-merge); major: waits for a person
  -> main -> edge images (same night at the latest)
  -> release candidate (optional) -> stable release
```

- **`.github/dependabot.yml`**: the `FROM` lines of every image and the compose images are checked daily; Python
  and GitHub Actions weekly. Patch and minor updates are grouped apart from majors, so a major never holds back the rest.
- **`.github/workflows/dependabot-automerge.yml`**: turns on GitHub auto-merge for Dependabot patch and minor PRs.
  GitHub merges them only once the required **ci passed** check is green. Majors get a comment and stay open.
- **`.github/workflows/publish.yml`**: on every push to `main` and every night it runs CI and then pushes all four
  images as `edge`, `edge-<date>` and `sha-<short>`. The nightly run pulls base images again without the build
  cache, so OS package fixes land even when no file changed. It also picks up auto-merged PRs: a merge made with
  the workflow token doesn't start a push run of its own.
- **`.github/workflows/stable-scan.yml`**: every Monday it scans the `latest` images with Trivy. If there are
  fixable HIGH/CRITICAL vulnerabilities it opens (or updates) the issue *Stable images have fixable
  vulnerabilities*: that's the cue for a patch release. It closes the issue when a release fixes them.

## Cutting a release

Versions follow [semver](https://semver.org). The version lives in `collector/pyproject.toml`; tags are `vX.Y.Z`.
Write notes under `## [Unreleased]` in `CHANGELOG.md` as you go (PR by PR).

On an up-to-date, clean `main` with CI green:

```sh
./dev.sh release minor --pre rc   # 0.3.2 -> 0.4.0-rc.1: candidate images, a GitHub prerelease
#   test it: NETMONX_VERSION=0.4.0-rc.1 in .env on a test machine (or your own), docker compose pull && up -d
./dev.sh release pre              # 0.4.0-rc.1 -> 0.4.0-rc.2, after fixes
./dev.sh release --finalize       # 0.4.0-rc.2 -> 0.4.0: stable, latest
./dev.sh release patch            # 0.4.0 -> 0.4.1: a fix release (no candidate needed)
./dev.sh release patch --dry-run  # show what would change, change nothing
```

`scripts/release.sh` checks the branch and tree, runs `./dev.sh check`, bumps the version (and `NETMONX_VERSION`
in `.env.example` for stable releases), moves the Unreleased notes under the new version, commits, checks that the
commit really has the new version, tags and pushes. The tag starts `publish.yml`, which refuses a tag that doesn't
match `pyproject.toml`, builds and tags the images, and creates the GitHub Release with the CHANGELOG section,
`docker-compose.yml`, `env.example` and a bundle with the docs.

When to use a release candidate: upstream majors (a new Grafana or Prometheus major), dashboard or alert changes,
anything that touches the compose file. A patch release with only dependency updates that have been on edge for a
few days can go straight to stable.

### A fix for an older line

Releases are cut from `main`. If `main` has moved on to 0.5 and 0.4 needs a fix, branch from the tag
(`git switch -c release-0.4 v0.4.1`), fix, and tag `v0.4.2` there by hand. `publish.yml` gives it `0.4.2` and
`0.4`, but not `latest` or `stable`: those only move for the highest stable version.

### A broken release

Never move or delete a pushed tag: someone may have pulled it. Release the next patch version with the fix, and
say in its notes what was wrong with the previous one.

## Repository settings this relies on

- **Settings → General → Pull Requests → Allow auto-merge**: on.
- **Ruleset for `main`**: pull request required (squash), and **Require status checks to pass** with
  `ci passed`. Without the required check, auto-merge would merge Dependabot PRs before CI finishes.
- **Packages**: each `netmonx-*` package on ghcr.io is **public** (a new package starts private; change it under
  the package's settings after its first push) and linked to this repository.
