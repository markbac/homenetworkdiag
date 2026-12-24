"""Restarts sorted by cause; only unexpected ones raise issues (D-50)."""
import time

from meshlens import reboots
from meshlens.analysis_net import restart_issues

UNITS = ["u-main", "u-ff", "u-sf", "u-spare", "u-office", "u-garden"]
NAMES = {"u-main": "Main router", "u-ff": "First Floor", "u-sf": "Second Floor", "u-spare": "Spare room",
         "u-office": "Office", "u-garden": "Garden"}


def at(day, hh, mm, ss=0):
    """Local time on a day of December 2026 (6 Dec 2026 is a Sunday)."""
    return time.mktime((2026, 12, day, hh, mm, ss, 0, 0, -1))


def r(unit, t):
    return {"unit": unit, "boot": t, "seen": t + 200}


def live_like():
    rs = [r(u, at(d, 3, 0, 20 + i)) for d in (6, 13, 20) for i, u in enumerate(UNITS)]   # Sundays 03:00
    rs += [r("u-office", at(17, 2, 32)), r("u-office", at(19, 2, 32)), r("u-garden", at(20, 2, 32)),
           r("u-sf", at(5, 4, 9)), r("u-ff", at(5, 4, 42)), r("u-garden", at(19, 9, 55))]
    fw = [(at(17, 2, 34), "u-office"), (at(20, 2, 38), "u-garden")]
    requested = [(at(5, 4, 9, 30), "u-sf")]
    return rs, fw, requested


def test_parse_schedule():
    assert reboots.parse_schedule("1", "10000000300") == [6 * 1440 + 180]          # Sundays 03:00
    assert reboots.parse_schedule("1", "01000102330") == [0 * 1440 + 23 * 60 + 30, 4 * 1440 + 23 * 60 + 30]
    assert reboots.parse_schedule("0", "10000000300") == []
    assert reboots.parse_schedule("1", "junk") == [] and reboots.parse_schedule("1", "10000002560") == []
    assert reboots.describe([6 * 1440 + 180]) == "Sundays 03:00"
    assert reboots.describe([0 * 1440 + 1410, 3 * 1440 + 1410]) == "Mondays and Thursdays 23:30"


def test_firmware_notes_map_to_units():
    units = [{"mac": "u-office", "alias": "Office"}, {"mac": "u-garden", "alias": None, "model": "BD4 Outdoor"}]
    changes = [{"ts": 1.0, "note": "Firmware on Office changed: a → b (recorded automatically)"},
               {"ts": 2.0, "note": "Firmware on BD4 Outdoor changed: a → b (recorded automatically)"},
               {"ts": 3.0, "note": "MeshLens updated: 0.9.3 → 0.9.4 (recorded automatically)"}]
    assert reboots.firmware_changes(changes, units) == [(1.0, "u-office"), (2.0, "u-garden")]


def test_weekly_restarts_are_learned_and_causes_assigned():
    rs, fw, req = live_like()
    res = reboots.classify(rs, [], fw, req)
    assert res["schedule_source"] == "learned" and reboots.describe(res["schedule"]) == "Sundays 03:00"
    cause = {(x["unit"], time.localtime(x["boot"]).tm_mday, time.localtime(x["boot"]).tm_hour): x["cause"]
             for x in res["restarts"]}
    assert cause[("u-main", 13, 3)] == "scheduled"
    assert cause[("u-office", 17, 2)] == "firmware" and cause[("u-garden", 20, 2)] == "firmware"
    assert cause[("u-sf", 5, 4)] == "requested"
    assert cause[("u-office", 19, 2)] == "unexpected" and cause[("u-garden", 19, 9)] == "unexpected"
    assert cause[("u-ff", 5, 4)] == "unexpected"


def test_two_weeks_are_not_a_schedule_but_the_setting_is():
    rs = [r(u, at(d, 3, 0)) for d in (13, 20) for u in UNITS[:3]]
    assert reboots.classify(rs, [], [], [])["schedule"] == []
    assert {x["cause"] for x in reboots.classify(rs, [], [], [])["restarts"]} == {"mesh"}
    res = reboots.classify(rs, reboots.parse_schedule("1", "10000000300"), [], [])
    assert res["schedule_source"] == "setting" and {x["cause"] for x in res["restarts"]} == {"scheduled"}


def test_only_unexpected_restarts_raise_issues():
    rs, fw, req = live_like()
    rs += [r(u, at(22, 14, 5 + i)) for i, u in enumerate(UNITS[:4])]          # a power cut on a weekday afternoon
    info = reboots.classify(rs, [], fw, req)
    out = {(i["rule"], i["subject"]): i for i in restart_issues(info, NAMES, now=at(23, 12, 0))}
    office = out[("unit_restarted", "u-office")]
    assert office["title"] == "Office restarted unexpectedly" and office["severity"] == "low"
    assert "not at the scheduled restart (Sundays 03:00)" in office["evidence"]
    garden = out[("unit_restarted", "u-garden")]
    assert "19 Dec" in garden["evidence"]
    mesh = next(i for k, i in out.items() if k[0] == "mesh_restart")
    assert mesh["title"] == "4 mesh units restarted together" and mesh["severity"] == "medium"
    assert ("unit_restarted", "u-main") not in out                             # only its scheduled restarts
    assert ("unit_restarted", "u-ff") not in out                               # 5 Dec is over a week ago


def _drop(unit, t, minutes=1):
    return {"rule": "mass_drop", "severity": "high", "scope": "unit", "subject": unit, "title": f"Many devices dropped off {unit}",
            "evidence": "4 devices disconnected within a minute.", "cause": "c", "fixes": ["f"], "from": t, "to": t + 60 * minutes,
            "hidden": False, "devices": ["d1", "d2"]}


def test_issues_at_an_expected_restart_become_info():
    rs, fw, req = live_like()
    info = reboots.classify(rs, [], fw, req)
    unit_of = {u: u for u in UNITS}
    sched = _drop("u-spare", at(20, 3, 1))           # the Sunday 03:00 restart
    fwd = _drop("u-office", at(17, 2, 33))          # Office's firmware update
    other_unit = _drop("u-ff", at(17, 2, 33))       # First Floor didn't restart then, and the mesh didn't either
    long_one = _drop("u-spare", at(20, 1, 0), minutes=180)
    issues = [sched, fwd, other_unit, long_one]
    reboots.tie_issues(issues, info, unit_of, NAMES)
    assert sched["severity"] == "info" and "The mesh restarted at 03:00 (the scheduled restart)" in sched["evidence"]
    assert fwd["severity"] == "info" and "Office restarted at 02:32 (a firmware update)" in fwd["evidence"]
    assert other_unit["severity"] == "high" and "restart" not in other_unit
    assert long_one["severity"] == "high" and "restart" not in long_one


def test_an_unexpected_restart_and_its_drops_are_one_insight():
    from meshlens import insights
    rs, fw, req = live_like()
    info = reboots.classify(rs, [], fw, req)
    issues = restart_issues(info, NAMES, now=at(21, 12, 0))
    drop = _drop("u-office", at(19, 2, 33))
    issues.append(drop)
    reboots.tie_issues(issues, info, {u: u for u in UNITS}, NAMES)
    assert drop["severity"] == "high" and drop["restart"] == "unexpected-u-office"
    ins = insights.build(issues, [{"mac": u} for u in UNITS], now=at(21, 12, 0))
    office = next(x for x in ins if x["key"] == "restart:unexpected-u-office")
    assert office["title"] == "Office restarted unexpectedly, with 1 problem at the same time"
    assert office["severity"] == "high" and len(office["issues"]) == 2
