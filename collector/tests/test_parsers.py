import re
from pathlib import Path

import pytest

from netmon_collector import commands, parsers

FIX = Path(__file__).parent / "fixtures"


def fixture(name: str) -> str:
    return (FIX / name).read_text()


def test_fast_sections():
    sec = parsers.section_map(fixture("fast_snapshot.txt"))
    dev = parsers.parse_net_dev(sec["net_dev"])
    assert dev["eth0"]["rx_bytes"] == 98213876123
    assert dev["eth0"]["tx_bytes"] == 12398712311
    assert dev["eth6"]["tx_drop"] == 7
    assert parsers.parse_loadavg(sec["loadavg"]) == (0.42, 0.37, 0.31)
    mem = parsers.parse_meminfo(sec["meminfo"])
    assert mem["MemTotal"] == 506904 * 1024
    assert parsers.mem_available(mem) == 213448 * 1024
    assert parsers.parse_uptime(sec["uptime"]) == 864123.45
    cpu = parsers.parse_cpu_stat(sec["stat"])
    assert cpu["user"] == 12345.0 and cpu["idle"] == 987654.0
    assert parsers.parse_ints(sec["conntrack"]) == [812, 65536]


def test_mem_available_fallback():
    mem = {"MemFree": 10, "Buffers": 5, "Cached": 2}
    assert parsers.mem_available(mem) == 17


def test_ping_busybox():
    r = parsers.parse_ping(fixture("ping_busybox.txt"), expected=5)
    assert (r.sent, r.received) == (5, 4)
    assert r.loss_ratio == pytest.approx(0.2)
    assert r.min_ms == 11.904 and r.max_ms == 14.502
    assert r.avg_ms == pytest.approx(12.934, abs=1e-3)
    # |14.502-12.311| + |11.904-14.502| + |13.020-11.904|, over 3
    assert r.jitter_ms == pytest.approx((2.191 + 2.598 + 1.116) / 3, abs=1e-3)


def test_ping_iputils():
    text = (
        "64 bytes from 8.8.8.8: icmp_seq=1 ttl=117 time=10.1 ms\n"
        "64 bytes from 8.8.8.8: icmp_seq=2 ttl=117 time=10.5 ms\n"
        "2 packets transmitted, 2 received, 0% packet loss, time 1001ms\n"
    )
    r = parsers.parse_ping(text, expected=2)
    assert (r.sent, r.received, r.loss_ratio) == (2, 2, 0.0)


def test_ping_unreachable_counts_as_total_loss():
    r = parsers.parse_ping(fixture("ping_unreachable.txt"), expected=5)
    assert (r.sent, r.received, r.loss_ratio) == (5, 0, 1.0)
    assert r.avg_ms is None and r.jitter_ms is None


def test_traceroute_and_isp_hop():
    hops = parsers.parse_traceroute(fixture("traceroute.txt"))
    assert [h.ttl for h in hops] == [1, 2, 3, 4, 5]
    assert hops[0].ip == "73.12.34.1" and hops[0].rtt_ms == 8.404 and hops[0].loss_ratio == 0
    assert hops[1].sent == 3 and hops[1].rtts == [9.801, 10.199] and abs(hops[1].loss_ratio - 1 / 3) < 1e-9
    assert hops[2].ip is None and hops[2].rtt_ms is None and hops[2].loss_ratio == 1
    assert hops[3].ip == "68.86.90.1" and len(hops[3].rtts) == 3  # second router answered one probe
    assert parsers.pick_isp_hop("73.12.34.1", hops) == "73.12.34.1"


def test_isp_hop_behind_modem_nat():
    hops = [parsers.Hop(1, "192.168.0.1", 1.0), parsers.Hop(2, "100.72.0.1", 9.0)]
    # Private gateway (modem in router mode): use first ISP-side hop, CGNAT counts.
    assert parsers.pick_isp_hop("192.168.0.1", hops) == "100.72.0.1"
    assert parsers.pick_isp_hop("192.168.0.1", []) == "192.168.0.1"
    assert parsers.pick_isp_hop(None, []) is None


def test_slow_sections():
    sec = parsers.section_map(fixture("slow_snapshot.txt"))
    nv = parsers.parse_kv(sec["nvram"])
    assert nv["productid"] == "XT8" and nv["wan0_dns"] == "75.75.75.75 75.75.76.76"
    assert parsers.parse_wl_ifnames(nv) == {"eth4": "wl0", "eth5": "wl1", "eth6": "wl2"}
    nodes = parsers.parse_cfg_device_list(nv["cfg_device_list"])
    assert [n.ip for n in nodes] == ["192.168.50.1", "192.168.50.2", "192.168.50.3", "192.168.50.4"]
    assert nodes[1].mac == "04:D9:F5:AA:BB:02"
    assert parsers.parse_thermal(sec["thermal"]) == {"thermal_zone0": 67.542}
    leases = parsers.parse_leases(sec["leases"])
    assert [(x.mac, x.hostname) for x in leases] == [("7C:D9:5C:11:22:33", "Pixel-8"), ("A4:83:E7:44:55:66", "")]
    arp = parsers.parse_proc_arp(sec["arp"])
    assert len(arp) == 3 and {e.device for e in arp} == {"br0", "eth0"}


def test_wifi_snapshot():
    snap = parsers.parse_wifi_snapshot(fixture("wifi_snapshot.txt"))
    assert snap.temps == {"eth4": 58.0, "eth6": 61.0}
    assert snap.ssids["wl0.1"] == "HomeNet_Guest" and snap.ssids["wl2.5"] == ""
    a, b = snap.clients
    assert (a.iface, a.mac, a.rssi_dbm) == ("eth6", "7C:D9:5C:11:22:33", -52)
    assert a.tx_rate_mbps == 1201.0 and a.rx_rate_mbps == 864.8
    assert a.connected_seconds == 3612 and a.tx_bytes == 1123412341 and a.rx_bytes == 51234123
    assert (a.tx_pkts, a.tx_retries, a.tx_failed) == (9000, 1000, 3)
    # `wl rssi` printed 0, so fall back to smoothed rssi.
    assert (b.iface, b.rssi_dbm, b.tx_bytes) == ("eth4", -71, None)


def test_commands_reject_injection():
    with pytest.raises(ValueError):
        commands.ping("1.1.1.1; reboot")
    with pytest.raises(ValueError):
        commands.wifi_snapshot(["eth6 && nvram set x=1"])
    with pytest.raises(ValueError):
        commands.traceroute("$(id)")
    assert commands.ping("one.one.one.one", 3).text.startswith("ping -c 3 -w 5 one.one.one.one")


def test_commands_are_read_only():
    texts = [
        commands.fast_snapshot().text,
        commands.slow_snapshot().text,
        commands.wifi_snapshot(["eth4", "eth5"], ["wl0.1"]).text,
        commands.clients_snapshot().text,
        commands.security_snapshot().text,
        commands.config_hash().text,
        commands.syslog_tail().text,
        commands.node_aliases(["04:D9:F5:AA:BB:02"]).text,
        commands.port_status().text,
        commands.ping("1.1.1.1").text,
        commands.traceroute("1.1.1.1").text,
        commands.ping("2606:4700:4700::1111").text,
    ]
    for t in texts:
        for bad in ("nvram set", "nvram commit", "nvram unset", "rm ", "reboot", ">/jffs", "> /"):
            assert bad not in t
        # `service restart_x` changes the router; nvram key names like ipv6_service are fine.
        assert not re.search(r"(^|[\s;&|(`])service\s", t)
        # On stock firmware `sh` is a Broadcom memory read/write tool, not a shell: never call it.
        assert not re.search(r"(^|[\s;&|(`])(sh|sw|sb|fw|fh|fb)\s", t)


def test_band_info():
    assert parsers.band_info("2G") == ("2.4 GHz", "wl0")
    assert parsers.band_info("5G_1") == ("5 GHz", "wl1.1")
    assert parsers.band_info("5G1") == ("5 GHz-2", "wl2")
    assert parsers.band_info("60G") is None and parsers.band_info("5G_x") is None


def test_wl_vifs():
    assert parsers.parse_wl_vifs({"wl0_vifs": "wl0.1 wl0.2", "wl1_vifs": ""}) == {"wl0.1": "wl0", "wl0.2": "wl0"}


def test_clientlist_and_dedupe():
    raw = parsers.parse_clientlist(fixture("clientlist.json"))
    # Bad node keys and unknown bands are skipped.
    assert {c.node_mac for c in raw} == {"04:D9:F5:AA:BB:01", "04:D9:F5:AA:BB:02"}
    assert len(raw) == 9
    clients = parsers.dedupe_clients(raw, "04:D9:F5:AA:BB:01", {"04:D9:F5:AA:BB:01", "04:D9:F5:AA:BB:02"})
    by_mac = {c.mac: c for c in clients}
    assert len(clients) == 6 and "04:D9:F5:AA:BB:02" not in by_mac
    # The NAS shows as wired on the main router but is on the node's Wi-Fi: Wi-Fi wins.
    nas = by_mac["D0:50:99:00:00:09"]
    assert (nas.node_mac, nas.wired, nas.band, nas.ssid_key, nas.rssi_dbm) == (
        "04:D9:F5:AA:BB:02",
        False,
        "5 GHz-2",
        "wl2",
        -62,
    )
    # Wired on both: the mesh node wins.
    assert by_mac["B8:27:EB:00:00:05"].node_mac == "04:D9:F5:AA:BB:02"
    assert by_mac["A4:83:E7:44:55:66"].rssi_dbm is None
    assert by_mac["5E:11:22:33:44:55"].ssid_key == "wl0.1"
    assert parsers.parse_clientlist("") == [] and parsers.parse_clientlist("not json") == []


def test_custom_clientlist():
    value = "<Living room TV>a4:83:e7:44:55:66>0>0>>>><>11:22:33:44:55:66>0>0>>>><junk"
    assert parsers.parse_custom_clientlist(value) == {"A4:83:E7:44:55:66": "Living room TV"}


def test_dhcp_pool_size():
    assert parsers.dhcp_pool_size("192.168.50.2", "192.168.50.254") == 253
    assert parsers.dhcp_pool_size("192.168.50.9", "192.168.50.2") is None
    assert parsers.dhcp_pool_size("", "192.168.50.254") is None


@pytest.mark.parametrize(
    "text,channel,width,band,dfs",
    [
        ("3 (0x1003)", 3, 20, "2.4 GHz", False),
        ("44/80 (0xe22a)", 44, 80, "5 GHz", False),
        ("100/160 (0xec72)", 100, 160, "5 GHz", True),
        ("36l", 36, 40, "5 GHz", False),
        ("6g37/160 (0x6f2f)", 37, 160, "6 GHz", False),
        ("37/160 (0xaf2f)", 37, 160, "6 GHz", False),  # 6 GHz told apart by the chanspec band bits
    ],
)
def test_parse_chanspec(text, channel, width, band, dfs):
    cs = parsers.parse_chanspec(text)
    assert (cs.channel, cs.width_mhz, cs.band, cs.dfs) == (channel, width, band, dfs)


def test_radio_sections():
    snap = parsers.parse_wifi_snapshot(fixture("wifi_snapshot.txt"))
    eth4 = snap.radios["eth4"]
    assert eth4.chanspec.raw == "3" and eth4.noise_dbm == -87
    assert eth4.chanim["obss"] == 56 and eth4.chanim["idle"] == 32 and "knoise" not in eth4.chanim
    assert snap.radios["eth5"].noise_dbm is None and snap.radios["eth6"].chanim == {}
    assert parsers.parse_chanspec("wl: Unsupported") is None
    assert parsers.parse_chanim_stats("chanspec tx idle\n0x1003 5") == {}


def test_security_parsers():
    rules = parsers.parse_vts_rulelist("<NAS>8443>192.168.50.20>443>TCP><junk><Game>27015:27030>192.168.50.60>>BOTH>")
    assert [(r.name, r.ext_port, r.ip, r.int_port, r.proto) for r in rules] == [
        ("NAS", "8443", "192.168.50.20", "443", "TCP"),
        ("Game", "27015:27030", "192.168.50.60", "27015:27030", "BOTH"),
    ]
    sec = parsers.section_map(fixture("security_snapshot.txt"))
    maps = parsers.parse_upnp_leases(sec["upnp"])
    assert [(m.proto, m.ext_port, m.ip, m.desc) for m in maps] == [
        ("UDP", "3074", "192.168.50.60", "Xbox"),
        ("TCP", "32400", "192.168.50.20", "Plex Media Server"),
    ]
    (c,) = parsers.parse_openvpn_status(sec["openvpn 1"])
    assert (c.name, c.real_address, c.virtual_address, c.rx_bytes, c.tx_bytes, c.since) == (
        "laptop", "203.0.113.7", "10.8.0.2", 123456, 654321, 1794457200,
    )  # fmt: skip
    assert parsers.parse_openvpn_status(sec["openvpn 2"]) == []
    peers = parsers.parse_wg(sec["wg_handshakes"], sec["wg_transfer"])
    assert [(p.iface, p.handshake, p.rx_bytes) for p in peers] == [("wgs1", 1794460190, 1000), ("wgs1", 0, 0)]


def test_config_hash():
    assert parsers.parse_config_hash("97377d43e9aaedc8a08b1b743f0c5080  -\n4020\n") == (
        "97377d43e9aaedc8a08b1b743f0c5080", 4020,
    )  # fmt: skip
    assert parsers.parse_config_hash("") is None and parsers.parse_config_hash("nvram: not found") is None
    # Volatile keys are left out; real settings are kept.
    vol = re.compile(commands.CONFIG_VOLATILE_KEYS)
    for key in (
        "sys_uptime_now",
        "wan0_expires",
        "cfg_device_list",
        "wan0_state_t",
        "login_timestamp",
        "webs_state_info",
        "wl0.1_expire",
        "wan0_ipaddr",
    ):
        assert vol.match(f"{key}=x"), key
    for key in ("wl0_ssid", "wl0_wpa_psk", "vts_rulelist", "sshd_enable", "time_zone", "filter_lw_time_x"):
        assert not vol.match(f"{key}=x"), key


def test_syslog_events():
    lines = fixture("syslog.txt").splitlines()
    counts = parsers.count_syslog_events(lines)
    assert counts["wifi_connect"] == 1 and counts["wifi_disconnect"] == 1 and counts["band_steer"] == 1
    assert counts["ssh_login_key"] == 1 and counts["ssh_login_password"] == 1 and counts["dfs_radar"] == 0
    assert sum(counts.values()) == 11  # Auth and "determine candidate" lines aren't events
    assert parsers.new_syslog_lines("a\nb\nc", None) == ([], "c", False)
    assert parsers.new_syslog_lines("a\nb\nc", "b") == (["c"], "c", False)
    assert parsers.new_syslog_lines("x\ny", "b") == (["x", "y"], "y", True)
    assert parsers.new_syslog_lines("", "b") == ([], "b", False)


def test_parse_port_status():
    ports = parsers.parse_port_status((FIX / "port_status.json").read_text())
    assert len(ports) == 16  # 4 nodes x (W0, L1-L3); USB left out
    w0 = ports[-1]
    assert (w0.node_mac, w0.port, w0.up, w0.link_mbps, w0.max_mbps) == ("04:D9:F5:AA:BB:04", "W0", True, 1000, 2500)
    assert parsers.parse_port_status("") == []
    assert parsers.parse_port_status("not json") is None
    assert parsers.parse_port_status('{"node_info": {}}') is None


def test_node_aliases():
    assert parsers.parse_node_aliases((FIX / "node_aliases.txt").read_text()) == {
        "04:D9:F5:AA:BB:02": "Office",
        "04:D9:F5:AA:BB:03": 'Living "Room"',
    }
    with pytest.raises(ValueError):
        commands.node_aliases(["04:D9:F5:AA:BB:02; reboot"])


def test_parse_bridge_fdb():
    fdb = parsers.parse_bridge_fdb((FIX / "bridge_fdb.txt").read_text())
    assert fdb == {
        "eth2": ["00:11:32:AA:00:01"],  # the bridge's own address (is local = yes) is left out
        "eth3": ["04:D9:F5:AA:BB:02", "B8:27:EB:00:00:05", "D0:50:99:00:00:09"],
        "wl0.1": ["5E:11:22:33:44:55"],
    }
    assert parsers.parse_bridge_fdb("") == {}


def test_parse_acs_snapshot():
    acs = parsers.parse_acs_snapshot((FIX / "acs_snapshot.txt").read_text())
    assert set(acs) == {"eth4", "eth5"}  # eth6 printed nothing
    bss, chanim = acs["eth4"]
    assert bss[1] == 12 and bss[6] == 7 and bss[11] == 2
    assert chanim[11] == {"obss": 7.0, "txop": 9.0}
    assert acs["eth5"][1][100] == {"obss": 0.0, "txop": 91.0}
    over = parsers.overlapping_networks("2.4 GHz", bss)
    assert (over[1], over[6], over[9], over[11]) == (16, 13, 13, 4)
    assert parsers.overlapping_networks("5 GHz", acs["eth5"][0]) == {100: 3, 104: 4}


def test_suggest_channel():
    assert parsers.suggest_channel("2.4 GHz", {1: 16, 6: 13, 9: 13, 11: 4}, {}) == (11, 4)
    # Tie on networks: less neighbour airtime wins.
    assert parsers.suggest_channel("5 GHz", {36: 2, 40: 2}, {36: {"obss": 9.0}, 40: {"obss": 1.0}}) == (40, 2)
    assert parsers.suggest_channel("2.4 GHz", {9: 3}, {}) is None
    # Ties: stay put, else avoid DFS.
    assert parsers.suggest_channel("5 GHz", {36: 3, 44: 3}, {36: {"obss": 0.0}, 44: {"obss": 9.0}}, 44) == (44, 3)
    assert parsers.suggest_channel("5 GHz", {104: 0, 173: 0}, {}, 165) == (173, 0)
