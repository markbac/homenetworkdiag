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


def canonicalise(rows: Iterable[dict[str, Any]], pairs: dict[str, str]) -> list[dict[str, Any]]:
    """Copies of ``rows`` with paired addresses rewritten to the canonical one."""
    if not pairs:
        return list(rows)
    out = []
    for r in rows:
        m = r.get("mac")
        out.append({**r, "mac": pairs[m]} if m in pairs else r)
    return out
