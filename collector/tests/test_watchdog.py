"""Heartbeats, the watchdog's verdict and crash reports, and the event loop ticker."""

import asyncio
import os
import threading
import time

from netmon_collector import watchdog
from netmon_collector.selfmetrics import SelfMetrics


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_heartbeats_go_stale_only_past_their_limit():
    clock = Clock()
    beats = watchdog.Heartbeats(clock)
    beats.watch("r/fast", 100)
    beats.watch("r/slow", 500)
    beats.beat("unknown")  # ignored: not watched
    clock.t += 99
    assert beats.stale() == []
    clock.t += 2
    assert beats.stale() == ["r/fast: no progress for 101s (limit 100s)"]
    beats.beat("r/fast")
    assert beats.stale() == []
    clock.t += 600
    beats.unwatch("r/slow")
    assert beats.stale() == ["r/fast: no progress for 600s (limit 100s)"]


def test_watchdog_reports_dead_threads_and_exits(tmp_path):
    beats = watchdog.Heartbeats()
    dead = threading.Thread(target=lambda: None, name="http")
    dead.start()
    dead.join()
    codes = []
    dog = watchdog.Watchdog(beats, threads=[dead], report_dir=str(tmp_path), exit=codes.append)
    reasons = dog.check()
    assert reasons == ["thread http died"]
    dog.trip(reasons)
    assert codes == [watchdog.EXIT_CODE]
    [report] = os.listdir(tmp_path)
    text = (tmp_path / report).read_text()
    assert report.startswith("crash-") and "thread http died" in text and "Thread stacks:" in text


def test_reports_are_pruned_and_recent_ones_found(tmp_path):
    for i in range(8):
        (tmp_path / f"crash-2026010{i}T000000Z.txt").write_text("x")
    (tmp_path / "clients.json").write_text("{}")
    watchdog.prune_reports(str(tmp_path))
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["clients.json"] + [f"crash-2026010{i}T000000Z.txt" for i in range(3, 8)]
    old = tmp_path / "crash-20260103T000000Z.txt"
    os.utime(old, (time.time() - 3 * 86400,) * 2)
    recent = watchdog.recent_reports(str(tmp_path))
    assert str(old) not in recent and len(recent) == 4
    assert watchdog.recent_reports(None) == []


def test_task_stacks_from_another_thread():
    loop = asyncio.new_event_loop()
    started = threading.Event()

    async def idle():
        await asyncio.sleep(30)

    def serve():
        asyncio.set_event_loop(loop)
        loop.create_task(idle(), name="poller 10.0.0.2")
        loop.call_soon(started.set)
        loop.run_forever()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    started.wait(2)
    text = watchdog.tasks_from_thread(loop, timeout=2)
    assert "poller 10.0.0.2" in text and "idle" in text
    # A blocked loop can't answer; the report says so instead of hanging.
    loop.call_soon_threadsafe(time.sleep, 0.5)
    time.sleep(0.05)
    assert "did not answer" in watchdog.tasks_from_thread(loop, timeout=0.1)
    loop.call_soon_threadsafe(loop.stop)
    t.join(2)
    for task in asyncio.all_tasks(loop):
        task.cancel()
    loop.close()


def test_tick_beats_and_exports_loop_health():
    beats = watchdog.Heartbeats()
    m = SelfMetrics()

    async def main():
        task = asyncio.create_task(watchdog.tick(beats, m, interval=0.01))
        await asyncio.sleep(0.05)
        task.cancel()

    asyncio.run(main())
    assert beats.stale() == []
    assert "event_loop" in beats._limits
    assert m.asyncio_tasks._value.get() >= 2
