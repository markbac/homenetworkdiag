"""Issue rules for the services every device depends on: DNS, DHCP and one address per device.

Inputs (all optional) in ``net``: ``pings`` (ping_minutes rows, DNS checks included), ``dns_usage`` (db.dns_usage),
``inventory`` (inventory events), ``units``, ``router_ip``, ``pihole_ip``.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Any

from .analysis import _issue
from .analysis_net import _hm
from .names import display_name

DNS_FAIL_PCT = 2.0
DNS_BAD_MINUTES = 5          # minutes in which at least half the lookups failed
DNS_SLOW_MS = 100
DNS_SLOW_SHARE = 0.1         # of the minutes measured, and at least 10 of them
DNS_BUSY_HOUR = 1000         # lookups in an hour worth mentioning, when it is also 3x the device's busy hours
DNS_FLOOD_HOUR = 10000       # whatever is usual


def _failed(rows: list[dict[str, Any]]) -> float | None:
    sent = sum(r["sent"] or 0 for r in rows)
    return round(100 * sum(r["lost"] or 0 for r in rows) / sent, 1) if sent else None


def _dns_health(pings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    half_lost = lambda r: (r["sent"] or 0) > 0 and (r["lost"] or 0) * 2 >= r["sent"]
    # A minute in which this computer couldn't reach the router or the internet says nothing about DNS.
    down: set[int] = set()
    for kind in ("router", "internet"):
        per: dict[int, list[bool]] = defaultdict(list)
        for r in pings:
            if r["kind"] == kind:
                per[int(r["ts"] // 60)].append(half_lost(r))
        down |= {m for m, lost in per.items() if all(lost)}
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    public: list[dict[str, Any]] = []
    for r in pings:
        if int(r["ts"] // 60) in down:
            continue
        if r["kind"] == "dns":
            by[r["target"]].append(r)
        elif r["kind"] == "dns_public":
            public.append(r)
    pub = _failed(public)
    for target, rows in by.items():
        if sum(r["sent"] or 0 for r in rows) < 60:
            continue
        rows.sort(key=lambda r: r["ts"])
        server, name = target.removeprefix("dns:"), (rows[-1]["label"] or target).removeprefix("DNS: ")
        who = name if server in name else f"{name} ({server})"
        failed, bad = _failed(rows) or 0, [r["ts"] for r in rows if half_lost(r)]
        # Many homes block other DNS servers on purpose, so a public one that never answers is no comparison.
        compare = f" The public server failed {pub}% in the same time." if pub is not None and pub < 95 else ""
        upstream = bool(compare) and pub >= failed / 2
        if failed >= DNS_FAIL_PCT or len(bad) >= DNS_BAD_MINUTES:
            out.append(_issue(
                "dns_failing", "high" if failed >= 10 or len(bad) >= 30 else "medium", "network", target,
                f"DNS lookups fail at {who}",
                f"{failed}% of test lookups failed" + (f", including {len(bad)} minutes when most did (last {_hm(bad[-1])})" if bad else "")
                + "; the router and the internet answered pings at those times." + compare,
                "Every app looks names up before it connects, so when this fails, pages and apps hang or say there is no internet "
                "although Wi-Fi is fine. " + ("A public server failed as well, which points beyond your own server: the line or the ISP."
                                             if upstream else "Other servers did better, so it is this server or its connection."),
                [f"Restart {name}, and check it isn't overloaded or on weak Wi-Fi (a DNS server should be on a cable).",
                 "If it is a Pi-hole, look at its Diagnosis page and try another upstream DNS server.",
                 "Give the router a second DNS server of the same kind, so one can restart without the house noticing."],
                rows[0]["ts"], bad[-1] if bad else rows[-1]["ts"]))
            continue
        slow = [r["ts"] for r in rows if (r["avg_ms"] or 0) >= DNS_SLOW_MS]
        near = [r["p95_ms"] for r in pings if r["kind"] == "router" and r.get("p95_ms") is not None]
        if len(slow) >= max(10, DNS_SLOW_SHARE * len(rows)) and (not near or statistics.median(near) < 25):
            avg = round(statistics.median(r["avg_ms"] for r in rows if r["avg_ms"] is not None))
            out.append(_issue(
                "dns_slow", "medium", "network", target, f"DNS is slow at {who}",
                f"Lookups took over {DNS_SLOW_MS} ms in {len(slow)} of {len(rows)} minutes (last {_hm(slow[-1])}); typical {avg} ms.",
                "A page can need dozens of lookups, so a slow DNS server makes everything feel slow to start, while speed tests look "
                "fine. A server at home normally answers in a few milliseconds.",
                [f"Check {name}'s load and connection (a cable rather than Wi-Fi).",
                 "Try a faster upstream DNS server in its settings."], rows[0]["ts"], slow[-1]))
    return out


def _dns_busy(net: dict[str, Any], devs: dict[str, dict[str, Any]], unit_macs: set[str], now: float) -> list[dict[str, Any]]:
    out = []
    for u in net.get("dns_usage") or []:
        # Lookups passed on by the router or a mesh unit are the whole house's, not one device's.
        if not u["mac"] or u["mac"] in unit_macs or u["ip"] in (net.get("router_ip"), net.get("pihole_ip")):
            continue
        n, past = u["last_hour"], sorted(u["hourly"])
        usual = past[int(0.95 * (len(past) - 1))] if len(past) >= 24 else None
        flood = n >= DNS_FLOOD_HOUR
        if not flood and not (usual is not None and n >= DNS_BUSY_HOUR and n >= 3 * usual):
            continue
        name = display_name(devs.get(u["mac"]) or {}, u["mac"])
        out.append(_issue(
            "dns_busy", "medium" if flood else "low", "device", u["mac"], f"{name} is making far more DNS lookups than usual"
            if usual is not None and n >= 3 * usual else f"{name} is flooding your DNS server",
            f"{n:,} lookups in the last hour" + (f"; its busy hours are usually around {usual:,}." if usual is not None else "."),
            "A device that can't reach something keeps asking for it, sometimes many times a second: often a blocked or closed-down "
            "service, a lost internet connection, or an app stuck in a loop. It loads the DNS server for everyone.",
            ["Restart the device or update its app.",
             "See what it asks for in Pi-hole's Query Log (filter by this device). If it is a blocked name it needs, allow it."],
            now - 3600, now))
    return out


def _dhcp(net: dict[str, Any], devs: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in net.get("inventory") or []:
        if e["kind"] == "rogue_dhcp":
            by[e["detail"]["ip"]].append(e)
    for ip, es in by.items():
        es.sort(key=lambda e: e["ts"])
        last = es[-1]
        d = devs.get(last["mac"]) if last["mac"] else None
        name = f"{display_name(d, last['mac'])} ({ip})" if d else ip
        gives = [f"{what} {', '.join(last['detail'][k])}" for k, what in (("router", "router"), ("dns", "DNS server"))
                 if last["detail"].get(k)]
        out.append(_issue(
            "rogue_dhcp", "high", "network", ip, f"A second DHCP server is handing out addresses: {name}",
            f"It answered {len(es)} of the hourly checks, last {_hm(last['ts'])}"
            + (f", telling devices to use {' and '.join(gives)}." if gives else "."),
            "Devices take the first answer they get. Those that get this one can end up with a wrong address, router or DNS server: "
            "connected, but with no internet or cut off from the rest of the house, and it changes each time they rejoin.",
            ["Usually a second router, or an extender or powerline Wi-Fi unit left in router mode: turn its DHCP server off "
             "(or set it to access point mode), then restart the affected devices.",
             "If you run this one on purpose, for example in Pi-hole, add its address under Settings → Network → "
             "Other DHCP servers you run. Two should not serve the same network."],
            es[0]["ts"], last["ts"], count=len(es)))
    return out


def _addresses(net: dict[str, Any], devs: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in net.get("inventory") or []:
        if e["kind"] == "address_moved":
            by[e["detail"]["ip"]].append(e)
    nm = lambda m: display_name(devs.get(m) or {}, m)
    for ip, es in by.items():
        es.sort(key=lambda e: e["ts"])
        back, seen = 0, {es[0]["detail"]["from"]}
        for e in es:
            back += e["mac"] in seen
            seen.add(e["mac"])
        a, b = es[-1]["detail"]["from"], es[-1]["mac"]
        who = " and ".join(f"{nm(m)} ({m})" if nm(m) != m else m for m in (a, b))
        if ip == net.get("router_ip"):
            out.append(_issue(
                "router_address_conflict", "high" if back else "medium", "network", ip,
                "Another device answers for the router's address" if back else "The router's address moved to different hardware",
                f"{ip} was answered by {who}; {len(es)} change{'s' if len(es) > 1 else ''}, last {_hm(es[-1]['ts'])}.",
                "Everything sent to the internet goes to this address. If something else answers for it, devices lose their connection "
                "at random. It is nearly always a second router or extender set to the same address; rarely, a device that is "
                "deliberately listening in.",
                ["If you have just replaced the router (or this computer changed network), this is expected and clears within a day.",
                 f"Otherwise find {nm(b)} in Devices, unplug it, and see whether the problem stops. Then give it another address."],
                es[0]["ts"], es[-1]["ts"], count=len(es)))
        # An address given to another device once is normal. Going back and forth means both are using it.
        elif back >= 2 and nm(a) != nm(b):
            out.append(_issue(
                "address_conflict", "high", "network", ip, f"Two devices are using the address {ip}",
                f"It went back and forth between {who} {len(es)} times, last {_hm(es[-1]['ts'])}.",
                "Two devices with one address take turns being reachable, so both drop out at random. Usually one has a fixed address "
                "set by hand that the router also gives out.",
                ["Set the one with the fixed address back to automatic (DHCP), and reserve an address for it on the router instead "
                 "(LAN → DHCP Server → Manual assignment).",
                 "Or move its fixed address outside the router's DHCP pool. Then restart both devices."],
                es[0]["ts"], es[-1]["ts"], count=len(es), devices=[a, b]))
    return out


def lan_issues(net: dict[str, Any], devs: dict[str, dict[str, Any]], now: float) -> list[dict[str, Any]]:
    unit_macs = {m for u in net.get("units") or [] for m in [u["mac"], *(u.get("macs") or [])]}
    return [*_dns_health(net.get("pings") or []), *_dns_busy(net, devs, unit_macs, now), *_dhcp(net, devs), *_addresses(net, devs)]
