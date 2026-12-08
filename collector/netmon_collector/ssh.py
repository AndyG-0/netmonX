"""One long-lived SSH connection per router node."""

from __future__ import annotations

import asyncio
import logging
import time

import asyncssh

from .commands import Command
from .selfmetrics import SELF, SelfMetrics

log = logging.getLogger(__name__)


class RouterConnection:
    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        key_path: str,
        known_hosts: str | None,
        timeout: float = 20.0,
        max_parallel: int = 3,
        metrics: SelfMetrics | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.key_path = key_path
        self.known_hosts = known_hosts
        self.timeout = timeout
        self.metrics = metrics or SELF
        self._conn: asyncssh.SSHClientConnection | None = None
        self._connect_lock = asyncio.Lock()
        # Dropbear on the router handles a few channels fine; keep it gentle.
        self._sem = asyncio.Semaphore(max_parallel)

    async def _connection(self) -> asyncssh.SSHClientConnection:
        async with self._connect_lock:
            if self._conn is not None and self._conn.is_closed():
                # Closed under us (keepalive timeout, router reboot): never hand out a dead connection.
                log.info("connection to %s was closed; reconnecting", self.host)
                self._conn = None
            if self._conn is None:
                log.info("connecting to %s@%s:%s", self.username, self.host, self.port)
                self._conn = await asyncio.wait_for(
                    asyncssh.connect(
                        self.host,
                        port=self.port,
                        username=self.username,
                        client_keys=[self.key_path],
                        known_hosts=self.known_hosts,
                        connect_timeout=self.timeout,
                        login_timeout=self.timeout,
                        # A silent router is dropped after 3 unanswered keepalives (90 s).
                        keepalive_interval=30,
                        keepalive_count_max=3,
                        agent_path=None,
                    ),
                    self.timeout,
                )
                self.metrics.connects.labels(self.host).inc()
            return self._conn

    async def run(self, command: Command) -> str:
        if not isinstance(command, Command):
            raise TypeError("only commands from commands.py may be run")
        conn = None
        try:
            conn = await self._connection()
            async with self._sem:
                start = time.monotonic()
                result = await asyncio.wait_for(conn.run(command.text, check=False), command.timeout or self.timeout)
                self.metrics.command_seconds.labels(self.host, command.name).observe(time.monotonic() - start)
        except Exception:
            # Whatever went wrong, don't keep a connection that may be broken: the next command reconnects.
            self.metrics.command_errors.labels(self.host, command.name).inc()
            self.reset(conn)
            raise
        out = result.stdout if isinstance(result.stdout, str) else (result.stdout or b"").decode(errors="replace")
        return out

    def reset(self, conn: asyncssh.SSHClientConnection | None = None) -> None:
        """Close `conn` if it is still the current connection (default: the current one).

        A command that fails late on an old connection must not close the new one another command opened.
        """
        if conn is None:
            conn = self._conn
        if conn is not None and conn is self._conn:
            self._conn = None
            conn.close()
