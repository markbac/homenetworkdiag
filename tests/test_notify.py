"""Home Assistant messages: when and what. Names and addresses are invented."""
import datetime as dt
import time

import pytest

from meshlens import config, notify

U, D = "02:00:00:00:00:77", "02:00:00:00:10:01"
UK, DK = f"unit:{U}", f"device:{D}"


def at(h, m=0, day=22):
    return time.mktime(dt.datetime(2026, 12, day, h, m).timetuple())


NOON = at(12)
TARGETS = {UK: {"10.0.0.9", "Shed"}, DK: {"10.0.0.50"}}


def _pings(target, good_until, now=NOON, start=3600, label=None, until=None):
    """One row a minute; answered up to ``good_until``, lost after it, and no rows after ``until``."""
    t0 = now - start
    return [{"ts": t0 + 60 * n, "target": target, "label": label or target, "sent": 30,
             "lost": 0 if t0 + 60 * n < good_until else 30}
            for n in range(int(start / 60)) if until is None or t0 + 60 * n < until]


ROUTER = _pings("10.0.0.1", NOON)


def test_quiet_hours():
    assert [notify.quiet(at(h, m)) for h, m in ((21, 59), (22, 0), (3, 0), (7, 29), (7, 30))] == [False, True, True, True, False]


def test_daily_due_once_a_day_from_0807_and_not_at_night():
    assert not notify.daily_due(at(8, 6), None) and notify.daily_due(at(8, 7), None)
    assert notify.daily_due(at(15), "2026-12-21") and not notify.daily_due(at(15), "2026-12-22")
    assert not notify.daily_due(at(23), None)


def _an(insights=(), issues=(), score=62):
    return {"network": {"score": score, "label": "fair"}, "issues": list(issues), "insights": list(insights)}


def test_daily_message():
    ins = [{"title": f"Problem {n}", "severity": s} for n, s in enumerate(("high", "medium", "medium", "medium", "low"), 1)]
    assert notify.daily_message(_an(ins)) == ("MeshLens: network health 62/100 (fair)",
                                             "4 problems need attention.\n1. Problem 1\n2. Problem 2\n3. Problem 3")
    assert notify.daily_message(_an(ins[4:]))[1] == "Nothing needs attention."
    assert notify.daily_message(_an(score=None))[0] == "MeshLens: no health score yet"


def test_offline_after_five_minutes():
    assert notify.offline(ROUTER + _pings("10.0.0.9", NOON - 240), TARGETS, NOON, set()) == set()
    assert notify.offline(ROUTER + _pings("10.0.0.9", NOON - 600), TARGETS, NOON, set()) == {UK}


def test_offline_when_the_unit_is_no_longer_pinged_or_changed_address():
    gone = _pings("10.0.0.9", NOON - 600, until=NOON - 540)
    assert notify.offline(ROUTER + gone, TARGETS, NOON, set()) == {UK}
    moved = _pings("10.0.0.10", NOON, start=300, label="Shed")
    assert notify.offline(ROUTER + gone + moved, TARGETS, NOON, set()) == set()


def test_no_offline_alert_when_meshlens_itself_is_cut_off_or_paused():
    dead = _pings("10.0.0.1", NOON - 600) + _pings("10.0.0.9", NOON - 600)
    assert notify.offline(dead, TARGETS, NOON, set()) == set()
    assert notify.offline([], TARGETS, NOON, set()) == set()
    assert notify.offline(dead, TARGETS, NOON, {UK}) == {UK}                     # already open: can't tell it has cleared


def test_never_answering_is_not_offline_but_an_open_one_stays_open():
    rows = ROUTER + _pings("10.0.0.50", 0)
    assert notify.offline(rows, TARGETS, NOON, set()) == set()
    assert notify.offline(rows, TARGETS, NOON, {DK}) == {DK}


RATES = {D: {"2.4": {"median": 5.4, "rssi": -60, "slow_share": 0.01, "spells": 0}}}


def _samples(end, rate=0.6, n=10):
    return [{"ts": end - 65 * (n - 1 - i), "mac": D, "unit": U, "band": "2.4", "rssi": -60, "tx_rate": rate} for i in range(n)]


def test_slow_now():
    assert notify.slow(_samples(NOON - 30), RATES, NOON)[D]["rate"] == 0.6
    assert notify.slow(_samples(NOON - 900), RATES, NOON) == {}                  # over
    assert notify.slow(_samples(NOON - 30, n=4), RATES, NOON) == {}              # not 5 minutes yet
    often = {D: {"2.4": {**RATES[D]["2.4"], "slow_share": 0.2}}}
    assert notify.slow(_samples(NOON - 30), often, NOON) == {}


def test_one_message_until_it_clears():
    s, send = notify.step({}, {UK}, NOON)
    assert send == [UK]
    s = notify.sent(s, UK, NOON)
    s, send = notify.step(s, {UK}, NOON + 60)
    assert send == []
    s, _ = notify.step(s, set(), NOON + 120)
    assert notify.step(s, {UK}, NOON + 180)[1] == [UK]


def test_unsent_is_offered_again_and_night_waits_for_morning():
    s, _ = notify.step({}, {UK}, NOON)
    assert notify.step(s, {UK}, NOON + 60)[1] == [UK]                            # the send failed
    s, send = notify.step({}, {UK}, at(23))
    assert send == [] and notify.step(s, {UK}, at(7, 30, day=23))[1] == [UK]
    assert notify.step(s, set(), at(7, 30, day=23))[1] == []                     # cleared in the night


def test_speed_message_at_most_once_a_day_per_device():
    k = f"speed:{D}"
    s = notify.sent(notify.step({}, {k}, NOON)[0], k, NOON)
    s, _ = notify.step(s, set(), NOON + 600)
    assert notify.step(s, {k}, NOON + 1200)[1] == []
    assert notify.step(s, {k}, NOON + 86400)[1] == [k]


def _iss(rule, sev="high", subject=U, frm=NOON, **kw):
    return {"rule": rule, "severity": sev, "subject": subject, "title": rule, "from": frm, "hidden": False, "evidence": "e", **kw}


def _chg(a, b, ts=NOON):
    return {"ts": ts, "unit": U, "kind": "channel_change", "detail": {"from_channel": a, "to_channel": b, "band": "2.4"}}


def test_events_first_run_is_silent_then_only_what_is_new():
    s, ev = notify.new_events(None, _an(issues=[_iss("mass_drop"), _iss("radio_errors")]), [_chg(1, 9)])
    assert ev == []
    later = _an(issues=[_iss("mass_drop"), _iss("mass_drop", frm=NOON + 600), _iss("unit_hot"), _iss("weak_signal", "medium"),
                        _iss("kick_loop", hidden=True)])
    s, ev = notify.new_events(s, later, [_chg(1, 9), _chg(9, 6, NOON + 60), _chg(6, 6, NOON + 90), _chg(None, 6, NOON + 95)])
    assert [(t, d.get("rule")) for t, d in ev] == [("meshlens_channel_change", None), ("meshlens_mass_drop", None),
                                                    ("meshlens_issue_opened", "unit_hot"), ("meshlens_issue_cleared", "radio_errors")]
    assert ev[0][1]["from_channel"] == 9 and ev[0][1]["to_channel"] == 6
    assert notify.new_events(s, later, [_chg(9, 6, NOON + 60)])[1] == []


@pytest.fixture
def ha(tmp_home, monkeypatch):
    from meshlens.store import db
    posts, cfg = [], config.Config()
    cfg.homeassistant.url = "http://ha.example:8123"

    def poster(url, body, headers, verify=True):
        if ha_state["fail"]:
            raise OSError("no route")
        posts.append((url.split("/api/")[1], body))
    ha_state = {"fail": False}
    issues = _an([{"title": "Shed is down", "severity": "high"}])
    m = notify.Messenger(cfg, lambda: issues, lambda: "tok", poster)
    db.conn().execute("INSERT INTO units(mac, alias, ip, role) VALUES (?, 'Shed', '10.0.0.9', 'node')", (U,))
    db.conn().commit()
    db.insert_many("ping_minutes", [{**p, "kind": "node"} for p in ROUTER + _pings("10.0.0.9", NOON - 600)])
    return cfg, m, posts, ha_state


def test_nothing_is_sent_by_default(ha):
    cfg, m, posts, _ = ha
    m.run(NOON)
    assert posts == []


def test_daily_summary_once_with_a_link_to_the_overview(ha):
    cfg, m, posts, _ = ha
    cfg.reports.daily_notify, cfg.reports.link = "notify.mobile_app_x", "http://meshlens.example/report?week=1"
    m.run(NOON); m.run(NOON + 60)
    assert len(posts) == 1 and posts[0][0] == "services/notify/mobile_app_x"
    assert posts[0][1]["message"].endswith("1. Shed is down") and posts[0][1]["data"]["url"] == "http://meshlens.example/"


def test_alert_once_and_retried_after_a_failed_send(ha):
    cfg, m, posts, state = ha
    cfg.reports.alert_notify = "notify.mobile_app_x"
    state["fail"] = True
    m.run(NOON)
    state["fail"] = False
    m.run(NOON + 60)
    assert posts == []                                                          # waits 5 minutes after a failure
    from meshlens.store import db
    db.insert_many("ping_minutes", [{"ts": NOON + 240, "target": "10.0.0.1", "label": "r", "kind": "router", "sent": 30, "lost": 0}])
    m.run(NOON + 301); m.run(NOON + 361)
    assert [b["title"] for _p, b in posts] == ["Shed is not responding"]


def test_events_go_to_the_event_bus(ha):
    cfg, m, posts, _ = ha
    cfg.reports.ha_events = True
    m.run(NOON)
    m.analysis = lambda: _an(issues=[_iss("unit_hot")])
    m.run(NOON + 60)
    assert posts == []                                                          # looks every 5 minutes
    m.run(NOON + 301)
    assert posts[0][0] == "events/meshlens_issue_opened" and posts[0][1]["rule"] == "unit_hot"


def test_new_settings_reach_the_messenger(tmp_home):
    from meshlens.engine import Engine
    e = Engine(config.Config())
    new = config.Config()
    new.homeassistant.url, new.reports.alert_notify = "http://ha.example:8123", "notify.x"
    assert not e.messenger.enabled()
    e.apply_config(new)
    assert e.messenger.enabled()


def test_settings_are_checked():
    cfg = config.Config()
    cfg.reports.daily_notify, cfg.reports.alert_notify, cfg.reports.ha_events = "mobile_app_x", "phone", True
    errs = " ".join(config.validate(cfg))
    assert "daily summary: give" in errs and "alerts: give" in errs and "events: set the Home Assistant address" in errs
