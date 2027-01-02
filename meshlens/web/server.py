"""aiohttp web server: static UI, login, JSON API.

All ``/api`` routes except the auth ones need a valid session cookie, or a request
from inside the home when the login is switched off there (see ``home.py``). State-
changing requests must be JSON (with SameSite=Strict cookies this blocks CSRF).
Secrets are accepted (router password) but never returned.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from .. import __released__, __version__
from .. import config as config_mod
from .. import integrations, journeys, secrets
from ..engine import Engine
from ..store import db
from .auth import Auth
from .home import from_home

log = logging.getLogger("meshlens.web")
STATIC = Path(__file__).parent / "static"
COOKIE = "meshlens_session"
ENGINE = web.AppKey("engine", object)
AUTH = web.AppKey("auth", Auth)


def _client(request: web.Request) -> str:
    return request.remote or "?"


def _no_login_needed(request: web.Request) -> bool:
    """At home with the login switched off there. A password must exist first, as it guards every other way in."""
    cfg = request.app[ENGINE].cfg
    return (not cfg.web.login_at_home and request.app[AUTH].configured
            and from_home(request.remote, request.host, request.headers, cfg.network.subnets, cfg.web.home_names))


def _for_other_apps(request: web.Request) -> bool:
    """D-53: /api/home-network may also be read from the ranges in web.app_networks, under the same rule as people at home."""
    cfg = request.app[ENGINE].cfg
    return (bool(cfg.web.app_networks) and request.method == "GET" and request.path == "/api/home-network" and not cfg.web.login_at_home
            and request.app[AUTH].configured
            and from_home(request.remote, request.host, request.headers, [*cfg.network.subnets, *cfg.web.app_networks], cfg.web.home_names))


def _allowed(request: web.Request) -> bool:
    return request.app[AUTH].valid(request.cookies.get(COOKIE)) or _no_login_needed(request) or _for_other_apps(request)


def build_app(engine: Engine, auth: Auth) -> web.Application:
    app = web.Application(middlewares=[_security])
    app[ENGINE], app[AUTH] = engine, auth
    r = app.router
    r.add_get("/", index)
    r.add_get("/report", report_page)
    r.add_static("/static", STATIC)
    r.add_get("/api/auth/state", auth_state)
    r.add_post("/api/auth/setup", auth_setup)
    r.add_post("/api/auth/login", auth_login)
    r.add_post("/api/auth/logout", auth_logout)
    r.add_get("/api/status", status)
    r.add_get("/api/units", units)
    r.add_get("/api/home-network", home_network)
    r.add_get("/api/devices", devices)
    r.add_get("/api/devices/{mac}", device)
    r.add_patch("/api/devices/{mac}", device_update)
    r.add_get("/api/events", events)
    r.add_get("/api/stability", stability)
    r.add_get("/api/findings", findings)
    r.add_get("/api/radios", radios)
    r.add_post("/api/collect", collect)
    r.add_post("/api/auth/password", auth_password)
    r.add_get("/api/settings", settings_get)
    r.add_post("/api/settings/devices", settings_devices)
    r.add_post("/api/settings/test/{section}", settings_test)
    r.add_post("/api/settings/{section}", settings_section)
    r.add_get("/api/analysis", analysis_get)
    r.add_get("/api/trends", trends)
    r.add_get("/api/topology", topology_get)
    r.add_get("/api/channels", channels_get)
    r.add_get("/api/issues/hidden", hidden_get)
    r.add_get("/api/checklist", checklist_get)
    r.add_post("/api/devices/watch", devices_watch)
    r.add_get("/api/changes", changes_get)
    r.add_post("/api/changes", change_add)
    r.add_post("/api/changes/{cid:\\d+}/delete", change_delete)
    r.add_get("/api/esp-devices", esp_devices_get)
    r.add_get("/api/probes", probes_get)
    r.add_post("/api/probes/add", probe_add)
    r.add_post("/api/probes/{pid}/{action:(pair|confirm|placement|forget)}", probe_action)
    r.add_post("/api/issues/hide", hide_post)
    r.add_get("/api/monitor/live", monitor_live)
    r.add_get("/api/monitor/history", monitor_history)
    r.add_post("/api/speedtest", speedtest_run)
    r.add_get("/api/speedtests", speedtests_get)
    r.add_get("/api/powerline", powerline_get)
    r.add_post("/api/discovery/run", discovery_run)
    r.add_get("/api/ports", ports_get)
    r.add_post("/api/update/check", update_check)
    r.add_get("/api/connect", connect_info)
    r.add_get("/api/connect/qr.svg", connect_qr)
    r.add_get("/api/graphs", graphs_get)
    r.add_get("/api/units/{mac}/detail", unit_detail)
    r.add_get("/api/hostpc", hostpc_get)
    r.add_get("/api/export/datasets", export_datasets)
    r.add_get("/api/export", export_get)
    r.add_get("/api/devices/{mac}/graphs", device_graphs)
    r.add_get("/api/devices/{mac}/story", device_story)
    r.add_get("/api/weekly", weekly_get)
    r.add_get("/manifest.webmanifest", manifest)
    r.add_get("/icon-{size:(180|192|512)}.png", icon)
    r.add_post("/api/update/install", update_install)
    return app


VERSION_META = '<meta name="nt-app-version" content="">'
DATE_META = '<meta name="nt-app-date" content="">'


async def index(request: web.Request) -> web.Response:
    """The dashboard page, with the version written in for the About box (Neutralino mark in the header)."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace(VERSION_META, VERSION_META.replace('""', f'"{__version__}"'))
    html = html.replace(DATE_META, DATE_META.replace('""', f'"{__released__}"'))
    return web.Response(text=html, content_type="text/html")


async def report_page(request: web.Request) -> web.FileResponse:
    """Printable report of the whole network; the browser saves it as a PDF. Its data comes from the (logged-in) API."""
    return web.FileResponse(STATIC / "report.html")


CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; "


def frame_ancestors_policy(allowed: list[str]) -> str:
    """D-43: no page may frame MeshLens unless listed (e.g. a wall board); the list never widens anything else."""
    origins = [a.strip().rstrip("/") for a in allowed if a and a.strip()]
    return "frame-ancestors " + (" ".join(["'self'", *origins]) if origins else "'none'")


@web.middleware
async def _security(request: web.Request, handler):
    path = request.path
    if path.startswith("/api/") and not path.startswith("/api/auth/"):
        if not _allowed(request):
            return web.json_response({"error": "login required"}, status=401)
    if request.method in ("POST", "PATCH", "PUT", "DELETE") and request.content_type != "application/json":
        return web.json_response({"error": "JSON body required"}, status=415)
    resp = await handler(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = CSP + frame_ancestors_policy(request.app[ENGINE].cfg.web.frame_ancestors)
    if not request.app[ENGINE].cfg.web.frame_ancestors:
        resp.headers["X-Frame-Options"] = "DENY"   # for old browsers; it can't list allowed pages, so only when none are
    if path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    elif path in ("/", "/report") or path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-cache"   # revalidate, so a new version's pages load right after an update
    return resp


def _login_response(request: web.Request, payload: dict[str, Any]) -> web.Response:
    token = request.app[AUTH].new_session()
    resp = web.json_response(payload)
    resp.set_cookie(COOKIE, token, httponly=True, samesite="Strict", max_age=30 * 86400,
                    secure=request.secure)
    return resp


# ---------------------------------------------------------------- auth

async def auth_state(request: web.Request) -> web.Response:
    auth: Auth = request.app[AUTH]
    return web.json_response({"setup_needed": not auth.configured, "logged_in": _allowed(request),
                              "no_login_needed": _no_login_needed(request)})


async def auth_setup(request: web.Request) -> web.Response:
    auth: Auth = request.app[AUTH]
    if auth.configured:
        return web.json_response({"error": "already set up"}, status=409)
    pw = (await request.json()).get("password") or ""
    if len(pw) < 10:
        return web.json_response({"error": "use at least 10 characters"}, status=400)
    auth.set_password(pw)
    return _login_response(request, {"ok": True})


async def auth_login(request: web.Request) -> web.Response:
    auth: Auth = request.app[AUTH]
    client = _client(request)
    if auth.locked(client):
        return web.json_response({"error": "too many attempts, wait 5 minutes"}, status=429)
    pw = (await request.json()).get("password") or ""
    if not auth.check_password(pw):
        auth.failed(client)
        await asyncio.sleep(1)
        return web.json_response({"error": "wrong password"}, status=401)
    return _login_response(request, {"ok": True})


async def auth_password(request: web.Request) -> web.Response:
    """Change the dashboard password (needs the current one); logs out every other session."""
    auth: Auth = request.app[AUTH]
    if not _allowed(request):
        return web.json_response({"error": "login required"}, status=401)
    body = await request.json()
    client = _client(request)
    if auth.locked(client):
        return web.json_response({"error": "too many attempts, wait 5 minutes"}, status=429)
    if not auth.check_password(body.get("current") or ""):
        auth.failed(client)
        return web.json_response({"error": "current password is wrong"}, status=403)
    new = body.get("new") or ""
    if len(new) < 10:
        return web.json_response({"error": "use at least 10 characters"}, status=400)
    auth.set_password(new)
    auth.end_all()
    return _login_response(request, {"ok": True})


async def auth_logout(request: web.Request) -> web.Response:
    request.app[AUTH].end(request.cookies.get(COOKIE))
    resp = web.json_response({"ok": True})
    resp.del_cookie(COOKIE)
    return resp


# ---------------------------------------------------------------- data

def _since(request: web.Request, default_hours: float = 24) -> float:
    try:
        hours = float(request.query.get("hours", default_hours))
    except ValueError:
        hours = default_hours
    return time.time() - max(0.1, min(hours, 24 * 31)) * 3600


async def status(request: web.Request) -> web.Response:
    return web.json_response(request.app[ENGINE].status())


async def units(request: web.Request) -> web.Response:
    return web.json_response(db.units())


async def home_network(request: web.Request) -> web.Response:
    """D-53: the Wi-Fi routers, Thread networks and Matter devices, for other home apps such as ESP Fleet."""
    heard = request.app[ENGINE].discovery.heard

    def name(m: dict[str, Any]) -> str:
        host = m["host"].lower()
        d = db.device(":".join(host[i:i + 2] for i in range(0, 12, 2))) if len(host) == 12 else None
        d = d or (db.device_by_ip(m["address"]) if m["address"] else None)
        return (d and (d.get("user_name") or d.get("name"))) or ""

    return web.json_response({
        "routers": [{"name": u["alias"] or u["model"] or u["mac"], "macs": sorted({u["mac"], *u["macs"]})} for u in db.units()],
        "thread": heard["thread"], "matter": [{**m, "name": name(m)} for m in heard["matter"]], "heard": heard["at"]})


async def devices(request: web.Request) -> web.Response:
    devs = db.devices()
    try:
        health = (await asyncio.to_thread(request.app[ENGINE].analysis, 24))["devices"]
    except Exception:  # analysis must never break the device list
        health = {}
    for d in devs:
        h = health.get(d["mac"])
        if h:
            d["health"] = h["score"]
    now_at = {s["mac"]: s for s in db.latest_stations()}
    for d in devs:
        s = now_at.get(d["mac"])
        if s and time.time() - s["ts"] < 600:
            d["live"] = {k: s[k] for k in ("unit", "iface", "band", "rssi", "tx_rate", "rx_rate", "ts")}
    return web.json_response(devs)


async def device(request: web.Request) -> web.Response:
    mac = request.match_info["mac"].lower()
    d = db.device(mac)
    if not d:
        return web.json_response({"error": "unknown device"}, status=404)
    since = _since(request)
    evs = db.events(since, mac=mac, limit=5000)
    d["history"] = db.station_history(mac, since)
    d["journey"] = journeys.journey(evs, mac)
    st = journeys.stability(evs)
    d["stability"] = _stab_json(st[0]) if st else None
    d["findings"] = [f for f in journeys.findings(evs)]
    a = await asyncio.to_thread(request.app[ENGINE].analysis, 24)
    d["health"] = a["devices"].get(mac)
    d["issues"] = [i for i in a["issues"] if i["subject"] == mac or mac in (i.get("devices") or [])]
    d["daily"] = db.daily_summary(_day(-30), mac)
    d["ports"] = db.open_ports(mac)
    d["inventory"] = db.inventory_events(time.time() - 30 * 86400, mac)[:50]
    d["names"] = json.loads(d.get("names") or "{}")
    d["services"] = json.loads(d.get("services") or "[]")
    # What is normal for it (D-40), its other addresses (D-41) and today's rough patches.
    from .. import episodes, normals
    canon, macs = _family(request.app[ENGINE], mac)
    d["kind"] = normals.device_kind(d)
    d["kind_guess"] = normals.device_kind({**d, "user_kind": None})
    d["normal"] = db.device_normals_get().get(canon)
    d["addresses"] = macs
    fam = normals.canonicalise([e for m in macs for e in (evs if m == mac else db.events(since, mac=m, limit=5000))],
                               {m: canon for m in macs if m != canon})
    d["patches"] = episodes.rough_patches(fam).get(canon, [])
    return web.json_response(d)


async def device_update(request: web.Request) -> web.Response:
    mac = request.match_info["mac"].lower()
    body = await request.json()
    if "watched" in body:
        body["watched"] = 1 if body["watched"] else 0
    ok = db.update_enrichment(mac, **{k: (v if v != "" else None) for k, v in body.items()})
    return web.json_response({"ok": ok}, status=200 if ok else 404)


async def events(request: web.Request) -> web.Response:
    kinds = [k for k in request.query.get("kind", "").split(",") if k] or None
    return web.json_response(db.events(_since(request), mac=request.query.get("mac"), kinds=kinds,
                                       limit=min(int(request.query.get("limit", 500)), 5000)))


def _stab_json(s: journeys.DeviceStability) -> dict[str, Any]:
    return {"mac": s.mac, "connects": s.connects, "disconnects": s.disconnects, "kicks": s.kicks,
            "roam_attempts": s.roam_attempts, "roams": s.roams, "moved_away": s.moved_away,
            "units": sorted(s.units), "weakest_rssi": s.weakest_rssi, "score": s.score, "last_event": s.last_event}


async def stability(request: web.Request) -> web.Response:
    st = journeys.stability(db.events(_since(request), limit=100000))
    return web.json_response([_stab_json(s) for s in st if s.score > 0])


async def findings(request: web.Request) -> web.Response:
    return web.json_response(journeys.findings(db.events(_since(request), limit=100000)))


async def radios(request: web.Request) -> web.Response:
    return web.json_response(db.latest_radio())


async def collect(request: web.Request) -> web.Response:
    request.app[ENGINE].collect_now(full=True)
    return web.json_response({"ok": True})


# ---------------------------------------------------------------- analysis

def _day(offset: int = 0) -> str:
    import datetime as dt
    return (dt.date.today() + dt.timedelta(days=offset)).isoformat()


async def analysis_get(request: web.Request) -> web.Response:
    try:
        hours = max(1.0, min(float(request.query.get("hours", 24)), 24 * 31))
    except ValueError:
        hours = 24.0
    return web.json_response(await asyncio.to_thread(request.app[ENGINE].analysis, hours))


async def trends(request: web.Request) -> web.Response:
    from .. import analysis
    try:
        days = max(7, min(int(request.query.get("days", 30)), 366))
    except ValueError:
        days = 30
    rows = db.daily_summary(_day(-(days - 1)))
    cmp_rows = db.daily_summary(_day(-13))
    return web.json_response({"days": analysis.trend(rows), "compare": analysis.compare_periods(cmp_rows, 7, _day())})


# ---------------------------------------------------------------- topology, monitors, tests, discovery

async def esp_devices_get(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(request.app[ENGINE].esp_devices))


async def probes_get(request: web.Request) -> web.Response:
    from ..collectors.probes import view
    return web.json_response(await asyncio.to_thread(view, db.units(), db.devices()))


async def probe_add(request: web.Request) -> web.Response:
    """Ask an address directly (when the probe's announcements don't reach this PC)."""
    import ipaddress
    body = await request.json()
    try:
        ip = str(ipaddress.ip_address(str(body.get("ip") or "").strip()))
    except ValueError:
        return web.json_response({"error": "enter the probe's IP address (shown on its SETUP → ABOUT page)"}, status=400)
    if not ipaddress.ip_address(ip).is_private:
        return web.json_response({"error": "probes are on your home network: use a local address"}, status=400)
    eng = request.app[ENGINE]

    def go():
        st, info = eng.probes.http("GET", ip, "/api/info", None, None, 5)
        if st != 200 or not info.get("probe"):
            return {"ok": False, "error": f"no MeshLens probe answered at {ip}"}
        eng.probes.seen({"id": info["probe"], "ip": ip, "chip": info.get("chip"), "bands": ",".join(info.get("bands") or []),
                         "firmware": info.get("firmware"), "adopted": info.get("adopted")})
        eng.probes.poll()
        return {"ok": True, "id": info["probe"]}
    try:
        res = await asyncio.to_thread(go)
    except OSError as e:
        res = {"ok": False, "error": f"no answer from {ip}: {e}"}
    return web.json_response(res, status=200 if res["ok"] else 400)


async def probe_action(request: web.Request) -> web.Response:
    pid, action = request.match_info["pid"], request.match_info["action"]
    eng = request.app[ENGINE]
    body = await request.json()
    fn = {"pair": lambda: eng.probes.start_pairing(pid),
          "confirm": lambda: eng.probes.confirm_pairing(pid, str(body.get("code") or "").strip()),
          "placement": lambda: eng.probes.set_placement(pid, str(body.get("room") or ""), str(body.get("spot") or "")),
          "forget": lambda: eng.probes.forget(pid)}[action]
    try:
        res = await asyncio.to_thread(fn)
    except KeyError:
        return web.json_response({"error": "unknown probe"}, status=404)
    except OSError as e:
        res = {"ok": False, "error": f"the probe didn't answer: {e}"}
    if res.get("ok"):
        with eng._lock:
            eng._analysis.clear()
            eng._channels = None
    return web.json_response(res, status=200 if res.get("ok") else 400)


async def checklist_get(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(request.app[ENGINE].checklist))


async def devices_watch(request: web.Request) -> web.Response:
    """Watch (or stop watching) several devices at once: {"macs": [...], "watched": bool}."""
    body = await request.json()
    macs = [str(m).lower() for m in body.get("macs") or []][:200]
    n = sum(1 for m in macs if db.update_enrichment(m, watched=1 if body.get("watched", True) else 0))
    eng = request.app[ENGINE]
    with eng._lock:
        eng._analysis.clear()
    return web.json_response({"ok": True, "changed": n})


async def changes_get(request: web.Request) -> web.Response:
    eng = request.app[ENGINE]

    def go():
        out = db.changes(time.time() - 90 * 86400)
        for c in out[:10]:
            c["impact"] = eng.change_impact(c["ts"])
        return out
    return web.json_response(await asyncio.to_thread(go))


async def change_add(request: web.Request) -> web.Response:
    body = await request.json()
    note = str(body.get("note") or "").strip()[:200]
    if not note:
        return web.json_response({"error": "say what you changed"}, status=400)
    try:
        ts = float(body.get("ts") or time.time())
    except (TypeError, ValueError):
        ts = time.time()
    ts = min(ts, time.time())
    return web.json_response({"ok": True, "id": db.add_change(ts, note)})


async def change_delete(request: web.Request) -> web.Response:
    db.delete_change(int(request.match_info["cid"]))
    return web.json_response({"ok": True})


async def hidden_get(request: web.Request) -> web.Response:
    return web.json_response(db.hidden_issues())


async def hide_post(request: web.Request) -> web.Response:
    """Hide (or show again) one issue for one subject: {"rule", "subject", "hidden": bool, "title"}."""
    body = await request.json()
    rule, subject = str(body.get("rule") or ""), str(body.get("subject") or "")
    if not rule or not subject:
        return web.json_response({"error": "rule and subject are required"}, status=400)
    title = str(body.get("title") or "")[:200] or None
    await asyncio.to_thread(request.app[ENGINE].set_issue_hidden, rule, subject, bool(body.get("hidden", True)), title)
    return web.json_response({"ok": True})


async def channels_get(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(request.app[ENGINE].channels))


async def topology_get(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(request.app[ENGINE].topology))


async def monitor_live(request: web.Request) -> web.Response:
    eng = request.app[ENGINE]
    return web.json_response(eng.monitor.live() + eng.dns.live())


async def monitor_history(request: web.Request) -> web.Response:
    since = _since(request)
    rows = db.ping_minutes(since, request.query.get("target"))
    by: dict[str, dict[str, Any]] = {}
    for r in rows:
        t = by.setdefault(r["target"], {"target": r["target"], "kind": r["kind"], "label": r["label"], "rows": []})
        t["rows"].append([r["ts"], r["avg_ms"], r["max_ms"], r["jitter_ms"], r["lost"], r["sent"]])
    return web.json_response(list(by.values()))


async def speedtest_run(request: web.Request) -> web.Response:
    engine: Engine = request.app[ENGINE]
    body = await request.json() if request.can_read_body else {}
    if (body or {}).get("where") == "router":
        res = await asyncio.to_thread(engine.run_router_speedtest, "manual")
        return web.json_response(res, status=409 if (res.get("error") or "").startswith(("router speed tests are off", "a router")) else 200)
    res = await asyncio.to_thread(engine.run_speedtest, "manual")
    return web.json_response(res, status=409 if res.get("error") == "a speed test is already running" else 200)


async def speedtests_get(request: web.Request) -> web.Response:
    try:
        days = max(1, min(int(request.query.get("days", 30)), 366))
    except ValueError:
        days = 30
    return web.json_response(db.speed_tests(time.time() - days * 86400))


async def powerline_get(request: web.Request) -> web.Response:
    from ..collectors.devolo import links
    adapters = db.plc_adapters()
    rates = db.plc_latest_rates()
    hist = db.plc_rate_history(time.time() - 7 * 86400)
    return web.json_response({"adapters": adapters, "links": links(adapters, rates), "history": hist,
                              "status": request.app[ENGINE].devolo.status})


async def discovery_run(request: web.Request) -> web.Response:
    body = await request.json()
    what = body.get("what")
    if what not in ("sweep", "services", "ports"):
        return web.json_response({"error": "what must be sweep, services or ports"}, status=400)
    mac = (body.get("mac") or "").lower() or None
    if mac and not db.device(mac):
        return web.json_response({"error": "unknown device"}, status=404)
    request.app[ENGINE].discovery.request(what, mac)
    return web.json_response({"ok": True})


# ---------------------------------------------------------------- phones: addresses, QR, home-screen app

def _connect_urls(request: web.Request) -> list[dict[str, Any]]:
    from . import connect
    engine = request.app[ENGINE]
    adv = getattr(engine, "advertiser", None)
    if engine.cfg.web.bind in ("127.0.0.1", "localhost"):
        return []
    return connect.urls(engine.cfg.web.port, engine.cfg.router.host, bool(adv and adv.ok))


async def connect_info(request: web.Request) -> web.Response:
    engine = request.app[ENGINE]
    local_only = engine.cfg.web.bind in ("127.0.0.1", "localhost")
    return web.json_response({"urls": await asyncio.to_thread(_connect_urls, request), "local_only": local_only})


async def connect_qr(request: web.Request) -> web.Response:
    from . import connect
    urls = await asyncio.to_thread(_connect_urls, request)
    try:
        i = int(request.query.get("i", 0))
        url = urls[i]["url"]
    except (ValueError, IndexError):
        return web.json_response({"error": "no such address"}, status=404)
    return web.Response(body=connect.qr_svg(url), content_type="image/svg+xml")


_ICONS: dict[int, bytes] = {}


async def icon(request: web.Request) -> web.Response:
    from . import connect
    size = int(request.match_info["size"])
    if size not in _ICONS:
        _ICONS[size] = connect.icon_png(size)
    return web.Response(body=_ICONS[size], content_type="image/png", headers={"Cache-Control": "max-age=86400"})


async def manifest(request: web.Request) -> web.Response:
    return web.json_response({
        "name": "MeshLens", "short_name": "MeshLens", "start_url": "/", "display": "standalone",
        "background_color": "#0e1218", "theme_color": "#2463eb",
        "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]},
        content_type="application/manifest+json")


async def graphs_get(request: web.Request) -> web.Response:
    from .. import graphs
    try:
        hours = max(1.0, min(float(request.query.get("hours", 24)), 24 * 31))
    except ValueError:
        hours = 24.0
    return web.json_response(await asyncio.to_thread(graphs.collect_cached, hours))


async def unit_detail(request: web.Request) -> web.Response:
    from .. import unitview
    d = await asyncio.to_thread(unitview.detail, request.match_info["mac"])
    return web.json_response(d) if d else web.json_response({"error": "unknown unit"}, status=404)


async def export_datasets(request: web.Request) -> web.Response:
    from .. import export
    return web.json_response([{"key": k, "label": v[0], "ranged": v[1] is not None} for k, v in export.DATASETS.items()])


async def export_get(request: web.Request) -> web.StreamResponse:
    """GET /api/export?d=events,signal&from=2026-11-01T00:00&to=2026-11-08T00:00&format=csv|json|zip"""
    from .. import export
    q = request.query
    keys = [k for k in (q.get("d") or "").split(",") if k]
    if not keys or any(k not in export.DATASETS for k in keys):
        return web.json_response({"error": "choose datasets: " + ", ".join(export.DATASETS)}, status=400)
    try:
        t1 = export.parse_time(q.get("to"), time.time())
        t0 = export.parse_time(q.get("from"), t1 - 86400)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    if t0 >= t1:
        return web.json_response({"error": "'from' must be before 'to'"}, status=400)
    fmt = q.get("format", "csv")
    stamp = time.strftime("%Y%m%d-%H%M", time.localtime(t0)) + "_" + time.strftime("%Y%m%d-%H%M", time.localtime(t1))
    if fmt == "json" and len(keys) > 1:
        resp = web.StreamResponse(headers={"Content-Type": "application/json; charset=utf-8",
                                           "Content-Disposition": f'attachment; filename="meshlens_{stamp}.json"'})
        await resp.prepare(request)
        it = export.json_multi_chunks(keys, t0, t1)
        while True:
            chunk = await asyncio.to_thread(lambda: next(it, None))
            if chunk is None:
                break
            await resp.write(chunk)
        await resp.write_eof()
        return resp
    if fmt == "zip" or len(keys) > 1:
        body = await asyncio.to_thread(export.zip_file, keys, t0, t1)
        return web.Response(body=body, content_type="application/zip",
                            headers={"Content-Disposition": f'attachment; filename="meshlens_{stamp}.zip"'})
    key = keys[0]
    ext, ctype, gen = ("json", "application/json", export.json_chunks) if fmt == "json" else ("csv", "text/csv", export.csv_chunks)
    resp = web.StreamResponse(headers={"Content-Type": f"{ctype}; charset=utf-8",
                                       "Content-Disposition": f'attachment; filename="meshlens_{key}_{stamp}.{ext}"'})
    await resp.prepare(request)
    it = gen(key, t0, t1)
    while True:
        chunk = await asyncio.to_thread(lambda: next(it, None))
        if chunk is None:
            break
        await resp.write(chunk)
    await resp.write_eof()
    return resp


async def hostpc_get(request: web.Request) -> web.Response:
    engine = request.app[ENGINE]
    units = {u["mac"]: u.get("alias") or u.get("model") or u["mac"] for u in db.units()}
    scan = db.air_scan_latest()
    for b in scan:
        b["unit_name"] = units.get(b.get("own_unit"))
    st = engine.host.status
    return web.json_response({"enabled": engine.cfg.hostpc.enabled, "link": st.get("link"), "adapters": st.get("adapters"),
                              "last_scan": st.get("last_scan"), "scan": scan})


def _family(engine: Any, mac: str) -> tuple[str, list[str]]:
    """A device's canonical address and every address it uses (Wi-Fi 7 pairs, D-41)."""
    pairs = getattr(engine, "pairs", lambda: {})() or {}
    canon = pairs.get(mac, mac)
    return canon, [canon] + sorted(a for a, c in pairs.items() if c == canon)


def _story(engine: Any, mac: str, at: float, span: float) -> dict[str, Any]:
    from .. import normals, story
    from ..names import display_name
    canon, macs = _family(engine, mac)
    lo, hi = at - span, at + span
    evs, sms = [], []
    for m in macs:
        evs += db.events(lo, mac=m, until=hi, limit=5000)
        sms += [s for s in db.station_history(m, lo) if s["ts"] <= hi]
    pairs = {m: canon for m in macs if m != canon}
    pings = [p for p in db.ping_minutes(lo) if p["ts"] <= hi]
    out = story.story(canon, at, span, normals.canonicalise(evs, pairs), normals.canonicalise(sms, pairs), pings,
                      db.units(), display_name(db.device(canon), canon))
    out["addresses"] = macs
    return out


async def weekly_get(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(request.app[ENGINE].weekly_report))


async def device_story(request: web.Request) -> web.Response:
    """What happened to a device around a moment (``at``, default now; ``span`` seconds each side, max 2 h)."""
    try:
        at = float(request.query.get("at") or time.time())
        span = max(300.0, min(float(request.query.get("span") or 1800), 7200.0))
    except ValueError:
        return web.json_response({"error": "at and span must be numbers"}, status=400)
    mac = request.match_info["mac"].lower()
    return web.json_response(await asyncio.to_thread(_story, request.app[ENGINE], mac, at, span))


async def device_graphs(request: web.Request) -> web.Response:
    from .. import graphs
    try:
        hours = max(1.0, min(float(request.query.get("hours", 24)), 24 * 31))
    except ValueError:
        hours = 24.0
    return web.json_response(await asyncio.to_thread(graphs.device, request.match_info["mac"], hours))


async def update_check(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(request.app[ENGINE].check_update))


async def update_install(request: web.Request) -> web.Response:
    engine: Engine = request.app[ENGINE]
    if not engine.update_info.get("available"):
        return web.json_response({"error": "no update available"}, status=409)
    import threading
    threading.Thread(target=engine.install_update, daemon=True).start()
    return web.json_response({"ok": True})


async def ports_get(request: web.Request) -> web.Response:
    return web.json_response(db.open_ports())


# ---------------------------------------------------------------- settings

SECRET_SECTIONS = ("router", "pihole", "homeassistant", "unifi", "espfleet")
INFRA_VENDORS = ("ubiquiti", "tp-link", "tp link", "devolo", "netgear", "cisco", "zyxel", "d-link", "mikrotik",
                 "aruba", "hewlett", "linksys", "draytek")


def _settings_payload(engine: Engine) -> dict[str, Any]:
    cfg = engine.cfg
    out = cfg.as_dict()
    out["secret_set"] = {s: secrets.has_secret(secrets.SERVICE_KINDS[s], secrets.service_ident(s, cfg))
                         for s in SECRET_SECTIONS if s == "router" or getattr(cfg, s).url}
    for d in out["devices"]:
        d["ident"] = secrets.device_ident(d["host"], d["username"])
        d["password_set"] = bool(d["host"]) and secrets.has_secret("device", d["ident"])
    out["device_kinds"] = list(config_mod.DEVICE_KINDS)
    known = {d["host"] for d in out["devices"]}
    out["suggested_devices"] = [
        {"name": d.get("user_name") or d.get("name") or d["mac"], "host": d["ip"], "vendor": d["vendor"], "mac": d["mac"]}
        for d in db.devices()
        if d.get("ip") and d["ip"] not in known and d.get("vendor")
        and any(v in d["vendor"].lower() for v in INFRA_VENDORS) and (d.get("wired") or "devolo" in d["vendor"].lower())]
    out["config_file"] = str(cfg.path)
    return out


async def settings_get(request: web.Request) -> web.Response:
    return web.json_response(_settings_payload(request.app[ENGINE]))


def _apply(engine: Engine, new_cfg: config_mod.Config) -> web.Response | None:
    errs = config_mod.validate(new_cfg)
    if errs:
        return web.json_response({"error": "; ".join(errs)}, status=400)
    new_cfg.save()
    engine.apply_config(new_cfg)
    return None


async def settings_section(request: web.Request) -> web.Response:
    """Save one settings section. Secrets (password/token) go to the Credential Manager, never to the file."""
    engine: Engine = request.app[ENGINE]
    section = request.match_info["section"]
    if section not in config_mod.SECTIONS:
        return web.json_response({"error": "unknown section"}, status=404)
    body = await request.json()
    if not isinstance(body, dict):
        return web.json_response({"error": "object required"}, status=400)
    secret = body.pop("secret", None) or body.pop("password", None)
    clear = bool(body.pop("clear_secret", None) or body.pop("clear_password", None))
    old_cfg = engine.cfg
    old_ident = secrets.service_ident(section, old_cfg) if section in SECRET_SECTIONS else None
    raw = old_cfg.as_dict()
    raw[section] = {**raw[section], **body}
    try:
        new_cfg = config_mod.from_dict(raw)
    except (TypeError, ValueError) as e:
        return web.json_response({"error": f"invalid value: {e}"}, status=400)
    err = _apply(engine, new_cfg)
    if err:
        return err
    if section in SECRET_SECTIONS:
        kind, ident = secrets.SERVICE_KINDS[section], secrets.service_ident(section, new_cfg)
        if clear:
            secrets.clear_secret(kind, ident)
        elif secret:
            secrets.set_secret(kind, ident, str(secret))
        elif (section == "router" and ident != old_ident and new_cfg.router.host == old_cfg.router.host
              and secrets.has_secret(kind, old_ident)):
            # Same router, new port or username: keep the password. A new address needs it entered again.
            secrets.set_secret(kind, ident, secrets.get_secret(kind, old_ident) or "")
    if section == "router":
        engine.collect_now(full=True)
    return web.json_response(_settings_payload(engine))


async def settings_devices(request: web.Request) -> web.Response:
    """Replace the list of switch / powerline / other device logins."""
    engine: Engine = request.app[ENGINE]
    items = (await request.json()).get("devices")
    if not isinstance(items, list) or not all(isinstance(d, dict) for d in items):
        return web.json_response({"error": "devices list required"}, status=400)
    live = [d for d in items if not d.get("removed")]
    raw = engine.cfg.as_dict()
    raw["devices"] = [{k: v for k, v in d.items() if k in ("name", "kind", "host", "username", "notes")} for d in live]
    try:
        new_cfg = config_mod.from_dict(raw)
    except (TypeError, ValueError) as e:
        return web.json_response({"error": f"invalid value: {e}"}, status=400)
    err = _apply(engine, new_cfg)
    if err:
        return err
    keep = set()
    for d, item in zip(new_cfg.devices, live):
        ident = secrets.device_ident(d.host, d.username)
        keep.add(ident)
        orig = item.get("orig_ident")
        if item.get("clear_password"):
            secrets.clear_secret("device", ident)
        elif item.get("password"):
            secrets.set_secret("device", ident, str(item["password"]))
        elif orig and orig != ident and orig.split("@")[-1] == d.host.lower() and secrets.has_secret("device", orig):
            secrets.set_secret("device", ident, secrets.get_secret("device", orig) or "")
    for item in items:  # Removed or renamed entries: drop passwords nothing uses any more.
        orig = item.get("orig_ident")
        if orig and orig not in keep:
            secrets.clear_secret("device", orig)
    return web.json_response(_settings_payload(engine))


async def settings_test(request: web.Request) -> web.Response:
    """Read-only connection test with the stored (or just typed, unsaved) secret."""
    engine: Engine = request.app[ENGINE]
    section = request.match_info["section"]
    if section not in ("pihole", "homeassistant", "unifi"):
        return web.json_response({"error": "nothing to test for this section"}, status=404)
    cfg = engine.cfg
    svc = getattr(cfg, section)
    if not svc.url:
        return web.json_response({"ok": False, "detail": "Enter and save the address first."})
    body = await request.json()
    secret = (body or {}).get("secret") or secrets.get_secret(secrets.SERVICE_KINDS[section],
                                                              secrets.service_ident(section, cfg))
    if not secret:
        return web.json_response({"ok": False, "detail": "No password or token stored yet."})
    try:
        if section == "pihole":
            res = await integrations.test_pihole(svc.url, svc.version, secret, svc.verify_tls)
        elif section == "homeassistant":
            res = await integrations.test_homeassistant(svc.url, secret, svc.verify_tls)
        else:
            res = await integrations.test_unifi(svc.url, svc.username, secret, svc.site, svc.verify_tls)
    except Exception as e:  # network errors, bad certificates, non-JSON answers
        res = {"ok": False, "detail": f"Could not connect: {type(e).__name__}: {e}"}
    return web.json_response(res)


# ---------------------------------------------------------------- running

def run_in_thread(engine: Engine, auth: Auth, host: str, port: int) -> tuple[asyncio.AbstractEventLoop, Any]:
    """Start the server on its own event loop thread (used by the tray app)."""
    import threading

    loop = asyncio.new_event_loop()
    started = threading.Event()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        runner = web.AppRunner(build_app(engine, auth), access_log=None)
        loop.run_until_complete(runner.setup())
        loop.run_until_complete(web.TCPSite(runner, host, port).start())
        if host not in ("127.0.0.1", "localhost"):
            from .connect import Advertiser
            engine.advertiser = Advertiser()
            engine.advertiser.start(port, engine.cfg.router.host)
        log.info("web UI on http://%s:%s", "localhost" if host in ("0.0.0.0", "127.0.0.1") else host, port)
        started.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())

    t = threading.Thread(target=_run, name="meshlens-web", daemon=True)
    t.start()
    started.wait(10)
    return loop, t
