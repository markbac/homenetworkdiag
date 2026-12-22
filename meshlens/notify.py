"""Messages through Home Assistant (D-45): a daily summary, urgent alerts, and events on its event bus. All off by default.

The functions at the top are pure rules; ``Messenger`` reads the database, sends, and remembers what was sent."""
from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from . import linkspeed
from .store import db

log = logging.getLogger("meshlens.notify")

DAILY_AT = (8, 7)
QUIET_FROM, QUIET_TO = (22, 0), (7, 30)
ALERT_AFTER = 300
LOOKBACK = 7200          # a device must have answered within this time to count as newly offline
FRESH = 180              # something must have answered this recently, or MeshLens itself may be cut off
SPEED_REPEAT = 86400
EVENTS_EVERY = 300
RETRY_AFTER = 300


def _hm(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def quiet(now: float) -> bool:
    t = time.localtime(now)
    return (t.tm_hour, t.tm_min) >= QUIET_FROM or (t.tm_hour, t.tm_min) < QUIET_TO


def day_key(now: float) -> str:
    return dt.date.fromtimestamp(now).isoformat()


def daily_due(now: float, last_day: str | None) -> bool:
    t = time.localtime(now)
    return day_key(now) != last_day and (t.tm_hour, t.tm_min) >= DAILY_AT and not quiet(now)


def daily_message(analysis: dict[str, Any]) -> tuple[str, str]:
    net = analysis["network"]
    title = ("MeshLens: no health score yet" if net["score"] is None
             else f"MeshLens: network health {net['score']}/100 ({net['label']})")
    act = [i["title"] for i in analysis["insights"] if i["severity"] in ("high", "medium")]
    if not act:
        return title, "Nothing needs attention."
    head = f"{len(act)} problem{'s need' if len(act) != 1 else ' needs'} attention."
    return title, "\n".join([head, *(f"{n}. {t}" for n, t in enumerate(act[:3], 1))])


def offline(pings: Iterable[dict[str, Any]], targets: dict[str, set[str]], now: float, open_keys: Iterable[str]) -> set[str]:
    """Which ``targets`` (key -> addresses and labels) have not answered for 5 minutes.

    Goes by the last answer, because a unit that leaves the mesh stops being pinged. One that never answers is left out,
    unless it is already open. When nothing at all has answered lately, nothing new is raised and nothing clears."""
    known = set(open_keys) & set(targets)
    last: dict[str, float] = {}
    newest = 0.0
    for p in pings:
        if (p.get("sent") or 0) <= (p.get("lost") or 0):
            continue
        end = p["ts"] + 60
        newest = max(newest, end)
        for name in (p.get("target"), p.get("label")):
            if name:
                last[name] = max(last.get(name, 0.0), end)
    if now - newest > FRESH:
        return known
    out = set()
    for key, names in targets.items():
        seen = max((last.get(n, 0.0) for n in names), default=0.0)
        if (seen and now - seen >= ALERT_AFTER) or (not seen and key in known):
            out.add(key)
    return out


def slow(samples: Iterable[dict[str, Any]], rates: dict[str, dict[str, Any]], now: float) -> dict[str, dict[str, Any]]:
    """Devices in a slow spell right now, leaving out ones that are often that slow."""
    return {s["mac"]: s for s in linkspeed.slow_spells(samples, rates)
            if now - s["to"] <= FRESH and s["slow_share"] <= linkspeed.OFTEN_SLOW_SHARE}


def step(state: dict[str, Any], current: set[str], now: float) -> tuple[dict[str, Any], list[str]]:
    """Update the open problems and say which need a message now. Call ``sent`` for each one that went out."""
    opened = {k: state.get("open", {}).get(k, now) for k in current}
    done = state.get("sent", {})

    def wanted(k: str) -> bool:
        if done.get(k, -1.0) >= opened[k]:
            return False
        return not (k.startswith("speed:") and k in done and now - done[k] < SPEED_REPEAT)

    return {"open": opened, "sent": done}, [] if quiet(now) else sorted(k for k in current if wanted(k))


def sent(state: dict[str, Any], key: str, now: float) -> dict[str, Any]:
    return {**state, "sent": {**state["sent"], key: now}}


def new_events(state: dict[str, Any] | None, analysis: dict[str, Any], changes: Iterable[dict[str, Any]],
               ) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
    """Home Assistant events for what is new since ``state``. The first look (``None``) only takes note."""
    moves = {}
    for c in sorted(changes, key=lambda c: c["ts"]):
        d = c["detail"]
        if d.get("from_channel") is not None and str(d["from_channel"]) != str(d.get("to_channel")):
            moves[f"{c['unit']}|{d.get('band')}|{int(c['ts'])}"] = {
                "unit": c["unit"], "band": d.get("band"), "from_channel": d["from_channel"], "to_channel": d.get("to_channel")}
    live = [i for i in analysis["issues"] if i["severity"] == "high" and not i.get("hidden")]
    drops = {f"{i['subject']}|{int((i['from'] or 0) // 60)}": {"unit": i["subject"], "title": i["title"], "evidence": i["evidence"]}
             for i in live if i["rule"] == "mass_drop"}
    high = {f"{i['rule']}|{i['subject']}": {k: i[k] for k in ("rule", "subject", "title", "evidence")}
            for i in live if i["rule"] != "mass_drop"}
    new = {"changes": list(moves), "drops": list(drops), "high": {k: v["title"] for k, v in high.items()}}
    if state is None:
        return new, []
    out = [("meshlens_channel_change", v) for k, v in moves.items() if k not in state["changes"]]
    out += [("meshlens_mass_drop", v) for k, v in drops.items() if k not in state["drops"]]
    out += [("meshlens_issue_opened", v) for k, v in high.items() if k not in state["high"]]
    for k, title in state["high"].items():
        if k not in high:
            rule, _, subject = k.partition("|")
            out.append(("meshlens_issue_cleared", {"rule": rule, "subject": subject, "title": title}))
    return new, out


class Messenger:
    """``analysis`` returns the last 24 hours' analysis; ``token`` the Home Assistant token, or None."""

    def __init__(self, cfg: Any, analysis: Callable[[], dict[str, Any]], token: Callable[[], str | None],
                 poster: Callable[..., None] | None = None):
        self.cfg, self.analysis, self.token, self.poster = cfg, analysis, token, poster
        self._busy = threading.Lock()
        self._retry_at = 0.0
        self._events_at = 0.0

    def enabled(self) -> bool:
        r = self.cfg.reports
        return bool(self.cfg.homeassistant.url and (r.daily_notify or r.alert_notify or r.ha_events))

    def start(self) -> None:
        """Run once in the background, so a slow or missing Home Assistant never holds up polling."""
        if self.enabled():
            threading.Thread(target=self.run, name="meshlens-notify", daemon=True).start()

    def run(self, now: float | None = None) -> None:
        now = now or time.time()
        if not self.enabled() or now < self._retry_at or not self._busy.acquire(blocking=False):
            return
        try:
            token = self.token()
            if not token:
                return
            r = self.cfg.reports
            if r.alert_notify:
                self._alerts(now, token)
            if r.daily_notify and daily_due(now, db.meta_get("ha_daily")):
                self._notify(r.daily_notify, *daily_message(self.analysis()), token)
                db.meta_set("ha_daily", day_key(now))
            if r.ha_events and now - self._events_at >= EVENTS_EVERY:
                self._events(now, token)
        except Exception as e:
            self._retry_at = now + RETRY_AFTER
            log.warning("Home Assistant message not sent, trying again in 5 minutes: %s", e)
        finally:
            self._busy.release()

    # ------------------------------------------------------------ sending

    def _post(self, path: str, body: dict[str, Any], token: str) -> None:
        from .weekly import _post
        ha = self.cfg.homeassistant
        (self.poster or _post)(f"{ha.url.rstrip('/')}/api/{path}", body, {"Authorization": f"Bearer {token}"}, verify=ha.verify_tls)

    def _notify(self, service: str, title: str, message: str, token: str) -> None:
        body: dict[str, Any] = {"title": title, "message": message}
        link = urlsplit(self.cfg.reports.link)
        if link.netloc:
            url = f"{link.scheme}://{link.netloc}/"      # the Overview, not the weekly report
            body["data"] = {"url": url, "clickAction": url}
        self._post(f"services/notify/{service.strip().partition('.')[2]}", body, token)

    def _alerts(self, now: float, token: str) -> None:
        from .names import display_name
        state = json.loads(db.meta_get("ha_alerts") or "{}")
        names: dict[str, str] = {}
        targets: dict[str, set[str]] = {}
        unit_names: dict[str, str] = {}
        for u in db.units():
            name = u.get("alias") or u.get("model") or u["mac"]
            for m in (u["mac"], *(u.get("macs") or [])):
                unit_names[m] = name
            if u.get("ip") and u.get("role") != "router":
                targets[f"unit:{u['mac']}"], names[u["mac"]] = {u["ip"], name}, name
        watched = {d["mac"]: d for d in db.devices() if d.get("watched")}
        for mac, d in watched.items():
            names[mac] = display_name(d, mac)
            if d.get("ip"):
                targets[f"device:{mac}"] = {d["ip"]}     # not its name: two devices can share one
        current = offline(db.ping_minutes(now - LOOKBACK), targets, now, state.get("open", {}))
        rates = {m: n["rates"] for m, n in db.device_normals_get().items() if m in watched and n.get("rates")}
        crawling = slow((s for s in db.station_samples_since(now - LOOKBACK) if s["mac"] in rates), rates, now) if rates else {}
        # A device that has gone quiet altogether gets one message, not two.
        current |= {f"speed:{m}" for m in crawling if f"device:{m}" not in current}
        state, send = step(state, current, now)
        db.meta_set("ha_alerts", json.dumps(state))
        for key in send:
            kind, _, mac = key.partition(":")
            if kind == "speed":
                s = crawling[mac]
                title = f"{names[mac]} is far slower than usual"
                text = (f"{s['rate']:g} of its usual {s['usual']:g} Mbit/s since {_hm(min(s['from'], state['open'][key]))}, on "
                        f"{s['band']} GHz via {unit_names.get(s['unit'], s['unit'])}.")
            else:
                title = f"{names[mac]} is not responding"
                text = f"No reply since about {_hm(state['open'][key] - ALERT_AFTER)}."
            self._notify(self.cfg.reports.alert_notify, title, text, token)
            state = sent(state, key, now)
            db.meta_set("ha_alerts", json.dumps(state))

    def _events(self, now: float, token: str) -> None:
        raw = db.meta_get("ha_events")
        state, events = new_events(json.loads(raw) if raw else None, self.analysis(),
                                   db.events(now - 86400, kinds=["channel_change"]))
        names = {u["mac"]: u.get("alias") or u.get("model") or u["mac"] for u in db.units()}
        for kind, data in events:
            if "unit" in data:
                data = {**data, "unit_name": names.get(data["unit"], data["unit"])}
            self._post(f"events/{kind}", data, token)
        db.meta_set("ha_events", json.dumps(state))
        self._events_at = now
