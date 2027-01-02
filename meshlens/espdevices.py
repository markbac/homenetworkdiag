"""What MeshLens makes of the ESP32 devices in ESP Fleet: the weak-router issue and the ESP devices page (D-54). Pure functions."""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

from .hostpc import own_unit
from .names import display_name

GAIN = 10                # dB. The EspFleet library itself only moves for this much, so less is no fault
LASTING = 1800           # it looks for a stronger router every 10 minutes, so after this moving doesn't work
GAP = 900                # readings further apart than this don't show that it lasted
ONLINE = 600
ZIGBEE = range(11, 27)


def _name(d: dict[str, Any], dev: dict[str, Any] | None) -> str:
    return (dev or {}).get("user_name") or d.get("name") or display_name(dev, d["mac"])


def issues(net: dict[str, Any], devs: dict[str, dict[str, Any]], now: float) -> list[dict[str, Any]]:
    from .analysis import _dur, _issue
    cfg, units, names = net.get("analysis_cfg"), net.get("units") or [], net.get("unit_names") or {}
    known = net.get("esp_devices") or {}
    if not cfg or not known:
        return []
    margin = max(GAIN, cfg.sticky_margin_db)
    runs: dict[str, list[list[dict[str, Any]]]] = defaultdict(list)
    last: dict[str, dict[str, Any]] = {}
    for s in net.get("esp_samples") or []:
        mac, before = s["mac"], last.get(s["mac"])
        bad = s["better_rssi"] is not None and s["here_rssi"] is not None and s["here_rssi"] <= cfg.weak_rssi_dbm \
            and s["better_rssi"] - s["here_rssi"] >= margin
        if bad:
            if before and runs[mac] and runs[mac][-1][-1] is before and s["bssid"] == before["bssid"] and s["ts"] - before["ts"] <= GAP:
                runs[mac][-1].append(s)
            else:
                runs[mac].append([s])
        last[mac] = s

    def unit(bssid: str) -> str:
        u = own_unit(bssid, units)
        return names.get(u, u) if u else bssid

    out = []
    for mac, rs in runs.items():
        rs = [r for r in rs if r[-1]["ts"] - r[0]["ts"] >= LASTING]
        if not rs or mac not in known:
            continue
        run = rs[-1]
        s = run[-1]
        name, here, there = _name(known[mac], devs.get(mac)), unit(s["bssid"]), unit(s["better_bssid"])
        out.append(_issue(
            "weak_router", "medium", "device", mac, f"{name} stays on a weak router",
            f"It was on {here} at {s['here_rssi']} dBm for {_dur(s['ts'] - run[0]['ts'])}, although it heard {there} at "
            f"{s['better_rssi']} dBm. Measured by the device itself.",
            "These devices look for a stronger router every 10 minutes and move by themselves. This one didn't: its own job may "
            f"keep the radio busy, or {there} doesn't let it join.",
            ["Restart the device: it joins the strongest router it hears.",
             f"If it comes back to {here}, check in the ASUS app that it isn't bound to that unit.",
             "If it keeps happening, its firmware may not be letting the EspFleet library use Wi-Fi (fleet_radio_free)."],
            run[0]["ts"], s["ts"], count=len(rs)))
    return out


def overlaps(zigbee: int, wifi: int) -> bool:
    """Does a 20 MHz wide 2.4 GHz Wi-Fi channel cover this Zigbee or Thread channel?"""
    return abs((2405 + 5 * (zigbee - 11)) - (2484 if wifi == 14 else 2407 + 5 * wifi)) <= 11


def probe_of(mac: str, probes: Iterable[dict[str, Any]]) -> str | None:
    """The probe that is this same device: its name ends in the last half of the MAC (c5-0a0b0c)."""
    end = "-" + mac.replace(":", "")[-6:]
    return next((p["id"] for p in probes if p["id"].lower().endswith(end)), None)


def view(known: dict[str, dict[str, Any]], units: list[dict[str, Any]], devices: list[dict[str, Any]], probes: list[dict[str, Any]],
         events: list[dict[str, Any]], air: list[dict[str, Any]], now: float) -> dict[str, Any]:
    """Everything the ESP devices page shows. ``events``: a day of them. ``air``: access points heard lately (PC and probes)."""
    unames = {u["mac"]: u.get("alias") or u.get("model") or u["mac"] for u in units}
    devs = {d["mac"]: d for d in devices}
    rooms = {p["id"]: p.get("room") for p in probes}

    def unit(bssid: str) -> str:
        u = own_unit(bssid, units) if bssid else None
        return unames.get(u, u) if u else bssid

    drops: dict[str, int] = defaultdict(int)
    rejoins: dict[str, int] = defaultdict(int)
    for e in events:
        if e["kind"] in ("fleet_drop", "fleet_rejoin") and e["ts"] >= now - 86400:
            (drops if e["kind"] == "fleet_drop" else rejoins)[e["mac"]] += e["detail"].get("count") or 0

    rows, heard = [], []
    noise: dict[int, int] = {}
    frames: dict[int, int] = defaultdict(int)
    nets: dict[tuple, dict[str, Any]] = {}
    for mac, d in known.items():
        dev, link, probe = devs.get(mac), d["link"], probe_of(mac, probes)
        name = _name(d, dev)
        place = (dev or {}).get("room") or rooms.get(probe) or name
        ch = d["channel"]
        rows.append({**{k: d[k] for k in ("mac", "ip", "project", "version", "library", "chip", "rssi", "channel", "uptime", "reset", "seen")},
                     "name": name, "place": place, "router": unit(d["bssid"]), "band": None if not ch else "2.4" if ch <= 14 else "5",
                     "online": now - d["seen"] < ONLINE, "probe": probe, "drops_24h": drops[mac], "rejoins_24h": rejoins[mac], "details": bool(link),
                     **{k: link.get(k) for k in ("joined_for", "drops", "drop_reason", "moves", "rejoins", "gateway_ms", "gateway_lost")}})
        cells: dict[str, dict[str, Any]] = {}
        for r in link.get("routers") or []:
            u = unit(r["bssid"])
            joined = r["bssid"] == d["bssid"] or bool(cells.get(u, {}).get("joined"))
            if u not in cells or r["rssi"] > cells[u]["rssi"]:
                cells[u] = {"rssi": r["rssi"], "channel": r["channel"]}
            cells[u]["joined"] = joined
        if cells:
            heard.append({"mac": mac, "place": place, "name": name, "at": link["routers_at"], "cells": cells})
        radio = d["radio"] or {}
        for c in radio.get("channels") or []:
            if c["noise"] is not None:
                noise[c["channel"]] = max(noise.get(c["channel"], -127), c["noise"])
            frames[c["channel"]] += c["frames"] or 0
        for n in radio.get("networks") or []:
            e = nets.setdefault((n["kind"], n["channel"], n["pan"]), {**n, "heard_by": []})
            e["name"] = e["name"] or n["name"]
            if n["rssi"] is not None and (e["rssi"] is None or n["rssi"] > e["rssi"]):
                e["rssi"] = n["rssi"]
            e["heard_by"].append(place)

    yours = {i["channel"] for u in units for i in (u.get("info") or {}).get("ifaces") or []
             if i.get("band") == "2.4" and isinstance(i.get("channel"), int) and not str(i.get("iface")).startswith("apcli")}
    others = {a["bssid"]: a["channel"] for a in air if a.get("band") == "2.4" and a.get("channel") and not own_unit(a["bssid"], units)}
    scans = [d["radio"]["at"] for d in known.values() if d["radio"]]
    rows.sort(key=lambda r: r["name"].lower())
    heard.sort(key=lambda r: r["place"].lower())
    return {"devices": rows, "heard": heard, "routers": sorted({u for h in heard for u in h["cells"]}),
            "zigbee": [{"channel": z, "noise": noise.get(z), "frames": frames.get(z, 0),
                        "networks": [n for k, n in nets.items() if k[1] == z],
                        "yours": sorted(c for c in yours if overlaps(z, c)),
                        "neighbours": sum(1 for c in others.values() if overlaps(z, c))} for z in ZIGBEE] if scans else [],
            "zigbee_at": max(scans, default=None), "wifi_surveyed": bool(air)}
