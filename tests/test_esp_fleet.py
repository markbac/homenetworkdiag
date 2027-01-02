"""ESP32 connections read from ESP Fleet: cleaning, events, the weak-router issue, the page's data (invented addresses)."""
import asyncio
import copy

import pytest
from aiohttp import web

from meshlens import espdevices, graphs
from meshlens.collectors import espfleet as E
from meshlens.config import AnalysisConfig, Config

NOW = 1_800_000_000.0
ID, MAC = "0a1b2c0a0b0c", "0a:1b:2c:0a:0b:0c"
LOUNGE, OFFICE = "02:28:aa:00:10:64", "02:28:aa:00:20:64"       # units
AP_L, AP_L5, AP_O = "06:28:aa:11:10:64", "06:28:aa:11:10:68", "06:28:aa:11:20:64"   # what they broadcast
UNITS = [{"mac": LOUNGE, "alias": "Lounge", "role": "router", "macs": []}, {"mac": OFFICE, "alias": "Office", "role": "node", "macs": []}]


def heard(here=-80, other=-60):
    return [{"bssid": AP_O, "channel": 6, "rssi": other}, {"bssid": AP_L, "channel": 6, "rssi": here}]


def device(link=None, **over):
    return {"id": ID, "name": "Hall sensor", "project": "sensor", "version": "1.2.0", "chip": "esp32c6", "library": "2.2.0",
            "ip": "10.0.10.30", "age": 10, "uptime": 5000, "reset": "power on", "rssi": -61, "bssid": AP_L, "channel": 6,
            "link": {"joined_for": 4900, "drops": 0, "moves": 0, "gateway_ms": 4, "gateway_lost": 3, "routers_age": 100,
                     "routers": heard(-61, -75), **(link or {})}, "radio": None, "radio_age": None, **over}


RADIO = {"scanning": False, "problem": "", "age": 40, "channels": [{"channel": 11, "noise": -92, "frames": 3}, {"channel": 99, "noise": 1}],
         "networks": [{"kind": "zigbee", "name": "", "channel": 15, "pan": "0x1a2b", "id": "", "rssi": -70, "open": False, "routers": 2},
                      {"kind": "thread", "name": "Home <b>", "channel": 25, "pan": "0x0001", "id": "ab", "rssi": -50, "routers": 1}],
         "matter": [{"host": "0A0B0C0D0E0F0102", "homes": 2}, 5]}


@pytest.fixture
def fleet(tmp_home, monkeypatch):
    from meshlens.store import db
    for u in UNITS:
        db.upsert_unit(u["mac"], alias=u["alias"], role=u["role"], macs="[]", reachable=1)
    monkeypatch.setattr(E.secrets, "get_secret", lambda k, i: "key")
    cfg = Config()
    cfg.espfleet.enabled, cfg.espfleet.url = True, "http://10.0.10.5:8106"

    class Fleet:
        said = {"devices": []}
        db_ = db

        async def fetch(self, url, key, verify):
            assert (url, key) == ("http://10.0.10.5:8106", "key")
            if isinstance(self.said, Exception):
                raise self.said
            return copy.deepcopy(self.said)

        def poll(self, now, *devices):
            self.said = {"devices": list(devices)}
            self.c.poll(now)

        def events(self, *kinds):
            return [(e["kind"], e["ts"], e["detail"]) for e in reversed(db.events(0, kinds=list(kinds) or None))]
    f = Fleet()
    f.c = E.EspFleetCollector(lambda: cfg, f.fetch)
    return f


# ---------------------------------------------------------------- what is taken in

def test_a_reading_is_stored_under_the_devices_mac(fleet):
    fleet.poll(NOW, device())
    d = fleet.db_.esp_devices()[MAC]
    assert d["name"] == "Hall sensor" and d["seen"] == NOW - 10 and d["link"]["routers_at"] == NOW - 110
    s = fleet.db_.esp_samples_since(0)
    assert len(s) == 1 and s[0]["mac"] == MAC and s[0]["ts"] == NOW - 10 and s[0]["gateway_ms"] == 4
    assert fleet.events() == [] and fleet.c.status["devices"] == 1 and not fleet.c.status["error"]


def test_the_same_check_in_is_not_stored_twice(fleet):
    fleet.poll(NOW, device())
    fleet.poll(NOW + 300, device(age=310))
    assert len(fleet.db_.esp_samples_since(0)) == 1


@pytest.mark.parametrize("bad", [None, 5, [], "x", {}, {"devices": None}, {"devices": {"a": 1}}, {"devices": [None, 5, {}, {"id": "../x"}]}])
def test_an_answer_that_makes_no_sense_changes_nothing(fleet, bad):
    fleet.poll(NOW, device())
    fleet.said = bad
    fleet.c.poll(NOW + 300)
    assert len(fleet.db_.esp_samples_since(0)) == 1


def test_bad_values_are_left_out_and_the_rest_kept():
    d = E.clean(device(rssi="strong", bssid="nonsense", channel=True, name="A\x00B" + "x" * 99, uptime=float("nan"),
                       link={"drops": -1, "gateway_ms": 1e99, "drop_reason": ["x"], "routers": [5, {"bssid": "zz"}, *heard()] * 20},
                       radio={"channels": "x", "networks": {"a": 1}, "matter": 5}), NOW)
    assert (d["rssi"], d["bssid"], d["channel"], d["uptime"]) == (None, "", None, None)
    assert len(d["name"]) <= 40 and "\x00" not in d["name"]
    assert d["link"]["drops"] is None and d["link"]["gateway_ms"] is None and d["link"]["drop_reason"] == ""
    assert 0 < len(d["link"]["routers"]) <= 8 and d["link"]["gateway_lost"] == 3
    assert E.clean(device(link=None, radio=7) | {"link": 5}, NOW)["link"] == {}
    for bad in (None, {"id": 5}, {"id": "0A"}, device(age=None), device(age=-5)):
        assert E.clean(bad, NOW) is None


def test_radio_lists_are_cleaned_and_the_last_ones_kept(fleet):
    fleet.poll(NOW, device(radio=RADIO, radio_age=100))
    r = fleet.db_.esp_devices()[MAC]["radio"]
    assert r["at"] == NOW - 140 and r["channels"] == [{"channel": 11, "noise": -92, "frames": 3}] and len(r["networks"]) == 2
    assert r["matter"] == [{"host": "0A0B0C0D0E0F0102", "homes": 2}]
    fleet.poll(NOW + 300, device(uptime=5300, radio={"scanning": True}, radio_age=1))
    assert fleet.db_.esp_devices()[MAC]["radio"] == r


def test_a_device_removed_from_esp_fleet_goes_and_an_error_keeps_them(fleet):
    fleet.poll(NOW, device())
    fleet.said = E.Refused("no")
    fleet.c.poll(NOW + 300)
    assert MAC in fleet.db_.esp_devices() and "no" in fleet.c.status["error"]
    assert not fleet.c.due(NOW + 700) and fleet.c.due(NOW + 300 + 1800)          # a refused key waits longer
    fleet.poll(NOW + 2400)
    assert fleet.db_.esp_devices() == {} and not fleet.c.status["error"]


# ---------------------------------------------------------------- events

def test_drops_and_a_change_of_router(fleet):
    fleet.poll(NOW, device())
    fleet.poll(NOW + 300, device({"drops": 2, "drop_reason": "BEACON_TIMEOUT", "joined_for": 60, "moves": 1}, uptime=5300, bssid=AP_O))
    drop, router = fleet.events("fleet_drop") + fleet.events("fleet_router")
    assert drop[1] == NOW + 300 - 10 - 60 and drop[2] == {"count": 2, "reason": "BEACON_TIMEOUT"}
    assert router[2] == {"from": LOUNGE, "to": OFFICE, "moved": True}
    assert {e["mac"] for e in fleet.db_.events(0)} == {MAC} and fleet.db_.events(0, kinds=["fleet_router"])[0]["unit"] == OFFICE
    fleet.poll(NOW + 600, device({"drops": 2, "moves": 1}, uptime=5600, bssid=AP_O))
    assert len(fleet.events()) == 2


def test_joining_again_because_nothing_got_through_is_not_a_drop(fleet):
    fleet.poll(NOW, device({"rejoins": 1}))
    fleet.poll(NOW + 300, device({"rejoins": 3, "joined_for": 60}, uptime=5300))
    assert fleet.events() == [("fleet_rejoin", NOW + 230, {"count": 2})]
    v = espdevices.view(fleet.db_.esp_devices(), UNITS, [], [], fleet.db_.events(0), [], NOW + 300)["devices"][0]
    assert (v["rejoins"], v["rejoins_24h"], v["drops_24h"]) == (3, 2, 0) and fleet.db_.esp_samples_since(0)[-1]["rejoins"] == 3
    fleet.poll(NOW + 600, device({"rejoins": 1, "joined_for": 20}, uptime=100))          # and after a restart
    assert [e[2] for e in fleet.events("fleet_rejoin")] == [{"count": 2}, {"count": 1}]


def test_a_device_that_does_not_count_rejoins(fleet):
    fleet.poll(NOW, device())
    fleet.poll(NOW + 300, device({"rejoins": 2}, uptime=5300))
    assert fleet.events() == [] and espdevices.view(fleet.db_.esp_devices(), UNITS, [], [], [], [], NOW)["devices"][0]["rejoins"] == 2


def test_another_band_of_the_same_unit_is_not_a_change_of_router(fleet):
    fleet.poll(NOW, device())
    fleet.poll(NOW + 300, device(uptime=5300, bssid=AP_L5, channel=36))
    assert fleet.events() == []


def test_a_restart_starts_the_counters_again(fleet):
    fleet.poll(NOW, device({"drops": 7}))
    fleet.poll(NOW + 300, device({"drops": 1, "joined_for": 50}, uptime=100, reset="crash"))
    assert fleet.events("fleet_restart") == [("fleet_restart", NOW + 190, {"reason": "crash"})]
    assert fleet.events("fleet_drop")[0][2]["count"] == 1


def test_a_restart_is_noticed_after_a_long_gap(fleet):
    fleet.poll(NOW, device(uptime=100))
    fleet.poll(NOW + 86400, device(uptime=5000))
    assert len(fleet.events("fleet_restart")) == 1


def test_the_uptime_counter_starting_again_is_not_a_restart(fleet):
    fleet.poll(NOW, device({"drops": 3}, uptime=4294967 - 100))
    fleet.poll(NOW + 300, device({"drops": 3}, uptime=200))
    assert fleet.events() == []


# ---------------------------------------------------------------- the issue

def weak(fleet, minutes, here=-80, other=-60, age=100, rssi=-80, step=5):
    for i in range(0, minutes + 1, step):
        fleet.poll(NOW + i * 60, device({"routers": heard(here, other), "routers_age": age}, uptime=5000 + i * 60, rssi=rssi))
    return issues(fleet, NOW + minutes * 60)


def issues(fleet, now):
    return espdevices.issues({"esp_devices": fleet.db_.esp_devices(), "esp_samples": fleet.db_.esp_samples_since(0),
                              "unit_names": {u["mac"]: u["alias"] for u in UNITS}, "units": UNITS,
                              "analysis_cfg": AnalysisConfig()}, {MAC: {"mac": MAC, "name": "ESP_0A0B0C"}}, now)


def test_staying_on_a_weak_router_is_an_issue(fleet):
    i, = weak(fleet, 40)
    assert (i["rule"], i["subject"], i["scope"], i["severity"]) == ("weak_router", MAC, "device", "medium")
    assert "Hall sensor" in i["title"] and "Lounge" in i["evidence"] and "Office" in i["evidence"] and "-60 dBm" in i["evidence"]
    assert i["from"] == NOW - 10 and i["to"] == NOW + 2400 - 10


@pytest.mark.parametrize("how", [{"minutes": 20}, {"here": -70, "rssi": -70}, {"other": -71}, {"age": 7200}, {"minutes": 60, "step": 30}])
def test_no_issue_when_short_good_close_old_or_with_gaps(fleet, how):
    assert weak(fleet, **{"minutes": 40, **how}) == []


def test_a_stronger_band_of_the_same_unit_is_no_issue(fleet):
    for i in range(0, 41, 5):
        fleet.poll(NOW + i * 60, device({"routers": [{"bssid": AP_L5, "channel": 36, "rssi": -50}, {"bssid": AP_L, "channel": 6, "rssi": -80}]},
                                        uptime=5000 + i * 60, rssi=-80))
    assert issues(fleet, NOW + 2400) == []


def test_the_issue_joins_others_about_the_device():
    from meshlens.insights import build
    base = {"severity": "medium", "scope": "device", "subject": MAC, "title": "t", "cause": "c", "fixes": [], "from": NOW, "to": NOW}
    assert len(build([{**base, "rule": "weak_router"}, {**base, "rule": "weak_signal"}], UNITS, NOW)) == 1


# ---------------------------------------------------------------- the page

def test_view(fleet):
    fleet.poll(NOW, device(radio=RADIO, radio_age=0))
    fleet.poll(NOW + 300, device({"drops": 2, "joined_for": 60}, uptime=5300, radio=RADIO, radio_age=0))
    devs = [{"mac": MAC, "name": "ESP_0A0B0C", "room": "Hall"}]
    air = [{"ts": NOW, "bssid": "02:bb:00:00:00:01", "band": "2.4", "channel": 1}, {"ts": NOW, "bssid": "02:bb:00:00:00:02", "band": "5", "channel": 36}]
    units = [{**UNITS[0], "info": {"ifaces": [{"iface": "ra0", "band": "2.4", "channel": 1}]}}, UNITS[1]]
    v = espdevices.view(fleet.db_.esp_devices(), units, devs, [{"id": "c5-0a0b0c", "ip": "10.0.10.30"}], fleet.db_.events(0), air, NOW + 300)
    d, = v["devices"]
    assert (d["name"], d["place"], d["router"], d["band"], d["online"]) == ("Hall sensor", "Hall", "Lounge", "2.4", True)
    assert d["probe"] == "c5-0a0b0c" and d["drops_24h"] == 2 and d["mac"] == MAC
    assert v["routers"] == ["Lounge", "Office"]
    row, = v["heard"]
    assert row["place"] == "Hall" and row["cells"]["Lounge"] == {"rssi": -61, "channel": 6, "joined": True} and not row["cells"]["Office"]["joined"]
    ch = {c["channel"]: c for c in v["zigbee"]}
    assert list(ch) == list(range(11, 27))
    assert ch[11]["yours"] == [1] and ch[11]["neighbours"] == 1 and ch[11]["noise"] == -92
    assert ch[15]["yours"] == [] and ch[15]["neighbours"] == 0 and ch[15]["networks"][0]["kind"] == "zigbee"


@pytest.mark.parametrize("wifi, zigbee", [(1, {11, 12, 13, 14}), (6, {16, 17, 18, 19}), (11, {21, 22, 23, 24})])
def test_which_zigbee_channels_a_wifi_channel_covers(wifi, zigbee):
    assert {z for z in range(11, 27) if espdevices.overlaps(z, wifi)} == zigbee


def test_a_probe_with_another_address_range_is_not_mixed_up():
    probes = [{"id": "c5-0a0b0c", "ip": "10.0.10.30"}, {"id": "c5-0a0b0d", "ip": "10.0.10.31"}]
    assert espdevices.probe_of(MAC, probes) == "c5-0a0b0c" and espdevices.probe_of("0a:1b:2c:ff:ff:ff", probes) is None


def test_device_graphs_have_its_own_readings(fleet):
    import time
    now = time.time()
    fleet.poll(now, device())
    g = graphs.device(MAC, 1)["esp"]
    assert g["signal"][0][1] == -61 and g["gateway_ms"][0][1] == 4 and g["gateway_lost"][0][1] == 3
    assert graphs.device("02:00:00:00:00:99", 1)["esp"] is None


# ---------------------------------------------------------------- asking ESP Fleet

def serve(handler):
    async def go():
        app = web.Application()
        app.router.add_get("/api/connections", handler)
        app.router.add_get("/else", handler)
        run = web.AppRunner(app)
        await run.setup()
        site = web.TCPSite(run, "127.0.0.1", 0)
        await site.start()
        try:
            return await E.fetch(f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/", "k", True)
        finally:
            await run.cleanup()
    return asyncio.run(go())


def test_fetch_sends_the_key_and_reads_json():
    async def ok(r):
        assert r.headers["Authorization"] == "Bearer k"
        return web.json_response({"devices": []})
    assert serve(ok) == {"devices": []}


def test_fetch_refuses_a_wrong_key_a_redirect_and_too_much():
    async def no(r):
        return web.json_response({}, status=401)

    async def away(r):
        raise web.HTTPFound("/else")

    async def much(r):
        return web.Response(body=b" " * (E.MOST + 10))
    with pytest.raises(E.Refused):
        serve(no)
    for h in (away, much):
        with pytest.raises(ValueError):
            serve(h)


def test_the_engine_gives_the_page_its_data_and_raises_the_issue(fleet):
    import time

    from meshlens.engine import Engine
    e = Engine(Config())           # opens its own database
    for u in UNITS:
        fleet.db_.upsert_unit(u["mac"], alias=u["alias"], role=u["role"], macs="[]", reachable=1)
    now = time.time()
    for i in range(8):
        fleet.poll(now - (7 - i) * 300, device({"routers": heard()}, uptime=5000 + i * 300, rssi=-80))
    assert e.esp_devices()["devices"][0]["router"] == "Lounge"
    found = [i for i in e.analysis(24)["issues"] if i["rule"] == "weak_router"]
    assert len(found) == 1 and found[0]["subject"] == MAC


def test_the_key_is_tied_to_the_address():
    from meshlens import secrets
    cfg = Config()
    cfg.espfleet.url = "http://10.0.10.5:8106/"
    assert secrets.service_ident("espfleet", cfg) == "http://10.0.10.5:8106" and "espfleet" in secrets.SERVICE_KINDS


def test_what_esp_fleet_sends_when_a_device_said_little(fleet):
    """As ESP Fleet answers: "" and 0 for a router it wasn't told, null for what was never sent, and more keys than are used here."""
    now = NOW + 300
    little = device(bssid="", channel=0, radio=None, radio_age=None)
    little["link"] = None
    d = E.clean(little, now)
    assert (d["bssid"], d["channel"], d["link"], d["radio"]) == ("", None, {}, None)
    radio = {"scanning": False, "problem": "", "age": 240, "channels": [{"channel": 11, "noise": -71, "frames": 11}], "networks": [], "matter": None}
    d = E.clean(device(radio=radio, radio_age=60), now)
    assert d["radio"]["at"] == now - 300 and d["radio"]["matter"] == [] and len(d["radio"]["channels"]) == 1
    fleet.poll(NOW, little)
    fleet.poll(now, device({"drops": 2, "rejoins": 1}, uptime=5300))          # its first details only set the baseline
    assert fleet.events() == []
