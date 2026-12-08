"""Liveness: heartbeats from every loop, a /healthz verdict, and a watchdog that restarts a stuck collector.

A failing router is not a hang: poll loops beat after every round, whether the poll worked or not. Only code
that stops moving (a blocked event loop, a poll that never returns, a dead HTTP thread) goes stale.

Docker and Podman don't restart a container for an unhealthy healthcheck, so the watchdog exits the process
instead (exit code 70) and the compose restart policy brings it back. Before it exits it writes a crash
report (reason, every thread's stack, every asyncio task's stack) to STATE_DIR, which outlives the container.
"""

from __future__ import annotations

import asyncio
import faulthandler
import io
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable

from .selfmetrics import SelfMetrics

log = logging.getLogger(__name__)

EXIT_CODE = 70  # EX_SOFTWARE
REPORT_PREFIX = "crash-"
REPORTS_KEPT = 5
EVENT_LOOP = "event_loop"
EVENT_LOOP_LIMIT = 60.0


class Heartbeats:
    """Last beat per key (monotonic time) and how long each key may stay quiet. Thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}
        self._limits: dict[str, float] = {}

    def watch(self, key: str, limit: float) -> None:
        """Start watching `key`; it counts as having just beaten."""
        with self._lock:
            self._limits[key] = limit
            self._last[key] = self.clock()

    def unwatch(self, key: str) -> None:
        with self._lock:
            self._limits.pop(key, None)
            self._last.pop(key, None)

    def beat(self, key: str) -> None:
        with self._lock:
            if key in self._limits:
                self._last[key] = self.clock()

    def stale(self, now: float | None = None) -> list[str]:
        """One line per key that has been quiet longer than its limit."""
        now = self.clock() if now is None else now
        with self._lock:
            return [
                f"{key}: no progress for {now - self._last[key]:.0f}s (limit {limit:.0f}s)"
                for key, limit in sorted(self._limits.items())
                if now - self._last[key] > limit
            ]


async def tick(beats: Heartbeats, metrics: SelfMetrics, interval: float = 1.0) -> None:
    """Beat for the event loop itself, and export how late its timers fire and how many tasks are alive."""
    loop = asyncio.get_running_loop()
    beats.watch(EVENT_LOOP, EVENT_LOOP_LIMIT)
    while True:
        start = loop.time()
        await asyncio.sleep(interval)
        metrics.event_loop_lag.set(max(0.0, loop.time() - start - interval))
        metrics.asyncio_tasks.set(len(asyncio.all_tasks()))
        beats.beat(EVENT_LOOP)


def format_tasks(loop: asyncio.AbstractEventLoop | None = None) -> str:
    """Stacks of every asyncio task. Call it on the loop's own thread."""
    out = io.StringIO()
    tasks = asyncio.all_tasks(loop)
    out.write(f"{len(tasks)} asyncio tasks\n")
    for task in sorted(tasks, key=lambda t: t.get_name()):
        out.write(f"\n--- {task!r}\n")
        task.print_stack(file=out)
    return out.getvalue()


def tasks_from_thread(loop: asyncio.AbstractEventLoop, timeout: float = 5.0) -> str:
    """format_tasks() run on `loop` from another thread; a note instead if the loop doesn't answer."""
    done = threading.Event()
    result: list[str] = []

    def grab() -> None:
        try:
            result.append(format_tasks(loop))
        except Exception as exc:  # a report with less in it beats no report
            result.append(f"could not list tasks: {exc!r}\n")
        done.set()

    try:
        loop.call_soon_threadsafe(grab)
    except RuntimeError as exc:  # loop closed
        return f"event loop unavailable: {exc}\n"
    if not done.wait(timeout):
        return f"event loop did not answer within {timeout:.0f}s (it is blocked; see the thread stacks)\n"
    return result[0]


def write_report(report_dir: str, reasons: Iterable[str], tasks_text: str, now: float | None = None) -> str | None:
    """Write crash-<time>.txt (reasons, thread stacks, task stacks) and keep only the newest few."""
    now = time.time() if now is None else now
    try:
        os.makedirs(report_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
        path = os.path.join(report_dir, f"{REPORT_PREFIX}{stamp}.txt")
        with open(path, "w") as f:
            f.write(f"netmonX collector watchdog report, {stamp}\n\nReasons:\n")
            f.writelines(f"  {r}\n" for r in reasons)
            f.write("\nThread stacks:\n")
            f.flush()
            faulthandler.dump_traceback(file=f, all_threads=True)
            f.write("\nasyncio tasks:\n")
            f.write(tasks_text)
        prune_reports(report_dir)
        return path
    except OSError as exc:
        log.error("could not write crash report to %s: %s", report_dir, exc)
        return None


def _reports(report_dir: str) -> list[str]:
    try:
        names = os.listdir(report_dir)
    except OSError:
        return []
    return sorted(os.path.join(report_dir, n) for n in names if n.startswith(REPORT_PREFIX) and n.endswith(".txt"))


def prune_reports(report_dir: str, keep: int = REPORTS_KEPT) -> None:
    for path in _reports(report_dir)[:-keep] if keep else _reports(report_dir):
        try:
            os.remove(path)
        except OSError:
            pass


def recent_reports(report_dir: str | None, max_age: float = 86400, now: float | None = None) -> list[str]:
    """Crash reports written in the last `max_age` seconds, oldest first."""
    if not report_dir:
        return []
    now = time.time() if now is None else now
    out = []
    for path in _reports(report_dir):
        try:
            if now - os.path.getmtime(path) <= max_age:
                out.append(path)
        except OSError:
            pass
    return out


class Watchdog:
    """Background thread: when a heartbeat goes stale or a watched thread dies, report and exit."""

    def __init__(
        self,
        beats: Heartbeats,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        threads: Iterable[threading.Thread] = (),
        report_dir: str | None = None,
        interval: float = 10.0,
        exit: Callable[[int], object] = os._exit,  # noqa: A002 - injected by tests
    ) -> None:
        self.beats = beats
        self.loop = loop
        self.threads = list(threads)
        self.report_dir = report_dir
        self.interval = interval
        self._exit = exit

    def check(self) -> list[str]:
        reasons = self.beats.stale()
        reasons += [f"thread {t.name} died" for t in self.threads if not t.is_alive()]
        return reasons

    def trip(self, reasons: list[str]) -> None:
        log.critical("watchdog: collector is stuck, exiting so it restarts: %s", "; ".join(reasons))
        tasks_text = tasks_from_thread(self.loop) if self.loop else ""
        if self.report_dir:
            path = write_report(self.report_dir, reasons, tasks_text)
            if path:
                log.critical("watchdog: crash report written to %s", path)
        # The same evidence in the container log, for when the state volume isn't at hand.
        sys.stderr.write("\nThread stacks:\n")
        sys.stderr.flush()
        faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
        sys.stderr.write("\n" + tasks_text)
        for handler in logging.getLogger().handlers:
            handler.flush()
        sys.stderr.flush()
        self._exit(EXIT_CODE)

    def run(self) -> None:
        while True:
            time.sleep(self.interval)
            reasons = self.check()
            if reasons:
                self.trip(reasons)
                return

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.run, name="watchdog", daemon=True)
        t.start()
        return t
