import asyncio
import json
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from meshlens import config
from meshlens.discovery import services
from meshlens.discovery.homenet import Record, read
from meshlens.store import db
from meshlens.web.auth import Auth
from meshlens.web.server import _allowed, build_app

from test_web import FakeEngine

OMR = b"\x40\xfd\x12\x34\x56\x78\x9a\x00\x01"          # fd12:3456:789a:1::/64
TXT = {b"nn": b"Home-1234", b"xp": b"\x01\x02\x03\x04\x05\x06\x07\x08", b"pt": b"part", b"tv": b"1.4.0"}


def border(name, ip, **more):
    return Record("_meshcop._udp", name, "box-" + name.lower(), [ip, "fe80::1"], {**TXT, **{k.encode(): v for k, v in more.items()}})


def matter(host, *addresses, node="0011223344556677-0000000000000001"):
    return Record("_matter._tcp", node, host, list(addresses), {b"": None})


def test_thread_network_and_its_border_routers():
    got = read([border("Hub", "10.0.10.34", vn=b"IKEA", mn=b"DIRIGERA", omr=OMR), border("TV", "10.0.10.8", vn=b"Google Inc.", mn=b"TV Streamer")])
    assert got["thread"] == [{"name": "Home-1234", "id": "0102030405060708", "split": False, "border_routers": [
        {"name": "Hub", "vendor": "IKEA", "model": "DIRIGERA", "version": "1.4.0", "address": "10.0.10.34"},
        {"name": "TV", "vendor": "Google Inc.", "model": "TV Streamer", "version": "1.4.0", "address": "10.0.10.8"}]}]


def test_a_network_in_two_parts():
    assert read([border("A", "10.0.10.1"), border("B", "10.0.10.2", pt=b"xxxx")])["thread"][0]["split"]


def test_two_networks():
    got = read([border("A", "10.0.10.1"), border("B", "10.0.10.2", nn=b"Other", xp=b"\x01" * 8, pt=b"xxxx")])["thread"]
    assert [(n["name"], n["split"]) for n in got] == [("Home-1234", False), ("Other", False)]


def test_matter_devices_and_how_they_connect():
    got = read([border("Hub", "10.0.10.34", omr=OMR),
                matter("0A1B2C3D4E5F6071", "fd12:3456:789a:1:2207::1"), matter("AABBCCDDEE01", "fd12:3456:789a:1:2207::2"),  # both in the Thread range
                matter("0A0B0C0D0E01", "10.0.10.51", "fe80::2"), matter("0A0B0C0D0E02", "fd94::1"),
                matter("0A0B0C0D0E030000", "10.0.10.44", "fd94::2"),                                                        # a server, not Thread
                matter("0A0B0C0D0E01", "10.0.10.51", node="0011223344556677-0000000000000002")])["matter"]
    assert {m["host"]: (m["over"], m["address"]) for m in got} == {
        "0A1B2C3D4E5F6071": ("Thread", ""), "AABBCCDDEE01": ("Thread", ""), "0A0B0C0D0E01": ("Wi-Fi or Ethernet", "10.0.10.51"),
        "0A0B0C0D0E02": ("Wi-Fi or Ethernet", ""), "0A0B0C0D0E030000": ("Wi-Fi or Ethernet", "10.0.10.44")}
    assert len(got) == 5


def test_thread_without_a_range_to_go_by():
    got = read([matter("0A1B2C3D4E5F6071", "fd33::1")])["matter"]
    assert got[0]["over"] == "Thread"


def test_rubbish_is_left_out():
    got = read([Record("_meshcop._udp", "A\n" * 99, "a", ["x"], {b"nn": b"\xff\xfe", b"xp": None, b"omr": b"\x99"}), matter("h", "nonsense"), matter("")])
    assert len(got["thread"]) == 1 and len(got["thread"][0]["border_routers"][0]["name"]) <= 60
    assert [m["host"] for m in got["matter"]] == ["h"]


def test_the_browse_keeps_what_thread_needs(monkeypatch):
    info = mock.Mock(properties={b"nn": b"Home-1234"}, server="box.local.")
    info.parsed_addresses.return_value = ["fd12::1"]
    zc = mock.Mock()
    zc.get_service_info.return_value = info

    def browser(_zc, type_, listener):
        if type_.startswith("_meshcop"):
            listener.add_service(_zc, type_, "Hub." + type_)
        return mock.Mock()
    monkeypatch.setattr("zeroconf.Zeroconf", lambda **k: zc)
    monkeypatch.setattr("zeroconf.ServiceBrowser", browser)
    monkeypatch.setattr("zeroconf.ZeroconfServiceTypes.find", lambda **k: ())
    heard = []
    assert services.mdns_browse(0, heard) == {}            # IPv6 only, so no device of the list
    assert heard == [Record("_meshcop._udp", "Hub", "box", ["fd12::1"], {b"nn": b"Home-1234"})]


def asks(path, remote, method="GET", login_at_home=False, configured=True, apps=("172.16.0.0/12",), **headers):
    engine = FakeEngine()
    engine.cfg.web.login_at_home = login_at_home
    engine.cfg.network.subnets = ["10.0.10.0/23"]
    engine.cfg.web.app_networks = list(apps)
    auth = mock.Mock(configured=configured)
    auth.valid.return_value = False
    transport = mock.Mock()
    transport.get_extra_info.side_effect = lambda k, d=None: (remote, 1) if k == "peername" else d
    return _allowed(make_mocked_request(method, path, headers={"Host": "10.0.10.20:8787", **headers}, app=build_app(engine, auth), transport=transport))


def test_who_may_ask():
    """Other containers on the same server may read this one address. Everything else keeps its rule."""
    box = "172.19.0.3"
    assert asks("/api/home-network", box) and asks("/api/home-network", "10.0.10.50")
    for path in ("/api/units", "/api/devices", "/api/settings", "/api/home-network/x"):
        assert not asks(path, box), path
    assert not asks("/api/home-network", box, apps=())                 # off unless it is set
    assert not asks("/api/home-network", "10.200.14.2")
    assert asks("/api/home-network", "10.200.14.2", apps=("10.200.0.0/16",))
    assert not asks("/api/home-network", box, method="POST")
    assert not asks("/api/home-network", box, login_at_home=True)
    assert not asks("/api/home-network", box, configured=False)
    assert not asks("/api/home-network", "203.0.113.9")
    assert not asks("/api/home-network", box, **{"CF-Ray": "x"})
    assert not asks("/api/home-network", box, **{"X-Forwarded-For": "203.0.113.9"})
    assert not asks("/api/home-network", box, **{"Host": "evil.example.com"})
    assert not asks("/api/home-network", box, **{"Origin": "http://evil.example.com"})


def test_the_setting():
    assert config.Config().web.app_networks == []
    for good in ("10.200.0.0/16", "172.16.0.0/12", "192.168.100.0/24"):
        assert not config.validate(config.from_dict({"web": {"app_networks": [good]}})), good
    for bad in ("0.0.0.0/0", "203.0.113.0/24", "10.0.0.0/7", "rubbish"):
        assert config.validate(config.from_dict({"web": {"app_networks": [bad]}})), bad


def test_the_answer(tmp_home):
    engine = FakeEngine()
    engine.discovery = mock.Mock(heard={**read([matter("0A0B0C0D0E01", "10.0.10.51"), matter("0A1B2C3D4E5F6071", "fd33::1")]), "at": 5.0})
    engine.cfg.web.login_at_home = False
    db.upsert_unit("02:11:22:33:44:64", alias="Office", model="X", macs=json.dumps(["02:11:22:33:44:64", "06:11:22:13:44:64"]))
    db.upsert_device("0a:0b:0c:0d:0e:01", 1.0, ip="10.0.10.51")
    db.update_enrichment("0a:0b:0c:0d:0e:01", user_name="Kitchen speaker")
    auth = Auth(tmp_home / "web_auth.json")
    auth.set_password("correct horse battery")

    async def scenario():
        async with TestClient(TestServer(build_app(engine, auth))) as c:
            return await (await c.get("/api/home-network")).json()
    got = asyncio.run(scenario())
    assert got["routers"] == [{"name": "Office", "macs": ["02:11:22:33:44:64", "06:11:22:13:44:64"]}]
    assert {m["host"]: m["name"] for m in got["matter"]} == {"0A0B0C0D0E01": "Kitchen speaker", "0A1B2C3D4E5F6071": ""}
    assert got["thread"] == [] and got["heard"] == 5.0
