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
| `v0.4.0` | one stable release, pinned (recommended) | you change it |
| `stable` or `latest` | newest stable release | a promotion to stable |
| `test` | the current release candidate | a promotion to test |
| `v0.5.0-rc.1` | one release candidate | never (each candidate has its own tag) |
| `edge` | `main`, rebuilt nightly with upstream updates | every merge to `main`, and every night |
| `edge-20261210`, `sha-1a2b3c4d5e6f` | one particular edge build | never |

Already-published releases up to `0.3.2` were tagged without the leading `v` and keep those tags.

Releases are never built: a promotion retags images that already ran on edge. A release candidate is the
`sha-` build of the commit tagged `edge`, and the stable release is that same candidate, so what you tested is what
you run. A `sha-` tag is written once: the nightly rebuild of an unchanged `main` refreshes `edge` but leaves it
alone. Base images are pinned by digest, so an upstream base image update arrives as a Dependabot commit with its
own `sha-` build. Upstream fixes reach stable through a new promotion. `edge` is the opposite: it follows `main` and upstream
closely, and it is where updates get tested before they become stable.

The git tags `edge`, `test` and `stable` mark the commit each channel runs; `vX.Y.Z` and `vX.Y.Z-rc.N` tags mark
releases.

## How updates flow

```
upstream release (Grafana, Prometheus, Python, packages, actions)
  -> Dependabot PR (daily for images, weekly for Python and actions)
  -> CI ("ci passed": lint, tests, each image built + smoke tested + scanned, end to end against a fake router)
  -> patch/minor: merges by itself (auto-merge); major: waits for a person
  -> main -> edge images and the `edge` git tag (same night at the latest)
  -> promote to test (release candidate) -> promote to stable
```

- **`.github/dependabot.yml`**: the `FROM` lines of every image and the compose images are checked daily; Python
  and GitHub Actions weekly. Patch and minor updates are grouped apart from majors, so a major never holds back the rest.
- **`.github/workflows/dependabot-automerge.yml`**: turns on GitHub auto-merge for Dependabot patch and minor PRs.
  GitHub merges them only once the required **ci passed** check is green. Majors get a comment and stay open.
- **`.github/workflows/publish.yml`**: on every push to `main` and every night it runs CI, pushes all four
  images (and the two test doubles the server's edge copy runs, see `.preview/preview.toml` `[edge]`) as `edge`,
  `edge-<date>` and `sha-<12 hex>`, and then moves the git tag `edge` to the commit. The nightly run pulls base
  images again without the build cache, so OS package fixes land even when no file changed. It also picks up
  auto-merged PRs: a merge made with the workflow token doesn't start a push run of its own.
- **`.github/workflows/promote.yml`**: run by hand; promotes edge to test or test to stable (below).
- **`.github/workflows/stable-scan.yml`**: every Monday it scans the `latest` images with Trivy. If there are
  fixable HIGH/CRITICAL vulnerabilities it opens (or updates) the issue *Stable images have fixable
  vulnerabilities*: that's the cue for a patch release. It closes the issue when a release fixes them.

## Cutting a release

Versions follow [semver](https://semver.org); tags are `vX.Y.Z` (stable) and `vX.Y.Z-rc.N` (test). Label each PR
(`breaking`, `feature`/`enhancement`, `bug`, `dependencies`): the labels pick the next version and group the
release notes (`.github/release.yml`).

Promote from the Actions tab (**Promote** → **Run workflow**), or from a terminal:

```sh
gh workflow run promote.yml -f channel=test     # edge -> test: release candidate v0.4.0-rc.1, a GitHub prerelease
#   test it: NETMONX_VERSION=test (or v0.4.0-rc.1) in .env on a test machine, docker compose pull && up -d
gh workflow run promote.yml -f channel=test     # again after fixes reached edge: v0.4.0-rc.2
gh workflow run promote.yml -f channel=stable   # test -> stable: v0.4.0, stable, latest
gh workflow run promote.yml -f channel=test -f version=1.0.0   # pick the version yourself
```

`scripts/release.sh` (the same as `./dev.sh release test|stable`; add `--dry-run` to see what it would do) takes
the commit the `edge` tag points to (for stable: the `test` tag), works out the version from the last `vX.Y.Z` tag
and the labels of the PRs merged since (`breaking` major, `feature` minor, anything else patch; stable keeps the
candidate's version), retags every image's `sha-<commit>` build as `<channel>` and the git tag (`vX.Y.Z` or
`vX.Y.Z-rc.N`; stable also `latest`), creates the GitHub release with generated notes, `docker-compose.yml`, `env.example` and a bundle with
the docs (from that commit), and moves the channel's git tag last.

Every stable release goes through test first. A candidate with only dependency updates that have been on edge for a
few days can be promoted to stable right away; upstream majors, dashboard or alert changes and anything that
touches the compose file deserve some time on test.

`CHANGELOG.md` is still kept by hand under `## [Unreleased]`; the GitHub release notes are generated from the PRs.

### A broken release

Never move or delete a version tag: someone may have pulled it. Merge the fix, promote it to test and then stable,
and say in the release notes what was wrong with the previous one.

## Repository settings this relies on

- **Settings → General → Pull Requests → Allow auto-merge**: on.
- **Ruleset for `main`**: pull request required (squash), and **Require status checks to pass** with
  `ci passed`. Without the required check, auto-merge would merge Dependabot PRs before CI finishes.
- **Packages**: each `netmonx-*` package on ghcr.io is **public** (a new package starts private; change it under
  the package's settings after its first push) and linked to this repository. That includes the test doubles
  `netmonx-fake-router` and `netmonx-preview-demo`, which the server's edge copy pulls.
- **Tags `edge`, `test`, `stable`**: moved by the workflows with `git push --force`, so no tag ruleset may block
  force-pushing them.
