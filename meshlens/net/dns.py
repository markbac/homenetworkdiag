"""DNS response time and failures (ISP-02): one small lookup per server, timed.

Always the same well-known name, so nothing about the household is sent. A DNS server answers it from memory
most of the time, which is what devices see for the names they use all day.
"""
from __future__ import annotations

import secrets
import socket
import struct
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from .icmp import Reply

NAME = "example.com"
PUBLIC = "1.1.1.1"             # for comparison: is it our DNS server, or the internet?
INTERVAL_S = 15
SERVFAIL, REFUSED = 2, 5


def query(name: str, tid: int) -> bytes:
    labels = b"".join(bytes([len(x)]) + x.encode() for x in name.split("."))
    return struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0) + labels + b"\0" + struct.pack(">HH", 1, 1)


def probe(target: str, timeout_ms: int = 1000, port: int = 53) -> Reply:
    """Look NAME up at ``dns:<server>``. No answer, "server failed" and "refused" all count as failures."""
    tid = secrets.randbelow(65536)
    try:
        family, _, _, _, addr = socket.getaddrinfo(target.removeprefix("dns:"), port, type=socket.SOCK_DGRAM)[0]
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.connect(addr)             # only answers from this server are received
            t0 = time.perf_counter()
            s.send(query(NAME, tid))
            while (left := timeout_ms / 1000 - (time.perf_counter() - t0)) > 0:
                s.settimeout(left)
                data = s.recv(2048)
                if len(data) >= 12 and data[:2] == tid.to_bytes(2, "big"):
                    ok = data[3] & 15 not in (SERVFAIL, REFUSED)
                    return Reply(ok, round((time.perf_counter() - t0) * 1000, 2) if ok else None)
    except OSError:
        pass
    return Reply(False)


def monitor_cfg(cfg) -> SimpleNamespace:
    """The part of the settings PingMonitor needs."""
    return SimpleNamespace(enabled=cfg.monitor.enabled and cfg.monitor.dns_checks, interval_seconds=INTERVAL_S)


def targets(cfg) -> list[dict[str, Any]]:
    """The home's DNS servers (Settings → Network; the router if none), Pi-hole, and a public one to compare with."""
    servers = {s: s for s in cfg.network.dns_servers if "/" not in s} or {cfg.router.host: "Router"}
    if cfg.pihole.enabled and (host := urlsplit(cfg.pihole.url).hostname):
        servers[host] = "Pi-hole"
    out = [{"target": f"dns:{s}", "kind": "dns", "label": f"DNS: {label}"} for s, label in servers.items()]
    if PUBLIC not in servers:
        out.append({"target": f"dns:{PUBLIC}", "kind": "dns_public", "label": f"DNS: public ({PUBLIC})"})
    return out
