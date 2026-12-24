"""Own-scan minutes left out, stalls located on the path, recent radio errors, same-name devices (D-47..D-49)."""
from meshlens import config, selfbusy
from meshlens.analysis import analyse, radio_recent
from meshlens.monitor import PingMonitor
from meshlens.names import distinct_names

ROUTER = "02:00:00:00:01:64"
UNITS = [{"mac": ROUTER, "alias": "Main router", "role": "router", "reachable": 1, "macs": []}]


def ping(ts, target, kind, label, max_ms=5, lost=0, busy=0):
    return {"ts": ts, "target": target, "kind": kind, "label": label, "sent": 30, "lost": lost, "avg_ms": 4,
            "max_ms": max_ms, "p95_ms": 6, "jitter_ms": 1, "busy": busy}


def issues(pings, **kw):
    net = {"pings": pings, "monitor_cfg": config.MonitorConfig(), **kw}
    return analyse([], [], kw.pop("radios", []), UNITS, [], {}, now=200 * 60, net=net)["issues"]


def test_monitor_marks_minutes_of_own_scans(monkeypatch):
    stored = []
    monkeypatch.setattr("meshlens.monitor.db.insert_many", lambda t, rows: stored.extend(rows))
    selfbusy.reset()
    mon = PingMonitor(config.MonitorConfig(), lambda: [{"target": "r", "kind": "router", "label": "Router"}],
                      pinger=lambda t, timeout: type("R", (), {"ok": True, "rtt_ms": 1.0})())
    mon.minute = 100
    mon.tick(100 * 60 + 5)
    mon.flush(101 * 60 + 1)                        # quiet minute
    span = selfbusy.begin("sweep", 101 * 60 + 20)  # a sweep starts and is still running at the flush
    mon.tick(101 * 60 + 30)
    mon.flush(102 * 60 + 1, force=True)
    selfbusy.end(span, 102 * 60 + 40)
    assert [r["busy"] for r in stored] == [0, 1]
    assert selfbusy.overlapping(102 * 60 + 60, 102 * 60 + 65) == ["sweep"]   # settling time after it ends
    assert selfbusy.overlapping(104 * 60, 105 * 60) == []
    selfbusy.reset()


def test_internet_spikes_during_home_stalls_are_not_blamed_on_the_isp():
    pings = []
    for i in range(120):
        stall = i % 10 == 0                                  # 12 minutes where the router itself was slow
        ts = i * 60
        pings.append(ping(ts, "10.0.10.1", "router", "Router", 180 if stall else 5))
        pings.append(ping(ts, "10.0.11.139", "node", "Office", 6))            # next to the server: stays fast
        pings.append(ping(ts, "10.0.11.29", "node", "First Floor", 190 if stall else 8))
        pings.append(ping(ts, "1.1.1.1", "internet", "1.1.1.1", 200 if stall else 9))
    found = {i["rule"]: i for i in issues(pings)}
    assert "isp_problem" not in found
    loc = found["local_latency"]
    assert "12 minutes" in loc["evidence"] and "Office kept answering normally while First Floor slowed" in loc["evidence"]
    assert "12 slow minutes to the internet" in loc["evidence"] and "Office is on the MeshLens server's side" in loc["cause"]
    assert loc["severity"] == "medium"                       # 10% of minutes


def test_real_internet_trouble_is_still_reported_and_own_scans_left_out():
    pings = []
    for i in range(120):
        ts = i * 60
        busy = i % 15 == 0
        pings.append(ping(ts, "10.0.10.1", "router", "Router", 300 if busy else 5, busy=int(busy)))
        pings.append(ping(ts, "1.1.1.1", "internet", "1.1.1.1", 400 if (busy or i % 20 == 1) else 9, busy=int(busy)))
    found = {i["rule"]: i for i in issues(pings)}
    assert "local_latency" not in found                      # the router's slow minutes were all MeshLens's own scans
    isp = found["isp_problem"]
    assert "6 minutes with spikes" in isp["evidence"] and "8 minutes of MeshLens's own scans" in isp["evidence"]


def test_radio_recent_sums_growth_and_skips_restarts():
    rows = [{"ts": 0, "unit": "u", "iface": "ra0", "tx_success": 1000, "tx_fail": 100, "rx_success": 5000, "rx_crc": 50},
            {"ts": 3600, "unit": "u", "iface": "ra0", "tx_success": 1900, "tx_fail": 200, "rx_success": 6000, "rx_crc": 60},
            {"ts": 4000, "unit": "u", "iface": "ra0", "tx_success": 10, "tx_fail": 0, "rx_success": 10, "rx_crc": 0},
            {"ts": 7200, "unit": "u", "iface": "ra0", "tx_success": 1010, "tx_fail": 0, "rx_success": 1010, "rx_crc": 0}]
    r = radio_recent(rows)["u|ra0"]
    assert r["tx_frames"] == 2000 and r["tx_fail_pct"] == 5.0 and r["rx_crc_pct"] == 0.5 and r["hours"] == 2.0


def _radio(tx_now, tx_total=18.7):
    radios = [{"unit": ROUTER, "iface": "ra0", "band": "2.4", "tx_fail_pct": tx_total, "rx_crc_pct": 1.0}]
    recent = {f"{ROUTER}|ra0": {"tx_frames": 50000, "rx_frames": 90000, "tx_fail_pct": tx_now, "rx_crc_pct": 1.0, "hours": 6}}
    net = {"radio_recent": recent}
    return [i for i in analyse([], [], radios, UNITS, [], {}, now=1000, net=net)["issues"] if i["rule"] == "radio_errors"]


def test_radio_errors_judge_the_last_hours():
    assert _radio(0.5) == []                                 # bad since restart, fine now: nothing to report
    hot = _radio(30.0)
    assert hot and hot[0]["severity"] == "high"
    assert hot[0]["evidence"].startswith("In the last 6 hours: transmit failures 30.0%")
    assert "worse than before" in hot[0]["evidence"] and "since the unit last restarted: 18.7%" in hot[0]["evidence"]


def test_same_name_devices_get_told_apart():
    devs = [{"mac": "42:38:f2:27:4f:d6", "name": "moto-g86", "randomised": 1, "last_seen": 100},
            {"mac": "4a:c5:6b:6d:70:49", "name": "moto-g86", "randomised": 1, "last_seen": 100},
            {"mac": "3a:99:7f:fd:a8:ec", "name": "Pixel", "randomised": 1, "last_seen": 100},
            {"mac": "3a:99:7f:fd:a8:ed", "name": "Pixel", "randomised": 1, "last_seen": 100},
            {"mac": "00:93:37:55:2e:31", "name": "MINISF", "last_seen": 100 - 40 * 86400},
            {"mac": "58:47:ca:71:7f:a5", "name": "MINISF", "last_seen": 100},
            {"mac": "02:00:00:00:00:01", "user_name": "Hall plug", "name": "P110", "last_seen": 100},
            {"mac": "02:00:00:00:00:02", "name": "P110", "last_seen": 100}]
    n = distinct_names(devs, {"3a:99:7f:fd:a8:ed": "3a:99:7f:fd:a8:ec"}, now=100)
    assert n["42:38:f2:27:4f:d6"] == "moto-g86 (4f:d6)" and n["4a:c5:6b:6d:70:49"] == "moto-g86 (70:49)"
    assert n["3a:99:7f:fd:a8:ec"] == n["3a:99:7f:fd:a8:ed"] == "Pixel"     # one phone, two links
    assert n["58:47:ca:71:7f:a5"] == "MINISF"                               # the old address is long gone
    assert n["02:00:00:00:00:01"] == "Hall plug" and n["02:00:00:00:00:02"] == "P110"
