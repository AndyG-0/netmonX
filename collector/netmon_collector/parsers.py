"""Pure functions that turn router command output into plain data.

Kept free of I/O so they can be tested against captured router output.
Router builds differ, so every parser tolerates missing or odd lines.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass, field

_MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")


def split_sections(text: str) -> list[tuple[str, str]]:
    """Split output that uses `@@name` header lines into (header, body) pairs."""
    sections: list[tuple[str, str]] = []
    header: str | None = None
    body: list[str] = []
    for line in text.splitlines():
        if line.startswith("@@"):
            if header is not None:
                sections.append((header, "\n".join(body)))
            header, body = line[2:].strip(), []
        elif header is not None:
            body.append(line)
    if header is not None:
        sections.append((header, "\n".join(body)))
    return sections


def section_map(text: str) -> dict[str, str]:
    return dict(split_sections(text))


# --- /proc ----------------------------------------------------------------

NET_DEV_FIELDS = (
    "rx_bytes",
    "rx_packets",
    "rx_errs",
    "rx_drop",
    "rx_fifo",
    "rx_frame",
    "rx_compressed",
    "rx_multicast",
    "tx_bytes",
    "tx_packets",
    "tx_errs",
    "tx_drop",
    "tx_fifo",
    "tx_colls",
    "tx_carrier",
    "tx_compressed",
)


def parse_net_dev(text: str) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    for line in text.splitlines():
        if ":" not in line or "|" in line:
            continue
        name, _, rest = line.partition(":")
        values = rest.split()
        if len(values) < len(NET_DEV_FIELDS):
            continue
        try:
            nums = [int(v) for v in values[: len(NET_DEV_FIELDS)]]
        except ValueError:
            continue
        result[name.strip()] = dict(zip(NET_DEV_FIELDS, nums, strict=False))
    return result


def parse_loadavg(text: str) -> tuple[float, float, float] | None:
    parts = text.split()
    try:
        return float(parts[0]), float(parts[1]), float(parts[2])
    except (IndexError, ValueError):
        return None


def parse_meminfo(text: str) -> dict[str, int]:
    """Return memory values in bytes, keyed by the /proc/meminfo name."""
    result: dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^(\w+):\s+(\d+)(?:\s+kB)?", line)
        if m:
            result[m.group(1)] = int(m.group(2)) * 1024
    return result


def mem_available(mem: dict[str, int]) -> int | None:
    if "MemAvailable" in mem:
        return mem["MemAvailable"]
    if "MemFree" in mem:
        return mem["MemFree"] + mem.get("Buffers", 0) + mem.get("Cached", 0)
    return None


def parse_uptime(text: str) -> float | None:
    try:
        return float(text.split()[0])
    except (IndexError, ValueError):
        return None


CPU_MODES = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")


def parse_cpu_stat(text: str, user_hz: int = 100) -> dict[str, float]:
    """Total CPU seconds by mode from the first line of /proc/stat."""
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == "cpu":
            values = parts[1 : 1 + len(CPU_MODES)]
            return {mode: int(v) / user_hz for mode, v in zip(CPU_MODES, values, strict=False) if v.isdigit()}
    return {}


def parse_ints(text: str) -> list[int]:
    return [int(t) for t in text.split() if t.lstrip("-").isdigit()]


# --- ping / traceroute ----------------------------------------------------


@dataclass
class PingResult:
    sent: int
    received: int
    rtts_ms: list[float] = field(default_factory=list)

    @property
    def loss_ratio(self) -> float:
        return 1.0 if self.sent == 0 else max(0, self.sent - self.received) / self.sent

    @property
    def min_ms(self) -> float | None:
        return min(self.rtts_ms) if self.rtts_ms else None

    @property
    def max_ms(self) -> float | None:
        return max(self.rtts_ms) if self.rtts_ms else None

    @property
    def avg_ms(self) -> float | None:
        return sum(self.rtts_ms) / len(self.rtts_ms) if self.rtts_ms else None

    @property
    def jitter_ms(self) -> float | None:
        """Mean difference between consecutive replies (RFC 3550 style, unsmoothed)."""
        if len(self.rtts_ms) < 2:
            return None
        diffs = [abs(b - a) for a, b in zip(self.rtts_ms, self.rtts_ms[1:], strict=False)]
        return sum(diffs) / len(diffs)


def parse_ping(text: str, expected: int) -> PingResult:
    """Parse BusyBox or iputils ping output.

    If the summary line is missing (for example "Network unreachable"), every
    expected packet counts as lost.
    """
    rtts = [float(m) for m in re.findall(r"time[=<]([\d.]+)\s*ms", text)]
    m = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received", text)
    if m:
        return PingResult(int(m.group(1)), int(m.group(2)), rtts)
    return PingResult(expected, len(rtts), rtts)


@dataclass
class Hop:
    ttl: int
    ip: str | None
    rtt_ms: float | None  # average of the probes that came back
    sent: int = 1
    rtts: list[float] = field(default_factory=list)

    @property
    def loss_ratio(self) -> float:
        return 1 - len(self.rtts) / self.sent if self.sent else 0.0


def parse_traceroute(text: str) -> list[Hop]:
    """Busybox `traceroute -q N`: per hop, an address then a time or `*` for each probe.

    A probe answered by a different router prints that address before its time; the
    hop keeps the first address.
    """
    hops: list[Hop] = []
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        ttl, rest = int(m.group(1)), m.group(2)
        ip_m = _IPV4_RE.search(rest)
        rtts = [float(x) for x in re.findall(r"([\d.]+)\s*ms", rest)]
        sent = len(rtts) + rest.count("*")
        hops.append(
            Hop(ttl, ip_m.group(1) if ip_m else None, sum(rtts) / len(rtts) if rtts else None, max(sent, 1), rtts)
        )
    return hops


_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def is_isp_side(ip: str) -> bool:
    """True for public or carrier-grade NAT addresses (both belong to the ISP)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr in _CGNAT:
        return True
    return addr.is_global


def pick_isp_hop(wan_gateway: str | None, hops: list[Hop]) -> str | None:
    """The first address on the ISP's side of the router.

    Usually that's the WAN gateway. If the gateway is private (a modem doing
    its own NAT in front of the router), use the first ISP-side traceroute hop.
    """
    if wan_gateway and is_isp_side(wan_gateway):
        return wan_gateway
    for hop in hops:
        if hop.ip and is_isp_side(hop.ip):
            return hop.ip
    return wan_gateway or None


# --- nvram / tables -------------------------------------------------------


def parse_kv(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            result[key.strip()] = value.strip()
    return result


@dataclass
class MeshNode:
    model: str
    ip: str
    mac: str


def parse_cfg_device_list(value: str) -> list[MeshNode]:
    """Parse nvram `cfg_device_list`, e.g. `<XT8>192.168.50.1>AA:BB:..>1<XT8>...`."""
    nodes: list[MeshNode] = []
    for entry in value.split("<"):
        fields = entry.split(">")
        if len(fields) < 3:
            continue
        model, ip, mac = fields[0].strip(), fields[1].strip(), fields[2].strip().upper()
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        nodes.append(MeshNode(model, ip, mac))
    return nodes


def parse_wl_ifnames(nvram: dict[str, str]) -> dict[str, str]:
    """Map each Wi-Fi interface to its radio unit (wl0, wl1, ...)."""
    result: dict[str, str] = {}
    for unit in range(4):
        iface = nvram.get(f"wl{unit}_ifname", "").strip()
        if iface:
            result[iface] = f"wl{unit}"
    for iface in nvram.get("wl_ifnames", "").split():
        result.setdefault(iface, "wl?")
    return result


@dataclass
class Lease:
    mac: str
    ip: str
    hostname: str
    expires: int


def parse_leases(text: str) -> list[Lease]:
    leases: list[Lease] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4 or not _MAC_RE.match(parts[1]):
            continue
        host = "" if parts[3] == "*" else parts[3]
        try:
            expires = int(parts[0])
        except ValueError:
            expires = 0
        leases.append(Lease(parts[1].upper(), parts[2], host, expires))
    return leases


@dataclass
class ArpEntry:
    ip: str
    mac: str
    device: str


def firmware_version(info: str) -> str:
    """webs_state_info "3004_388_24911-g2055148" -> "3.0.0.4.388_24911-g2055148" (like firmver.buildno_extendno)."""
    info = info.strip()
    m = re.match(r"^(\d)(\d)(\d)(\d)_(.+)$", info)
    return f"{m[1]}.{m[2]}.{m[3]}.{m[4]}.{m[5]}" if m else info


def parse_dualwan(value: str) -> list[str]:
    """wans_dualwan "wan usb" -> ["wan", "usb"]; "wan none" -> ["wan"]."""
    return [w for w in value.split() if w and w != "none"]


def dhcp_pool_size(start: str, end: str) -> int | None:
    """Addresses from dhcp_start to dhcp_end inclusive; None if either is missing or they're reversed."""
    try:
        a, b = int(ipaddress.IPv4Address(start.strip())), int(ipaddress.IPv4Address(end.strip()))
    except ValueError:
        return None
    return b - a + 1 if b >= a else None


def parse_proc_arp(text: str) -> list[ArpEntry]:
    """Complete entries from /proc/net/arp (flag 0x2 set)."""
    entries: list[ArpEntry] = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 6:
            continue
        try:
            complete = int(parts[2], 16) & 0x2
        except ValueError:
            continue
        if complete and parts[3] != "00:00:00:00:00:00":
            entries.append(ArpEntry(parts[0], parts[3].upper(), parts[5]))
    return entries


def parse_thermal(text: str) -> dict[str, float]:
    """`/sys/class/thermal/thermal_zoneN/temp <millideg>` lines -> {zoneN: celsius}."""
    result: dict[str, float] = {}
    for line in text.splitlines():
        m = re.search(r"(thermal_zone\d+)/temp\s+(-?\d+)", line)
        if m:
            raw = int(m.group(2))
            result[m.group(1)] = raw / 1000 if abs(raw) > 200 else float(raw)
    return result


# --- Wi-Fi (Broadcom `wl`) ------------------------------------------------


@dataclass
class WifiClient:
    iface: str
    mac: str
    rssi_dbm: int | None = None
    tx_rate_mbps: float | None = None
    rx_rate_mbps: float | None = None
    connected_seconds: int | None = None
    tx_bytes: int | None = None
    rx_bytes: int | None = None
    tx_pkts: int | None = None  # unicast frames sent (first tries), since association
    tx_retries: int | None = None
    tx_failed: int | None = None  # gave up after all retries


def parse_phy_tempsense(text: str) -> float | None:
    m = re.match(r"^\s*(-?\d+)", text)
    return float(m.group(1)) if m else None


def _int_after(pattern: str, text: str) -> int | None:
    m = re.search(pattern, text)
    return int(m.group(1)) if m else None


def parse_sta(iface: str, mac: str, body: str) -> WifiClient:
    client = WifiClient(iface=iface, mac=mac.upper())
    lines = body.splitlines()
    # `wl rssi` prints a bare number on its own line, before sta_info output.
    if lines and re.fullmatch(r"\s*-\d+\s*", lines[0]):
        client.rssi_dbm = int(lines[0])
    if client.rssi_dbm is None or client.rssi_dbm == 0:
        client.rssi_dbm = _int_after(r"smoothed rssi:\s*(-\d+)", body)
    if client.rssi_dbm is None:
        m = re.search(r"per antenna average rssi of rx data frames:\s*([-\d\s]+)", body)
        if m:
            vals = [int(v) for v in m.group(1).split() if v.startswith("-")]
            client.rssi_dbm = max(vals) if vals else None
    tx = _int_after(r"rate of last tx pkt:\s*(\d+)\s*kbps", body)
    rx = _int_after(r"rate of last rx pkt:\s*(\d+)\s*kbps", body)
    client.tx_rate_mbps = tx / 1000 if tx is not None else None
    client.rx_rate_mbps = rx / 1000 if rx is not None else None
    client.connected_seconds = _int_after(r"in network\s+(\d+)\s+seconds", body)
    client.tx_bytes = _int_after(r"tx total bytes:\s*(\d+)", body)
    client.rx_bytes = _int_after(r"rx data bytes:\s*(\d+)", body)
    client.tx_pkts = _int_after(r"tx total pkts sent:\s*(\d+)", body)
    client.tx_retries = _int_after(r"tx pkts retries:\s*(\d+)", body)
    client.tx_failed = _int_after(r"tx pkts retry exhausted:\s*(\d+)", body)
    if client.tx_failed is None:
        client.tx_failed = _int_after(r"tx failures:\s*(\d+)", body)
    return client


def parse_ssid(text: str) -> str:
    """`wl ssid` prints `Current SSID: "name"`."""
    m = re.search(r'SSID:\s*"(.*)"', text)
    return m.group(1) if m else ""


@dataclass(frozen=True)
class Chanspec:
    raw: str  # as printed, e.g. "44/80"
    channel: int
    width_mhz: int
    band: str  # "2.4 GHz", "5 GHz" or "6 GHz"

    @property
    def dfs(self) -> bool:
        """5 GHz channels 52-144 need radar detection and can be forced to move."""
        return self.band == "5 GHz" and 52 <= self.channel <= 144


_CHANSPEC_RE = re.compile(r"^(6g)?(\d+)(?:(/\d+)|([lu]))?\s*(?:\((0x[0-9a-fA-F]+)\))?")


def parse_chanspec(text: str) -> Chanspec | None:
    """`wl chanspec`: "3 (0x1003)", "36l", "44/80 (0xe22a)", "6g37/160 (0x...)"."""
    m = _CHANSPEC_RE.match(text.strip())
    if not m:
        return None
    six, chan, slash, lu, hexs = m.groups()
    channel = int(chan)
    width = int(slash[1:]) if slash else 40 if lu else 20
    if six:
        band = "6 GHz"
    elif hexs and int(hexs, 16) & 0xC000 == 0x8000:  # Broadcom 11ax chanspec band bits
        band = "6 GHz"
    else:
        band = "2.4 GHz" if channel <= 14 else "5 GHz"
    return Chanspec(m.group(0).split("(")[0].strip(), channel, width, band)


def parse_noise(text: str) -> int | None:
    m = re.search(r"-\d+", text)
    return int(m.group(0)) if m else None


CHANIM_STATS = ("tx", "inbss", "obss", "nocat", "nopkt", "doze", "txop", "goodtx", "badtx", "idle")


def parse_chanim_stats(text: str) -> dict[str, float]:
    """`wl chanim_stats`: a header row starting with "chanspec", then one row of percentages."""
    lines = [line.split() for line in text.splitlines() if line.strip()]
    for i, cols in enumerate(lines[:-1]):
        if cols and cols[0] == "chanspec":
            row = lines[i + 1]
            if len(row) != len(cols):
                return {}
            out = {}
            for k, v in zip(cols, row, strict=False):
                if k in CHANIM_STATS:
                    try:
                        out[k] = float(v)
                    except ValueError:
                        pass
            return out
    return {}


@dataclass
class Radio:
    chanspec: Chanspec | None = None
    noise_dbm: int | None = None
    chanim: dict[str, float] = field(default_factory=dict)


@dataclass
class WifiSnapshot:
    clients: list[WifiClient] = field(default_factory=list)
    temps: dict[str, float] = field(default_factory=dict)  # radio iface -> celsius
    ssids: dict[str, str] = field(default_factory=dict)  # iface -> SSID ("" if none)
    radios: dict[str, Radio] = field(default_factory=dict)  # radio iface -> channel, noise, airtime


def parse_wifi_snapshot(text: str) -> WifiSnapshot:
    snap = WifiSnapshot()
    for header, body in split_sections(text):
        parts = header.split()
        if parts[0] == "wl_temp" and len(parts) == 2:
            t = parse_phy_tempsense(body)
            if t is not None:
                snap.temps[parts[1]] = t
        elif parts[0] in ("chanspec", "noise", "chanim") and len(parts) == 2:
            radio = snap.radios.setdefault(parts[1], Radio())
            if parts[0] == "chanspec":
                radio.chanspec = parse_chanspec(body)
            elif parts[0] == "noise":
                radio.noise_dbm = parse_noise(body)
            else:
                radio.chanim = parse_chanim_stats(body)
        elif parts[0] == "ssid" and len(parts) == 2:
            snap.ssids[parts[1]] = parse_ssid(body)
        elif parts[0] == "sta" and len(parts) == 3 and _MAC_RE.match(parts[2]):
            snap.clients.append(parse_sta(parts[1], parts[2], body))
    return snap


def parse_wl_vifs(nvram: dict[str, str]) -> dict[str, str]:
    """Map virtual Wi-Fi interfaces (guest networks, and the main SSIDs on mesh nodes) to their radio unit."""
    result: dict[str, str] = {}
    for unit in range(4):
        for vif in nvram.get(f"wl{unit}_vifs", "").split():
            result[vif] = f"wl{unit}"
    return result


# --- AiMesh client list (/tmp/clientlist.json on the main router) ---------------

# Band keys in clientlist.json, mapped to a label and the radio unit that carries it.
# A suffix like "_1" means guest network 1 on that band (interface wlN.1).
_BANDS = {"2G": ("2.4 GHz", 0), "5G": ("5 GHz", 1), "5G1": ("5 GHz-2", 2), "6G": ("6 GHz", 2), "6G1": ("6 GHz-2", 3)}


@dataclass
class MeshClient:
    node_mac: str  # the AiMesh node the client is attached to
    mac: str
    ip: str
    wired: bool
    band: str = ""  # "2.4 GHz", "5 GHz", ... ("" for wired)
    ssid_key: str = ""  # nvram SSID key for the network, e.g. "wl0" or "wl0.1"
    rssi_dbm: int | None = None


def band_info(key: str) -> tuple[str, str] | None:
    """`5G_1` -> ("5 GHz", "wl1.1"). None for unknown keys."""
    base, _, idx = key.partition("_")
    if base not in _BANDS or (idx and not idx.isdigit()):
        return None
    label, unit = _BANDS[base]
    return label, f"wl{unit}.{idx}" if idx else f"wl{unit}"


def parse_clientlist(text: str) -> list[MeshClient]:
    """Every entry in clientlist.json, as the router reports it (may contain duplicates)."""
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        return []
    out: list[MeshClient] = []
    if not isinstance(data, dict):
        return out
    for node_mac, bands in data.items():
        if not isinstance(bands, dict) or not _MAC_RE.match(node_mac):
            continue
        for key, clients in bands.items():
            if not isinstance(clients, dict):
                continue
            wired = key == "wired_mac"
            info = None if wired else band_info(key)
            if not wired and info is None:
                continue
            for mac, attrs in clients.items():
                if not _MAC_RE.match(mac):
                    continue
                attrs = attrs if isinstance(attrs, dict) else {}
                rssi = None
                try:
                    rssi = int(attrs.get("rssi", "")) or None
                except (TypeError, ValueError):
                    pass
                out.append(
                    MeshClient(
                        node_mac=node_mac.upper(),
                        mac=mac.upper(),
                        ip=str(attrs.get("ip", "") or ""),
                        wired=wired,
                        band=info[0] if info else "",
                        ssid_key=info[1] if info else "",
                        rssi_dbm=rssi,
                    )
                )
    return out


def dedupe_clients(clients: list[MeshClient], primary_mac: str, skip_macs: set[str]) -> list[MeshClient]:
    """One entry per device.

    The main router also lists devices behind a mesh node as "wired" (their traffic arrives over the
    backhaul), so a Wi-Fi entry beats a wired one and a mesh node beats the main router. AiMesh nodes
    themselves are left out.
    """
    best: dict[str, MeshClient] = {}
    rank = lambda c: (c.wired, c.node_mac == primary_mac)  # noqa: E731  (lower is better)
    for c in clients:
        if c.mac in skip_macs:
            continue
        if c.mac not in best or rank(c) < rank(best[c.mac]):
            best[c.mac] = c
    return list(best.values())


def parse_custom_clientlist(value: str) -> dict[str, str]:
    """nvram `custom_clientlist`: names set in the Asus app, `<name>MAC>...<name>MAC>...`."""
    names: dict[str, str] = {}
    for entry in value.split("<"):
        fields = entry.split(">")
        if len(fields) > 1 and _MAC_RE.match(fields[1].strip()) and fields[0].strip():
            names[fields[1].strip().upper()] = fields[0].strip()
    return names


# --- security exposure and VPN -------------------------------------------------


@dataclass(frozen=True)
class PortForward:
    name: str
    ext_port: str
    ip: str
    int_port: str
    proto: str


def parse_vts_rulelist(value: str) -> list[PortForward]:
    """`vts_rulelist`: `<name>ext_port>ip>int_port>proto>...` per rule (later fields, e.g. source IP, ignored)."""
    out = []
    for rule in value.split("<"):
        f = rule.split(">")
        if len(f) >= 5 and f[1] and f[2]:
            out.append(PortForward(f[0], f[1], f[2], f[3] or f[1], f[4].upper()))
    return out


@dataclass(frozen=True)
class UpnpMapping:
    proto: str
    ext_port: str
    ip: str
    int_port: str
    desc: str


def parse_upnp_leases(text: str) -> list[UpnpMapping]:
    """miniupnpd lease file: `PROTO:EXT:IP:INT:TIMESTAMP:DESC` (or without TIMESTAMP on older builds)."""
    out = []
    for line in text.splitlines():
        f = line.strip().split(":", 5)
        if len(f) < 4 or not f[1].isdigit():
            continue
        desc = ""
        if len(f) == 6:
            desc = f[5] if f[4].isdigit() else f"{f[4]}:{f[5]}"
        elif len(f) == 5:
            desc = "" if f[4].isdigit() else f[4]
        out.append(UpnpMapping(f[0].upper(), f[1], f[2], f[3], desc))
    return out


@dataclass(frozen=True)
class VpnClient:
    name: str
    real_address: str
    virtual_address: str
    rx_bytes: int | None
    tx_bytes: int | None
    since: int | None


def _to_int(v: str | None) -> int | None:
    try:
        return int(v) if v not in (None, "") else None
    except ValueError:
        return None


def parse_openvpn_status(text: str) -> list[VpnClient]:
    """OpenVPN `--status-version 2` (commas) or 3 (tabs): columns come from the HEADER,CLIENT_LIST row."""
    cols: list[str] = []
    out = []
    for line in text.splitlines():
        f = line.rstrip("\r").split("\t" if "\t" in line else ",")
        if f[:2] == ["HEADER", "CLIENT_LIST"]:
            cols = f[2:]
        elif f[0] == "CLIENT_LIST" and cols:
            row = dict(zip(cols, f[1:], strict=False))
            real = row.get("Real Address", "")
            out.append(
                VpnClient(
                    name=row.get("Common Name", ""),
                    real_address=real.rsplit(":", 1)[0] if real.count(":") == 1 else real,  # drop the port
                    virtual_address=row.get("Virtual Address", ""),
                    rx_bytes=_to_int(row.get("Bytes Received")),
                    tx_bytes=_to_int(row.get("Bytes Sent")),
                    since=_to_int(row.get("Connected Since (time_t)")),
                )
            )
    return out


@dataclass
class WgPeer:
    iface: str
    peer: str  # public key
    handshake: int = 0  # unix time, 0 = never
    rx_bytes: int | None = None
    tx_bytes: int | None = None


def parse_wg(handshakes: str, transfer: str) -> list[WgPeer]:
    """`wg show all latest-handshakes` (iface key ts) and `wg show all transfer` (iface key rx tx)."""
    peers: dict[tuple[str, str], WgPeer] = {}
    for line in handshakes.splitlines():
        f = line.split()
        if len(f) == 3 and f[2].isdigit():
            peers[(f[0], f[1])] = WgPeer(f[0], f[1], int(f[2]))
    for line in transfer.splitlines():
        f = line.split()
        if len(f) == 4 and f[2].isdigit() and f[3].isdigit():
            p = peers.setdefault((f[0], f[1]), WgPeer(f[0], f[1]))
            p.rx_bytes, p.tx_bytes = int(f[2]), int(f[3])
    return list(peers.values())


def parse_config_hash(text: str) -> tuple[str, int | None] | None:
    """`<md5>  -` then the key count. None if the router printed no hash."""
    m = re.match(r"\s*([0-9a-f]{32})\b", text)
    if not m:
        return None
    count = re.search(r"^\s*(\d+)\s*$", text[m.end() :], re.M)
    return m.group(1), int(count.group(1)) if count else None


# --- AiMesh node names ------------------------------------------------------


def parse_node_aliases(text: str) -> dict[str, str]:
    """`<MAC> "cfg_alias":"Living Room"` per line -> {MAC: name}; nodes without a name are left out."""
    out: dict[str, str] = {}
    for m in re.finditer(r'^([0-9A-Fa-f:]{17}) +"cfg_alias": *"((?:[^"\\]|\\.)*)"', text, re.M):
        try:
            name = json.loads(f'"{m.group(2)}"').strip()
        except ValueError:
            continue
        if name:
            out[m.group(1).upper()] = name
    return out


# --- Ethernet ports ----------------------------------------------------------


@dataclass
class Port:
    node_mac: str  # upper case
    port: str  # W0 (WAN), L1..Ln (LAN); USB ports are left out
    up: bool
    link_mbps: int
    max_mbps: int
    ifname: str = ""  # Linux interface behind the port (eth1), to match the bridge's MAC table


def parse_port_status(text: str) -> list[Port] | None:
    """/tmp/diag_port_status.json: port_info -> node MAC -> port -> {is_on, link_rate, max_rate}.

    None when the text isn't that JSON (empty is fine: older firmware has no such file).
    """
    if not text.strip():
        return []
    try:
        data = json.loads(text)
        info = data["port_info"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(info, dict):
        return None
    out: list[Port] = []
    for node_mac, ports in info.items():
        if not isinstance(ports, dict) or not _MAC_RE.match(node_mac):
            continue
        for name, p in sorted(ports.items()):
            if not isinstance(p, dict) or not re.fullmatch(r"[WL]\d+", name):
                continue
            try:
                link, top = int(p.get("link_rate") or 0), int(p.get("max_rate") or 0)
            except ValueError:
                continue
            ifname = str(p.get("ifname") or "")
            ifname = ifname if re.fullmatch(r"[A-Za-z0-9._-]{1,15}", ifname) else ""
            out.append(Port(node_mac.upper(), name, str(p.get("is_on")) == "1" and link > 0, link, top, ifname))
    return out


def parse_bridge_fdb(text: str) -> dict[str, list[str]]:
    """`@@brif` (interface + port_no from sysfs, hex) then `@@fdb` (`brctl showmacs br0`, decimal port numbers).

    Returns interface -> MACs learned on it (upper case, the bridge's own addresses left out).
    """
    sec = section_map(text)
    ports: dict[int, str] = {}
    for line in sec.get("brif", "").splitlines():
        parts = line.split()
        if len(parts) == 2:
            try:
                ports[int(parts[1], 16)] = parts[0]
            except ValueError:
                continue
    out: dict[str, list[str]] = {}
    for line in sec.get("fdb", "").splitlines():
        parts = line.split()
        if len(parts) < 3 or not parts[0].isdigit() or not _MAC_RE.match(parts[1]) or parts[2] != "no":
            continue
        iface = ports.get(int(parts[0]))
        if iface:
            macs = out.setdefault(iface, [])
            if parts[1].upper() not in macs:
                macs.append(parts[1].upper())
    return out


# --- acsd (the router's automatic channel selection) ---------------------------


def _chanspec_channel(token: str) -> int | None:
    """Channel number from a hex chanspec (0x1009 -> 9, 0xd02c -> 44) or a plain number."""
    try:
        return int(token, 16) & 0xFF if token.lower().startswith("0x") else int(token)
    except ValueError:
        return None


def parse_acs_bss(text: str) -> dict[int, int]:
    """`acs_cli2 -i <radio> dump bss`: channel -> networks using it (as primary or as part of a wider channel)."""
    out: dict[int, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        try:
            out[int(parts[0])] = sum(int(v) for v in parts[1:])
        except ValueError:
            continue
    return out


def parse_acs_chanim(text: str) -> dict[int, dict[str, float]]:
    """`acs_cli2 -i <radio> dump chanim`: channel -> {"obss": %, "txop": %} from acsd's per-channel samples."""
    out: dict[int, dict[str, float]] = {}
    header: list[str] | None = None
    for line in text.splitlines():
        cols = line.split()
        if cols and cols[0] == "chanspec":
            header = cols
            continue
        if not header or len(cols) != len(header):
            continue
        ch = _chanspec_channel(cols[0])
        if ch is None:
            continue
        row = {}
        for k, v in zip(header, cols, strict=False):
            if k in ("obss", "txop"):
                try:
                    row[k] = float(v)
                except ValueError:
                    pass
        if row:
            out[ch] = row
    return out


def overlapping_networks(band: str, bss: dict[int, int]) -> dict[int, int]:
    """Networks a radio on each channel would share airtime with.

    2.4 GHz channels are 5 MHz apart but 20 MHz wide, so anything within 4 channels overlaps.
    On 5 and 6 GHz the counts already include wider neighbours (nExt columns), so it's the channel itself.
    """
    if band != "2.4 GHz":
        return dict(bss)
    return {ch: sum(n for other, n in bss.items() if abs(other - ch) <= 4) for ch in bss}


def suggest_channel(
    band: str, overlap: dict[int, int], chanim: dict[int, dict[str, float]], current: int | None = None
) -> tuple[int, int] | None:
    """(channel, overlapping networks) with the fewest neighbours.

    2.4 GHz only considers 1, 6 and 11, the three channels that don't overlap each other. On a tie the
    current channel wins (no point moving), then one outside the 5 GHz DFS range (52-144, radar can force
    those to move), then less neighbour airtime.
    """
    candidates = [c for c in overlap if c in (1, 6, 11)] if band == "2.4 GHz" else list(overlap)
    if not candidates:
        return None
    dfs = lambda c: band == "5 GHz" and 52 <= c <= 144  # noqa: E731
    best = min(candidates, key=lambda c: (overlap[c], c != current, dfs(c), chanim.get(c, {}).get("obss", 0.0), c))
    return best, overlap[best]


def parse_acs_snapshot(text: str) -> dict[str, tuple[dict[int, int], dict[int, dict[str, float]]]]:
    """Radio interface -> (networks per channel, airtime per channel)."""
    out: dict[str, tuple[dict[int, int], dict[int, dict[str, float]]]] = {}
    for header, body in split_sections(text):
        parts = header.split()
        if len(parts) != 2 or parts[0] not in ("acs_bss", "acs_chanim"):
            continue
        bss, chanim = out.setdefault(parts[1], ({}, {}))
        if parts[0] == "acs_bss":
            bss.update(parse_acs_bss(body))
        else:
            chanim.update(parse_acs_chanim(body))
    return {k: v for k, v in out.items() if v[0] or v[1]}


# --- syslog ----------------------------------------------------------------

# Events counted from /tmp/syslog.log. Patterns come from stock Asus firmware logs
# (3.0.0.4.388); a firmware that words things differently just counts nothing.
SYSLOG_EVENTS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (event, re.compile(rx))
    for event, rx in (
        ("wan_down", r"WAN(\(\d\))? Connection: .*(link down|[Dd]isconnect|did not function|lost)"),
        ("wan_restored", r"WAN(\(\d\))? Connection: WAN was restored"),
        ("ssh_login_password", r"dropbear\[\d+\]: Password auth succeeded"),
        ("ssh_login_key", r"dropbear\[\d+\]: Pubkey auth succeeded"),
        ("ssh_login_failed", r"dropbear\[\d+\]: .*(Bad password attempt|nonexistent user|Max auth tries)"),
        ("web_login_failed", r"(?i)abnormal logins|login fail"),
        ("vpn_login", r"vpnserver\d\[\d+\]: .*authentication succeeded for username"),
        ("vpn_login_failed", r"vpnserver\d\[\d+\]: .*(AUTH_FAILED|[Aa]uthentication failed|TLS handshake failed)"),
        ("wifi_connect", r"wlceventd: .*: (Re)?Assoc \S+, status: Successful"),
        ("wifi_disconnect", r"wlceventd: .*: (Disassoc|Deauth_ind) \S+,"),
        ("roam_assist", r"roamast: Roam a client"),
        ("weak_signal_kick", r"roamast: .*disconnect weak signal strength station"),
        ("band_steer", r"bsd: bsd: Sending act Frame"),
        ("dfs_radar", r"(?i)radar"),
        ("out_of_memory", r"(?i)out of memory|oom-killer|Killed process"),
        ("crash", r"(?i)segfault|kernel panic|Oops:"),
    )
)


def new_syslog_lines(text: str, last: str | None) -> tuple[list[str], str | None, bool]:
    """Lines after `last` (the newest line seen on the previous poll).

    Returns (new lines, newest line now, gap). Gap is True when `last` isn't in
    the output any more (the log rotated, or more lines came than were read),
    in which case every line counts. With last=None (first poll) nothing counts.
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    newest = lines[-1] if lines else last
    if last is None:
        return [], newest, False
    for i in range(len(lines) - 1, -1, -1):
        if lines[i] == last:
            return lines[i + 1 :], newest, False
    return lines, newest, bool(lines)


def count_syslog_events(lines: list[str]) -> dict[str, int]:
    counts = {event: 0 for event, _ in SYSLOG_EVENTS}
    for line in lines:
        for event, rx in SYSLOG_EVENTS:
            if rx.search(line):
                counts[event] += 1
                break
    return counts
