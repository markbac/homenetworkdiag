"""D-43: other pages may show MeshLens in a frame only when listed in web.frame_ancestors."""
import asyncio

from aiohttp.test_utils import TestClient, TestServer

from meshlens import config
from meshlens.web.auth import Auth
from meshlens.web.server import build_app, frame_ancestors_policy

from test_web import FakeEngine


def test_policy():
    assert frame_ancestors_policy([]) == "frame-ancestors 'none'"
    assert frame_ancestors_policy(["http://board.example.uk/", " ", "http://10.0.10.5:8101"]) == \
        "frame-ancestors 'self' http://board.example.uk http://10.0.10.5:8101"


def test_settings():
    assert config.from_dict({}).web.frame_ancestors == []
    ok = config.from_dict({"web": {"frame_ancestors": ["http://board.example.uk", "https://10.0.10.5:8101/"]}})
    assert not config.validate(ok)
    for bad in ("*", "board.example.uk", "javascript:alert(1)", "http://a.uk; script-src *", "http://a.uk/path"):
        assert config.validate(config.from_dict({"web": {"frame_ancestors": [bad]}})), bad


def test_headers(tmp_home):
    engine = FakeEngine()

    async def scenario():
        app = build_app(engine, Auth(tmp_home / "web_auth.json"))
        async with TestClient(TestServer(app)) as c:
            r = await c.get("/")
            assert r.headers["X-Frame-Options"] == "DENY"
            assert r.headers["Content-Security-Policy"].endswith("frame-ancestors 'none'")
            engine.cfg.web.frame_ancestors = ["http://board.example.uk"]
            r = await c.get("/")
            assert "X-Frame-Options" not in r.headers
            csp = r.headers["Content-Security-Policy"]
            assert csp.endswith("frame-ancestors 'self' http://board.example.uk")
            assert "script-src 'self'" in csp          # nothing else is loosened

    asyncio.run(scenario())
