"""Which DHCP servers answer on the home network (SEC-03).

Broadcasts one DISCOVER, as any device does when it joins, and collects the offers. No offer is accepted, so no
address is taken. Method from ``homelab-unified``.
"""
from __future__ import annotations

import ipaddress
import secrets
import socket
import struct
import sys
import time
from typing import Any

MAC = bytes.fromhex("024d4c444350")        # made up and always the same, so servers don't hold an address per check
MAGIC = b"\x63\x82\x53\x63"


def discover(xid: int) -> bytes:
    head = struct.pack(">BBBBIHH", 1, 1, 6, 0, xid, 0, 0x8000)          # 0x8000: answer by broadcast
    return head + bytes(16) + MAC + bytes(10 + 64 + 128) + MAGIC + b"\x35\x01\x01" + b"\x37\x03\x01\x03\x06" + b"\xff"


def parse_offer(data: bytes, xid: int) -> dict[str, Any] | None:
    """{"router", "dns"} the server hands out, or None when this isn't an offer for us."""
    if len(data) < 240 or data[0] != 2 or data[4:8] != xid.to_bytes(4, "big") or data[236:240] != MAGIC:
        return None
    opts, i = {}, 240
    while i + 1 < len(data) and data[i] != 255:
        if data[i] == 0:
            i += 1
            continue
        opts[data[i]] = data[i + 2:i + 2 + data[i + 1]]
        i += 2 + data[i + 1]
    if opts.get(53) != b"\x02":
        return None

    def ips(v: bytes) -> list[str]:
        return [str(ipaddress.IPv4Address(v[k:k + 4])) for k in range(0, len(v) - 3, 4)]
    return {"router": ips(opts.get(3, b"")), "dns": ips(opts.get(6, b""))}


def local_address(towards: str) -> str:
    """This computer's address on the network that has ``towards`` (nothing is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((towards, 9))
        return s.getsockname()[0]


def _interface(address: str) -> str | None:
    import fcntl
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for _, name in socket.if_nameindex():
            try:
                raw = fcntl.ioctl(s, 0x8915, struct.pack("256s", name.encode()[:15]))      # SIOCGIFADDR
            except OSError:
                continue
            if socket.inet_ntoa(raw[20:24]) == address:
                return name
    return None


def find_servers(router: str, seconds: float = 4.0) -> list[dict[str, Any]]:
    """Every DHCP server that offers an address: [{"ip", "router", "dns"}]. OSError when the check can't run.

    Tied to the home network's adapter: virtual ones (Hyper-V, Docker) have DHCP servers of their own.
    """
    here = local_address(router)
    xid = secrets.randbits(32)
    found: dict[str, dict[str, Any]] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)        # the computer's own DHCP client has port 68 too
        if sys.platform == "win32":
            s.bind((here, 68))
        else:
            if name := _interface(here):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, name.encode())
            s.bind(("", 68))
        s.sendto(discover(xid), ("255.255.255.255", 67))
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            s.settimeout(left)
            try:
                data, addr = s.recvfrom(2048)
            except TimeoutError:
                break
            if offer := parse_offer(data, xid):
                found[addr[0]] = {"ip": addr[0], **offer}
    return list(found.values())
