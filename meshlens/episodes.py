"""Short episodes worth explaining: rough patches, leftover listings, joins to a struggling unit, 6 GHz edge.

Pure functions over event / sample / ping dicts (like ``journeys.py``), tested without a database.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

PATCH_JOINS = 3          # joins ...
PATCH_SECONDS = 120      # ... within this many seconds make a rough patch


def rough_patches(events: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Per device: runs of >= 3 joins within 2 minutes, merged when they touch (within 2 minutes of each other).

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
