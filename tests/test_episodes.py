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
    evs = [ev(t) for t in (0, 30, 60, 150, 200, 250)]
    p = episodes.rough_patches(evs)["p"]
    assert len(p) == 1 and p[0]["joins"] == 6
