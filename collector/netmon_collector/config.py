"""Settings read from environment variables (see .env.example)."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

from .commands import safe_host

log = logging.getLogger(__name__)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    raw = _env(name)
    return default if not raw else raw.lower() in ("1", "true", "yes", "on")


def _mbps(name: str) -> float:
    """A speed in Mbit/s; empty or unreadable means 0 (not set)."""
    try:
        return max(0.0, float(_env(name, "0") or 0))
    except ValueError:
        log.warning("%s should be a number of Mbit/s; ignoring %r", name, _env(name))
        return 0.0


def _list(name: str, default: str = "") -> list[str]:
    return [p.strip() for p in _env(name, default).split(",") if p.strip()]


DEFAULT_KNOWN_HOSTS = "/run/secrets/known_hosts"  # secrets/known_hosts on the host, written by scripts/setup.sh


def _known_hosts() -> str | None:
    """Path of the known_hosts file that verifies the router's host key, or None (no checking).

    Unset ROUTER_KNOWN_HOSTS means DEFAULT_KNOWN_HOSTS; empty turns checking off. A path that isn't a regular file
    (missing, or the empty directory Docker makes for a missing bind-mount source) also turns it off, with a
    warning, so installs without the file keep working.
    """
    path = _env("ROUTER_KNOWN_HOSTS", DEFAULT_KNOWN_HOSTS)
    if path and not os.path.isfile(path):
        log.warning("ROUTER_KNOWN_HOSTS %s is not a file; host key checking is off", path)
        path = ""
    if not path:
        log.warning(
            "router host key is not verified; run scripts/setup.sh to write secrets/known_hosts (see the README)"
        )
        return None
    return path


@dataclass
class Config:
    router_host: str
    router_port: int
    router_user: str
    key_path: str
    known_hosts: str | None
    ping_targets: list[str]
    ping_count: int
    isp_hop: str  # "auto", "none" or an address
    mesh_nodes: list[str]  # ["auto"], [] or addresses
    mesh_ssh: bool
    fast_interval: float
    slow_interval: float
    listen_port: int
    listen_addr: str = "0.0.0.0"
    state_dir: str | None = None  # saves device history here so it survives restarts
    devices_file: str | None = None  # devices.yml: names, owners, types, offline alerts
    oui_file: str | None = None  # Wireshark `manuf` file for MAC vendor names
    client_retention_days: float = 30
    ping6_targets: list[str] = field(default_factory=list)  # used only if the router has IPv6 on
    lan_client_ping: bool = False  # list online clients at /sd/clients for blackbox pings
    lan_client_ping_max: int = 50
    isp_plan_down: float = 0  # Mbit/s you pay for; 0 = not set
    isp_plan_up: float = 0
    mqtt_url: str = ""  # empty: no MQTT bridge
    mqtt_topic: str = "netmonx"
    mqtt_discovery: bool = True  # Home Assistant discovery configs
    mqtt_devices: str = "named"  # "named" (devices.yml) or "all"
    watchdog: bool = True  # exit (so the container restarts) when the event loop or a poll loop stops moving

    @classmethod
    def from_env(cls) -> Config:
        host = _env("ROUTER_HOST")
        if not host:
            raise SystemExit("ROUTER_HOST is required")
        known_hosts = _known_hosts()
        isp_hop = _env("ISP_HOP", "auto")
        if isp_hop not in ("auto", "none"):
            safe_host(isp_hop)
        mesh = _list("MESH_NODES", "auto")
        if mesh in (["none"], ["off"]):
            mesh = []
        for m in mesh:
            if m != "auto":
                safe_host(m)
        targets = _list("ROUTER_PING_TARGETS", "1.1.1.1,8.8.8.8")
        for t in targets:
            safe_host(t)
        targets6 = _list("ROUTER_PING6_TARGETS", "2606:4700:4700::1111,2001:4860:4860::8888")
        if targets6 in (["none"], ["off"]):
            targets6 = []
        for t in targets6:
            if ":" not in safe_host(t):
                raise ValueError(f"ROUTER_PING6_TARGETS must be IPv6 addresses: {t!r}")
        return cls(
            router_host=safe_host(host),
            router_port=int(_env("ROUTER_PORT", "22")),
            router_user=_env("ROUTER_USER", "admin"),
            key_path=_env("ROUTER_KEY_PATH", "/run/secrets/router_key"),
            known_hosts=known_hosts,
            ping_targets=targets,
            ping6_targets=targets6,
            ping_count=int(_env("PING_COUNT", "5")),
            isp_hop=isp_hop,
            mesh_nodes=mesh,
            mesh_ssh=_bool("MESH_SSH", True),
            fast_interval=float(_env("FAST_INTERVAL", "15")),
            slow_interval=float(_env("SLOW_INTERVAL", "300")),
            listen_port=int(_env("LISTEN_PORT", "9877")),
            listen_addr=_env("LISTEN_ADDR", "0.0.0.0"),
            state_dir=_env("STATE_DIR") or None,
            devices_file=_env("DEVICES_FILE") or None,
            oui_file=_env("OUI_FILE") or None,
            client_retention_days=float(_env("CLIENT_RETENTION_DAYS", "30")),
            lan_client_ping=_bool("LAN_CLIENT_PING", False),
            lan_client_ping_max=int(_env("LAN_CLIENT_PING_MAX", "50")),
            isp_plan_down=_mbps("ISP_PLAN_DOWN"),
            isp_plan_up=_mbps("ISP_PLAN_UP"),
            mqtt_url=_env("MQTT_URL"),
            mqtt_topic=_env("MQTT_TOPIC", "netmonx"),
            mqtt_discovery=_bool("MQTT_DISCOVERY", True),
            mqtt_devices=_env("MQTT_DEVICES", "named"),
            watchdog=_bool("WATCHDOG", True),
        )
