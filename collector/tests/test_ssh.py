"""RouterConnection: a broken connection is always replaced, and only the broken one is closed."""

import asyncio

import pytest

from netmon_collector import ssh
from netmon_collector.commands import Command, fast_snapshot
from netmon_collector.selfmetrics import SelfMetrics


class Result:
    stdout = "ok"


class Conn:
    def __init__(self, error: BaseException | None = None, delay: float = 0) -> None:
        self.error = error
        self.delay = delay
        self.closed = False

    async def run(self, text, check):
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return Result()

    def close(self):
        self.closed = True

    def is_closed(self):
        return self.closed


def make(timeout: float = 20.0) -> ssh.RouterConnection:
    return ssh.RouterConnection("10.0.0.1", 22, "admin", "/key", None, timeout=timeout, metrics=SelfMetrics())


def test_any_error_resets_the_connection():
    rc = make()
    conn = rc._conn = Conn(error=ValueError("asyncssh internals broke"))
    with pytest.raises(ValueError):
        asyncio.run(rc.run(fast_snapshot()))
    assert rc._conn is None and conn.closed


def test_late_failure_does_not_close_a_newer_connection():
    rc = make()
    old, new = Conn(), Conn()
    rc._conn = new
    rc.reset(old)  # a command on `old` failed after another command had already reconnected
    assert rc._conn is new and not new.closed


def test_closed_connection_is_replaced(monkeypatch):
    rc = make()
    rc._conn = Conn()
    rc._conn.closed = True  # e.g. keepalive gave up while idle
    fresh = Conn()

    async def connect(*args, **kwargs):
        assert kwargs["keepalive_count_max"] == 3 and kwargs["login_timeout"] == 20.0
        return fresh

    monkeypatch.setattr(ssh.asyncssh, "connect", connect)
    assert asyncio.run(rc.run(fast_snapshot())) == "ok"
    assert rc._conn is fresh


def test_known_hosts_reaches_asyncssh(monkeypatch):
    rc = ssh.RouterConnection("10.0.0.1", 22, "admin", "/key", "/run/secrets/known_hosts", metrics=SelfMetrics())
    seen = {}

    async def connect(*args, **kwargs):
        seen.update(kwargs)
        return Conn()

    monkeypatch.setattr(ssh.asyncssh, "connect", connect)
    asyncio.run(rc.run(fast_snapshot()))
    assert seen["known_hosts"] == "/run/secrets/known_hosts"


def test_command_timeout_overrides_the_default():
    rc = make(timeout=0.05)
    rc._conn = Conn(delay=0.2)
    assert asyncio.run(rc.run(Command("slow", "true", timeout=1.0))) == "ok"
    rc._conn = Conn(delay=0.2)
    with pytest.raises(TimeoutError):
        asyncio.run(rc.run(Command("fast", "true")))
    assert rc._conn is None
