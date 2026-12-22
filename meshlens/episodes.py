"""Short episodes worth explaining: rough patches, leftover listings, joins to a struggling unit, 6 GHz edge.

Pure functions over event / sample / ping dicts (like ``journeys.py``), tested without a database.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

PATCH_JOINS = 3          # joins ...
PATCH_SECONDS = 120      # ... within this many seconds make a rough patch


def rough_patches(events: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Per device: runs of >= 3 joins within 2 minutes, merged when they touch (within 2 minutes of each other),
    that visit at least two units or bands.

    Each: ``from``, ``to``, ``joins``, ``units`` and ``bands`` visited in order (no repeats)."""
    joins: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in events:
        if e.get("kind") == "connect" and e.get("mac"):
            joins[e["mac"]].append(e)
    out: dict[str, list[dict[str, Any]]] = {}
    for mac, js in joins.items():
        js.sort(key=lambda e: e["ts"])
        # Mark every join that sits in some 2-minute window holding >= 3 joins.
        hot = [False] * len(js)
        i = 0
        for j in range(len(js)):
            while js[j]["ts"] - js[i]["ts"] > PATCH_SECONDS:
                i += 1
            if j - i + 1 >= PATCH_JOINS:
                for k in range(i, j + 1):
                    hot[k] = True
        runs: list[list[dict[str, Any]]] = []
        for e, h in zip(js, hot):
            if not h:
                continue
            if runs and e["ts"] - runs[-1][-1]["ts"] <= PATCH_SECONDS:
                runs[-1].append(e)
            else:
                runs.append([e])
        # Rejoining the same unit on the same band is "keeps disconnecting", not hopping between units.
        runs = [r for r in runs if len({(e.get("unit"), e.get("band")) for e in r}) >= 2]
        if runs:
            out[mac] = [{"from": r[0]["ts"], "to": r[-1]["ts"], "joins": len(r),
                         "units": _uniq(e.get("unit") for e in r), "bands": _uniq(e.get("band") for e in r)}
                        for r in runs]
    return out


def _uniq(xs: Iterable[Any]) -> list[Any]:
    seen: list[Any] = []
    for x in xs:
        if x is not None and x not in seen:
            seen.append(x)
    return seen


def _polls(rows: list[dict[str, Any]], gap: float = 30) -> list[list[dict[str, Any]]]:
    """Group one device's readings (sorted by time) into polls: readings within ``gap`` seconds."""
    out: list[list[dict[str, Any]]] = []
    for r in rows:
        if out and r["ts"] - out[-1][0]["ts"] <= gap:
            out[-1].append(r)
        else:
            out.append([r])
    return out


def leftover_listings(samples: Iterable[dict[str, Any]], min_polls: int = 3) -> list[dict[str, Any]]:
    """A unit still listing a device that has joined another unit, for >= ``min_polls`` polls running.

    The unit that had the device before is the leftover one; its connected time keeps rising (when reported).
    Each: ``unit`` (the leftover), ``mac``, ``other`` (where it really is), ``from``, ``to``, ``polls``."""
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in samples:
        if s.get("mac") and s.get("unit"):
            by[s["mac"]].append(s)
    out: list[dict[str, Any]] = []
    for mac, rows in by.items():
        rows.sort(key=lambda r: r["ts"])
        prev_units: set[str] = set()
        run: list[dict[str, dict[str, Any]]] = []
        old: str | None = None

        def close() -> None:
            if old and len(run) >= min_polls:
                cs = [p[old].get("connected_s") for p in run if p[old].get("connected_s") is not None]
                if len(cs) < 2 or cs[-1] > cs[0]:
                    other = next((u for u in run[-1] if u != old), None)
                    out.append({"unit": old, "mac": mac, "other": other, "from": run[0][old]["ts"],
                                "to": run[-1][old]["ts"], "polls": len(run)})

        for poll in _polls(rows):
            units = {r["unit"]: r for r in poll}
            if len(units) >= 2 and (old in units if run else bool(prev_units & set(units))):
                if not run:
                    old = next(iter(sorted(prev_units & set(units))))
                run.append(units)
            else:
                close()
                run, old = [], None
            prev_units = set(units)
        close()
    return sorted(out, key=lambda x: x["from"])


def struggling_joins(events: Iterable[dict[str, Any]], pings: Iterable[dict[str, Any]],
                     units: Iterable[dict[str, Any]], lost_min: int = 3, p95_ms: float = 150) -> list[dict[str, Any]]:
    """Joins to a unit in a minute when MeshLens's pings to that unit lost >= 3 or had p95 > 150 ms."""
    by_ip = {u.get("ip"): u["mac"] for u in units if u.get("ip")}
    by_label = {(u.get("alias") or "").lower(): u["mac"] for u in units if u.get("alias")}
    bad: dict[tuple[str, float], dict[str, Any]] = {}
    for p in pings:
        if p.get("kind") not in ("router", "node"):
            continue
        unit = by_ip.get(p.get("target")) or by_label.get((p.get("label") or "").lower())
        if not unit:
            continue
        if (p.get("lost") or 0) >= lost_min or (p.get("p95_ms") or 0) > p95_ms:
            bad[(unit, float(p["ts"]) // 60 * 60)] = p
    out = []
    for e in events:
        if e.get("kind") != "connect" or not e.get("mac") or not e.get("unit"):
            continue
        p = bad.get((e["unit"], e["ts"] // 60 * 60))
        if p:
            out.append({"unit": e["unit"], "mac": e["mac"], "ts": e["ts"], "lost": p.get("lost") or 0,
                        "p95": p.get("p95_ms")})
    return sorted(out, key=lambda x: x["ts"])


def six_ghz_edge(samples: Iterable[dict[str, Any]], weak: int = -72, within: float = 600) -> list[dict[str, Any]]:
    """A device on 6 GHz at <= -72 dBm that is on 2.4 GHz within 10 minutes. One entry per fall."""
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in samples:
        if s.get("mac"):
            by[s["mac"]].append(s)
    out = []
    for mac, rows in by.items():
        rows.sort(key=lambda r: r["ts"])
        last6: dict[str, Any] | None = None
        for poll in _polls(rows):
            six = [r for r in poll if str(r.get("band")) == "6"]
            if six:
                # The newest association is the real one when an old unit still lists the device.
                last6 = min(six, key=lambda r: r.get("connected_s") if r.get("connected_s") is not None else 1e12)
                continue
            if last6 and any(str(r.get("band")) == "2.4" for r in poll):
                if (last6.get("rssi") is not None and last6["rssi"] <= weak and poll[0]["ts"] - last6["ts"] <= within):
                    out.append({"unit": last6.get("unit"), "mac": mac, "ts": last6["ts"], "rssi": last6["rssi"],
                                "fell_at": poll[0]["ts"]})
                last6 = None
    return sorted(out, key=lambda x: x["ts"])
