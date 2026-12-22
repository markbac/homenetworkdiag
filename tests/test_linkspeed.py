"""Usual link speed, slow spells and interference. Names and addresses are invented."""
from meshlens import linkspeed as ls
from meshlens.analysis import analyse

A, B, C = "02:00:00:00:10:01", "02:00:00:00:10:02", "02:00:00:00:10:03"
U1, U2 = "02:00:00:00:00:64", "02:00:00:00:00:48"
NOW = 1_800_000_000.0
USUAL = {"median": 5.4, "rssi": -60, "slow_share": 0.01, "spells": 0}


def _rows(mac, rates, start=NOW - 3600, unit=U1, rssi=-60, band="2.4", step=65):
    return [{"ts": start + i * step, "mac": mac, "unit": unit, "band": band, "rssi": rssi, "tx_rate": r, "connected_s": 1}
            for i, r in enumerate(rates)]


def test_spell_needs_five_minutes_and_allows_one_better_reading():
    assert ls.spells(_rows(A, [5.4, 0.6, 0.6, 0.6, 5.4, 5.4]), 1.35) == []
    s = ls.spells(_rows(A, [5.4, 0.6, 0.6, 0.6, 5.4, 0.6, 0.6, 0.6, 5.4, 5.4]), 1.35)
    assert len(s) == 1 and len(s[0]) == 6


def test_gap_in_readings_ends_a_spell():
    early = _rows(A, [0.6] * 3)
    late = _rows(A, [0.6] * 3, start=early[-1]["ts"] + 900)
    assert ls.spells(early + late, 1.35) == []


def test_missing_readings_are_skipped():
    rows = _rows(A, [None] * 10) + _rows(B, [5.4] * 10, rssi=None)
    r = ls.learn_rates(rows * 1, min_samples=5)
    assert A not in r and r[B]["2.4"]["rssi"] is None
    assert ls.slow_spells(_rows(B, [0.6] * 10, rssi=None), r)[0]["signal_change"] is None


def test_learn_rates():
    r = ls.learn_rates(_rows(A, [5.4] * 90 + [0.6] * 10), min_samples=50)[A]["2.4"]
    assert r == {"median": 5.4, "rssi": -60, "slow_share": 0.1, "spells": 1}
    assert ls.learn_rates(_rows(A, [5.4] * 40), min_samples=50) == {}


def _both(delay=0, unit_b=U1, rssi_b=-60, usual_b=USUAL):
    slow = [5.4] * 5 + [0.6] * 10 + [5.4] * 5
    rows = _rows(A, slow) + _rows(B, slow, start=NOW - 3600 + delay, unit=unit_b, rssi=rssi_b)
    return ls.interference(ls.slow_spells(rows, {A: {"2.4": USUAL}, B: {"2.4": usual_b}}))


def test_two_devices_slowing_together_is_interference():
    g = _both(delay=60)
    assert len(g) == 1 and g[0]["unit"] == U1 and {s["mac"] for s in g[0]["spells"]} == {A, B}
    assert g[0]["from"] == NOW - 3600 + 5 * 65


def test_not_interference():
    assert _both(delay=180) == []                                  # not together
    assert _both(unit_b=U2) == []                                  # different radios
    assert _both(rssi_b=-75) == []                                 # moved away: range, not interference
    assert _both(usual_b={**USUAL, "slow_share": 0.2}) == []       # often that slow


def _analyse(rows, kinds, rates=True, watched=()):
    devs = [{"mac": m, "name": n, "user_kind": k, "watched": int(m in watched), "last_seen": NOW}
            for m, n, k in kinds]
    normals = {m: {"rates": {"2.4": USUAL}} for m, _n, _k in kinds} if rates else {}
    units = [{"mac": U1, "alias": "Main router", "role": "router", "reachable": 1, "macs": [U1]}]
    return {i["rule"]: i for i in analyse([], rows, [], units, devs, {}, now=NOW, normals=normals)["issues"]}


SLOW = [5.4] * 5 + [0.6] * 10 + [5.4] * 5


def test_analyse_raises_one_interference_issue_and_no_speed_drops():
    out = _analyse(_rows(A, SLOW) + _rows(B, SLOW), [(A, "Kitchen speaker", "fixed"), (B, "Bar speaker", "fixed")])
    i = out["interference_24"]
    assert i["severity"] == "medium" and i["subject"] == U1 and i["devices"] == [A, B]
    assert "Kitchen speaker" in i["title"] and "Bar speaker" in i["title"] and "0.6 of 5.4" in i["evidence"]
    assert "speed_drop" not in out


def test_devices_with_the_same_name_are_counted():
    out = _analyse(_rows(A, SLOW) + _rows(B, SLOW), [(A, "Speaker", "fixed"), (B, "Speaker", "fixed")])
    assert out["interference_24"]["title"] == "2.4 GHz interference slowed 2 × Speaker"


def test_lone_drop_only_for_fixed_or_watched_devices_that_rarely_do_it():
    assert _analyse(_rows(A, SLOW), [(A, "Speaker", "fixed")])["speed_drop"]["severity"] == "low"
    assert "speed_drop" not in _analyse(_rows(A, SLOW), [(A, "Phone", "mobile")])
    assert "speed_drop" in _analyse(_rows(A, SLOW), [(A, "Phone", "mobile")], watched=(A,))


def test_no_learned_speeds_no_speed_issues():
    out = _analyse(_rows(A, SLOW) + _rows(B, SLOW), [(A, "a", "fixed"), (B, "b", "fixed")], rates=False)
    assert "interference_24" not in out and "speed_drop" not in out
