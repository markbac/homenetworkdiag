"""Mesh structure on the Topology tab: which unit each unit is fixed to, and whether it is using it."""
from meshlens import topology
from meshlens.collectors.asus import parsers as P
from meshlens.store import db

HALL, FIRST, SPARE, GARDEN = "02:00:00:00:01:64", "02:00:00:00:01:60", "02:00:00:00:02:48", "02:00:00:00:03:e8"
NOW = 1000.0


def _bh(parent, band="5", rssi=-50):
    return {"parent": parent, "band": band, "rssi": rssi, "ts": NOW}


def _units(**spare):
    return [{"mac": HALL, "role": "router", "alias": "Hall", "reachable": 1, "macs": []},
            {"mac": FIRST, "role": "node", "alias": "First Floor", "reachable": 1, "macs": [], "backhaul": [_bh(HALL)]},
            {"mac": SPARE, "role": "node", "alias": "Spare room", "reachable": 1, "macs": [], **spare}]


def _spare(**fields):
    t = topology.build(_units(**fields), [], [], [], [], now=NOW)
    return next(n for n in t["nodes"] if n["id"] == SPARE)


def test_uplink_in_use_matches_the_fixed_one_even_in_capitals():
    n = _spare(parent_hint=FIRST.upper(), backhaul=[_bh(FIRST)])
    assert n["fixed"] == {"parent": FIRST, "state": "ok", "other_bands": []}


def test_uplink_on_another_unit_is_flagged():
    n = _spare(parent_hint=FIRST, backhaul=[_bh(HALL)])
    assert n["parent"] == HALL
    assert n["fixed"] == {"parent": FIRST, "state": "elsewhere", "other_bands": []}


def test_one_band_on_another_unit_is_listed():
    n = _spare(parent_hint=FIRST, backhaul=[_bh(FIRST), _bh(HALL, "2.4", -61)])
    assert n["fixed"] == {"parent": FIRST, "state": "ok", "other_bands": [{"band": "2.4", "parent": HALL}]}


def test_no_live_reading_is_unknown_not_a_match():
    n = _spare(parent_hint=FIRST, backhaul=[])
    assert n["parent"] == FIRST and n["fixed"]["state"] == "unknown"


def test_wired_unit_and_unit_on_auto():
    assert _spare(backhaul=[_bh(FIRST)])["fixed"] is None
    assert _spare(parent_hint="", backhaul=[_bh(FIRST)])["fixed"] is None
    assert _spare(parent_hint="02:99:99:99:99:99", backhaul=[_bh(FIRST)])["fixed"] is None   # a unit no longer in the mesh


def test_node_settings_give_the_fixed_uplink():
    s = '{"misc":{"cfg_alias":"Garden"},"prefer_ap":{"amas_wlc_target_bssid":"%s"}}'
    assert P.parse_node_settings(s % "<02:00:00:00:02:48")["prefer_parent"] == SPARE
    assert P.parse_node_settings(s % "")["prefer_parent"] == ""                       # read, and set to Auto
    assert P.parse_node_settings('{"misc":{"cfg_alias":"Garden"}}')["prefer_parent"] is None   # not in the file


def test_going_back_to_auto_clears_the_stored_uplink(tmp_home):
    db.upsert_unit(GARDEN, role="node", parent_hint=SPARE)
    db.upsert_unit(GARDEN, parent_hint=None)                                          # not read this time: kept
    assert db.units()[0]["parent_hint"] == SPARE
    db.upsert_unit(GARDEN, parent_hint="")
    assert not db.units()[0]["parent_hint"]
