"""Link speed against each device's own usual speed: slow spells, and interference that slows several devices at once.

Idle devices also lower their link speed, so one device slowing down is weak evidence. Several on the same radio starting
within a couple of minutes of each other, with their signal unchanged, points to interference (D-44)."""
from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Iterable
from itertools import groupby
from typing import Any

WINDOW_DAYS = 7
SLOW_SHARE_OF_USUAL = 0.25
MIN_SECONDS = 300
MIN_READINGS = 4
MAX_GAP = 300            # MeshLens (or the device) was away: don't stretch a spell over it
MIN_SAMPLES = 1000       # about 18 hours of readings
TOGETHER_SECONDS = 120
SIGNAL_DROP_DB = -6
OFTEN_SLOW_SHARE = 0.05


def spells(rows: Iterable[dict[str, Any]], limit: float) -> list[list[dict[str, Any]]]:
    """The slow readings of each spell at or below ``limit``. ``rows``: one device on one band, in time order."""
    out: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    better = 0

    def close() -> None:
        if len(cur) >= MIN_READINGS and cur[-1]["ts"] - cur[0]["ts"] >= MIN_SECONDS:
            out.append(list(cur))
        cur.clear()

    for r in rows:
        if not r.get("tx_rate"):
            continue
        if cur and r["ts"] - cur[-1]["ts"] > MAX_GAP:
            close()
        if r["tx_rate"] <= limit:
            cur.append(r)
            better = 0
        elif cur:
            better += 1
            if better > 1:
                close()
    close()
    return out


def _by_band(rows: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if r.get("tx_rate") and r.get("band"):
            out.setdefault(str(r["band"]), []).append(r)
    return out


def _signal(rows: Iterable[dict[str, Any]]) -> float | None:
    xs = [r["rssi"] for r in rows if r.get("rssi") is not None]
    return statistics.median(xs) if xs else None


def learn_rates(rows: Iterable[dict[str, Any]], min_samples: int = MIN_SAMPLES) -> dict[str, dict[str, dict[str, Any]]]:
    """Usual speed per device and band. ``rows`` must be sorted by mac, then ts; only one device is held in memory."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for mac, dev in groupby(rows, key=lambda r: r["mac"]):
        for band, rs in _by_band(dev).items():
            if len(rs) < min_samples:
                continue
            median = statistics.median(r["tx_rate"] for r in rs)
            slow = spells(rs, median * SLOW_SHARE_OF_USUAL)
            out.setdefault(mac, {})[band] = {"median": median, "rssi": _signal(rs), "spells": len(slow),
                                             "slow_share": round(sum(map(len, slow)) / len(rs), 3)}
    return out


def slow_spells(samples: Iterable[dict[str, Any]], rates: dict[str, dict[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Slow spells of every device with a known usual speed, oldest first. ``samples`` in time order."""
    per: dict[str, list[dict[str, Any]]] = {}
    for s in samples:
        if s["mac"] in rates:
            per.setdefault(s["mac"], []).append(s)
    out = []
    for mac, dev in per.items():
        for band, rs in _by_band(dev).items():
            usual = rates[mac].get(band)
            if not usual:
                continue
            for sp in spells(rs, usual["median"] * SLOW_SHARE_OF_USUAL):
                sig = _signal(sp)
                out.append({"mac": mac, "band": band, "unit": Counter(r.get("unit") for r in sp).most_common(1)[0][0],
                            "from": sp[0]["ts"], "to": sp[-1]["ts"], "usual": usual["median"],
                            "rate": statistics.median(r["tx_rate"] for r in sp),
                            "signal_change": None if sig is None or usual["rssi"] is None else sig - usual["rssi"],
                            "slow_share": usual["slow_share"], "prior": usual["spells"]})
    return sorted(out, key=lambda s: s["from"])


def interference(found: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Spells on one unit's 2.4 GHz radio that start together, with the signal no weaker than usual."""
    groups: list[list[dict[str, Any]]] = []
    for s in sorted(found, key=lambda s: s["from"]):
        if (s["band"] != "2.4" or not s["unit"] or s["slow_share"] > OFTEN_SLOW_SHARE
                or s["signal_change"] is None or s["signal_change"] < SIGNAL_DROP_DB):
            continue
        g = next((g for g in groups if g[0]["unit"] == s["unit"] and s["from"] - g[0]["from"] <= TOGETHER_SECONDS
                  and all(x["mac"] != s["mac"] for x in g)), None)
        if g:
            g.append(s)
        else:
            groups.append([s])
    return [{"unit": g[0]["unit"], "from": g[0]["from"], "to": max(s["to"] for s in g), "spells": g}
            for g in groups if len(g) > 1]
