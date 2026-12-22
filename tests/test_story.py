from meshlens import story

UNITS = [{"mac": "main", "alias": "Main router", "ip": "10.0.10.1", "role": "router"},
         {"mac": "first", "alias": "First Floor", "ip": "10.0.11.29"},
         {"mac": "garden", "alias": "Garden", "ip": "10.0.11.129"}]
T = 1_797_789_000.0      # around 17:50


def ev(dt, kind, unit, band=None, **detail):
    return {"ts": T + dt, "kind": kind, "mac": "p", "unit": unit, "band": band, "iface": None, "detail": detail}


def sm(dt, unit, band, rssi, cs=None):
    return {"ts": T + dt, "unit": unit, "mac": "p", "band": band, "rssi": rssi, "tx_rate": 100, "connected_s": cs}


def ping(dt, label, target, lost, p95, kind="node"):
    return {"ts": (T + dt) // 60 * 60, "target": target, "label": label, "kind": kind, "lost": lost, "sent": 30,
            "p95_ms": p95, "avg_ms": 10, "max_ms": p95}


EVENTS = [ev(250, "connect", "garden", "2.4"), ev(270, "disconnect", "main"), ev(270, "connect", "main", "5"),
          ev(326, "connect", "first", "2.4"), ev(391, "disconnect", "garden", initiator="ap"),
          ev(391, "leave", "garden", rssi=-79)]
SAMPLES = [sm(-600, "first", "6", -73, 3000), sm(-60, "first", "6", -77, 3500), sm(-60, "main", "6", -76, 20),
           sm(330, "first", "2.4", -69, 4)]
PINGS = [ping(250, "Garden", "10.0.11.129", 4, 300), ping(250, "First Floor", "10.0.11.29", 0, 12),
         ping(250, "1.1.1.1", "1.1.1.1", 0, 12, kind="internet")]


def test_story_hops_headline():
    s = story.story("p", T + 300, 1800, EVENTS, SAMPLES, PINGS, UNITS, "Pixel")
    assert "changed units 3 times in 76 s" in s["headline"]
    assert s["no_data"] is False and s["steps"][0]["text"].startswith("Was on First Floor")
    texts = " | ".join(x["text"] for x in s["steps"])
    assert "Joined Garden on 2.4 GHz" in texts and "Garden ended the connection" in texts
    assert "Fell from 6 GHz" in texts


def test_story_struggling_unit_mentioned():
    s = story.story("p", T + 300, 1800, EVENTS, SAMPLES, PINGS, UNITS, "Pixel")
    g = next(u for u in s["units_health"] if u["unit"] == "garden")
    assert g["struggling"] is True and g["worst_lost"] == 4
    assert "Garden was dropping pings" in s["headline"]
    assert s["internet"]["ok"] is True


def test_story_no_data():
    s = story.story("p", T, 1800, [], [], [], UNITS, "Pixel")
    assert s["no_data"] is True and s["steps"] == [] and "no readings" in s["headline"]


def test_story_quiet_period():
    s = story.story("p", T, 1800, [], [sm(-100, "first", "6", -60), sm(100, "first", "6", -62)], [], UNITS, "Pixel")
    assert "stayed on First Floor" in s["headline"]


def test_headline_uses_patch_nearest_the_time_asked():
    later = [ev(900 + k * 20, "connect", u, "5") for k, u in enumerate(["garden", "first", "main", "garden"])]
    s = story.story("p", T + 300, 1800, EVENTS + later, SAMPLES, PINGS, UNITS, "Pixel")
    assert "changed units 3 times in 76 s" in s["headline"]
