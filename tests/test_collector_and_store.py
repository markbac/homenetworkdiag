import time

from meshlens.collectors.asus.collector import AsusCollector
from meshlens.collectors.asus.ssh import SshError
from meshlens.config import RouterConfig
from meshlens.store import db


def fake_runner(texts):
    calls = []

    def run(host, port, user, password, script, timeout):
        calls.append((host, script))
        if host not in texts:
            raise SshError(f"{host}: unreachable")
        return texts[host]
    run.calls = calls
    return run


def test_poll_stores_mesh(tmp_home, fixture_text):
    runner = fake_runner({"10.0.10.1": fixture_text("asus/router_mediatek.txt"),
                          "10.0.11.14": fixture_text("asus/node_qualcomm.txt")})
    c = AsusCollector(RouterConfig(), tmp_home, runner=runner)
    st = c.poll("pw", full=True)
    assert st["error"] is None
    # Router script asks for the rotated log on first poll; the second poll does not.
    assert "/tmp/syslog.log-1" in runner.calls[0][1] and "nvram show" not in runner.calls[0][1]

    units = {u["mac"]: u for u in db.units()}
    assert units["02:00:00:00:01:64"]["role"] == "router" and units["02:00:00:00:01:64"]["chip"] == "mediatek"
    assert units["02:00:00:00:02:44"]["chip"] == "qualcomm" and units["02:00:00:00:02:44"]["reachable"] == 1
    assert units["02:00:00:00:01:60"]["reachable"] == 0          # 10.0.11.29 not answering in this test
    assert units["02:00:00:00:01:60"]["alias"] == "First Floor"
    # Radio addresses are recorded so log BSSIDs (e.g. a roam target) resolve to a unit.
    assert {"02:00:00:00:01:64", "02:00:00:00:01:66"} <= set(units["02:00:00:00:01:64"]["macs"])
    assert "06:00:00:00:02:45" in units["02:00:00:00:02:44"]["macs"]          # from the backhaul table (relist)
    garden = units["02:00:00:00:03:e8"]                            # in client data but not a managed node
    assert garden["alias"] == "Garden" and garden["reachable"] == 0 and "cfg_device_list" in garden["last_error"]
    assert "02:00:00:00:03:e8" in c.current_units                 # still tracked, so the engine pings it

    devs = {d["mac"]: d for d in db.devices()}
    assert devs["02:aa:00:00:00:02"]["name"] == "Test-Laptop" and devs["02:aa:00:00:00:02"]["wifi_auth"] == "WPA3-SAE"
    assert devs["02:aa:00:00:00:03"]["name"] == "printer" and devs["02:aa:00:00:00:03"]["name_src"] == "dhcp"
    assert devs["02:bb:00:00:00:01"]["wired"] == 1
    assert devs["0a:00:00:00:00:01"]["randomised"] == 1
    assert "02:00:00:00:01:60" not in devs                          # units are not devices

    assert len(db.latest_stations()) == 3                           # 2 MediaTek + 1 Qualcomm
    radios = {(r["unit"], r["iface"]): r for r in db.latest_radio()}
    assert radios[("02:00:00:00:01:64", "ra0")]["tx_fail_pct"] == 15.7
    evs = db.events(0)
    assert len(evs) == 6 + 5

    # Second poll: same log lines are not stored twice; rotated log not requested again.
    c.poll("pw", full=False)
    assert len(db.events(0)) == 11
    assert "/tmp/syslog.log-1" not in runner.calls[3][1]


def test_router_unreachable(tmp_home):
    c = AsusCollector(RouterConfig(), tmp_home, runner=fake_runner({}))
    st = c.poll(None)
    assert "unreachable" in st["error"] and db.units() == []


def test_enrichment_and_prune(tmp_home):
    now = time.time()
    db.upsert_device("02:AA:00:00:00:02", now, name="X", vendor="V")
    assert db.update_enrichment("02:aa:00:00:00:02", user_name="Ollie's PC", watched=1, bogus="ignored")
    d = db.device("02:aa:00:00:00:02")
    assert d["user_name"] == "Ollie's PC" and d["watched"] == 1 and d["name"] == "X"
    db.upsert_device("02:aa:00:00:00:02", now, name="Y")             # detection never overwrites user data
    assert db.device("02:aa:00:00:00:02")["user_name"] == "Ollie's PC"
    db.insert_many("station_samples", [{"ts": now - 40 * 86400, "unit": "u", "mac": "m"}, {"ts": now, "unit": "u", "mac": "m"}])
    db.prune(31, 366, now)
    assert len(db.station_history("m", 0)) == 1


def test_migration_adds_columns(tmp_path):
    import sqlite3
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE units (mac TEXT PRIMARY KEY, model TEXT)")
    c.execute("INSERT INTO units(mac, model) VALUES ('aa', 'BT8')")
    c.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    c.execute("CREATE TABLE devices (mac TEXT PRIMARY KEY, name TEXT)")
    c.commit()
    c.close()
    db.init(old)
    cols = {r[1] for r in db.conn().execute("PRAGMA table_info(units)")}
    assert {"macs", "chip", "alias", "parent_hint"} <= cols and db.units()[0]["model"] == "BT8"
    dcols = {r[1] for r in db.conn().execute("PRAGMA table_info(devices)")}
    assert {"last_alive", "names", "dtype", "watched", "user_name"} <= dcols
    db.close()


def test_names_prefer_dhcp_over_vendor_class_and_follow_mld(tmp_home):
    from meshlens.collectors.asus import parsers as P
    nmp = {"0a:aa:00:00:00:01": {"name": "android-dhcp-17", "vendor": "android-dhcp-17", "vendorclass": "android-dhcp-17",
                                 "name_src": "nmp_vc_json.js"},
           "02:aa:00:00:00:09": {"name": "MSFT 5.0", "vendorclass": "MSFT 5.0", "name_src": "nmp_vc_json.js"}}
    leases = {"0a:aa:00:00:00:01": {"ip": "10.0.11.6", "hostname": "Pixel-9a"},
              "0a:aa:00:00:00:10": {"ip": "10.0.11.209", "hostname": "Pixel-10-Pro"}}
    f = {}
    AsusCollector._enrich(f, "0a:aa:00:00:00:01", nmp, leases, None)
    assert f["name"] == "Pixel-9a" and f["name_src"] == "dhcp" and f["os_hint"] == "android-dhcp-17" and "vendor" not in f
    f = {}
    AsusCollector._enrich(f, "02:aa:00:00:00:09", nmp, {}, None)
    assert "name" not in f and f["os_hint"] == "MSFT 5.0"   # a vendor class is not a name: left for NetBIOS etc.
    from meshlens.names import display_name
    assert display_name({"os_hint": "MSFT 5.0", "vendor": "ALFA, INC."}) == "Windows PC (ALFA)"

    text = ("@@@ identity\nproductid=BT8\n@@@ tools\nmwctl: /usr/sbin/mwctl\n@@@ cfg_device_list\n<ZenWiFi_BT8>10.0.10.1>02:00:00:00:01:64>1\n"
            '@@@ clientlist\n{"02:00:00:00:01:64":{"6G_1":{"0A:AA:00:00:00:11":{"ip":"","rssi":"-77"}}}}'
            '@@@ allwclientlist\n{"02:00:00:00:01:64":{"6G_1":{"0A:AA:00:00:00:11":{"ifname":"rax1","wifi_auth":"WPA3-SAE",'
            '"mld_mac":"0A:AA:00:00:00:10"}}}}\n@@@ leases\n3275 0a:aa:00:00:00:10 10.0.11.209 Pixel-10-Pro *\n')
    c = AsusCollector(RouterConfig(), tmp_home, runner=lambda *a: text)
    c.poll("pw", full=True)
    d = db.device("0a:aa:00:00:00:11")
    assert d["name"] == "Pixel-10-Pro" and "Wi-Fi 7 link" in d["name_src"] and d["ip"] == "10.0.11.209"
    assert d["band"] == "6" and d["wifi_auth"] == "WPA3-SAE"


def test_router_keeps_its_mac_when_mesh_list_is_empty(tmp_home, fixture_text):
    """During a reboot or firmware update cfg_device_list can come back empty; the router must
    not be stored as a second unit under a placeholder key."""
    full = fixture_text("asus/router_mediatek.txt")
    head, rest = full.split("@@@ cfg_device_list\n", 1)
    empty = head + "@@@ cfg_device_list\n" + rest.split("\n", 1)[1]
    texts = {"10.0.10.1": full, "10.0.11.14": fixture_text("asus/node_qualcomm.txt")}
    c = AsusCollector(RouterConfig(), tmp_home, runner=fake_runner(texts))
    c.poll("pw", full=True)
    texts["10.0.10.1"] = empty
    c.poll("pw", full=False)
    assert "main" not in {u["mac"] for u in db.units()}

    # A fresh process (collector restarted) recovers the router MAC from the database.
    c2 = AsusCollector(RouterConfig(), tmp_home, runner=fake_runner(texts))
    c2.poll("pw", full=False)
    assert "main" not in {u["mac"] for u in db.units()}
