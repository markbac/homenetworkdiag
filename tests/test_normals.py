from meshlens import normals


def test_kind_phone_from_dtype():
    assert normals.device_kind({"dtype": "phone / tablet", "name": "Pixel-10-Pro"}) == "mobile"


def test_kind_user_type_wins():
    assert normals.device_kind({"dtype": "phone / tablet", "user_type": "fixed"}) == "fixed"
    assert normals.device_kind({"dtype": "tv / streamer", "user_type": "Phone"}) == "mobile"


def test_kind_roku_fixed():
    assert normals.device_kind({"dtype": "tv / streamer", "name": "50HisenseRokuTV"}) == "fixed"


def test_kind_lwip_gadget():
    assert normals.device_kind({"name": "lwip0"}) == "gadget"
    assert normals.device_kind({"dtype": "smart home", "name": "P110"}) == "gadget"


def test_kind_laptop_is_mobile():
    assert normals.device_kind({"dtype": "computer", "name": "MDB-Laptop"}) == "mobile"
    assert normals.device_kind({"dtype": "computer", "name": "ArloPC"}) == "fixed"


def test_kind_unknown():
    assert normals.device_kind({}) == "unknown"


def _d(mac, name, rnd=1, last=0.0):
    return {"mac": mac, "name": name, "randomised": rnd, "last_seen": last}


def test_pairs_mlo_adjacent():
    devs = [_d("3a:99:7f:fd:a8:ec", "Pixel-10-Pro", last=1), _d("3a:99:7f:fd:a8:ed", "Pixel-10-Pro", last=2)]
    p = normals.address_pairs(devs, samples={"3a:99:7f:fd:a8:ed": 900, "3a:99:7f:fd:a8:ec": 100})
    assert p == {"3a:99:7f:fd:a8:ec": "3a:99:7f:fd:a8:ed"}


def test_pairs_not_same_name_only():
    devs = [_d("3a:99:7f:fd:a8:ec", "iPhone"), _d("52:10:00:00:00:01", "iPhone")]
    assert normals.address_pairs(devs) == {}


def test_pairs_not_if_not_randomised():
    devs = [_d("00:11:22:33:44:01", "cam", rnd=0), _d("00:11:22:33:44:02", "cam", rnd=0)]
    assert normals.address_pairs(devs) == {}


def test_pairs_need_same_name():
    devs = [_d("3a:99:7f:fd:a8:ec", "Pixel-10-Pro"), _d("3a:99:7f:fd:a8:ed", "Pixel-9a")]
    assert normals.address_pairs(devs) == {}


def test_canonicalise():
    rows = [{"mac": "a", "x": 1}, {"mac": "b", "x": 2}, {"mac": None}]
    assert [r["mac"] for r in normals.canonicalise(rows, {"a": "b"})] == ["b", "b", None]
    assert rows[0]["mac"] == "a"   # input untouched
