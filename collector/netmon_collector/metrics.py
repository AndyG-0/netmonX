"""Metric definitions and the in-memory store that Prometheus reads from.

Each poll replaces one "group" of samples (for example node X's fast
snapshot). If a poll fails, that group is dropped, so Prometheus never sees
stale values that look current.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from importlib import metadata

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily
from prometheus_client.registry import Collector

# name -> (type, help). Counter names leave off `_total`; the client adds it.
METRICS: dict[str, tuple[str, str]] = {
    "asus_up": ("gauge", "1 if the last SSH poll of this node worked."),
    "asus_last_poll_timestamp_seconds": ("gauge", "Unix time of the last successful poll, per loop."),
    "asus_poll_errors": ("counter", "Failed polls, per loop."),
    "asus_router_info": ("gauge", "Router model and firmware (value is always 1)."),
    "asus_router_uptime_seconds": ("gauge", "Router uptime."),
    "asus_router_load1": ("gauge", "1-minute load average."),
    "asus_router_load5": ("gauge", "5-minute load average."),
    "asus_router_load15": ("gauge", "15-minute load average."),
    "asus_router_cpu_seconds": ("counter", "CPU time spent in each mode, all cores."),
    "asus_router_memory_total_bytes": ("gauge", "Total RAM."),
    "asus_router_memory_available_bytes": ("gauge", "RAM available to programs."),
    "asus_router_conntrack_entries": ("gauge", "Tracked connections (NAT table size)."),
    "asus_router_conntrack_max": ("gauge", "Connection table limit."),
    "asus_router_temperature_celsius": ("gauge", "Temperature sensors (CPU zones and Wi-Fi radios)."),
    "asus_net_receive_bytes": ("counter", "Bytes received per interface."),
    "asus_net_transmit_bytes": ("counter", "Bytes sent per interface."),
    "asus_net_receive_packets": ("counter", "Packets received per interface."),
    "asus_net_transmit_packets": ("counter", "Packets sent per interface."),
    "asus_net_receive_errors": ("counter", "Receive errors per interface."),
    "asus_net_transmit_errors": ("counter", "Transmit errors per interface."),
    "asus_net_receive_drops": ("counter", "Dropped incoming packets per interface."),
    "asus_net_transmit_drops": ("counter", "Dropped outgoing packets per interface."),
    "asus_wan_up": ("gauge", "1 if the router reports the WAN as connected (wan0_state_t == 2)."),
    "asus_wan_link_up": ("gauge", "1 if the WAN port has a cable link."),
    "asus_wan_info": ("gauge", "WAN addressing (value is always 1)."),
    "asus_wan_receive_bytes": ("counter", "Bytes received on the WAN interface."),
    "asus_wan_transmit_bytes": ("counter", "Bytes sent on the WAN interface."),
    "asus_dualwan_info": ("gauge", "Dual WAN is on: which WAN types and the mode (value is always 1)."),
    "asus_ipv6_info": ("gauge", "IPv6 service type, prefix and router address (value is always 1)."),
    "asus_ipv6_enabled": ("gauge", "1 if IPv6 is turned on in the router."),
    "asus_firmware_update_available": ("gauge", "1 if the router's own update check found newer firmware."),
    "asus_config_hash_info": ("gauge", "Hash of the router's settings (nvram minus volatile keys); value is 1."),
    "asus_config_keys": ("gauge", "nvram keys in the config hash."),
    "asus_config_changes": ("counter", "Times the router's settings changed since the collector started."),
    "asus_config_last_change_timestamp_seconds": ("gauge", "Unix time the collector saw the settings change."),
    "asus_exposure_enabled": ("gauge", "1 if a setting that opens the router or LAN to the outside is on."),
    "asus_port_forwards": ("gauge", "Port forwarding rules configured (vts_rulelist)."),
    "asus_port_forward_info": ("gauge", "One series per port forwarding rule (value is always 1)."),
    "asus_upnp_mappings": ("gauge", "Ports opened by devices through UPnP."),
    "asus_upnp_mapping_info": ("gauge", "One series per UPnP port mapping (value is always 1)."),
    "asus_vpn_clients": ("gauge", "Connected VPN clients per server (WireGuard: handshake in the last 3 minutes)."),
    "asus_vpn_client_connected_since_timestamp_seconds": ("gauge", "Unix time an OpenVPN client connected."),
    "asus_vpn_client_receive_bytes": ("counter", "Bytes received from a VPN client (resets on reconnect)."),
    "asus_vpn_client_transmit_bytes": ("counter", "Bytes sent to a VPN client (resets on reconnect)."),
    "asus_wireguard_peer_last_handshake_timestamp_seconds": ("gauge", "Unix time of a WireGuard peer handshake."),
    "asus_wan_ip_changes": ("counter", "Times the WAN IP changed since the collector started."),
    "asus_ping_rtt_min_ms": ("gauge", "Lowest round trip in the last ping burst from the router."),
    "asus_ping_rtt_avg_ms": ("gauge", "Average round trip in the last ping burst from the router."),
    "asus_ping_rtt_max_ms": ("gauge", "Highest round trip in the last ping burst from the router."),
    "asus_ping_jitter_ms": ("gauge", "Average change between consecutive round trips."),
    "asus_ping_loss_ratio": ("gauge", "Share of pings lost in the last burst (0-1)."),
    "asus_ping_packets_sent": ("counter", "Pings sent from the router."),
    "asus_ping_packets_received": ("counter", "Ping replies received by the router."),
    "asus_port_up": ("gauge", "1 if the Ethernet port has a link (port: W0 = WAN/uplink, L1.. = LAN)."),
    "asus_port_link_speed_mbps": ("gauge", "Speed the Ethernet port linked at, Mbit/s (0 when down)."),
    "asus_port_max_speed_mbps": ("gauge", "Fastest speed the Ethernet port supports, Mbit/s."),
    "asus_port_devices": ("gauge", "Device MACs the node's LAN bridge has seen on the Ethernet port lately."),
    "asus_port_neighbor_info": (
        "gauge",
        "What is plugged into the Ethernet port: a mesh node, one device, or a count (value is always 1).",
    ),
    "asus_syslog_events": ("counter", "Router log lines matching a known event (WAN down, logins, Wi-Fi, OOM...)."),
    "asus_syslog_lines": ("counter", "Router log lines read since the collector started."),
    "asus_syslog_gaps": ("counter", "Polls where the log had moved on too far to know which lines were new."),
    "asus_traceroute_hop_rtt_ms": ("gauge", "Average round trip to each hop of the latest traceroute (3 probes)."),
    "asus_traceroute_hop_loss_ratio": ("gauge", "Share of the latest traceroute's probes to the hop with no answer."),
    "asus_traceroute_hop_probes_sent": ("counter", "Traceroute probes sent to each hop (by hop number)."),
    "asus_traceroute_hop_probes_received": ("counter", "Traceroute probes each hop answered."),
    "asus_isp_hop_info": ("gauge", "Address used as the ISP's first hop (value is always 1)."),
    "asus_dhcp_leases": ("gauge", "Active DHCP leases."),
    "asus_dhcp_pool_size": ("gauge", "Addresses in the DHCP pool (dhcp_start to dhcp_end)."),
    "asus_dhcp_lease_info": ("gauge", "One series per DHCP lease (value is always 1)."),
    "asus_arp_entries": ("gauge", "Devices with a complete ARP entry, per interface."),
    "asus_mesh_node_info": ("gauge", "AiMesh nodes known to the main router (value is always 1)."),
    "asus_wifi_clients": ("gauge", "Associated Wi-Fi clients per interface (radio or virtual SSID)."),
    "asus_clients": ("gauge", "Devices by mesh node, connection, band and SSID (AiMesh client list)."),
    "asus_client_info": ("gauge", "One series per device in the AiMesh client list (value is always 1)."),
    "asus_client_online": ("gauge", "1 if the device is in the latest AiMesh client list, 0 if it was seen recently."),
    "asus_client_last_seen_timestamp_seconds": ("gauge", "Unix time the device was last in the client list."),
    "asus_client_first_seen_timestamp_seconds": ("gauge", "Unix time the collector first saw the device."),
    "asus_client_new": ("gauge", "1 for an hour after a device shows up for the first time."),
    "asus_client_roams": ("counter", "Times the device moved to another mesh node or band while online."),
    "asus_client_5ghz_capable": ("gauge", "1 if the device has been seen on 5 or 6 GHz (within the retention)."),
    "asus_client_last_roam_timestamp_seconds": ("gauge", "Unix time of the device's latest roam, labelled from/to."),
    "asus_device_offline_alert_hours": ("gauge", "Offline alert threshold from devices.yml, per device."),
    "asus_client_rssi_dbm": ("gauge", "Device signal strength as seen by its mesh node (AiMesh client list)."),
    "asus_wifi_client_rssi_dbm": ("gauge", "Client signal strength."),
    "asus_wifi_client_snr_db": ("gauge", "Client signal minus its radio's noise floor."),
    "asus_wifi_radio_info": ("gauge", "Radio band, chanspec and whether the channel is DFS (value is always 1)."),
    "asus_wifi_channel": ("gauge", "Primary channel of the radio."),
    "asus_wifi_channel_width_mhz": ("gauge", "Channel width of the radio."),
    "asus_wifi_channel_changes": ("counter", "Channel or width changes seen since the collector started."),
    "asus_wifi_noise_dbm": ("gauge", "Noise floor of the radio."),
    "asus_wifi_channel_neighbors": (
        "gauge",
        "Other networks that overlap each channel, from the router's last channel scan (acsd).",
    ),
    "asus_wifi_current_channel_neighbors": ("gauge", "Other networks that overlap the radio's current channel."),
    "asus_wifi_channel_suggested": (
        "gauge",
        "Channel with the fewest overlapping networks in the last scan (label channel); value is that count.",
    ),
    "asus_wifi_channel_obss_percent": ("gauge", "Airtime used by other networks on each channel (acsd's samples)."),
    "asus_wifi_channel_free_percent": ("gauge", "Airtime free to send on each channel (txop, acsd's samples)."),
    "asus_wifi_airtime_percent": ("gauge", "Share of airtime per state from `wl chanim_stats` (tx, obss, idle, ...)."),
    "asus_wifi_client_tx_rate_mbps": ("gauge", "Link rate of the last frame sent to the client."),
    "asus_wifi_client_rx_rate_mbps": ("gauge", "Link rate of the last frame received from the client."),
    "asus_wifi_client_connected_seconds": ("gauge", "How long the client has been associated."),
    "asus_wifi_client_transmit_bytes": ("counter", "Bytes sent to the client."),
    "asus_wifi_client_tx_packets": ("counter", "Unicast frames sent to the client since it associated."),
    "asus_wifi_client_tx_retries": ("counter", "Frames to the client that needed a retry."),
    "asus_wifi_client_tx_failures": ("counter", "Frames to the client dropped after all retries."),
    "asus_wifi_client_score": ("gauge", "Wi-Fi experience 0-100 from signal, link rate and retries."),
    "asus_wifi_client_receive_bytes": ("counter", "Bytes received from the client."),
}


@dataclass(frozen=True)
class Sample:
    name: str
    value: float
    labels: tuple[tuple[str, str], ...] = ()


def sample(name: str, value: float | int | None, **labels: str) -> Sample | None:
    if name not in METRICS:
        raise KeyError(f"undefined metric {name}")
    if value is None:
        return None
    return Sample(name, float(value), tuple(sorted((k, str(v)) for k, v in labels.items())))


class Store:
    def __init__(self) -> None:
        self._groups: dict[tuple[str, str], list[Sample]] = {}
        self._lock = threading.Lock()
        # node label -> "Office (192.168.50.3)": added as node_name to every series with a node label.
        self.node_names: dict[str, str] = {}

    def set(self, node: str, group: str, samples: list[Sample | None]) -> None:
        clean = [s for s in samples if s is not None]
        with self._lock:
            self._groups[(node, group)] = clean

    def drop(self, node: str, group: str) -> None:
        with self._lock:
            self._groups.pop((node, group), None)

    def groups_of(self, node: str) -> list[str]:
        with self._lock:
            return [g for n, g in self._groups if n == node]

    def snapshot(self) -> list[Sample]:
        with self._lock:
            return [s for group in self._groups.values() for s in group]


class StoreCollector(Collector):
    def __init__(self, store: Store) -> None:
        self.store = store

    def collect(self):
        by_name: dict[str, list[Sample]] = {}
        names = self.store.node_names
        for s in self.store.snapshot():
            labels = dict(s.labels)
            if "node" in labels and "node_name" not in labels:  # the IP until the first client poll names it
                name = names.get(labels["node"], labels["node"])
                s = Sample(s.name, s.value, tuple(sorted({**labels, "node_name": name}.items())))
            by_name.setdefault(s.name, []).append(s)
        for name, samples in sorted(by_name.items()):
            kind, help_text = METRICS[name]
            label_names = sorted({k for s in samples for k, _ in s.labels})
            family_cls = CounterMetricFamily if kind == "counter" else GaugeMetricFamily
            family = family_cls(name, help_text, labels=label_names)
            seen: set[tuple[str, ...]] = set()
            for s in samples:
                labels = dict(s.labels)
                values = tuple(labels.get(k, "") for k in label_names)
                if values in seen:
                    continue
                seen.add(values)
                family.add_metric(list(values), s.value)
            yield family


def collector_version() -> str:
    """COLLECTOR_VERSION (set by the image build), else the installed package version."""
    if version := os.environ.get("COLLECTOR_VERSION", "").strip():
        return version
    try:
        return metadata.version("netmon-collector")
    except metadata.PackageNotFoundError:
        return "unknown"


class BuildInfoCollector(Collector):
    """netmonx_collector_build_info{version="..."} 1, to see which release is running."""

    def __init__(self, version: str | None = None) -> None:
        self.version = version or collector_version()

    def collect(self):
        family = GaugeMetricFamily(
            "netmonx_collector_build_info", "netmonX collector version, always 1", labels=["version"]
        )
        family.add_metric([self.version], 1)
        yield family


class IspPlanCollector(Collector):
    """netmonx_isp_plan_bits{direction} from ISP_PLAN_DOWN/ISP_PLAN_UP (Mbit/s), for the ISP report card."""

    def __init__(self, down_mbps: float = 0, up_mbps: float = 0) -> None:
        self.plan = {"download": down_mbps, "upload": up_mbps}

    def collect(self):
        family = GaugeMetricFamily(
            "netmonx_isp_plan_bits", "Speed you pay your ISP for, in bit/s (ISP_PLAN_DOWN/UP)", labels=["direction"]
        )
        for direction, mbps in self.plan.items():
            if mbps > 0:
                family.add_metric([direction], mbps * 1e6)
        yield family
