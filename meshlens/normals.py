"""What is normal for each device (D-40): its kind, paired addresses, and a baseline learned from its history.

Pure functions over dicts, tested without a database. The engine stores the learned normals hourly
(``device_normals``) and analysis compares each device with its own normal instead of fixed limits alone.
"""
from __future__ import annotations

import statistics
import time
from collections import Counter, defaultdict
from typing import Any, Iterable

KINDS = ("mobile", "fixed", "gadget")
READY_DAYS = 7          # days of history before a normal changes any issue
WINDOW_DAYS = 28        # how far back a normal looks

_USER_WORDS = {
    "mobile": ("mobile", "phone", "tablet", "laptop", "watch", "ipad", "notebook"),
    "fixed": ("fixed", "tv", "streamer", "console", "speaker", "desktop", "pc", "printer", "nas", "server", "camera"),
    "gadget": ("gadget", "smart", "plug", "bulb", "sensor", "iot", "light", "switch"),
}
_DTYPE = {"phone / tablet": "mobile", "tv / streamer": "fixed", "speaker": "fixed", "console": "fixed",
          "printer": "fixed", "nas / server": "fixed", "camera": "fixed", "network": "fixed", "powerline": "fixed",
          "computer": "fixed", "smart home": "gadget"}
_MOBILE_NAMES = ("iphone", "ipad", "pixel", "galaxy", "android", "moto", "oneplus", "xiaomi", "laptop", "macbook",
                 "notebook", "watch", "tablet")
_GADGET_NAMES = ("lwip", "esp_", "esp-", "espressif", "tuya", "shelly", "sonoff", "tapo", "meross", "luceco", "govee",
                 "p110", "p304", "mss", "smart plug", "wiz", "tasmota")


def device_kind(dev: dict[str, Any] | None) -> str:
    """``mobile`` | ``fixed`` | ``gadget`` | ``unknown``. The user's type wins, then names that say it, then the
    classified type."""
    d = dev or {}
    if (d.get("user_kind") or "") in KINDS:
        return d["user_kind"]
    user = (d.get("user_type") or "").strip().lower()
    if user:
        if user in KINDS:
            return user
        for kind, words in _USER_WORDS.items():
            if any(w in user for w in words):
                return kind
    text = " ".join(str(d.get(k) or "") for k in ("user_name", "name", "vendor", "model")).lower()
    if any(w in text for w in _MOBILE_NAMES):
        return "mobile"
    if any(w in text for w in _GADGET_NAMES):
        return "gadget"
    kind = _DTYPE.get((d.get("dtype") or "").lower())
    return kind or "unknown"


def _mac_int(mac: str) -> int | None:
    try:
        return int(mac.replace(":", "").replace("-", ""), 16)
    except (ValueError, AttributeError):
        return None


def address_pairs(devices: Iterable[dict[str, Any]], samples: dict[str, int] | None = None) -> dict[str, str]:
    """Alias address -> canonical address for one device seen under two adjacent addresses (D-41).

    Wi-Fi 7 multi-link phones use one address with multi-link units and the next one with older units. Only
    private (randomised) addresses with the same name whose first five bytes match and last byte differs by one
    are paired, so two phones that are both called "iPhone" are never merged. The canonical one has more
    readings (``samples``), else was seen last."""
    samples = samples or {}
    by: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for d in devices:
        mac = (d.get("mac") or "").lower()
        name = (d.get("user_name") or d.get("name") or "").strip().lower()
        if d.get("randomised") and name and len(mac) == 17:
            by[(mac[:14], name)].append(d)
    out: dict[str, str] = {}
    for group in by.values():
        group.sort(key=lambda d: d["mac"])
        for a, b in zip(group, group[1:]):
            ia, ib = _mac_int(a["mac"]), _mac_int(b["mac"])
            if ia is None or ib is None or ib - ia != 1 or a["mac"] in out or b["mac"] in out:
                continue
            rank = lambda d: (samples.get(d["mac"], 0), d.get("last_seen") or 0)   # noqa: E731
            keep, alias = (a, b) if rank(a) >= rank(b) else (b, a)
            out[alias["mac"].lower()] = keep["mac"].lower()
    return out


def _pct(xs: list[float], p: float) -> float:
    """Nearest-rank percentile."""
    import math
    s = sorted(xs)
    return s[max(0, math.ceil(p * len(s)) - 1)] if s else 0


def learn(daily: Iterable[dict[str, Any]], samples: Iterable[dict[str, Any]], patches: dict[str, list[float]],
          now: float | None = None, pairs: dict[str, str] | None = None,
          events_from: float | None = None) -> dict[str, dict[str, Any]]:
    """Each device's normal from the last ``WINDOW_DAYS`` whole days (today left out).

    ``daily``: daily_device_summary rows; ``samples``: thinned station samples (ts, mac, unit, band, rssi);
    ``patches``: rough-patch start times per device, from join events starting at ``events_from``. Returns per mac: ``days``, ``ready``, ``disc_median``,
    ``disc_p90``, ``patch_median``, ``patch_p90``, ``units`` and ``bands`` (share of readings), ``rssi_median``,
    ``hours`` (share of days online in each local hour), ``patch_hours`` (rough patches per local hour)."""
    import datetime as dt
    now = now or time.time()
    pairs = pairs or {}
    today = dt.date.fromtimestamp(now)
    first = (today - dt.timedelta(days=WINDOW_DAYS)).isoformat()
    start_ts = time.mktime((today - dt.timedelta(days=WINDOW_DAYS)).timetuple())
    end_ts = time.mktime(today.timetuple())
    disc: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in daily:
        if not first <= r["day"] < today.isoformat():
            continue
        mac = pairs.get(r["mac"], r["mac"])
        disc[mac][r["day"]] += r.get("disconnects") or 0
    per_patch: dict[str, Counter] = defaultdict(Counter)
    patch_hours: dict[str, list[int]] = defaultdict(lambda: [0] * 24)
    for mac, starts in patches.items():
        mac = pairs.get(mac, mac)
        for t in starts:
            if start_ts <= t < end_ts:
                per_patch[mac][dt.date.fromtimestamp(t).isoformat()] += 1
                patch_hours[mac][time.localtime(t).tm_hour] += 1
    units: dict[str, Counter] = defaultdict(Counter)
    bands: dict[str, Counter] = defaultdict(Counter)
    rssi: dict[str, list[int]] = defaultdict(list)
    online: dict[str, set[tuple[str, int]]] = defaultdict(set)
    for s in samples:
        if not start_ts <= s["ts"] < end_ts:
            continue
        mac = pairs.get(s["mac"], s["mac"])
        if s.get("unit"):
            units[mac][s["unit"]] += 1
        if s.get("band"):
            bands[mac][str(s["band"])] += 1
        if s.get("rssi") is not None:
            rssi[mac].append(s["rssi"])
        lt = time.localtime(s["ts"])
        online[mac].add((time.strftime("%Y-%m-%d", lt), lt.tm_hour))
    out: dict[str, dict[str, Any]] = {}
    for mac in set(disc) | set(units):
        days = sorted(disc.get(mac, {}))
        d_counts = [disc[mac][d] for d in days]
        # Rough patches come from raw join events, which may not reach back as far as the daily summaries.
        p_days = [d for d in days if events_from is None or time.mktime(dt.date.fromisoformat(d).timetuple()) >= events_from]
        p_counts = [per_patch[mac].get(d, 0) for d in p_days]
        n_days = max(1, len({d for d, _h in online.get(mac, ())}))
        hours = [0.0] * 24
        for _d, h in online.get(mac, ()):
            hours[h] += 1
        share = lambda c: {k: round(v / sum(c.values()), 3) for k, v in c.most_common()} if c else {}   # noqa: E731
        out[mac] = {"days": len(days), "ready": len(days) >= READY_DAYS,
                    "disc_median": statistics.median(d_counts) if d_counts else 0, "disc_p90": _pct(d_counts, 0.9),
                    "patch_median": statistics.median(p_counts) if p_counts else 0, "patch_p90": _pct(p_counts, 0.9),
                    "units": share(units.get(mac)), "bands": share(bands.get(mac)),
                    "rssi_median": statistics.median(rssi[mac]) if rssi.get(mac) else None,
                    "hours": [round(h / n_days, 2) for h in hours], "patch_hours": patch_hours.get(mac, [0] * 24)}
    return out


def canonicalise(rows: Iterable[dict[str, Any]], pairs: dict[str, str]) -> list[dict[str, Any]]:
    """Copies of ``rows`` with paired addresses rewritten to the canonical one."""
    if not pairs:
        return list(rows)
    out = []
    for r in rows:
        m = r.get("mac")
        out.append({**r, "mac": pairs[m]} if m in pairs else r)
    return out
