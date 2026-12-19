"""Made-up data for preview copies of netmonX (claude-queue's `demo` profile; see .preview/ and CONTRIBUTING.md).

A preview has no router, no LAN and no raw sockets, and must not probe anything real. So:

- `model`: plausible latency, loss, traffic and speed-test curves, as pure functions of time;
- `fakes`: stand-ins for smokeping_prober, blackbox_exporter and Speedtest Tracker that answer from the model;
- `seed`: backfills a week of history into Prometheus for every series the running stack exports.

Not part of the installed collector (pyproject.toml packages only `netmon_collector`); the preview image runs it from
the source tree. Everything here refuses to run unless PREVIEW_PROFILE=demo.
"""

from __future__ import annotations

import os


class NotDemo(SystemExit):
    pass


def require_demo() -> None:
    """Stop unless this is a demo preview: fake data must never land in a real netmonX."""
    profile = os.environ.get("PREVIEW_PROFILE", "")
    if profile != "demo":
        raise NotDemo(
            f"refusing to run: PREVIEW_PROFILE is {profile!r}, not 'demo'. "
            "This writes made-up data and only belongs in a demo preview (there is no live preview profile)."
        )
