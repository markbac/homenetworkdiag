"""Human label for a device when the user hasn't named it (used in issue titles, the map and the UI)."""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

_OS = (("msft", "Windows PC"), ("android", "Android device"), ("dhcpcd", "Linux device"), ("udhcp", "Linux device"),
       ("ubnt", "Ubiquiti device"))


def os_label(hint: str | None) -> str | None:
    h = (hint or "").lower()
    return next((label for key, label in _OS if key in h), None)


def display_name(d: dict[str, Any] | None, mac: str = "") -> str:
    d = d or {}
    if d.get("user_name") or d.get("name"):
        return d.get("user_name") or d.get("name")
    vendor = (d.get("vendor") or "").split(",")[0].replace(" Inc.", "").replace(" INC.", "").strip()
    os_ = os_label(d.get("os_hint"))
    if os_ and vendor:
        return f"{os_} ({vendor})"
    if os_ or vendor:
        return f"{os_ or vendor} {(d.get('mac') or mac)[-5:]}"
    return d.get("mac") or mac


RECENT_S = 30 * 86400


def distinct_names(devices: Iterable[dict[str, Any]], pairs: dict[str, str] | None = None,
                   now: float = 0.0) -> dict[str, str]:
    """mac -> a name no other recent device shares (D-49).

    Two phones of the same model on the same family plan both call themselves "moto-g86-power-5G"; issue
    titles must not look like duplicates. Devices seen in the last 30 days that share a name get the end of
    their address added. A second address of one device (``pairs``: a multi-link phone) keeps the plain
    name, as does a device the user named."""
    pairs = pairs or {}
    devs = [d for d in devices if d.get("mac")]
    recent = [d for d in devs if d["mac"] not in pairs and (not now or now - (d.get("last_seen") or 0) <= RECENT_S)]
    count = Counter(display_name(d, d["mac"]).lower() for d in recent if not d.get("user_name"))
    out: dict[str, str] = {}
    for d in devs:
        mac = pairs.get(d["mac"], d["mac"])
        n = display_name(d, d["mac"])
        if not d.get("user_name") and count[n.lower()] > 1 and not n.endswith(mac[-5:]):
            n = f"{n} ({mac[-5:]})"
        out[d["mac"]] = n
    return out
