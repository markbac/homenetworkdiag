"""The home's Thread networks and Matter devices, from what they announce by mDNS (D-53). Listen-and-ask only.

A Thread device has no address of MeshLens's kind: it is reached by IPv6 through a border router, which announces it.
"""
from __future__ import annotations

import ipaddress
import re
from typing import Any, NamedTuple

KEPT = ("_meshcop._udp", "_matter._tcp")


class Record(NamedTuple):
    service: str
    instance: str
    host: str
    addresses: list[str]
    txt: dict[bytes, bytes | None]


def _text(v: bytes | str | None) -> str:
    if isinstance(v, bytes):
        v = v.decode(errors="replace")
    return " ".join("".join(c if c.isprintable() else " " for c in v or "").split())[:60]


def _ips(r: Record) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    out = []
    for a in r.addresses:
        try:
            out.append(ipaddress.ip_address(a.split("%")[0]))
        except ValueError:
            pass
    return out


def _range(omr: bytes | None) -> ipaddress.IPv6Network | None:
    """The addresses a border router gives to Thread devices: one byte of length, then that many bits."""
    if not omr or not 1 <= omr[0] <= 128 or len(omr) - 1 < (omr[0] + 7) // 8:
        return None
    return ipaddress.ip_network((omr[1:17].ljust(16, b"\0"), omr[0]), strict=False)


def _v4(r: Record) -> str:
    return next((str(a) for a in _ips(r) if a.version == 4), "")


def read(records: list[Record]) -> dict[str, Any]:
    """{thread: networks with their border routers, matter: one entry per device}."""
    nets: dict[tuple[str, str], dict[str, Any]] = {}
    parts: dict[tuple[str, str], set[bytes]] = {}
    ranges = []
    for r in sorted((r for r in records if r.service == "_meshcop._udp"), key=lambda r: r.instance):
        key = (_text(r.txt.get(b"nn")), (r.txt.get(b"xp") or b"").hex()[:16])
        net = nets.setdefault(key, {"name": key[0], "id": key[1], "split": False, "border_routers": []})
        net["border_routers"].append({"name": _text(r.instance), "vendor": _text(r.txt.get(b"vn")), "model": _text(r.txt.get(b"mn")),
                                      "version": _text(r.txt.get(b"tv")), "address": _v4(r)})
        if r.txt.get(b"pt"):
            parts.setdefault(key, set()).add(r.txt[b"pt"])
        net["split"] = len(parts.get(key, ())) > 1    # its border routers can't reach each other over Thread
        if (omr := _range(r.txt.get(b"omr"))) is not None:
            ranges.append(omr)

    matter: dict[str, dict[str, Any]] = {}
    for r in sorted((r for r in records if r.service == "_matter._tcp" and r.host), key=lambda r: (r.host, r.instance)):
        ips = _ips(r)
        # Thread devices call themselves by their 8-byte radio address, others usually by their 6-byte MAC.
        thread = any(a in n for a in ips for n in ranges if a.version == 6) or (
            bool(ips) and not _v4(r) and re.fullmatch(r"[0-9A-Fa-f]{16}", r.host) is not None)
        matter.setdefault(r.host, {"host": _text(r.host), "address": _v4(r), "over": "Thread" if thread else "Wi-Fi or Ethernet"})
    return {"thread": list(nets.values()), "matter": list(matter.values())}
