"""Entry point: start the /metrics server and a poller per router node."""

from __future__ import annotations

import asyncio
import faulthandler
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable

from prometheus_client import GCCollector, PlatformCollector, ProcessCollector
from prometheus_client.registry import CollectorRegistry

from . import mqtt, sd, watchdog
from .config import Config
from .metrics import BuildInfoCollector, IspPlanCollector, Store, StoreCollector, collector_version
from .poller import NodePoller, SharedState
from .presence import ClientTracker, DevicesFile, OuiTable
from .selfmetrics import SELF
from .ssh import RouterConnection

log = logging.getLogger("netmon_collector")


def _poller(
    cfg: Config,
    host: str,
    store: Store,
    shared: SharedState,
    primary: bool,
    heartbeats: watchdog.Heartbeats | None = None,
) -> NodePoller:
    conn = RouterConnection(host, cfg.router_port, cfg.router_user, cfg.key_path, cfg.known_hosts)
    return NodePoller(
        host,
        conn,
        store,
        shared,
        is_primary=primary,
        ping_targets=cfg.ping_targets,
        ping6_targets=cfg.ping6_targets,
        ping_count=cfg.ping_count,
        isp_hop_setting=cfg.isp_hop,
        fast_interval=cfg.fast_interval,
        slow_interval=cfg.slow_interval,
        heartbeats=heartbeats,
    )


class MeshSupervisor:
    """One poller per mesh node: starts new ones, stops those for nodes that left, restarts any that died.

    With MESH_NODES=auto the list is the main router's last successful report, so a failed poll of the main
    router never removes nodes.
    """

    def __init__(
        self,
        primary_host: str,
        hosts: Callable[[], list[str]],
        make_poller: Callable[[str], NodePoller],
    ) -> None:
        self.primary_host = primary_host
        self.hosts = hosts
        self.make_poller = make_poller
        self.pollers: dict[str, tuple[NodePoller, asyncio.Task]] = {}

    def _start(self, host: str) -> None:
        poller = self.make_poller(host)
        self.pollers[host] = (poller, asyncio.create_task(poller.run(), name=f"poller {host}"))

    def _stop(self, host: str) -> NodePoller:
        poller, task = self.pollers.pop(host)
        task.cancel()
        poller.conn.reset()
        poller.forget()
        return poller

    def step(self) -> None:
        wanted = [h for h in dict.fromkeys(self.hosts()) if h != self.primary_host]
        for host in [h for h in self.pollers if h not in wanted]:
            log.info("mesh node %s is gone; stopping its poller", host)
            self._stop(host)
        for host, (_, task) in list(self.pollers.items()):
            if task.done():
                exc = None if task.cancelled() else task.exception()
                log.error("poller for mesh node %s stopped; restarting it", host, exc_info=exc)
                self._stop(host)
                self._start(host)
        for host in wanted:
            if host not in self.pollers:
                log.info("starting poller for mesh node %s", host)
                self._start(host)

    async def run(self, interval: float) -> None:
        while True:
            self.step()
            await asyncio.sleep(interval)


def _log_loop_exception(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """Errors asyncio would otherwise print without a timestamp (e.g. "Task exception was never retrieved")."""
    log.error("asyncio: %s", context.get("message", "unhandled error"), exc_info=context.get("exception"))


def _log_thread_exception(args: threading.ExceptHookArgs) -> None:
    log.critical(
        "thread %s crashed",
        args.thread.name if args.thread else "?",
        exc_info=args.exc_value,  # logging takes the type and traceback from the exception
    )


async def run() -> None:
    cfg = Config.from_env()
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(_log_loop_exception)
    for path in watchdog.recent_reports(cfg.state_dir):
        log.warning("the watchdog restarted the collector in the last 24 h; crash report: %s", path)
    store = Store()
    registry = CollectorRegistry(auto_describe=True)
    registry.register(StoreCollector(store))
    registry.register(BuildInfoCollector())
    registry.register(IspPlanCollector(cfg.isp_plan_down, cfg.isp_plan_up))
    # process_resident_memory_bytes, process_start_time_seconds (restarts), open fds, GC and Python version.
    ProcessCollector(registry=registry)
    PlatformCollector(registry=registry)
    GCCollector(registry=registry)
    SELF.register(registry)
    beats = watchdog.Heartbeats()
    shared = SharedState(
        tracker=ClientTracker(cfg.state_dir, cfg.client_retention_days),
        devices=DevicesFile(cfg.devices_file),
        oui=OuiTable(cfg.oui_file),
    )
    routes = {
        "/sd/nodes": lambda: sd.sd_nodes(shared, cfg.router_host),
        "/sd/dns": lambda: sd.sd_dns(cfg.router_host),
        "/sd/clients": lambda: sd.sd_clients(shared, cfg.lan_client_ping, cfg.lan_client_ping_max),
    }
    http = sd.serve(sd.make_app(registry, routes, health=beats.stale), cfg.listen_addr, cfg.listen_port)
    log.info("collector %s serving metrics on %s:%s/metrics", collector_version(), cfg.listen_addr, cfg.listen_port)
    if cfg.watchdog:
        watchdog.Watchdog(beats, loop=loop, threads=[http], report_dir=cfg.state_dir).start()
    else:
        log.info("watchdog off (WATCHDOG=false): a stuck collector will not restart by itself")
    tasks = [
        _poller(cfg, cfg.router_host, store, shared, primary=True, heartbeats=beats).run(),
        watchdog.tick(beats, SELF),
    ]
    if cfg.mesh_ssh and cfg.mesh_nodes:
        auto = "auto" in cfg.mesh_nodes
        mesh = MeshSupervisor(
            cfg.router_host,
            (lambda: [n.ip for n in shared.mesh_nodes]) if auto else (lambda: cfg.mesh_nodes),
            lambda host: _poller(cfg, host, store, shared, primary=False, heartbeats=beats),
        )
        tasks.append(mesh.run(min(cfg.slow_interval, 60)))
    client = None
    try:
        settings = mqtt.MqttSettings.from_url(cfg.mqtt_url, cfg.mqtt_topic, cfg.mqtt_discovery, cfg.mqtt_devices)
    except ValueError as exc:
        log.error("MQTT bridge off: %s", exc)
        settings = None
    if cfg.mqtt_url and settings:
        client = mqtt.MqttClient(settings)
        bridge = mqtt.Bridge(client, lambda: mqtt.snapshot_from(shared, settings.devices))
        tasks.append(bridge.run(min(cfg.fast_interval, 30)))
        log.info("MQTT bridge to %s:%s, topic %s/", settings.host, settings.port, settings.prefix)
    # Stop promptly on Ctrl-C, `docker stop` or a dev reload.
    main_task = asyncio.current_task()
    assert main_task is not None  # run() is a coroutine, so there's always a current task
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, main_task.cancel)
    # `podman kill -s USR2 <container>`: log every asyncio task's stack (SIGUSR1 dumps thread stacks).
    loop.add_signal_handler(signal.SIGUSR2, lambda: log.warning("asyncio tasks:\n%s", watchdog.format_tasks()))
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        log.info("stopping")
        if client:
            await client.close()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("asyncssh").setLevel(logging.WARNING)
    # Tracebacks for crashes in native code (segfault, abort), and every thread's stack on SIGUSR1.
    faulthandler.enable()
    faulthandler.register(signal.SIGUSR1, all_threads=True)
    threading.excepthook = _log_thread_exception
    try:
        asyncio.run(run())
    except SystemExit:
        raise
    except BaseException:
        # Exit non-zero so the restart policy brings the collector back.
        log.critical("collector crashed", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
