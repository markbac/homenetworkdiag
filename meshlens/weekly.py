"""The weekly report (D-42): the last 7 days against the 7 before, and devices above their own normal.

``weekly`` is a pure function over prepared rows; ``due`` and ``send`` handle the optional Home Assistant
phone message (off unless ``reports.weekly_notify`` names a notify service).
"""
from __future__ import annotations

import datetime as dt
import json
import ssl
import time
import urllib.request
from collections import defaultdict
from typing import Any, Callable, Iterable

SEND_AT = (8, 7)   # Monday 08:07 local, or the first chance after it that week


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def weekly(daily: Iterable[dict[str, Any]], issue_log: Iterable[dict[str, Any]], normals: dict[str, dict[str, Any]],
           patches: dict[str, list[float]], unit_pings: Iterable[dict[str, Any]], reboots: dict[str, int],
           names: dict[str, str], now: float | None = None) -> dict[str, Any]:
    """``daily``: daily_device_summary rows for 14 days; ``unit_pings``: per unit ``minutes``, ``bad_minutes``
    (lost >= 3 of 30 or p95 > 150 ms), ``worst_lost`` over the last 7 days; ``reboots``: restarts per unit."""
    now = now or time.time()
    today = dt.date.fromtimestamp(now)
    cut = (today - dt.timedelta(days=6)).isoformat()
    prev_cut = (today - dt.timedelta(days=13)).isoformat()
    week_start = time.mktime((today - dt.timedelta(days=6)).timetuple())
    cur: dict[str, list[dict[str, Any]]] = defaultdict(list)
    prev: list[dict[str, Any]] = []
    for r in daily:
        if r["day"] >= cut:
            cur[r["mac"]].append(r)
        elif r["day"] >= prev_cut:
            prev.append(r)
    nm = lambda m: names.get(m, m)   # noqa: E731

    def score(rows: list[dict[str, Any]]) -> int | None:
        m = _mean([r["score"] for r in rows if r.get("score") is not None])
        return round(m) if m is not None else None

    score_now = score([r for rs in cur.values() for r in rs])
    score_prev = score(prev)

    above = []
    for mac, rows in cur.items():
        n = normals.get(mac)
        if not n or not n.get("ready"):
            continue
        per_day = sum(r.get("disconnects") or 0 for r in rows) / len(rows)
        if per_day >= max(6, 3 * n["disc_median"]) and per_day > n["disc_p90"]:
            above.append({"mac": mac, "name": nm(mac), "what": "disconnects", "per_day": round(per_day),
                          "usual": round(n["disc_median"])})
        week_patches = [t for t in patches.get(mac, []) if t >= week_start]
        p_day = len(week_patches) / 7
        if len(week_patches) >= 3 and p_day > max(n.get("patch_p90") or 0, 3 * (n.get("patch_median") or 0)):
            above.append({"mac": mac, "name": nm(mac), "what": "rough patches", "per_day": round(p_day, 1),
                          "usual": n.get("patch_median") or 0})
    above.sort(key=lambda a: -a["per_day"] / max(1, a["usual"]))

    worst = sorted(({"mac": m, "name": nm(m), "score": score(rs)} for m, rs in cur.items() if score(rs) is not None),
                   key=lambda w: w["score"])[:5]

    units = sorted(({"unit": u["unit"], "name": u.get("name") or nm(u["unit"]), "bad_minutes": u["bad_minutes"],
                     "worst_lost": u.get("worst_lost") or 0, "reboots": reboots.get(u["unit"], 0),
                     "minutes": u.get("minutes") or 0} for u in unit_pings),
                   key=lambda u: (-u["bad_minutes"], -u["reboots"]))

    hours = [0] * 24
    for ts in (t for ts in patches.values() for t in ts):
        if ts >= week_start:
            hours[time.localtime(ts).tm_hour] += 1

    log = list(issue_log)
    new = [i for i in log if i.get("first_seen", 0) >= week_start and not i.get("resolved_at")]
    resolved = [i for i in log if (i.get("resolved_at") or 0) >= week_start]

    head = "Not enough data for a weekly score yet." if score_now is None else (
        f"Network health {score_now} this week" + (f" ({score_prev} the week before)." if score_prev is not None else "."))
    if above:
        devs = {a["mac"] for a in above}
        head += f" {len(devs)} device{'s' if len(devs) != 1 else ''} above {'their' if len(devs) != 1 else 'its'} normal."
    trouble = [u for u in units if u["bad_minutes"] >= 30]
    if trouble:
        head += f" {trouble[0]['name']} had trouble in {trouble[0]['bad_minutes']} minutes."
    return {"generated": now, "from": week_start, "headline": head, "score_now": score_now, "score_prev": score_prev,
            "above_normal": above, "worst": worst, "units": units, "patch_hours": hours,
            "new_issues": new, "resolved": resolved}


def week_key(ts: float) -> str:
    y, w, _ = dt.date.fromtimestamp(ts).isocalendar()
    return f"{y}-W{w:02d}"


def due(now: float, last_key: str | None) -> bool:
    """Once per ISO week, from Monday 08:07 local onwards."""
    if week_key(now) == last_key:
        return False
    lt = time.localtime(now)
    return lt.tm_wday > 0 or (lt.tm_hour, lt.tm_min) >= SEND_AT


def _post(url: str, body: dict[str, Any], headers: dict[str, str], verify: bool = True) -> None:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={**headers, "Content-Type": "application/json"},
                                 method="POST")
    ctx = ssl._create_unverified_context() if url.startswith("https") and not verify else None   # noqa: S323 (a user setting)
    with urllib.request.urlopen(req, timeout=15, context=ctx) as r:   # noqa: S310 (the user's own Home Assistant)
        r.read()


def send(service: str, ha_url: str, token: str, title: str, message: str, link: str,
         poster: Callable[[str, dict[str, Any], dict[str, str]], None] | None = None) -> None:
    """Call a Home Assistant notify service (``notify.mobile_app_<phone>``) with the headline and a link."""
    domain, _, name = service.partition(".")
    if domain != "notify" or not name:
        raise ValueError("weekly_notify must be a notify service, e.g. notify.mobile_app_pixel_10_pro")
    body: dict[str, Any] = {"title": title, "message": message}
    if link:
        body["data"] = {"url": link, "clickAction": link}
    (poster or _post)(f"{ha_url.rstrip('/')}/api/services/notify/{name}", body, {"Authorization": f"Bearer {token}"})


def unit_trouble(pings: Iterable[dict[str, Any]], units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per mesh unit: minutes measured, minutes in trouble (>= 3 of 30 lost or p95 > 150 ms) and the worst loss.

    Pings to one unit at different addresses are merged. Minutes when nearly every target failed together are left
    out: that is MeshLens's own network connection, not the units."""
    by_ip = {u.get("ip"): u["mac"] for u in units if u.get("ip")}
    by_label = {(u.get("alias") or "").lower(): u["mac"] for u in units if u.get("alias")}
    names = {u["mac"]: u.get("alias") or u.get("model") or u["mac"] for u in units}
    per_min: dict[float, list[dict[str, Any]]] = defaultdict(list)
    for p in pings:
        if p.get("kind") in ("router", "node"):
            per_min[p["ts"]].append(p)
    out: dict[str, dict[str, Any]] = {}
    for ts, rows in per_min.items():
        if len(rows) >= 3 and sum(1 for r in rows if (r.get("lost") or 0) >= 25) >= 0.8 * len(rows):
            continue
        seen: dict[str, bool] = {}
        for r in rows:
            u = by_ip.get(r.get("target")) or by_label.get((r.get("label") or "").lower())
            if not u:
                continue
            o = out.setdefault(u, {"unit": u, "name": names[u], "minutes": 0, "bad_minutes": 0, "worst_lost": 0})
            lost = r.get("lost") or 0
            o["worst_lost"] = max(o["worst_lost"], lost)
            seen[u] = seen.get(u, False) or lost >= 3 or (r.get("p95_ms") or 0) > 150
        for u, bad in seen.items():
            out[u]["minutes"] += 1
            out[u]["bad_minutes"] += int(bad)
    return list(out.values())
