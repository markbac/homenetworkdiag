

def test_thin_caps_points_per_series_and_keeps_peaks_where_asked():
    from meshlens import graphs
    pts = [[1000 + i * 60, float(i % 10)] for i in range(10080)]          # a week of minutes
    loss = [[1000 + i * 60, 50.0 if i == 5000 else 0.0] for i in range(10080)]
    g = {"latency": {"avg": {"Router": pts}, "loss_pct": loss}, "hours": 168, "rssi": [{"from": -50, "count": 3}]}
    out = graphs.thin(g, 600)
    a = out["latency"]["avg"]["Router"]
    assert len(a) <= 600 and a[0][0] >= 1000 and abs(sum(v for _, v in a) / len(a) - 4.5) < 0.2
    assert len(out["latency"]["loss_pct"]) <= 600 and max(v for _, v in out["latency"]["loss_pct"]) == 50.0
    assert out["rssi"] == g["rssi"] and out["hours"] == 168
    short = [[1, 2.0], [2, None], [3, 4.0]]
    assert graphs.thin({"x": {"s": short}}, 600)["x"]["s"] == short
