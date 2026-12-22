import datetime as dt
import time

from meshlens import weekly

NOW = time.mktime(dt.date(2026, 12, 22).timetuple()) + 12 * 3600


def day(n):
    return (dt.date(2026, 12, 22) - dt.timedelta(days=n)).isoformat()


DAILY = ([{"day": day(n), "mac": "tv", "disconnects": 2, "score": 90} for n in range(14)]
         + [{"day": day(n), "mac": "pix", "disconnects": 200 if n < 7 else 20, "score": 50 if n < 7 else 80}
            for n in range(14)])
NORMALS = {"pix": {"ready": True, "days": 28, "disc_median": 20, "disc_p90": 40, "patch_median": 0, "patch_p90": 1},
           "tv": {"ready": True, "days": 28, "disc_median": 2, "disc_p90": 3, "patch_median": 0, "patch_p90": 0}}
NAMES = {"pix": "Pixel-10-Pro", "tv": "TV", "garden": "Garden"}
PINGS = [{"unit": "garden", "name": "Garden", "minutes": 10080, "bad_minutes": 140, "worst_lost": 18}]


def test_weekly_headline():
    w = weekly.weekly(DAILY, [], NORMALS, {}, PINGS, {"garden": 1}, NAMES, NOW)
    assert w["score_now"] == 70 and w["score_prev"] == 85
    assert w["headline"].startswith("Network health 70 this week (85 the week before).")
    assert "1 device above its normal" in w["headline"] and "Garden had trouble in 140 minutes" in w["headline"]
    assert w["units"][0] == {"unit": "garden", "name": "Garden", "bad_minutes": 140, "worst_lost": 18, "reboots": 1,
                             "minutes": 10080}


def test_weekly_above_normal_lists_device():
    w = weekly.weekly(DAILY, [], NORMALS, {}, PINGS, {}, NAMES, NOW)
    a = w["above_normal"]
    assert [x["mac"] for x in a] == ["pix"] and a[0]["per_day"] == 200 and a[0]["usual"] == 20
    assert w["worst"][0]["mac"] == "pix"


def test_weekly_patch_hours_and_issue_changes():
    patches = {"pix": [NOW - 3600 * k for k in (1, 2, 200)]}
    log = [{"rule": "x", "subject": "s", "title": "New thing", "severity": "medium", "first_seen": NOW - 86400,
            "resolved_at": None}, {"rule": "y", "subject": "s", "title": "Gone", "severity": "low",
                                   "first_seen": NOW - 30 * 86400, "resolved_at": NOW - 3600}]
    w = weekly.weekly(DAILY, log, NORMALS, patches, [], {}, NAMES, NOW)
    assert sum(w["patch_hours"]) == 2
    assert [i["title"] for i in w["new_issues"]] == ["New thing"] and [i["title"] for i in w["resolved"]] == ["Gone"]


def test_weekly_message_once_per_iso_week():
    sent = []
    monday = time.mktime(dt.date(2026, 12, 21).timetuple()) + 8 * 3600 + 10 * 60
    assert weekly.due(monday, None) is True
    assert weekly.due(monday - 3600, None) is False          # before 08:07
    wk = weekly.week_key(monday)
    assert weekly.due(monday + 86400, wk) is False           # already sent this week
    assert weekly.due(monday + 7 * 86400, wk) is True
    weekly.send("notify.mobile_app_x", "http://ha:8123", "tok", "t", "m", "http://link", poster=lambda *a: sent.append(a))
    url, body, headers = sent[0]
    assert url == "http://ha:8123/api/services/notify/mobile_app_x" and body["data"]["url"] == "http://link"
    assert headers["Authorization"] == "Bearer tok"


def test_engine_sends_once_and_only_when_configured(tmp_home, monkeypatch):
    import types
    from meshlens import config
    from meshlens.engine import Engine
    from meshlens.store import db
    sent = []
    monkeypatch.setattr("meshlens.weekly.send", lambda *a, **k: sent.append(a))
    monkeypatch.setattr("meshlens.secrets.get_secret", lambda kind, ident: "tok")
    cfg = config.Config()
    stub = types.SimpleNamespace(cfg=cfg, pairs=lambda: {})
    stub.weekly_report = lambda now=None: Engine.weekly_report(stub, now)
    monday = time.mktime(dt.date(2026, 12, 21).timetuple()) + 9 * 3600
    assert Engine.send_weekly_if_due(stub, monday) is False and not sent          # off by default
    cfg.reports.weekly_notify, cfg.homeassistant.url = "notify.mobile_app_x", "http://ha:8123"
    assert Engine.send_weekly_if_due(stub, monday) is True
    assert Engine.send_weekly_if_due(stub, monday + 3600) is False and len(sent) == 1
    assert sent[0][0] == "notify.mobile_app_x" and db.meta_get("weekly_sent") == "2026-W52"


def test_weekly_settings_validation():
    from meshlens import config
    cfg = config.Config()
    cfg.reports.weekly_notify = "mobile_app_x"
    assert any("notify service" in e for e in config.validate(cfg))


def test_unit_trouble_merges_addresses_and_skips_host_outages():
    T0 = NOW - 3600
    rows = []
    for m in range(10):
        ts = T0 + m * 60
        for target, label, kind in (("10.0.10.1", "Router", "router"), ("10.0.11.129", "Garden", "node"),
                                    ("10.0.11.130", "Garden", "node"), ("10.0.11.29", "First Floor", "node")):
            outage = m == 0                                  # everything lost at once: MeshLens's own network
            lost = 30 if outage else (6 if target.startswith("10.0.11.1") and m < 4 else 0)
            rows.append({"ts": ts, "target": target, "label": label, "kind": kind, "lost": lost, "p95_ms": 10})
    units = [{"mac": "garden", "ip": "10.0.11.129", "alias": "Garden"}, {"mac": "ff", "ip": "10.0.11.29", "alias": "First Floor"},
             {"mac": "main", "ip": "10.0.10.1", "alias": "Router"}]
    out = {u["unit"]: u for u in weekly.unit_trouble(rows, units)}
    assert out["garden"]["bad_minutes"] == 3 and out["garden"]["worst_lost"] == 6 and out["garden"]["minutes"] == 9
    assert out["ff"]["bad_minutes"] == 0 and out["ff"]["worst_lost"] == 0
