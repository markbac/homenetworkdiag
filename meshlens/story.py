"""What happened at a moment, for one device, in plain words ("What happened at…").

Pure function over the device's events and readings, MeshLens's pings and the units, tested without a database.
Events and samples must already have paired addresses merged (``normals.canonicalise``).
"""
from __future__ import annotations

import time
from typing import Any, Iterable

from . import episodes


def _t(ts: float) -> str:
    return time.strftime("%H:%M:%S", time.localtime(ts))


def _band(b: Any) -> str:
    return f"{b} GHz" if b else "Wi-Fi"


def _newest(poll: list[dict[str, Any]]) -> dict[str, Any]:
    """The real association in a poll: the one with the shortest connected time (old units may still list it)."""
    return min(poll, key=lambda r: r.get("connected_s") if r.get("connected_s") is not None else 1e12)


def story(mac: str, at: float, span: float, events: Iterable[dict[str, Any]], samples: Iterable[dict[str, Any]],
          pings: Iterable[dict[str, Any]], units: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """The device's story from ``at - span`` to ``at + span``: headline, numbered steps, unit and internet health."""
    lo, hi = at - span, at + span
    names = {u["mac"]: u.get("alias") or u.get("model") or u["mac"] for u in units}
    for u in units:
        for m in u.get("macs") or []:
            names.setdefault(m, names[u["mac"]])

    def un(m: str | None) -> str:
        return names.get(m or "", m or "an unknown unit")

    evs = sorted((e for e in events if e.get("mac") == mac and lo <= e["ts"] <= hi), key=lambda e: e["ts"])
    sms = sorted((s for s in samples if s.get("mac") == mac and lo <= s["ts"] <= hi), key=lambda s: s["ts"])
    pgs = [p for p in pings if lo <= p["ts"] <= hi]

    # Unit and internet health in the window.
    by_ip = {u.get("ip"): u["mac"] for u in units if u.get("ip")}
    by_label = {(u.get("alias") or "").lower(): u["mac"] for u in units if u.get("alias")}
    uh: dict[str, dict[str, Any]] = {}
    inet = {"ok": True, "worst_lost": 0, "worst_p95": None, "minutes": 0}
    for p in pgs:
        lost, p95 = p.get("lost") or 0, p.get("p95_ms")
        bad = lost >= 3 or (p95 or 0) > 150
        if p.get("kind") == "internet":
            inet["minutes"] += 1
            inet["worst_lost"] = max(inet["worst_lost"], lost)
            inet["worst_p95"] = max(inet["worst_p95"] or 0, p95 or 0)
            inet["ok"] = inet["ok"] and not bad
            continue
        if p.get("kind") not in ("router", "node"):
            continue
        u = by_ip.get(p.get("target")) or by_label.get((p.get("label") or "").lower())
        if not u:
            continue
        h = uh.setdefault(u, {"unit": u, "name": un(u), "worst_lost": 0, "worst_p95": None, "struggling": False,
                              "bad_minutes": []})
        h["worst_lost"] = max(h["worst_lost"], lost)
        h["worst_p95"] = max(h["worst_p95"] or 0, p95 or 0)
        if bad:
            h["struggling"] = True
            h["bad_minutes"].append(p["ts"])

    if not evs and not sms:
        return {"mac": mac, "from": lo, "to": hi, "no_data": True, "steps": [],
                "headline": f"MeshLens has no readings for {name} between {_t(lo)} and {_t(hi)}: it was off Wi-Fi, "
                            "asleep without being listed, or MeshLens wasn't collecting.",
                "units_health": sorted(uh.values(), key=lambda h: h["name"]), "internet": inet}

    steps: list[dict[str, Any]] = []
    polls = episodes._polls(sms)
    if polls:
        s = _newest(polls[0])
        steps.append({"ts": s["ts"], "tone": "info",
                      "text": f"Was on {un(s.get('unit'))} ({_band(s.get('band'))}, {s.get('rssi')} dBm)."})
    departed = {(e["ts"], e.get("unit")) for e in evs if e["kind"] == "disconnect"}
    for e in evs:
        k, d, unit = e["kind"], e.get("detail") or {}, un(e.get("unit"))
        if k == "connect":
            nxt = next((s for s in sms if s["ts"] >= e["ts"] and s.get("unit") == e.get("unit")), None)
            sig = f" at {nxt['rssi']} dBm" if nxt and nxt.get("rssi") is not None else ""
            band = e.get("band") or (nxt or {}).get("band")
            steps.append({"ts": e["ts"], "tone": "ok", "text": f"Joined {unit} on {_band(band)}{sig}."})
        elif k == "disconnect":
            by_ap = d.get("initiator") == "ap"
            rssi = d.get("rssi") or next((x.get("detail", {}).get("rssi") for x in evs if x["kind"] == "leave"
                                          and x["ts"] == e["ts"] and x.get("unit") == e.get("unit")), None)
            steps.append({"ts": e["ts"], "tone": "bad" if by_ap else "warn",
                          "text": (f"{unit} ended the connection" if by_ap else f"Left {unit}")
                          + (f" (signal {rssi} dBm)" if rssi is not None else "") + "."})
        elif k == "leave" and (e["ts"], e.get("unit")) not in departed:
            steps.append({"ts": e["ts"], "tone": "warn", "text": f"Left {unit}"
                          + (f" (signal {d['rssi']} dBm)" if d.get("rssi") is not None else "") + "."})
        elif k == "kick":
            steps.append({"ts": e["ts"], "tone": "bad", "text": f"{unit} pushed it off for a weak signal."})
        elif k == "assoc_failed":
            steps.append({"ts": e["ts"], "tone": "bad", "text": f"Failed to join {unit}."})
        elif k == "roam":
            steps.append({"ts": e["ts"], "tone": "info", "text": f"Was moved on by {unit}."})
    for f in episodes.six_ghz_edge(sms):
        steps.append({"ts": f["fell_at"], "tone": "warn",
                      "text": f"Fell from 6 GHz ({un(f['unit'])}, {f['rssi']} dBm) to 2.4 GHz: 6 GHz doesn't reach "
                              "well there."})
    for lft in episodes.leftover_listings(sms):
        steps.append({"ts": lft["to"], "tone": "info",
                      "text": f"{un(lft['unit'])} kept listing it until {_t(lft['to'])} although it had moved to "
                              f"{un(lft['other'])} (a leftover listing, not a second connection)."})
    sj = episodes.struggling_joins(evs, pgs, units)
    for j in sj:
        steps.append({"ts": j["ts"], "tone": "bad",
                      "text": f"{un(j['unit'])} was struggling at that minute: {j['lost']} of 30 pings to it lost"
                              + (f", slowest {j['p95']:.0f} ms" if j.get("p95") else "") + "."})
    steps.sort(key=lambda x: x["ts"])
    for s in steps:
        s["time"] = _t(s["ts"])

    # Headline: the worst thing first.
    patches = episodes.rough_patches(evs).get(mac, [])
    drops = [e for e in evs if e["kind"] in ("disconnect", "kick")]
    if patches:
        p = min(patches, key=lambda p: 0 if p["from"] <= at <= p["to"] else min(abs(p["from"] - at), abs(p["to"] - at)))
        head = (f"{name} changed units {p['joins']} times in {round(p['to'] - p['from'])} s at {_t(p['from'])} ("
                + " → ".join(un(u) for u in p["units"]) + ")")
        hit = sorted({un(j["unit"]) for j in sj if p["from"] - 60 <= j["ts"] <= p["to"] + 60})
        if hit:
            head += f", joining {' and '.join(hit)} while {' and '.join(hit)} was dropping pings"
        head += "."
    elif drops:
        head = f"{name} disconnected {len(drops)} time{'s' if len(drops) != 1 else ''} between {_t(lo)} and {_t(hi)}."
    else:
        where = sorted({un(s.get("unit")) for p in polls for s in [_newest(p)]})
        rs = [s["rssi"] for s in sms if s.get("rssi") is not None]
        head = (f"{name} stayed on {' and '.join(where)}" + (f", signal {min(rs)} to {max(rs)} dBm" if rs else "")
                + ": nothing went wrong on Wi-Fi.")
    others_ok = all(not h["struggling"] for h in uh.values()) and inet["ok"]
    if inet["minutes"]:
        head += " The internet was fine." if inet["ok"] and not others_ok else (
            " The internet and the mesh units were fine." if others_ok else " The internet was also struggling.")
    return {"mac": mac, "from": lo, "to": hi, "no_data": False, "headline": head, "steps": steps,
            "units_health": sorted(uh.values(), key=lambda h: h["name"]), "internet": inet}
