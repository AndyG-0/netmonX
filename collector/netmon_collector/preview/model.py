"""Plausible home-network measurements, as pure functions of time (for preview copies only).

Every value depends only on its arguments, so the live stand-ins (`fakes`) and the history seed (`seed`) draw the
same curves and meet without a jump. Addresses are documentation ranges, matching dev/fake-router.

The shape: quiet nights, a busy evening, an ISP that's a bit congested on some evenings, and a short WAN outage
every few days, so the uptime, loss and latency panels and the ISP report card have something to show.
"""

from __future__ import annotations

import hashlib
import math

DAY = 86400.0
# The demo household's clock (US Central, standard time). Only shifts when the evening peak happens.
LOCAL_OFFSET_S = -6 * 3600

# Base round-trip time in ms for each probe target. The ISP gateway matches dev/fake-router's FAKE_NETWORK
# (203.0.113.1); the router itself answers from the LAN.
GATEWAY = "203.0.113.1"
_BASE_RTT_MS = {GATEWAY: 7.0, "1.1.1.1": 11.0, "8.8.8.8": 14.0, "9.9.9.9": 16.0}
LAN_RTT_MS = 0.8
DEFAULT_RTT_MS = 18.0

# (hour of day, how busy 0..1): night, morning, working day, evening peak.
_BUSY = [(0, 0.15), (3, 0.03), (6, 0.05), (8, 0.35), (12, 0.3), (17, 0.45), (20, 1.0), (22, 0.8), (24, 0.15)]

PLAN_DOWN_BITS = 1000e6
PLAN_UP_BITS = 50e6
SPEEDTEST_EVERY_S = 7200.0  # Speedtest Tracker's default schedule: every 2 hours


def noise(key: str, t: float, step: float = 60.0) -> float:
    """Uniform in [0, 1), fixed for each (key, time bucket of `step` seconds)."""
    h = hashlib.blake2b(f"{key}|{int(t // step)}".encode(), digest_size=8).digest()
    return int.from_bytes(h, "big") / 2**64


def busy(t: float) -> float:
    """How busy the household (and the ISP's neighbourhood) is at time t: 0 at 3 am, 1 at the 8 pm peak."""
    hour = ((t + LOCAL_OFFSET_S) % DAY) / 3600
    for (h0, v0), (h1, v1) in zip(_BUSY, _BUSY[1:], strict=False):
        if h0 <= hour <= h1:
            return v0 + (v1 - v0) * (hour - h0) / (h1 - h0)
    return _BUSY[0][1]


def congested(t: float) -> bool:
    """Roughly two evenings in five, the ISP's local segment is congested."""
    return noise("congested", t, DAY) < 0.4


def outage(t: float) -> bool:
    """A WAN outage of 4 to 20 minutes on about one day in three, at a random time of that day."""
    day = math.floor(t / DAY)
    if noise("outage", day * DAY, DAY) >= 0.33:
        return False
    start = day * DAY + 3600 + noise("outage-start", day * DAY, DAY) * 21 * 3600
    length = 240 + noise("outage-length", day * DAY, DAY) * 960
    return start <= t < start + length


def load(t: float) -> float:
    """Extra latency factor from load: 1 when quiet, up to ~1.9 on a congested evening."""
    return 1 + busy(t) * (0.9 if congested(t) else 0.15)


def host_of(target: str) -> str:
    """The host in a probe target: `1.1.1.1:53` and `https://example.com/x` -> `1.1.1.1`, `example.com`."""
    host = target.split("://")[-1].split("/")[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def base_rtt_ms(target: str) -> float:
    host = host_of(target)
    if host in _BASE_RTT_MS:
        return _BASE_RTT_MS[host]
    if host.startswith("192.0.2.") or host in ("router", "localhost"):
        return LAN_RTT_MS
    return DEFAULT_RTT_MS


def is_lan(target: str) -> bool:
    return base_rtt_ms(target) == LAN_RTT_MS


def rtt_ms(target: str, t: float, step: float = 60.0) -> float | None:
    """Round-trip time to target at t; None when the packet is lost (or the WAN is down)."""
    lan = is_lan(target)
    if not lan and outage(t):
        return None
    if noise(f"loss|{target}", t, step) < loss_ratio(t, lan=lan):
        return None
    base = base_rtt_ms(target)
    if lan:
        return base * (0.7 + 0.6 * noise(f"rtt|{target}", t, step))
    spike = 25 * noise(f"spikeh|{target}", t, step) if noise(f"spike|{target}", t, step) < 0.02 else 0.0
    return base * load(t) + 3 * noise(f"rtt|{target}", t, step) + spike


def loss_ratio(t: float, lan: bool = False) -> float:
    """Packet loss to internet targets: a trace normally, more on congested evenings, all of it in an outage."""
    if lan:
        return 0.0
    if outage(t):
        return 1.0
    return 0.002 + (0.02 * busy(t) if congested(t) else 0.0)


def jitter_ms(target: str, t: float) -> float:
    return 0.3 + 2.5 * busy(t) * (1.5 if congested(t) else 0.5) + noise(f"jit|{target}", t)


def wan_rx_bytes_per_s(t: float) -> float:
    """Average download traffic: ~0.3 MB/s at night, ~9 MB/s (72 Mbit/s) at the evening peak."""
    if outage(t):
        return 0.0
    return 3e5 + 8.7e6 * busy(t) * (0.7 + 0.6 * noise("wan-rx", t, 300))


def wan_tx_bytes_per_s(t: float) -> float:
    return 0.12 * wan_rx_bytes_per_s(t) + (4e4 if not outage(t) else 0.0)


def speedtest_slot(t: float) -> int:
    """Index of the most recent speed test at or before t."""
    return int(t // SPEEDTEST_EVERY_S)


def speedtest_result(slot: int) -> dict[str, float]:
    """The speed test run at the start of `slot`: what Speedtest Tracker exports for it."""
    t = slot * SPEEDTEST_EVERY_S
    b = busy(t) if congested(t) else 0.2 * busy(t)
    ping = _BASE_RTT_MS["1.1.1.1"] + 2 * noise("st-ping", t, SPEEDTEST_EVERY_S)
    return {
        "download_bits": PLAN_DOWN_BITS * (0.94 - 0.4 * b) * (0.97 + 0.05 * noise("st-down", t, SPEEDTEST_EVERY_S)),
        "upload_bits": PLAN_UP_BITS * (0.93 - 0.15 * b) * (0.97 + 0.05 * noise("st-up", t, SPEEDTEST_EVERY_S)),
        "ping_ms": ping,
        "download_latency_iqm_ms": ping + 9 + 45 * b,
        "upload_latency_iqm_ms": ping + 14 + 60 * b,
    }
