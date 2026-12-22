

def test_firmware_flip_flop_cancels_out(tmp_home, monkeypatch):
    from meshlens.store import db
    clock = [1_000_000.0]
    monkeypatch.setattr(db.time, "time", lambda: clock[0])
    db.upsert_unit("aa:bb:cc:00:00:01", alias="Garden", firmware="3.0.0.6.102_58453-g1")
    for fw in ["3.0.0.6.102_58552", "3.0.0.6.102_58453", "3.0.0.6.102_58552", "3.0.0.6.102_58453", "3.0.0.6.102_58552"]:
        clock[0] += 60
        db.upsert_unit("aa:bb:cc:00:00:01", firmware=fw)
    notes = [c["note"] for c in db.changes()]
    assert notes == ["Firmware on Garden changed: 3.0.0.6.102_58453 → 3.0.0.6.102_58552 (recorded automatically)"]
    clock[0] += 7200                                   # a real downgrade much later is still recorded
    db.upsert_unit("aa:bb:cc:00:00:01", firmware="3.0.0.6.102_58453")
    assert len(db.changes()) == 2


def test_collapse_existing_firmware_flaps(tmp_home):
    from meshlens.store import db
    n = "Firmware on Office changed: {} → {} (recorded automatically)"
    for ts, a, b in [(100, "1", "2"), (160, "2", "1"), (220, "1", "2"), (280, "2", "1"), (340, "1", "2")]:
        db.add_change(ts, n.format(a, b))
    db.add_change(200, "Moved the Garden unit")
    assert db.collapse_firmware_flaps() == 4
    assert sorted(c["note"] for c in db.changes()) == [n.format("1", "2"), "Moved the Garden unit"]
    assert db.collapse_firmware_flaps() == 0
