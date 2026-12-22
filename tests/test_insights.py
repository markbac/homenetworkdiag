"""Grouping issues into insights. Names and addresses are invented."""
from meshlens.insights import build

R, G = "02:00:00:00:00:64", "02:00:00:00:00:77"
D1, D2 = "02:00:00:00:10:01", "02:00:00:00:10:02"
NOW = 1_800_000_000.0
UNITS = [{"mac": R, "alias": "Main router", "ip": "10.0.0.1", "macs": [R]},
         {"mac": G, "alias": "Shed", "ip": "10.0.0.9", "macs": [G]}]


def _i(rule, sev, scope, subject, title="t", **kw):
    return {"rule": rule, "severity": sev, "scope": scope, "subject": subject, "title": title, "evidence": "e", "cause": "c",
            "fixes": ["do this"], "from": None, "to": None, "hidden": False, **kw}


def test_weak_unit_link_is_one_insight():
    out = build([_i("mass_drop", "high", "unit", G, to=NOW - 7200, devices=None, count=5), _i("mass_drop", "high", "unit", G, to=NOW - 9000),
                 _i("node_loss", "medium", "unit", "10.0.0.9"), _i("joined_struggling_unit", "medium", "unit", G, devices=[D1, D2])],
                UNITS, NOW)
    assert len(out) == 1
    x = out[0]
    assert x["key"] == f"link:{G}" and x["severity"] == "high" and "Shed" in x["title"] and x["devices"] == 2
    assert len(x["issues"]) == 4 and not x["active"] and "uplink" in x["action"]


def test_interference_takes_in_the_radio_issues_of_that_band_only():
    out = build([_i("radio_errors", "high", "unit", R, band="2.4"), _i("radio_errors", "medium", "unit", R, band="5"),
                 _i("crowded_radio", "low", "unit", R),
                 _i("interference_24", "medium", "unit", R, "2.4 GHz interference slowed A and B", devices=[D1, D2], to=NOW - 60)],
                UNITS, NOW)
    assert [x["key"] for x in out] == [f"radio:{R}:2.4", f"radio:{R}:5"]
    assert out[0]["title"] == "2.4 GHz interference slowed A and B" and len(out[0]["issues"]) == 3


def test_internet_and_device_groups():
    out = build([_i("speed_low", "medium", "network", "speed"), _i("qos_off", "medium", "network", "qos"),
                 _i("flapping", "medium", "device", D1, "TV keeps disconnecting"), _i("rough_patches", "low", "device", D1)],
                UNITS, NOW)
    assert {x["key"]: len(x["issues"]) for x in out} == {"internet": 2, f"device:{D1}": 2}


def test_active_goes_by_the_latest_time_and_a_standing_condition_is_active():
    def active(*rows):
        return build(list(rows), UNITS, NOW)[0]["active"]
    counter = _i("radio_errors", "high", "unit", R, band="2.4")          # counted since the unit restarted, no time
    assert active(counter)
    assert not active(counter, _i("interference_24", "medium", "unit", R, to=NOW - 3600))
    assert active(counter, _i("interference_24", "medium", "unit", R, to=NOW - 60))


def test_one_device_with_two_addresses_counts_once():
    assert build([_i("dual_homed", "high", "device", D1, devices=[D1, D2])], UNITS, NOW)[0]["devices"] == 1


def test_hidden_and_info_left_out_and_single_issue_keeps_its_words():
    out = build([_i("dual_homed", "high", "device", D1, "Pi has two links"), _i("new_device", "info", "device", D2),
                 _i("node_loss", "medium", "unit", "10.0.0.9", hidden=True)], UNITS, NOW)
    assert len(out) == 1 and out[0]["title"] == "Pi has two links" and out[0]["action"] == "do this" and out[0]["why"] == "c"


def test_ranking_severity_then_active_then_devices():
    out = build([_i("flapping", "medium", "device", D1, to=NOW - 7200), _i("firmware_mismatch", "low", "network", "f"),
                 _i("vendor_pattern", "medium", "network", "v", to=NOW - 60), _i("mass_drop", "high", "unit", G, to=NOW - 7200)],
                UNITS, NOW)
    assert [x["severity"] for x in out] == ["high", "medium", "medium", "low"]
    assert out[1]["key"] == "vendor_pattern:v" and out[1]["active"] and not out[2]["active"]


def test_no_issues():
    assert build([], [], NOW) == []
