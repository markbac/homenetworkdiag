import time

from meshlens import analysis, config
from meshlens.analysis import analyse, device_score

NOW = 1_800_000_000.0
ROUTER = "02:00:00:00:01:64"
NODE = "02:00:00:00:02:44"
UNITS = [{"mac": ROUTER, "role": "router", "alias": "Main", "reachable": 1, "macs": []},
         {"mac": NODE, "role": "node", "alias": "Upstairs", "reachable": 1, "macs": ["0e:00:00:00:02:45"]}]


def ev(ts, kind, mac, unit=ROUTER, iface="ra1", **detail):
    return {"ts": NOW - ts, "kind": kind, "mac": mac, "unit": unit, "iface": iface,
            "band": "2.4" if iface.startswith("ra") and not iface.startswith("rai") else "5", "detail": detail}


def samples(mac, rssi, rate=50.0, unit=ROUTER, band="2.4", n=10):
    return [{"ts": NOW - 60 * i, "unit": unit, "mac": mac, "band": band, "rssi": rssi, "tx_rate": rate}
            for i in range(n, 0, -1)]


def rules(res):
    return {(i["rule"], i["subject"]) for i in res["issues"]}


def test_kick_loop_explains_threshold_and_fix():
    mac = "02:aa:00:00:00:02"
    evs = [ev(3000, "kick", mac), ev(2000, "kick", mac), ev(1000, "kick", mac),
           ev(1500, "roam_candidate", mac, target="0e:00:00:00:02:45", target_rssi=-74, rssi=-76)]
    res = analyse(evs, samples(mac, -75), [], UNITS, [{"mac": mac, "name": "PC"}],
                  {ROUTER: {"wl0_user_rssi": "-70"}}, now=NOW)
    kick = next(i for i in res["issues"] if i["rule"] == "kick_loop")
    assert kick["severity"] == "high" and kick["title"] == "PC keeps getting kicked off Wi-Fi"
    assert "-70 dBm on 2.4 GHz" in kick["cause"] and "down to -76 dBm" in kick["evidence"]
    assert any("-75 dBm" in f for f in kick["fixes"]) and kick["help"] == "issue-kick_loop"
    assert ("weak_signal", mac) in rules(res)
    assert res["devices"][mac]["label"] == "poor"


def test_sticky_client_and_flapping_with_good_signal():
    mac = "02:aa:00:00:00:03"
    evs = [ev(900, "roam_candidate", mac, target="0e:00:00:00:02:45", target_rssi=-55, rssi=-70),
           ev(500, "roam_candidate", mac, target="0e:00:00:00:02:45", target_rssi=-56, rssi=-71)]
    evs += [ev(3000 - i * 400, "disconnect", mac) for i in range(6)]
    res = analyse(evs, samples(mac, -60), [], UNITS, [], {}, now=NOW)
    sticky = next(i for i in res["issues"] if i["rule"] == "sticky_client")
    assert "Upstairs" in sticky["evidence"] and "15 dB stronger" in sticky["evidence"]
    flap = next(i for i in res["issues"] if i["rule"] == "flapping")
    assert "signal is good" in flap["cause"]


def test_sticky_not_reported_when_device_moved():
    mac = "02:aa:00:00:00:04"
    evs = [ev(900, "roam_candidate", mac, target="x", target_rssi=-55, rssi=-70), ev(880, "moved_away", mac),
           ev(500, "roam_candidate", mac, target="x", target_rssi=-56, rssi=-71), ev(450, "connect", mac)]
    assert "sticky_client" not in {r for r, _ in rules(analyse(evs, [], [], UNITS, [], {}, now=NOW))}


def test_radio_errors_unit_health_and_mass_drop():
    radios = [{"unit": ROUTER, "iface": "ra0", "band": "2.4", "tx_fail_pct": 15.7, "rx_crc_pct": 22.6, "temperature": 53}]
    evs = [ev(100 + i, "disconnect", f"02:aa:00:00:01:0{i}") for i in range(5)]
    res = analyse(evs, [], radios, UNITS, [], {}, now=NOW)
    radio = next(i for i in res["issues"] if i["rule"] == "radio_errors")
    assert radio["severity"] == "high" and any("20 MHz" in f for f in radio["fixes"])
    assert ("mass_drop", ROUTER) in rules(res)
    assert res["units"][ROUTER]["score"] < res["units"][NODE]["score"] == 100


def test_unsynced_unit_is_reported_and_unscored():
    units = UNITS + [{"mac": "02:00:00:00:03:e8", "alias": "Garden", "reachable": 0,
                      "last_error": "not in the router's cfg_device_list (not a managed node)"}]
    res = analyse([], [], [], units, [], {}, now=NOW)
    g = next(i for i in res["issues"] if i["subject"] == "02:00:00:00:03:e8")
    assert g["severity"] == "medium" and "synced" in g["title"] and res["units"]["02:00:00:00:03:e8"]["score"] is None


def test_vendor_pattern_and_settings_review():
    devs = [{"mac": f"02:aa:00:00:02:0{i}", "name": f"PC{i}", "vendor": "ALFA, Inc."} for i in range(3)]
    evs = [ev(3000 - j * 300, "kick", d["mac"]) for d in devs[:2] for j in range(5)]
    settings = {ROUTER: {"wl1_user_rssi": "-65", "wps_enable": "1", "emf_enable": "0", "misc_http_x": "1"}}
    res = analyse(evs, [], [], UNITS, devs, settings, now=NOW)
    r = rules(res)
    assert ("vendor_pattern", "ALFA, Inc.") in r
    assert {("aggressive_roaming", "wl1"), ("wps_on", "wps"), ("igmp_snooping_off", "emf"), ("remote_admin", "misc_http_x")} <= r
    assert res["issues"][0]["severity"] == "high"   # most severe first


def test_new_and_watched_devices():
    devs = [{"mac": "02:aa:00:00:03:01", "name": "New", "first_seen": NOW - 600, "last_seen": NOW},
            {"mac": "02:aa:00:00:03:02", "name": "Cam", "watched": 1, "first_seen": NOW - 9e5, "last_seen": NOW - 4 * 3600}]
    r = rules(analyse([], [], [], UNITS, devs, {}, now=NOW))
    assert ("new_device", "02:aa:00:00:03:01") in r and ("watched_offline", "02:aa:00:00:03:02") in r


def test_thresholds_are_configurable():
    mac = "02:aa:00:00:00:05"
    evs = [ev(3000, "kick", mac), ev(1000, "kick", mac)]
    assert "kick_loop" not in {x for x, _ in rules(analyse(evs, [], [], UNITS, [], {}, now=NOW))}
    cfg = config.AnalysisConfig(kick_loop_count=2)
    assert "kick_loop" in {x for x, _ in rules(analyse(evs, [], [], UNITS, [], {}, cfg, now=NOW))}


def test_network_summary_and_scores():
    assert device_score(0, 0, 0, -50) == 100 and device_score(3, 0, 0, -80) == 40
    empty = analyse([], [], [], [], [], {}, now=NOW)
    assert empty["network"]["score"] is None and "Not enough data" in empty["network"]["summary"]
    ok = analyse([], samples("02:aa:00:00:00:06", -50), [], UNITS, [], {}, now=NOW)
    assert ok["network"]["score"] == 100 and "Nothing needs attention" in ok["network"]["summary"]


def test_trend_and_compare():
    rows = [{"day": "2026-11-01", "mac": "a", "kicks": 4, "roams": 2, "connects": 1, "disconnects": 1, "score": 50},
            {"day": "2026-11-01", "mac": "b", "kicks": 0, "roams": 0, "connects": 1, "disconnects": 0, "score": 100},
            {"day": "2026-11-10", "mac": "a", "kicks": 1, "roams": 0, "connects": 1, "disconnects": 0, "score": 90}]
    t = analysis.trend(rows)
    assert t[0] == {"day": "2026-11-01", "devices": 2, "kicks": 4, "roam_attempts": 2, "disconnects": 1,
                    "poor_devices": 1, "avg_score": 75}
    c = analysis.compare_periods(rows, 7, "2026-11-13")
    assert c["current"]["kicks_per_day"] == 1.0 and c["previous"]["kicks_per_day"] == 4.0


def test_rollup_fills_daily_summary(tmp_home):
    from meshlens.store import db
    now = time.time()
    db.insert_events([{"ts": now - 10, "unit": "u", "kind": "kick", "mac": "m1", "raw_hash": "a"},
                      {"ts": now - 9, "unit": "u", "kind": "roam_candidate", "mac": "m1", "raw_hash": "b"}])
    db.insert_many("station_samples", [{"ts": now - 5, "unit": "u", "mac": "m1", "rssi": -60, "tx_rate": 100.0}])
    db.rollup_day("d", now - 100, now + 1, lambda k, r, d, rssi: device_score(k, r, d, rssi))
    row = db.daily_summary("d")[0]
    assert row["kicks"] == 1 and row["roams"] == 1 and row["avg_rssi"] == -60 and row["score"] == 88


def test_config_round_trip_and_validation(tmp_home):
    cfg = config.from_dict({"subnet": "192.168.1.0/24", "devices": [{"name": "sw", "kind": "tplink_easy_smart",
                                                                     "host": "10.0.10.195", "bogus": 1}],
                            "analysis": {"weak_rssi_dbm": "-75"}, "pihole": {"enabled": "true", "url": "http://p"}})
    assert cfg.network.subnets == ["192.168.1.0/24"] and cfg.devices[0].host == "10.0.10.195"
    assert cfg.analysis.weak_rssi_dbm == -75 and cfg.pihole.enabled is True
    assert config.validate(cfg) == []
    cfg.save()
    assert config.load().devices[0].kind == "tplink_easy_smart"
    bad = config.from_dict({"network": {"subnets": "10.0.10.0/23, nonsense"}, "devices": [{"kind": "x"}]})
    errs = " ".join(config.validate(bad))
    assert "nonsense" in errs and "needs a name or an address" in errs and "unknown kind" in errs


def test_named_device_without_address_still_saves():
    # A switch whose address isn't known yet (TL-SG608E on 16 Dec) must not block saving other settings.
    cfg = config.from_dict({"devices": [{"name": "TL-SG608E", "kind": "tplink_easy_smart", "host": ""}]})
    assert config.validate(cfg) == []


def test_unit_score_not_zeroed_by_many_mass_drops():
    # 6 separate "many devices dropped" bursts on one unit: penalty is capped, the unit still scores.
    evs = [ev(5000 - b * 600 + i, "disconnect", f"02:aa:00:00:0{b}:0{i}") for b in range(6) for i in range(5)]
    res = analyse(evs, [], [], UNITS, [], {}, now=NOW)
    assert sum(1 for i in res["issues"] if i["rule"] == "mass_drop") == 6
    assert res["units"][ROUTER]["score"] >= 70


def test_mass_drop_scales_with_clients_and_names_a_restart():
    clients = [f"02:aa:00:00:02:{i:02x}" for i in range(16)]
    smp = [s for m in clients for s in samples(m, -55, unit=NODE, n=5)]
    four = [ev(100 + i, "disconnect", clients[i], unit=NODE) for i in range(4)]
    assert ("mass_drop", NODE) not in rules(analyse(four, smp, [], UNITS, [], {}, now=NOW))   # 4 of 16 is ordinary churn
    six = [ev(100 + i, "disconnect", clients[i], unit=NODE) for i in range(6)]
    reboot = {"ts": NOW - 95, "kind": "unit_reboot", "mac": None, "unit": NODE, "iface": None, "detail": {}}
    md = next(i for i in analyse(six + [reboot], smp, [], UNITS, [], {}, now=NOW)["issues"] if i["rule"] == "mass_drop")
    assert "6 of 16" in md["evidence"] and "restarted" in md["evidence"]


def test_silent_unit_is_high_with_how_long():
    units = UNITS + [{"mac": "02:00:00:00:03:e8", "role": "node", "alias": "Garden", "reachable": 0,
                      "last_seen": NOW - 9 * 86400, "last_error": "no answer"}]
    i = next(i for i in analyse([], [], [], units, [], {}, now=NOW)["issues"] if i["rule"] == "unit_unreachable")
    assert i["severity"] == "high" and "no data for 9 days" in i["title"]
    units[-1]["last_seen"] = NOW - 1200          # 20 minutes: a blip, not yet high
    i = next(i for i in analyse([], [], [], units, [], {}, now=NOW)["issues"] if i["rule"] == "unit_unreachable")
    assert i["severity"] == "medium" and "no data" not in i["title"]


def test_node_ping_targets_include_unreadable_nodes_still_in_the_mesh():
    from meshlens.engine import node_ping_targets
    units = [{"mac": "r", "role": "router", "ip": "10.0.10.1", "reachable": 1},
             {"mac": "a", "role": "node", "ip": "10.0.11.29", "alias": "First Floor", "reachable": 1},
             {"mac": "g", "role": "node", "ip": "10.0.11.129", "alias": "Garden", "reachable": 0},
             {"mac": "old", "role": "node", "ip": "10.0.11.99", "alias": "Gone", "reachable": 0}]
    got = node_ping_targets(units, polled={"r", "a", "g"})
    assert [t["label"] for t in got] == ["First Floor", "Garden"]


# ---------------------------------------------------------------- judged against each device's own normal (D-40)
PHONE = "3a:99:7f:fd:a8:ed"


def _normal(median, p90, days=14, **kw):
    return {"ready": days >= 7, "days": days, "disc_median": median, "disc_p90": p90, "patch_median": 0,
            "patch_p90": 0, "units": kw.get("units", {}), "bands": {}, "rssi_median": None, "hours": [0] * 24,
            "patch_hours": [0] * 24}


def _drops(mac, n, every=300, start=20000):
    return [ev(start - i * every, "disconnect", mac) for i in range(n)]


def test_phone_roaming_not_flagged():
    devs = [{"mac": PHONE, "name": "Pixel-10-Pro", "dtype": "phone / tablet", "randomised": 1}]
    res = analyse(_drops(PHONE, 14), samples(PHONE, -74), [], UNITS, devs, {}, now=NOW,
                  normals={PHONE: _normal(40, 70)})
    assert not {r for r, s in rules(res) if s == PHONE} & {"flapping", "dropping_more", "weak_signal", "slow_link"}


def test_phone_far_above_normal_flagged():
    devs = [{"mac": PHONE, "name": "Pixel-10-Pro", "dtype": "phone / tablet", "randomised": 1}]
    res = analyse(_drops(PHONE, 60, every=120), [], [], UNITS, devs, {}, now=NOW, normals={PHONE: _normal(8, 15)})
    i = next(i for i in res["issues"] if i["rule"] == "dropping_more")
    assert i["subject"] == PHONE and i["severity"] == "medium"
    assert i["title"] == "Pixel-10-Pro is dropping far more than usual"
    assert "60 disconnects" in i["evidence"] and "about 8 a day" in i["evidence"]


def test_new_phone_no_normal_suppressed():
    devs = [{"mac": PHONE, "name": "Pixel-10-Pro", "dtype": "phone / tablet", "randomised": 1}]
    res = analyse(_drops(PHONE, 60, every=120), [], [], UNITS, devs, {}, now=NOW, normals={PHONE: _normal(8, 15, days=3)})
    assert not {r for r, s in rules(res) if s == PHONE} & {"flapping", "dropping_more"}


def test_flapping_grouped_once_per_device():
    tv = "02:bb:00:00:00:01"
    evs = [ev(80000 - h * 7200 - k * 60, "disconnect", tv) for h in range(9) for k in range(8)]
    res = analyse(evs, [], [], UNITS, [{"mac": tv, "name": "TV", "dtype": "tv / streamer"}], {}, now=NOW)
    flaps = [i for i in res["issues"] if i["rule"] == "flapping" and i["subject"] == tv]
    assert len(flaps) == 1 and flaps[0]["count"] == 72 and flaps[0]["bursts"] == 9


def test_fixed_at_normal_is_low():
    tv = "02:bb:00:00:00:01"
    res = analyse(_drops(tv, 10, every=200), [], [], UNITS, [{"mac": tv, "name": "TV", "dtype": "tv / streamer"}], {},
                  now=NOW, normals={tv: _normal(12, 20, days=20)})
    i = next(i for i in res["issues"] if i["rule"] == "flapping")
    assert i["severity"] == "low" and "its normal for 20 days" in i["evidence"]


def test_regular_pattern_detected():
    tv = "02:bb:00:00:00:01"
    base = NOW - (NOW % 3600) - 22 * 3600 + 120           # :02 past the hour
    evs = [{"ts": base + h * 7200 + k * 60, "kind": "disconnect", "mac": tv, "unit": ROUTER, "iface": "ra1",
            "band": "2.4", "detail": {}} for h in range(6) for k in range(7)]
    res = analyse(evs, [], [], UNITS, [{"mac": tv, "name": "TV", "dtype": "tv / streamer"}], {}, now=NOW)
    i = next(i for i in res["issues"] if i["rule"] == "flapping")
    assert i["pattern"] == {"minute": 2, "every_h": 2} and "every 2 h at :02" in i["evidence"]


def test_fixed_moved_unit():
    tv = "02:bb:00:00:00:01"
    sm = samples(tv, -60, unit=NODE, n=80)
    res = analyse([], sm, [], UNITS, [{"mac": tv, "name": "TV", "dtype": "tv / streamer"}], {}, now=NOW,
                  normals={tv: _normal(0, 0, units={ROUTER: 0.97, NODE: 0.03})})
    i = next(i for i in res["issues"] if i["rule"] == "moved_unit")
    assert i["severity"] == "low" and "Upstairs" in i["title"] and "Main" in i["evidence"]


# ---------------------------------------------------------------- episodes as issues
def _joins(mac, starts, unit=ROUTER):
    return [ev(s - k * 30, "connect", mac, unit=unit if k % 2 else NODE) for s in starts for k in range(3)]


def test_rough_patches_fixed_device_low():
    tv = "02:bb:00:00:00:01"
    res = analyse(_joins(tv, [5000, 20000]), [], [], UNITS, [{"mac": tv, "name": "TV", "dtype": "tv / streamer"}], {},
                  now=NOW)
    i = next(i for i in res["issues"] if i["rule"] == "rough_patches")
    assert i["subject"] == tv and i["count"] == 2 and len(i["patches"]) == 2


def test_rough_patches_phone_only_above_normal():
    devs = [{"mac": PHONE, "name": "Pixel-10-Pro", "dtype": "phone / tablet", "randomised": 1}]
    n = _normal(0, 0)
    n.update(patch_median=1, patch_p90=2, patch_hours=[0] * 17 + [5, 6] + [0] * 5)
    few = analyse(_joins(PHONE, [5000, 20000]), [], [], UNITS, devs, {}, now=NOW, normals={PHONE: n})
    assert "rough_patches" not in {r for r, _ in rules(few)}
    many = analyse(_joins(PHONE, [5000 + 1000 * k for k in range(6)]), [], [], UNITS, devs, {}, now=NOW,
                   normals={PHONE: n})
    i = next(i for i in many["issues"] if i["rule"] == "rough_patches")
    assert i["severity"] == "medium" and "usually about 1 a day" in i["evidence"] and "17–19h" in i["evidence"]


def test_unit_episode_issues():
    garden = {"mac": NODE, "role": "node", "alias": "Upstairs", "reachable": 1, "macs": [], "ip": "10.0.11.14"}
    units = [UNITS[0], garden]
    t = NOW - 3000
    evs = [{"ts": t + k * 600, "kind": "connect", "mac": f"02:cc:00:00:00:0{k}", "unit": NODE, "iface": "ath1",
            "band": "5", "detail": {}} for k in range(5)]
    pings = [{"ts": (t + k * 600) // 60 * 60, "target": "10.0.11.14", "kind": "node", "label": "Upstairs", "lost": 5, "sent": 30, "avg_ms": 50, "min_ms": 2, "max_ms": 400, "jitter_ms": 30,
              "p95_ms": 300} for k in range(5)]
    sm = []
    for k in range(2):
        b = NOW - 20000 + k * 5000
        sm += [{"ts": b, "unit": ROUTER, "mac": PHONE, "band": "6", "rssi": -76, "tx_rate": 50, "connected_s": 900},
               {"ts": b + 60, "unit": ROUTER, "mac": PHONE, "band": "2.4", "rssi": -60, "tx_rate": 50, "connected_s": 5}]
        sm += [{"ts": b + 200 + p * 60, "unit": u, "mac": "02:dd:00:00:00:01", "band": "5", "rssi": -60, "tx_rate": 50,
                "connected_s": c} for p in range(4) for u, c in ((NODE, 3000 + p * 60), (ROUTER, 10 + p * 60))]
        sm.insert(0, {"ts": b + 140, "unit": NODE, "mac": "02:dd:00:00:00:01", "band": "5", "rssi": -60,
                      "tx_rate": 50, "connected_s": 2940})
    res = analyse(evs, sorted(sm, key=lambda s: s["ts"]), [], units, [], {}, now=NOW, net={"pings": pings})
    got = {(i["rule"], i["subject"]): i for i in res["issues"]}
    j = got[("joined_struggling_unit", NODE)]
    assert j["severity"] == "medium" and j["count"] == 5
    assert ("six_ghz_edge", ROUTER) in got and got[("six_ghz_edge", ROUTER)]["count"] == 2
    left = got[("leftover_listing", NODE)]
    assert left["severity"] == "low" and left["count"] == 2 and "Upstairs" in left["title"]


def test_unknown_unit_name_falls_back_to_mac():
    gone = "02:ee:00:00:00:09"
    sm = [{"ts": NOW - 9000 + k * 1000, "unit": gone, "mac": PHONE, "band": "6", "rssi": -78, "tx_rate": 50}
          for k in range(2)]
    sm += [{"ts": NOW - 9000 + k * 1000 + 60, "unit": gone, "mac": PHONE, "band": "2.4", "rssi": -60, "tx_rate": 50}
           for k in range(2)]
    res = analyse([], sorted(sm, key=lambda s: s["ts"]), [], UNITS, [], {}, now=NOW)
    i = next(i for i in res["issues"] if i["rule"] == "six_ghz_edge")
    assert gone in i["title"]


def test_one_join_to_a_struggling_unit_is_not_an_issue():
    units = [UNITS[0], {**UNITS[1], "ip": "10.0.11.14"}]
    t = NOW - 3000
    pings = [{"ts": t // 60 * 60, "target": "10.0.11.14", "kind": "node", "label": "Upstairs", "lost": 1, "sent": 30,
              "avg_ms": 50, "min_ms": 2, "max_ms": 700, "jitter_ms": 30, "p95_ms": 620}]
    evs = [{"ts": t, "kind": "connect", "mac": PHONE, "unit": NODE, "iface": "ath1", "band": "5", "detail": {}}]
    res = analyse(evs, [], [], units, [], {}, now=NOW, net={"pings": pings})
    assert "joined_struggling_unit" not in {r for r, _ in rules(res)}
