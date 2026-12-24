"""Mesh unit restarts over the last weeks, sorted by cause (D-50). Pure functions.

A restart is found where a unit's uptime went down; its boot time is the sample time minus the new uptime.
Each one is put down to the first cause that fits:

- ``scheduled``: at the units' reboot schedule (ASUS ``reboot_schedule``), or at a weekly time when the mesh restarted
  in at least three different weeks (learned, for when the setting isn't read);
- ``firmware``: a firmware change was recorded for the unit around it;
- ``requested``: the unit logged a restart request (the ASUS app, its own services);
- ``mesh``: three or more units restarted within 45 minutes (a settings change on the router, a power cut);
- ``unexpected``: none of these (power, a crash, heat, someone unplugging it).
"""
from __future__ import annotations

import re
import statistics
import time
from typing import Any, Iterable

SLOP_MIN = 15             # a scheduled restart lands within this many minutes of the set time
WEEK_MIN = 7 * 24 * 60
LEARN_WEEKS = 3
MESH_UNITS, MESH_S = 3, 2700
_DAYS = ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")
_FW = re.compile(r"^Firmware on (.+) changed: ")


def _mow(t: float) -> int:
    """Minute of the week, Monday 00:00 = 0, in local time."""
    lt = time.localtime(t)
    return lt.tm_wday * 1440 + lt.tm_hour * 60 + lt.tm_min


def _gap(a: int, b: int) -> int:
    d = abs(a - b) % WEEK_MIN
    return min(d, WEEK_MIN - d)


def parse_schedule(enable: str | None, value: str | None) -> list[int]:
    """ASUS ``reboot_schedule``: seven day flags from Sunday, then HHMM (``00000011300`` = Saturdays 13:00).
    Returns minutes of the week; empty when off or unreadable."""
    v = (value or "").strip()
    if str(enable or "").strip() != "1" or len(v) < 11 or not v[:11].isdigit():
        return []
    hh, mm = int(v[7:9]), int(v[9:11])
    if hh > 23 or mm > 59:
        return []
    return [((i - 1) % 7) * 1440 + hh * 60 + mm for i, c in enumerate(v[:7]) if c == "1"]


def learn_schedule(boots: Iterable[float]) -> list[int]:
    """Weekly times (minutes of the week) when restarts happened in at least ``LEARN_WEEKS`` different weeks."""
    pts = sorted((_mow(t), int(t // (7 * 86400))) for t in boots)
    slots: list[int] = []
    for m, _ in pts:
        near = [(x, w) for x, w in pts if _gap(x, m) <= SLOP_MIN]
        if len({w for _, w in near}) >= LEARN_WEEKS:
            s = int(statistics.median(x for x, _ in near))
            if all(_gap(s, o) > SLOP_MIN for o in slots):
                slots.append(s)
    return sorted(slots)


def describe(slots: list[int]) -> str:
    """'Sundays 03:00' or 'Mondays and Thursdays 04:30'."""
    if not slots:
        return ""
    by_time: dict[str, list[str]] = {}
    for s in sorted(slots):
        by_time.setdefault(f"{s % 1440 // 60:02d}:{s % 60:02d}", []).append(_DAYS[s // 1440])
    return "; ".join((d[0] if len(d) == 1 else ", ".join(d[:-1]) + " and " + d[-1]) + " " + t for t, d in by_time.items())


def firmware_changes(changes: Iterable[dict[str, Any]], units: Iterable[dict[str, Any]]) -> list[tuple[float, str]]:
    """(time, unit mac) from the automatically recorded 'Firmware on <unit> changed' notes."""
    by_name = {}
    for u in units:
        for n in (u.get("alias"), u.get("model"), u["mac"]):
            if n:
                by_name[n] = u["mac"]
    out = []
    for c in changes:
        m = _FW.match(c.get("note") or "")
        if m and m.group(1) in by_name:
            out.append((c["ts"], by_name[m.group(1)]))
    return out


def classify(restarts: list[dict[str, Any]], schedule: list[int], fw: list[tuple[float, str]],
             requested: list[tuple[float, str]]) -> dict[str, Any]:
    """``restarts``: {unit, boot, seen} (seen = the sample that showed it). Returns the restarts with ``cause`` added,
    and the schedule used: ``{"restarts", "schedule", "schedule_source"}``."""
    learned = learn_schedule(r["boot"] for r in restarts)
    slots = list(schedule) or learned
    source = "setting" if schedule else ("learned" if learned else None)
    rs = sorted(({**r} for r in restarts), key=lambda r: r["boot"])
    for r in rs:
        b = r["boot"]
        if any(_gap(_mow(b), s) <= SLOP_MIN for s in [*schedule, *learned]):
            r["cause"] = "scheduled"
        elif any(u == r["unit"] and b - 3600 <= t <= (r.get("seen") or b) + 3600 for t, u in fw):
            r["cause"] = "firmware"
        elif any(u == r["unit"] and b - 900 <= t <= b + 300 for t, u in requested):
            r["cause"] = "requested"
    rest = [r for r in rs if "cause" not in r]
    for r in rest:
        grp = {x["unit"] for x in rest if abs(x["boot"] - r["boot"]) <= MESH_S}
        r["cause"] = "mesh" if len(grp) >= MESH_UNITS else "unexpected"
    return {"restarts": rs, "schedule": slots, "schedule_source": source}
