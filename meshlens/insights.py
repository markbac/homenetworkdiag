"""Turn the issue list into a few insights: one per problem, with the issues behind it (D-44). Pure functions."""
from __future__ import annotations

from typing import Any

SEVERITY = {"high": 0, "medium": 1, "low": 2}
ACTIVE_SECONDS = 900

LINK_RULES = {"mass_drop", "node_loss", "joined_struggling_unit", "unit_unreachable", "link_flap"}
RADIO_RULES = {"interference_24", "radio_errors", "crowded_radio"}
INTERNET_RULES = {"isp_problem", "speed_low", "bufferbloat", "qos_off", "wan_reconnect"}
DEVICE_RULES = {"flapping", "rough_patches", "join_failures", "kick_loop", "roam_storm", "sticky_client", "weak_signal",
                "slow_link", "dropping_more", "moved_unit", "outdoor_wander", "stuck_on_24", "device_loss", "speed_drop",
                "weak_router"}


RESTART_RULES = {"unit_restarted", "mesh_restart"}


def _key(i: dict[str, Any], unit: str | None) -> str:
    rule = i["rule"]
    if i.get("restart"):           # an unexpected restart and what it caused at the time (D-51)
        return f"restart:{i['restart']}"
    if rule in LINK_RULES and unit:
        return f"link:{unit}"
    if rule in RADIO_RULES and unit:
        return f"radio:{unit}:{i.get('band') or '2.4'}"
    if rule in INTERNET_RULES:
        return "internet"
    if rule in DEVICE_RULES:
        return f"device:{i['subject']}"
    return f"{rule}:{i['subject']}"


def _words(key: str, issues: list[dict[str, Any]], units: dict[str, dict[str, Any]]) -> tuple[str, str, str]:
    """Title, why and what to do. One kind of issue keeps its own words; a mix is described as the shared problem."""
    top = issues[0]
    own = (top["title"], top["cause"], (top["fixes"] or [""])[0])
    rules = {i["rule"] for i in issues}
    if len(rules) == 1:
        return own
    kind, _, rest = key.partition(":")
    if kind == "restart":
        r = next((i for i in issues if i["rule"] in RESTART_RULES), None)
        if r:
            n = sum(1 for i in issues if i["rule"] not in RESTART_RULES)
            return (r["title"] + (f", with {n} {'problem' if n == 1 else 'problems'} at the same time" if n else ""),
                    r["cause"], (r["fixes"] or [""])[0])
    if kind == "link":
        u = units.get(rest) or {}
        name = u.get("alias") or u.get("model") or rest
        if u.get("role") == "router":
            return own
        return (f"{name}'s link to the rest of the mesh is unreliable",
                f"{name} keeps losing contact or dropping its devices together, which points to its own link or power "
                "rather than to the devices.",
                f"Give {name} a better uplink: choose a closer unit as its uplink in the ASUS app, or use a cable. "
                "If it is already wired, check the cable and its power supply.")
    if kind == "radio":
        i = next((i for i in issues if i["rule"] == "interference_24"), top)
        return i["title"], i["cause"], (i["fixes"] or [""])[0]
    if kind == "internet" and rules == {"bufferbloat", "qos_off"}:
        i = next(i for i in issues if i["rule"] == "bufferbloat")
        return i["title"], i["cause"], (i["fixes"] or [""])[0]
    return own


def build(issues: list[dict[str, Any]], units: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """Insights, most important first: severity, then happening now, then devices affected. Hidden and info issues are
    left out. ``issues`` holds the positions of the issues behind each insight in the list passed in."""
    addr: dict[str, str] = {}
    for u in units:
        for a in (u["mac"], u.get("ip"), *(u.get("macs") or [])):
            if a:
                addr[a] = u["mac"]
    by_mac = {u["mac"]: u for u in units}
    groups: dict[str, list[int]] = {}
    for n, i in enumerate(issues):
        if not i.get("hidden") and i["severity"] in SEVERITY:
            groups.setdefault(_key(i, addr.get(i.get("subject") or "")), []).append(n)
    out = []
    for key, ns in groups.items():
        ns.sort(key=lambda n: SEVERITY[issues[n]["severity"]])
        rows = [issues[n] for n in ns]
        title, why, action = _words(key, rows, by_mac)
        devices = {m for i in rows for m in ([i["subject"]] if i["scope"] == "device" else i.get("devices") or [])}
        starts, ends = [i["from"] for i in rows if i["from"]], [i["to"] for i in rows if i["to"]]
        out.append({"key": key, "title": title, "severity": rows[0]["severity"], "why": why, "action": action,
                    # Issues without a time are standing conditions (a setting) or long counts, which can't say "now"
                    # for something that has ended.
                    "active": not ends or now - max(ends) <= ACTIVE_SECONDS,
                    "devices": len(devices), "from": min(starts, default=None), "to": max(ends, default=None), "issues": ns})
    return sorted(out, key=lambda x: (SEVERITY[x["severity"]], not x["active"], -x["devices"]))
