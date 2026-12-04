import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer
from multidict import CIMultiDict

from meshlens import config
from meshlens.web.auth import Auth
from meshlens.web.home import from_home
from meshlens.web.server import build_app

from test_web import FakeEngine

NETS = ["10.0.10.0/23"]
NAMES = ["meshlens.example.uk"]
PHONE, SERVER, BRIDGE, PUBLIC = "10.0.10.50", "10.0.10.20", "192.168.0.2", "203.0.113.9"


def home(remote, host, names=NAMES, **headers):
    return from_home(remote, host, CIMultiDict({k.replace("_", "-"): v for k, v in headers.items()}), NETS, names)


@pytest.mark.parametrize("remote,host,headers", [
    (PHONE, "10.0.10.20:8787", {}),
    ("127.0.0.1", "localhost:8787", {}),
    ("::1", "[::1]:8787", {}),
    ("::ffff:10.0.10.50", "10.0.10.20:8787", {}),
    ("127.0.0.1", "meshlens.example.uk", {"X_Forwarded_For": PHONE, "X_Forwarded_Host": "meshlens.example.uk"}),
    ("127.0.0.1", "MeshLens.local", {"X_Forwarded_For": PHONE}),
    (PHONE, "10.0.10.20:8787", {"Origin": "http://10.0.10.20:8787", "Sec_Fetch_Site": "same-origin"}),
])
def test_home(remote, host, headers):
    assert home(remote, host, **headers)


@pytest.mark.parametrize("remote,host,headers", [
    (PUBLIC, "10.0.10.20:8787", {}),                                                    # port opened on the router
    (BRIDGE, "meshlens.outside.info", {"X_Forwarded_For": PUBLIC}),                      # tunnel -> proxy container
    (SERVER, "meshlens.outside.info", {}),                                               # same, seen as a home address
    (SERVER, "meshlens.example.uk", {"CF_Connecting_IP": PUBLIC}),                       # tunnel under a home name
    (SERVER, "meshlens.example.uk", {"CF_Ray": "x"}),
    ("127.0.0.1", "meshlens.example.uk", {"X_Forwarded_For": PUBLIC}),                   # proxy with an outside visitor
    ("127.0.0.1", "meshlens.example.uk", {"X_Forwarded_For": f"{PHONE}, {PUBLIC}"}),     # faked first hop
    ("127.0.0.1", "meshlens.example.uk", {"X_Forwarded_For": f"{PUBLIC}, {PHONE}"}),
    ("127.0.0.1", "meshlens.example.uk", {"X_Forwarded_For": "rubbish"}),
    ("127.0.0.1", "meshlens.example.uk", {"X_Forwarded_Host": "meshlens.outside.info"}),
    ("127.0.0.1", "meshlens.example.uk", {"Forwarded": "for=10.0.10.50"}),
    (PHONE, "evil.example.com", {}),                                                     # DNS rebinding
    (PHONE, "notmeshlens.example.uk", {}),
    (PHONE, "meshlens.example.uk.evil.com", {}),
    (PHONE, "", {}),
    (None, "10.0.10.20", {}),
    (PHONE, "10.0.10.20:8787", {"Origin": "http://evil.example.com"}),                  # another website acting on it
    (PHONE, "10.0.10.20:8787", {"Origin": "null"}),
    (PHONE, "10.0.10.20:8787", {"Sec_Fetch_Site": "cross-site"}),
])
def test_not_home(remote, host, headers):
    assert not home(remote, host, **headers)


def test_every_forwarded_for_line_counts():
    h = CIMultiDict([("X-Forwarded-For", PHONE), ("X-Forwarded-For", PUBLIC)])
    assert not from_home("127.0.0.1", "meshlens.example.uk", h, NETS, NAMES)


def test_whole_domain():
    assert home(PHONE, "meshlens.example.uk", names=[".example.uk"])
    assert not home(PHONE, "badexample.uk", names=[".example.uk"])


def test_server(tmp_home, monkeypatch):
    monkeypatch.setattr("meshlens.config.Config.save", lambda self: None)
    engine = FakeEngine()

    async def scenario():
        app = build_app(engine, Auth(tmp_home / "web_auth.json"))
        async with TestClient(TestServer(app)) as c:
            engine.cfg.web.login_at_home = False
            st = await (await c.get("/api/auth/state")).json()
            assert st["setup_needed"] and not st["logged_in"]          # a password must exist first
            assert (await c.get("/api/devices")).status == 401
            app_auth = Auth(tmp_home / "web_auth.json")
            app_auth.set_password("correct horse battery")
            st = await (await c.get("/api/auth/state")).json()
            assert st["logged_in"] and st["no_login_needed"]
            assert (await c.get("/api/devices")).status == 200
            away = {"Host": "meshlens.outside.info"}
            assert (await c.get("/api/devices", headers=away)).status == 401
            assert not (await (await c.get("/api/auth/state", headers=away)).json())["logged_in"]
            assert (await c.post("/api/collect", json={}, headers={"Origin": "http://evil.example.com"})).status == 401
            # Changing the password still needs the old one.
            assert (await c.post("/api/auth/password", json={"current": "no", "new": "x" * 12})).status == 403
            # Away, the password works as before.
            r = await c.post("/api/auth/login", json={"password": "correct horse battery"}, headers=away)
            assert r.status == 200
            cookie = {"Cookie": f"meshlens_session={r.cookies['meshlens_session'].value}"}
            assert (await c.get("/api/devices", headers={**away, **cookie})).status == 200
            engine.cfg.web.login_at_home = True
            c.session.cookie_jar.clear()
            assert (await c.get("/api/devices")).status == 401         # default: asked everywhere

    asyncio.run(scenario())


def test_settings():
    cfg = config.from_dict({"web": {"login_at_home": False, "home_names": ["meshlens.example.uk", ".example.uk"]}})
    assert cfg.web.login_at_home is False and not config.validate(cfg)
    assert config.from_dict({}).web.login_at_home is True
    assert config.validate(config.from_dict({"web": {"home_names": ["http://x/"]}}))
    assert config.validate(config.from_dict({"web": {"home_names": ["."]}}))
