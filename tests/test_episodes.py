from meshlens import episodes


def ev(ts, kind="connect", mac="p", unit="u1", band="5"):
    return {"ts": ts, "kind": kind, "mac": mac, "unit": unit, "band": band, "detail": {}}


def test_rough_patch_three_joins_in_76s():
    evs = [ev(1000, unit="garden", band="2.4"), ev(1020, unit="main", band="5"), ev(1076, unit="first", band="2.4")]
    p = episodes.rough_patches(evs)["p"]
    assert len(p) == 1 and p[0]["joins"] == 3 and p[0]["from"] == 1000 and p[0]["to"] == 1076
    assert p[0]["units"] == ["garden", "main", "first"] and p[0]["bands"] == ["2.4", "5"]


def test_rough_patch_needs_three_within_two_minutes():
    assert episodes.rough_patches([ev(0), ev(100), ev(300)]) == {}


def test_rough_patches_merge_when_touching():
    evs = [ev(t, unit=f"u{i % 2}") for i, t in enumerate((0, 30, 60, 150, 200, 250))]
    p = episodes.rough_patches(evs)["p"]
    assert len(p) == 1 and p[0]["joins"] == 6


def sm(ts, unit, band="6", rssi=-70, mac="p", connected_s=None):
    return {"ts": ts, "unit": unit, "mac": mac, "band": band, "rssi": rssi, "tx_rate": 100, "connected_s": connected_s}


def test_leftover_listing_old_unit_keeps_device():
    rows = [sm(t, "first", connected_s=3600 + t) for t in range(0, 300, 60)]
    rows += [sm(t, "first", connected_s=3600 + t) for t in range(300, 700, 65)]
    rows += [sm(t + 1, "main", connected_s=t - 290) for t in range(300, 700, 65)]
    out = episodes.leftover_listings(rows)
    assert len(out) == 1 and out[0]["unit"] == "first" and out[0]["mac"] == "p" and out[0]["polls"] >= 3


def test_leftover_needs_three_polls():
    rows = [sm(0, "first", connected_s=10), sm(60, "first", connected_s=70), sm(61, "main", connected_s=5),
            sm(120, "first", connected_s=130), sm(121, "main", connected_s=65), sm(180, "main", connected_s=125)]
    assert episodes.leftover_listings(rows) == []


def test_struggling_join_when_unit_drops_pings():
    evs = [ev(17 * 3600 + 54 * 60 + 10, unit="garden"), ev(17 * 3600 + 30 * 60, unit="garden")]
    pings = [{"ts": 17 * 3600 + 54 * 60, "target": "10.0.11.129", "kind": "node", "label": "Garden", "lost": 4,
              "p95_ms": 300}, {"ts": 17 * 3600 + 30 * 60, "target": "10.0.11.129", "kind": "node", "label": "Garden",
                               "lost": 0, "p95_ms": 20}]
    units = [{"mac": "garden", "ip": "10.0.11.129", "alias": "Garden"}]
    out = episodes.struggling_joins(evs, pings, units)
    assert out == [{"unit": "garden", "mac": "p", "ts": 17 * 3600 + 54 * 60 + 10, "lost": 4, "p95": 300}]


def test_struggling_join_ignores_unknown_unit():
    pings = [{"ts": 0, "target": "10.9.9.9", "kind": "node", "label": "Elsewhere", "lost": 9, "p95_ms": 900}]
    assert episodes.struggling_joins([ev(10, unit="garden")], pings, []) == []


def test_six_ghz_edge_fall_to_24():
    rows = [sm(0, "first", "6", -74, connected_s=100), sm(60, "first", "6", -77, connected_s=160),
            sm(120, "first", "2.4", -66, connected_s=5)]
    out = episodes.six_ghz_edge(rows)
    assert out == [{"unit": "first", "mac": "p", "ts": 60, "rssi": -77, "fell_at": 120}]


def test_six_ghz_strong_is_not_edge():
    rows = [sm(0, "first", "6", -60), sm(60, "first", "2.4", -50)]
    assert episodes.six_ghz_edge(rows) == []


def test_same_unit_reconnects_are_not_a_rough_patch():
    # The Roku rejoining Garden 21 times is "keeps disconnecting", not hopping between units.
    assert episodes.rough_patches([ev(t, unit="garden", band="2.4") for t in (0, 20, 40, 60)]) == {}
    assert episodes.rough_patches([ev(0, unit="g", band="2.4"), ev(20, unit="g", band="5"), ev(40, unit="g", band="2.4")])
