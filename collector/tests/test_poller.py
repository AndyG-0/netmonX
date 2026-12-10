"""Run the poller against a fake connection that replays fixture output."""

import asyncio
import re
from pathlib import Path

from prometheus_client import generate_latest
from prometheus_client.registry import CollectorRegistry

from netmon_collector.metrics import Store, StoreCollector
from netmon_collector.poller import SLOW_GROUPS, NodePoller, SharedState

FIX = Path(__file__).parent / "fixtures"


class FakeConn:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.commands: list[str] = []

    async def run(self, command):
        self.commands.append(command.name)
        if self.fail:
            raise OSError("connection refused")
        name = {
            "fast_snapshot": "fast_snapshot.txt",
            "slow_snapshot": "slow_snapshot.txt",
            "wifi_snapshot": "wifi_snapshot.txt",
            "clients_snapshot": "clientlist.json",
            "security_snapshot": "security_snapshot.txt",
            "config_hash": "config_hash.txt",
            "ping": "ping_busybox.txt",
            "traceroute": "traceroute.txt",
            "syslog": "syslog.txt",
            "ports": "port_status.json",
            "node_aliases": "node_aliases.txt",
            "bridge_fdb": "bridge_fdb.txt",
            "acs_snapshot": "acs_snapshot.txt",
        }[command.name]
        return (FIX / name).read_text()


def make(conn, primary=True):
    store, shared = Store(), SharedState()
    poller = NodePoller(
        "192.168.50.1",
        conn,
        store,
        shared,
        is_primary=primary,
        ping_targets=["1.1.1.1", "8.8.8.8"],
        ping_count=5,
        isp_hop_setting="auto",
        fast_interval=15,
        slow_interval=300,
    )
    return poller, store, shared


def sample(text: str, series: str) -> float:
    """The value of one series (name and labels exactly as exposed) in exposition text."""
    for line in text.splitlines():
        if line.startswith(series + " "):
            return float(line.split(" ")[1])
    raise AssertionError(f"{series} not in output")


def render(store, names: bool = False) -> str:
    """Exposition text; without the node_name label unless names=True, to keep the assertions short."""
    reg = CollectorRegistry()
    reg.register(StoreCollector(store))
    text = generate_latest(reg).decode()
    if names:
        return text
    own = ("asus_clients{", "asus_client_info{")  # these carry node_name themselves
    return "\n".join(
        line if line.startswith(own) else re.sub(r',?node_name="[^"]*"(?=[,}])', "", line).replace("{,", "{")
        for line in text.split("\n")
    )


def test_full_cycle_primary():
    conn = FakeConn()
    poller, store, shared = make(conn)

    async def cycle():
        await poller._guard("slow", poller.poll_slow, SLOW_GROUPS)
        await poller._guard("fast", poller.poll_fast, ["fast", "ping"])
        await poller._guard("fast", poller.poll_fast, ["fast", "ping"])

    asyncio.run(cycle())
    text = render(store)

    assert poller.wan_iface == "eth0" and poller.isp_hop == "73.12.34.1"
    assert [n.ip for n in shared.mesh_nodes] == ["192.168.50.2", "192.168.50.3", "192.168.50.4"]
    assert shared.hostnames["7C:D9:5C:11:22:33"] == "Pixel-8"
    assert 'asus_up{node="192.168.50.1"} 1.0' in text
    assert 'asus_wan_up{node="192.168.50.1",wan="0"} 1.0' in text
    assert 'wan="1"' not in text  # single WAN: wan1 state is ignored
    assert 'asus_firmware_update_available{latest="3.0.0.4.388_25000-gabcdef0",node="192.168.50.1"} 1.0' in text
    assert 'asus_ipv6_enabled{node="192.168.50.1"} 0.0' in text
    assert "asus_dualwan_info" not in text
    # Compared as a number: prometheus-client versions write large floats differently (9.82e+010 vs 9.82e+10).
    assert sample(text, 'asus_wan_receive_bytes_total{iface="eth0",node="192.168.50.1"}') == 98213876123
    assert 'asus_ping_loss_ratio{node="192.168.50.1",role="isp_gateway",target="73.12.34.1"} 0.2' in text
    # Two bursts of 5 sent / 4 received accumulate.
    assert 'asus_ping_packets_sent_total{node="192.168.50.1",role="internet",target="8.8.8.8"} 10.0' in text
    assert 'asus_ping_packets_received_total{node="192.168.50.1",role="internet",target="8.8.8.8"} 8.0' in text
    assert 'asus_router_info{firmware="3.0.0.4.388_24353-g1a2b3c4"' in text
    assert 'hostname="Pixel-8"' in text
    assert 'asus_wifi_clients{iface="eth5",node="192.168.50.1",radio="wl1",ssid="HomeNet"} 0.0' in text
    assert (
        'asus_wifi_radio_info{band="5 GHz",chanspec="100/80",dfs="1",iface="eth5",node="192.168.50.1",radio="wl1"} 1.0'
        in text
    )
    assert 'asus_wifi_noise_dbm{iface="eth4",node="192.168.50.1",radio="wl0"} -87.0' in text
    assert 'asus_wifi_airtime_percent{iface="eth4",node="192.168.50.1",radio="wl0",stat="obss"} 56.0' in text
    assert 'asus_wifi_channel_changes_total{iface="eth6",node="192.168.50.1",radio="wl2"} 0.0' in text
    # eth6 client at -52 dBm over a -89 dBm noise floor
    assert 'asus_wifi_client_snr_db{hostname="Pixel-8",iface="eth6",mac="7C:D9:5C:11:22:33",' in text
    assert 'radio="wl2",ssid="HomeNet"} 37.0' in text
    assert 'asus_wifi_clients{iface="wl0.1",node="192.168.50.1",radio="wl0",ssid="HomeNet_Guest"} 0.0' in text
    assert 'iface="wl2.5"' not in text  # hidden backhaul with no clients
    # Mesh-wide client list: 6 devices, named nodes, guest SSIDs resolved.
    wired = 'asus_clients{band="",connection="wired",'
    assert wired + 'node="192.168.50.2",node_name="Office (192.168.50.2)",ssid=""} 1.0' in text
    assert wired + 'node="192.168.50.1",node_name="Main router (192.168.50.1)",ssid=""} 1.0' in text
    # Every series of a node gets its name, e.g. for dashboard legends.
    assert 'asus_up{node="192.168.50.1",node_name="Main router (192.168.50.1)"} 1.0' in render(store, names=True)
    assert (
        'asus_clients{band="2.4 GHz",connection="wifi",node="192.168.50.1",'
        'node_name="Main router (192.168.50.1)",ssid="HomeNet_Guest"} 1.0'
    ) in text
    assert text.count("asus_client_info{") == 6
    assert 'hostname="Living room TV"' in text
    assert 'asus_client_rssi_dbm{band="5 GHz-2",connection="wifi",hostname=""' in text
    assert 'asus_router_temperature_celsius{node="192.168.50.1",sensor="radio_eth6"} 61.0' in text
    assert 'asus_traceroute_hop_rtt_ms{hop="3",ip="*",node="192.168.50.1"}' not in text  # no rtt -> no sample
    assert 'asus_traceroute_hop_loss_ratio{hop="3",ip="*",node="192.168.50.1"} 1.0' in text
    assert 'asus_traceroute_hop_probes_sent_total{hop="2",node="192.168.50.1"} 3.0' in text
    assert 'asus_traceroute_hop_probes_received_total{hop="2",node="192.168.50.1"} 2.0' in text
    assert 'asus_dhcp_leases{node="192.168.50.1"} 2.0' in text
    assert 'asus_dhcp_pool_size{node="192.168.50.1"} 253.0' in text
    # Presence: every device is online; the first poll is the baseline, so nothing is "new".
    assert text.count("asus_client_online{") == 6 and "asus_client_new{" not in text
    assert 'vendor="Private (random) MAC"' in text  # 5E:... is a locally administered MAC
    # Ethernet ports: the main router by its own name, mesh nodes by IP; L1 on the main router has no link.
    assert 'asus_port_link_speed_mbps{node="192.168.50.1",port="W0"} 2500.0' in text
    assert 'asus_port_up{node="192.168.50.1",port="L1"} 0.0' in text
    assert 'asus_port_link_speed_mbps{node="192.168.50.2",port="L2"} 10.0' in text
    assert 'asus_port_max_speed_mbps{node="192.168.50.4",port="W0"} 2500.0' in text
    assert 'port="U1"' not in text  # USB
    # What's on each port, from the bridge MAC table: one named device, a mesh node, nothing on L1.
    assert 'asus_port_devices{node="192.168.50.1",port="L1"} 0.0' in text
    assert 'asus_port_devices{node="192.168.50.3",port="L1"}' not in text  # mesh nodes report their own
    assert (
        'asus_port_neighbor_info{connected="192.168.50.10",mac="00:11:32:AA:00:01",node="192.168.50.1",'
        'port="L2",slow_ok="false"} 1.0'
    ) in text
    assert 'asus_port_devices{node="192.168.50.1",port="L3"} 3.0' in text  # duplicate MAC counted once
    assert 'connected="mesh node Office (192.168.50.2)",mac="",node="192.168.50.1",port="L3"' in text
    assert "5E:11:22:33:44:55" not in text.split("asus_port_neighbor_info")[1].split("\n# ")[0]  # Wi-Fi port
    # Channel scan: 2.4 GHz counts overlapping networks (channel 11 shares with 7-15), 5 GHz the channel itself.
    lab = 'band="2.4 GHz",channel="11",iface="eth4",node="192.168.50.1",radio="wl0"'
    assert f"asus_wifi_channel_neighbors{{{lab}}} 4.0" in text
    assert f"asus_wifi_channel_neighbors{{{lab.replace('channel="11"', 'channel="1"')}}} 16.0" in text
    assert f"asus_wifi_channel_obss_percent{{{lab}}} 7.0" in text
    # The fixture radio is on 3 (overlaps 1-7: 23 networks); 11 has the fewest of 1/6/11.
    radio = 'band="2.4 GHz",iface="eth4",node="192.168.50.1",radio="wl0"'
    assert f"asus_wifi_current_channel_neighbors{{{radio}}} 23.0" in text
    assert 'asus_wifi_channel_suggested{band="2.4 GHz",channel="11",iface="eth4"' in text
    assert 'asus_wifi_current_channel_neighbors{band="5 GHz",iface="eth5"' in text  # on 100 (3 networks)
    assert 'asus_wifi_channel_suggested{band="5 GHz",channel="100",iface="eth5"' in text
    assert 'asus_wifi_channel_free_percent{band="5 GHz",channel="104",iface="eth5"' in text
    assert 'iface="eth6"' not in "".join(line for line in text.splitlines() if "channel_neighbors" in line)
    # Node names from the Asus app: on every series with a node label, and on the client counts.
    text = render(store, names=True)
    assert 'asus_up{node="192.168.50.1",node_name="Main router (192.168.50.1)"} 1.0' in text
    assert 'asus_port_up{node="192.168.50.3",node_name="Living \\"Room\\" (192.168.50.3)",port="W0"} 1.0' in text
    assert 'asus_port_up{node="192.168.50.4",node_name="Node (192.168.50.4)",port="W0"} 1.0' in text


def test_mesh_node_skips_wan_and_ping():
    conn = FakeConn()
    poller, store, _ = make(conn, primary=False)

    async def cycle():
        await poller.poll_slow()
        await poller.poll_fast()

    asyncio.run(cycle())
    text = render(store)
    assert "ping" not in conn.commands and "traceroute" not in conn.commands
    assert "asus_wan_up" not in text and "asus_dhcp_leases" not in text
    assert 'role="mesh"' in text


def test_failure_drops_values_and_marks_down():
    conn = FakeConn()
    poller, store, _ = make(conn)
    asyncio.run(poller._guard("slow", poller.poll_slow, SLOW_GROUPS))
    conn.fail = True
    asyncio.run(poller._guard("slow", poller.poll_slow, SLOW_GROUPS))
    text = render(store)
    assert 'asus_up{node="192.168.50.1"} 0.0' in text
    assert 'asus_poll_errors_total{loop="slow",node="192.168.50.1"} 1.0' in text
    assert "asus_wan_info" not in text


def test_node_labels_fall_back_when_names_repeat():
    from netmon_collector.parsers import MeshNode
    from netmon_collector.poller import node_labels

    mesh = [MeshNode(ip="192.168.50.2", mac="B", model="XT8"), MeshNode(ip="192.168.50.3", mac="C", model="XT8")]
    nodes, display = node_labels("192.168.50.1", "A", mesh, {"B": "XT8", "C": "XT8"})
    assert nodes == {"A": "192.168.50.1", "B": "192.168.50.2", "C": "192.168.50.3"}
    assert display == {
        "192.168.50.1": "Main router (192.168.50.1)",
        "192.168.50.2": "Node (192.168.50.2)",
        "192.168.50.3": "Node (192.168.50.3)",
    }


def test_client_ssid_comes_from_the_nodes_own_radios():
    from netmon_collector.parsers import MeshClient, WifiSnapshot
    from netmon_collector.poller import client_samples, ssid_keys

    # On the main router wl0.2 is "Stream"; on the node, wl0.2 is the guest network.
    main = {"wl0": "Home", "wl0.2": "Stream"}
    node = ssid_keys(WifiSnapshot(ssids={"eth4": "", "wl0.1": "Home", "wl0.2": "Guest"}), {"eth4": "wl0"})
    assert node == {"wl0.1": "Home", "wl0.2": "Guest"}
    clients = [
        MeshClient("N", "AA:00:00:00:00:01", "", False, "2.4 GHz", "wl0.2"),
        MeshClient("N", "AA:00:00:00:00:02", "", False, "2.4 GHz", "wl0"),  # node backhaul has no SSID: use main
    ]
    out = client_samples(clients, {"N": "10.0.0.2"}, {}, main, {}, {"10.0.0.2": node})
    info = [dict(s.labels) for s in out if s and s.name == "asus_client_info"]
    ssids = {lab["mac"]: lab["ssid"] for lab in info}
    assert ssids == {"AA:00:00:00:00:01": "Guest", "AA:00:00:00:00:02": "Home"}


def test_channel_tracker_counts_changes():
    from netmon_collector.poller import ChannelTracker

    t = ChannelTracker()
    assert t.update("eth5", "44/80") == 0
    assert t.update("eth5", "44/80") == 0
    assert t.update("eth5", "100/80") == 1
    assert t.update("eth4", "6") == 0


def test_dual_wan_and_ipv6():
    from netmon_collector import poller as P

    text = "@@wan_state\n2\n1\n0\n1\n"
    out = [x for x in P.fast_samples("r", text, None, True, dual_wan=True) if x]
    up = {dict(x.labels)["wan"]: x.value for x in out if x.name == "asus_wan_up"}
    assert up == {"0": 1, "1": 0}

    conn = FakeConn()
    poller, store, _ = make(conn)
    slow = (FIX / "slow_snapshot.txt").read_text()
    slow = (
        slow.replace("wans_dualwan=wan none", "wans_dualwan=wan usb")
        .replace("ipv6_service=disabled", "ipv6_service=dhcp6")
        .replace("ipv6_prefix=\n", "ipv6_prefix=2001:db8:1::\n")
    )
    conn.run = _fixed(conn.run, "slow_snapshot", slow)
    asyncio.run(poller._guard("slow", poller.poll_slow, ["slow"]))
    rendered = render(store)
    assert 'asus_dualwan_info{mode="failover",node="192.168.50.1",wans="wan usb"} 1.0' in rendered
    assert 'wan="1",wan_type="usb"' in rendered
    assert poller.dual_wan and poller.ipv6
    assert 'asus_ipv6_info{node="192.168.50.1",prefix="2001:db8:1::",prefix_length="64"' in rendered


def _fixed(run, name, text):
    async def wrapped(command):
        if command.name == name:
            return text
        return await run(command)

    return wrapped


def test_ping6_command():
    from netmon_collector import commands

    assert commands.ping("2606:4700:4700::1111", 3).text.startswith("ping6 -c 3")
    assert commands.ping("1.1.1.1", 3).text.startswith("ping -c 3")


def test_security_samples():
    from netmon_collector import poller as P

    nv = dict(
        line.split("=", 1) for line in (FIX / "slow_snapshot.txt").read_text().split("@@thermal")[0].splitlines()[1:]
    )
    out = [x for x in P.security_samples("r", nv, (FIX / "security_snapshot.txt").read_text(), 1794460200) if x]
    got = {(x.name, tuple(sorted(dict(x.labels).items()))): x.value for x in out}
    exposure = {dict(k[1])["setting"]: v for k, v in got.items() if k[0] == "asus_exposure_enabled"}
    assert exposure == {
        "ssh_wan": 0, "webui_wan": 0, "port_forwarding": 1, "upnp": 1, "wps": 1,
        "openvpn_server1": 1, "openvpn_server2": 0, "wireguard_server": 1,
    }  # fmt: skip
    by_name = {}
    for x in out:
        by_name.setdefault(x.name, []).append((dict(x.labels), x.value))
    assert by_name["asus_port_forwards"][0][1] == 2
    assert {lab["int_port"] for lab, _ in by_name["asus_port_forward_info"]} == {"443", "27015:27030"}
    assert [lab["desc"] for lab, _ in by_name["asus_upnp_mapping_info"]] == ["Xbox", "Plex Media Server"]
    vpn = {lab["server"]: v for lab, v in by_name["asus_vpn_clients"]}
    assert vpn == {"openvpn1": 1, "wireguard": 1}  # server 2 is off; one WireGuard peer is recent
    (since,) = by_name["asus_vpn_client_connected_since_timestamp_seconds"]
    assert since[0]["real_address"] == "203.0.113.7" and since[0]["client"] == "laptop" and since[1] == 1794457200
    peers = {lab["peer"] for lab, _ in by_name["asus_wireguard_peer_last_handshake_timestamp_seconds"]}
    assert peers == {"AAAAexam"}  # the peer that never connected has no handshake time


def test_wifi_score():
    from netmon_collector.poller import wifi_score

    assert wifi_score(-50, 1201, 80, 1000, 0) == 100
    assert wifi_score(-90, 0.0, 80, 0, 0) == 0  # no rate or frames yet: signal only
    # -70 dBm (0.5), half the 80 MHz rate (0.5), 10% retries (0.8): 0.25 + 0.15 + 0.16
    assert wifi_score(-70, 600.5, 80, 900, 100) == 56
    assert wifi_score(None, 1201, 80, 1, 0) is None


def test_syslog_counts_only_new_lines():
    conn = FakeConn()
    poller, store, _ = make(conn)
    log = (FIX / "syslog.txt").read_text().splitlines()
    first = poller._syslog("\n".join(log[:4]))  # first poll: the baseline, nothing counted
    base = {dict(s.labels)["event"]: s.value for s in first if s and s.name == "asus_syslog_events"}
    assert base["ssh_login_key"] == 0
    out = poller._syslog("\n".join(log[2:]))  # overlaps the last poll by two lines
    events = {dict(s.labels)["event"]: s.value for s in out if s and s.name == "asus_syslog_events"}
    assert events["wan_down"] == 1 and events["wan_restored"] == 1 and events["ssh_login_failed"] == 1
    assert events["ssh_login_password"] == 0 and events["wifi_connect"] == 0  # already seen in the first poll
    assert events["roam_assist"] == 1 and events["out_of_memory"] == 1 and events["vpn_login"] == 1
    lines = {s.name: s.value for s in out if s and s.name in ("asus_syslog_lines", "asus_syslog_gaps")}
    assert lines == {"asus_syslog_lines": len(log) - 4, "asus_syslog_gaps": 0}
    out = poller._syslog("Nov 12 00:00:01 syslogd started: BusyBox v1.25.1")  # rotated
    assert {s.name: s.value for s in out if s and s.name == "asus_syslog_gaps"} == {"asus_syslog_gaps": 1}
    fresh, _, _ = make(FakeConn())
    assert fresh._syslog("") == []  # a node without a readable log exports nothing


def test_failed_ping_cancels_the_other_commands():
    cancelled = []

    class Conn(FakeConn):
        async def run(self, command):
            if command.name == "ping":
                raise OSError("timeout")
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.append(command.name)
                raise

    poller, store, _ = make(Conn())
    asyncio.run(poller._guard("fast", poller.poll_fast, ["fast", "ping"]))
    assert cancelled == ["fast_snapshot"]
    assert 'asus_poll_errors_total{loop="fast",node="192.168.50.1"} 1.0' in render(store)


def test_forget_removes_everything_the_node_exported():
    from netmon_collector.watchdog import Heartbeats

    conn = FakeConn()
    poller, store, _ = make(conn)
    poller.heartbeats = beats = Heartbeats()
    poller._watch("fast", 15)
    asyncio.run(poller._guard("slow", poller.poll_slow, SLOW_GROUPS))
    asyncio.run(poller._guard("fast", poller.poll_fast, ["fast", "ping"]))
    assert store.groups_of("192.168.50.1")
    poller.forget()
    assert store.groups_of("192.168.50.1") == [] and render(store).strip() == ""
    assert beats._limits == {}


class StubPoller:
    def __init__(self, host, fail=False):
        self.host, self.fail, self.forgotten = host, fail, False
        self.conn = self

    def reset(self):
        pass

    def forget(self):
        self.forgotten = True

    async def run(self):
        if self.fail:
            raise RuntimeError("boom")
        await asyncio.sleep(60)


def test_mesh_supervisor_follows_the_node_list():
    from netmon_collector.main import MeshSupervisor

    hosts = ["192.168.50.1", "192.168.50.2", "192.168.50.3"]
    made: list[StubPoller] = []

    def factory(host):
        made.append(StubPoller(host, fail=host == "192.168.50.3" and len(made) < 2))
        return made[-1]

    async def main():
        sup = MeshSupervisor("192.168.50.1", lambda: hosts, factory)
        sup.step()
        assert sorted(sup.pollers) == ["192.168.50.2", "192.168.50.3"]  # never the main router
        await asyncio.sleep(0)  # .3's first poller dies
        sup.step()
        assert made[1].forgotten and sup.pollers["192.168.50.3"][0] is made[2]  # restarted
        hosts.remove("192.168.50.2")  # node changed IP or left the mesh
        sup.step()
        assert made[0].forgotten and list(sup.pollers) == ["192.168.50.3"]
        await asyncio.sleep(0)
        assert not sup.pollers["192.168.50.3"][1].done()  # the restarted poller keeps running
        for _, task in sup.pollers.values():
            task.cancel()

    asyncio.run(main())


def test_port_device_naming():
    from netmon_collector import presence
    from netmon_collector.poller import port_device_samples

    ifn = {"eth1": "L1", "eth2": "L2", "eth3": "L3", "eth4": "L4", "eth0": "W0"}
    fdb = {
        "eth1": ["AA:00:00:00:00:01"],
        "eth2": [f"AA:00:00:00:00:1{i}" for i in range(5)],
        "eth3": ["AA:00:00:00:00:21", "AA:00:00:00:00:22"],
        "eth0": ["MA:IN", "NO:D3", "AA:00:00:00:00:31"],
        "eth4": ["NO:D3", "NO:D4", "AA:00:00:00:00:41"],
    }
    meta = {"AA:00:00:00:00:01": presence.DeviceMeta(slow_link_ok=True)}
    out = [
        s
        for s in port_device_samples(
            "10.0.0.2",
            ifn,
            fdb,
            {"MA:IN": "10.0.0.1", "SE:LF": "10.0.0.2", "NO:D3": "10.0.0.3", "NO:D4": "10.0.0.4"},
            {"10.0.0.1": "Main router (10.0.0.1)"},
            {"AA:00:00:00:00:01": "printer", "AA:00:00:00:00:21": "nas"},
            {"AA:00:00:00:00:22": "10.0.0.50"},
            meta,
            "10.0.0.1",
        )
        if s.name == "asus_port_neighbor_info"
    ]
    got = {dict(s.labels)["port"]: (dict(s.labels)["connected"], dict(s.labels)["slow_ok"]) for s in out}
    assert got == {
        "L1": ("printer", "true"),
        "L2": ("5 devices (a switch or another router)", "false"),
        "L3": ("10.0.0.50, nas", "false"),
        "W0": ("uplink to Main router (10.0.0.1)", "false"),
        "L4": ("mesh nodes 10.0.0.3, 10.0.0.4", "false"),
    }
