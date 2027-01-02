"""ESP Fleet: how the connection of each ESP32 is doing, seen from the device (D-54). Read-only.

The devices measure it themselves and send it to ESP Fleet with their check-ins, so nothing is asked of them here.
Events come from comparing a reading with the one before.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from typing import Any, Callable

import aiohttp

from .. import secrets
from ..hostpc import own_unit
from ..store import db

log = logging.getLogger("meshlens.espfleet")

TIMEOUT = aiohttp.ClientTimeout(total=15)
MOST = 1_000_000                       # bytes in an answer
MOST_DEVICES = 64
HEARD_FRESH = 1800                     # a list of routers older than this says nothing about now
UPTIME_WRAP = 2 ** 32 / 1000           # the devices count milliseconds in 32 bits: back to 0 after 49.7 days
MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


class Refused(RuntimeError):
    pass


async def fetch(url: str, key: str, verify: bool) -> Any:
    async with aiohttp.ClientSession(timeout=TIMEOUT) as s:
        async with s.get(url.rstrip("/") + "/api/connections", headers={"Authorization": f"Bearer {key}"},
                         ssl=None if verify else False, allow_redirects=False) as r:
            if r.status in (401, 403):
                raise Refused("ESP Fleet did not accept the key")
            if r.status != 200:
                raise ValueError(f"ESP Fleet answered {r.status}")
            body = bytearray()
            async for part in r.content.iter_chunked(65536):
                body += part
                if len(body) > MOST:
                    raise ValueError("the answer is too big")
            return json.loads(body)


# -------------------------------------------------------------------- only values that make sense

def _num(v: Any, lo: float, hi: float) -> float | int | None:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi else None


def _int(v: Any, lo: int, hi: int) -> int | None:
    n = _num(v, lo, hi)
    return None if n is None else int(n)


def _text(v: Any, most: int) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in v[:500]).split())[:most] if isinstance(v, str) else ""


def _mac(v: Any) -> str:
    return v.lower() if isinstance(v, str) and MAC.fullmatch(v.lower()) else ""


def _rows(v: Any, most: int) -> list[dict[str, Any]]:
    return [x for x in v if isinstance(x, dict)][:most] if isinstance(v, list) else []


def _link(v: Any, seen: float) -> dict[str, Any]:
    if not isinstance(v, dict):
        return {}
    age = _num(v.get("routers_age"), 0, 1e9)
    routers = [{"bssid": _mac(r.get("bssid")), "channel": _int(r.get("channel"), 1, 196), "rssi": _int(r.get("rssi"), -127, -1)}
               for r in _rows(v.get("routers"), 8)]
    return {"joined_for": _num(v.get("joined_for"), 0, 1e9), "drops": _int(v.get("drops"), 0, 2 ** 32),
            "drop_reason": _text(v.get("drop_reason"), 40), "moves": _int(v.get("moves"), 0, 2 ** 32), "rejoins": _int(v.get("rejoins"), 0, 2 ** 32),
            "gateway_ms": _num(v.get("gateway_ms"), 0, 60000), "gateway_lost": _num(v.get("gateway_lost"), 0, 100),
            "routers": [r for r in routers if r["bssid"] and r["rssi"] is not None] if age is not None else [],
            "routers_at": None if age is None else seen - age}


def _radio(v: Any, came: float) -> dict[str, Any] | None:
    """Its last scan for Zigbee and Thread, or None when it has no results."""
    age = _num(v.get("age"), 0, 1e9) if isinstance(v, dict) else None
    if age is None:
        return None
    channels = [{"channel": _int(c.get("channel"), 11, 26), "noise": _int(c.get("noise"), -127, 20), "frames": _int(c.get("frames"), 0, 2 ** 32)}
                for c in _rows(v.get("channels"), 16)]
    nets = [{"kind": n["kind"] if n.get("kind") in ("zigbee", "thread") else "unknown", "name": _text(n.get("name"), 32),
             "channel": _int(n.get("channel"), 11, 26), "pan": _text(n.get("pan"), 10), "id": _text(n.get("id"), 16),
             "rssi": _int(n.get("rssi"), -127, 20), "open": n.get("open") is True, "routers": _int(n.get("routers"), 0, 1000)}
            for n in _rows(v.get("networks"), 16)]
    return {"at": came - age, "channels": [c for c in channels if c["channel"]], "networks": [n for n in nets if n["channel"]],
            "matter": [{"host": _text(m.get("host"), 60), "homes": _int(m.get("homes"), 0, 1000)}
                       for m in _rows(v.get("matter"), 40) if _text(m.get("host"), 60)]}


def clean(v: Any, now: float) -> dict[str, Any] | None:
    """One device as ESP Fleet describes it, with what makes no sense left out; None when it can't be used at all."""
    if not isinstance(v, dict) or not isinstance(v.get("id"), str) or not re.fullmatch("[0-9a-f]{12}", v["id"]):
        return None
    age = _num(v.get("age"), 0, 1e9)
    if age is None:
        return None
    seen = now - age
    return {"mac": ":".join(v["id"][i:i + 2] for i in range(0, 12, 2)), "seen": seen,
            **{k: _text(v.get(k), most) for k, most in (("name", 40), ("project", 40), ("version", 20), ("chip", 12),
                                                        ("library", 20), ("ip", 45), ("reset", 40))},
            "uptime": _num(v.get("uptime"), 0, 1e10), "rssi": _int(v.get("rssi"), -127, -1), "bssid": _mac(v.get("bssid")),
            "channel": _int(v.get("channel"), 1, 196), "link": _link(v.get("link"), seen),
            "radio": _radio(v.get("radio"), now - (_num(v.get("radio_age"), 0, 1e9) or 0))}


# -------------------------------------------------------------------- what happened since the reading before

def restarted(was: dict[str, Any], d: dict[str, Any]) -> bool:
    if was["uptime"] is None or d["uptime"] is None:
        return False
    passed = d["seen"] - was["seen"]
    short = was["uptime"] + passed - d["uptime"]          # how far it is behind a device that kept running
    slack = 60 + passed * 0.01
    return short > slack and abs(short - max(1, round(short / UPTIME_WRAP)) * UPTIME_WRAP) > slack


def changes(was: dict[str, Any], d: dict[str, Any], unit_of: Callable[[str], str | None]) -> list[dict[str, Any]]:
    """Events between two readings of one device."""
    out: list[dict[str, Any]] = []
    here = unit_of(d["bssid"]) or d["bssid"]

    def add(kind: str, ts: float, detail: dict[str, Any]) -> None:
        key = hashlib.sha1(f"{d['mac']}|{kind}|{round(d['seen'])}".encode()).hexdigest()
        out.append({"ts": ts, "unit": here or d["mac"], "kind": kind, "mac": d["mac"], "iface": None, "detail": detail, "raw_hash": key})

    again = restarted(was, d)
    if again:
        add("fleet_restart", d["seen"] - d["uptime"], {"reason": d["reset"]})
    link, before = d["link"], was["link"]
    joined = link.get("joined_for")
    back = d["seen"] - joined if joined else d["seen"]    # when it was connected again
    back = back if was["seen"] < back else d["seen"]

    def more(key: str) -> int:
        """How much a counter grew. They start at 0 again when the device restarts."""
        if link.get(key) is None or (not again and before.get(key) is None):
            return 0
        return link[key] - (0 if again else before[key])

    if (new := more("drops")) > 0:
        add("fleet_drop", back, {"count": new, "reason": link["drop_reason"]})
    if (new := more("rejoins")) > 0:          # the device left by itself, so the library doesn't count these as drops
        add("fleet_rejoin", back, {"count": new})
    if was["bssid"] and d["bssid"]:
        there = unit_of(was["bssid"]) or was["bssid"]
        if there != here:
            add("fleet_router", back, {"from": there, "to": here,
                                       "moved": more("moves") > 0})
    return out


def sample(d: dict[str, Any], unit_of: Callable[[str], str | None]) -> dict[str, Any]:
    """The row kept for graphs and for the weak-router issue."""
    link = d["link"]
    at = link.get("routers_at")
    routers = link.get("routers", []) if at is not None and d["bssid"] and d["seen"] - at <= HEARD_FRESH else []
    mine = unit_of(d["bssid"]) or d["bssid"]
    others = [r for r in routers if (unit_of(r["bssid"]) or r["bssid"]) != mine]
    best = max(others, key=lambda r: r["rssi"], default=None)
    # From the same list when it is there, so both are measured in the same way.
    here = next((r["rssi"] for r in routers if r["bssid"] == d["bssid"]), d["rssi"])
    return {"ts": d["seen"], "mac": d["mac"], "rssi": d["rssi"], "bssid": d["bssid"], "channel": d["channel"], "uptime": d["uptime"],
            **{k: link.get(k) for k in ("gateway_ms", "gateway_lost", "drops", "moves", "rejoins")},
            "here_rssi": here if best else None, "better_bssid": best and best["bssid"], "better_rssi": best and best["rssi"]}


class EspFleetCollector:
    POLL_SECONDS = 300
    BACKOFF_SECONDS = 1800             # after a refused key

    def __init__(self, cfg_getter: Callable[[], Any], fetcher=fetch):
        self.cfg = cfg_getter
        self.fetcher = fetcher
        self.next_poll = 0.0
        self.status: dict[str, Any] = {"last_poll": None, "devices": 0, "error": None}

    def due(self, now: float) -> bool:
        c = self.cfg().espfleet
        return c.enabled and bool(c.url) and now >= self.next_poll

    def poll(self, now: float | None = None) -> None:
        now = now or time.time()
        cfg = self.cfg()
        c = cfg.espfleet
        self.next_poll = now + self.POLL_SECONDS
        try:
            key = secrets.get_secret(secrets.SERVICE_KINDS["espfleet"], secrets.service_ident("espfleet", cfg)) or ""
            said = asyncio.run(self.fetcher(c.url, key, c.verify_tls))
            if not isinstance(said, dict) or not isinstance(said.get("devices"), list):
                raise ValueError("that is not ESP Fleet's list of devices")
            found = [d for v in said["devices"][:MOST_DEVICES] if (d := clean(v, now))]
            if said["devices"] and not found:
                raise ValueError("none of the devices could be read")
        except Exception as e:
            if isinstance(e, Refused):
                self.next_poll = now + self.BACKOFF_SECONDS
            (log.info if self.status["error"] else log.warning)("ESP Fleet: %s: %s", type(e).__name__, e)
            self.status["error"] = str(e) or type(e).__name__
            return
        self.store(found)
        self.status.update(last_poll=now, devices=len(found), error=None)

    def store(self, found: list[dict[str, Any]]) -> None:
        units = db.units()
        known = db.esp_devices()
        names: dict[str, str | None] = {}

        def unit_of(bssid: str) -> str | None:
            if bssid and bssid not in names:
                names[bssid] = own_unit(bssid, units)
            return names.get(bssid)

        samples, events, keep = [], [], {}
        for d in found:
            was = known.get(d["mac"])
            if was and d["radio"] is None:
                d["radio"] = was["radio"]
            keep[d["mac"]] = d
            if was and d["seen"] < was["seen"] + 15:       # no check-in since: what was compared then stays
                keep[d["mac"]] = {**was, "radio": d["radio"]}
                continue
            samples.append(sample(d, unit_of))
            if was:
                events += changes(was, d, unit_of)
        db.insert_many("esp_samples", samples)
        db.insert_events(events)
        db.put_esp_devices(keep)
