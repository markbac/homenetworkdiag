from meshlens import normals


def test_kind_phone_from_dtype():
    assert normals.device_kind({"dtype": "phone / tablet", "name": "Pixel-10-Pro"}) == "mobile"


def test_kind_user_type_wins():
    assert normals.device_kind({"dtype": "phone / tablet", "user_type": "fixed"}) == "fixed"
    assert normals.device_kind({"dtype": "tv / streamer", "user_type": "Phone"}) == "mobile"


def test_kind_roku_fixed():
    assert normals.device_kind({"dtype": "tv / streamer", "name": "50HisenseRokuTV"}) == "fixed"


def test_kind_lwip_gadget():
    assert normals.device_kind({"name": "lwip0"}) == "gadget"
    assert normals.device_kind({"dtype": "smart home", "name": "P110"}) == "gadget"


def test_kind_laptop_is_mobile():
    assert normals.device_kind({"dtype": "computer", "name": "MDB-Laptop"}) == "mobile"
    assert normals.device_kind({"dtype": "computer", "name": "ArloPC"}) == "fixed"


def test_kind_unknown():
    assert normals.device_kind({}) == "unknown"


def _d(mac, name, rnd=1, last=0.0):
    return {"mac": mac, "name": name, "randomised": rnd, "last_seen": last}


def test_pairs_mlo_adjacent():
    devs = [_d("3a:99:7f:fd:a8:ec", "Pixel-10-Pro", last=1), _d("3a:99:7f:fd:a8:ed", "Pixel-10-Pro", last=2)]
    p = normals.address_pairs(devs, samples={"3a:99:7f:fd:a8:ed": 900, "3a:99:7f:fd:a8:ec": 100})
    assert p == {"3a:99:7f:fd:a8:ec": "3a:99:7f:fd:a8:ed"}


def test_pairs_not_same_name_only():
    devs = [_d("3a:99:7f:fd:a8:ec", "iPhone"), _d("52:10:00:00:00:01", "iPhone")]
    assert normals.address_pairs(devs) == {}


def test_pairs_not_if_not_randomised():
    devs = [_d("00:11:22:33:44:01", "cam", rnd=0), _d("00:11:22:33:44:02", "cam", rnd=0)]
    assert normals.address_pairs(devs) == {}


def test_pairs_need_same_name():
    devs = [_d("3a:99:7f:fd:a8:ec", "Pixel-10-Pro"), _d("3a:99:7f:fd:a8:ed", "Pixel-9a")]
    assert normals.address_pairs(devs) == {}


def test_canonicalise():
    rows = [{"mac": "a", "x": 1}, {"mac": "b", "x": 2}, {"mac": None}]
    assert [r["mac"] for r in normals.canonicalise(rows, {"a": "b"})] == ["b", "b", None]
    assert rows[0]["mac"] == "a"   # input untouched


# ---------------------------------------------------------------- learning
import datetime as _dt
import time as _time

NOW = _time.mktime(_dt.date(2026, 12, 22).timetuple()) + 12 * 3600


def _day(n):
    return (_dt.date(2026, 12, 22) - _dt.timedelta(days=n)).isoformat()


def test_learn_medians():
    daily = [{"day": _day(n), "mac": "p", "disconnects": d, "kicks": 0, "roams": 0}
             for n, d in zip(range(1, 11), [10, 20, 30, 40, 50, 60, 70, 80, 90, 100])]
    daily.append({"day": _day(0), "mac": "p", "disconnects": 999})   # today: not part of the normal
    n = normals.learn(daily, [], {}, NOW)["p"]
    assert n["days"] == 10 and n["ready"] is True
    assert n["disc_median"] == 55 and n["disc_p90"] == 90


def test_learn_not_ready_under_7_days():
    daily = [{"day": _day(n), "mac": "p", "disconnects": 5} for n in range(1, 6)]
    assert normals.learn(daily, [], {}, NOW)["p"]["ready"] is False


def test_learn_null_and_missing_counts_ok():
    daily = [{"day": _day(n), "mac": "p", "disconnects": None} for n in range(1, 8)]
    n = normals.learn(daily, [], {}, NOW)["p"]
    assert n["disc_median"] == 0 and n["patch_median"] == 0


def test_learn_unit_shares_sum_to_1_and_patch_hours():
    daily = [{"day": _day(n), "mac": "p", "disconnects": 1} for n in range(1, 8)]
    samples = [{"ts": NOW - 86400 - i * 600, "mac": "p", "unit": "u1" if i % 4 else "u2", "band": "5", "rssi": -60}
               for i in range(40)]
    patch_ts = [NOW - 86400 * k for k in (1, 2, 3)]
    n = normals.learn(daily, samples, {"p": patch_ts}, NOW)["p"]
    assert abs(sum(n["units"].values()) - 1) < 1e-9 and n["units"]["u1"] == 0.75
    assert n["bands"] == {"5": 1.0} and n["rssi_median"] == -60
    hour = _time.localtime(NOW).tm_hour
    assert n["patch_hours"][hour] == 3 and n["patch_median"] == 0 and n["patch_p90"] == 1
    assert len(n["hours"]) == 24


def test_learn_merges_paired_addresses():
    daily = [{"day": _day(n), "mac": m, "disconnects": 2} for n in range(1, 8) for m in ("a", "b")]
    out = normals.learn(daily, [], {}, NOW, pairs={"a": "b"})
    assert "a" not in out and out["b"]["disc_median"] == 4


def test_normals_stored_and_learned_by_engine(tmp_home):
    import threading
    import types
    from meshlens.engine import Engine
    from meshlens.store import db
    c = db.conn()
    c.executemany("INSERT INTO daily_device_summary(day, mac, disconnects) VALUES (?, ?, ?)",
                  [(_day(n), "02:00:00:00:00:01", 3) for n in range(1, 9)])
    mac = "02:00:00:00:00:01"
    midnight = _time.mktime(_time.strptime(_day(0), "%Y-%m-%d"))
    c.executemany("INSERT INTO station_samples(ts, unit, mac, band, rssi, tx_rate) VALUES (?, 'u', ?, '2.4', -60, ?)",
                  [(midnight - 60 * n, mac, 5.4) for n in range(1, 1101)] + [(midnight + 60 * n, mac, 0.6) for n in range(5)])
    c.commit()
    stub = types.SimpleNamespace(_lock=threading.Lock())
    learned = Engine.learn_normals(stub, NOW)
    assert learned["02:00:00:00:00:01"]["ready"] is True
    stored = db.device_normals_get()["02:00:00:00:00:01"]
    assert stored["disc_median"] == 3 and stored["updated"] == NOW
    assert stored["rates"]["2.4"] == {"median": 5.4, "rssi": -60, "spells": 0, "slow_share": 0.0}   # today left out


def test_patch_normal_only_counts_days_with_join_data():
    daily = [{"day": _day(n), "mac": "p", "disconnects": 1} for n in range(1, 21)]
    patch_ts = [NOW - 86400 * k for k in (1, 2, 3, 4, 5) for _ in range(2)]
    n = normals.learn(daily, [], {"p": patch_ts}, NOW, events_from=NOW - 6 * 86400)["p"]
    assert n["patch_median"] == 2 and n["days"] == 20
