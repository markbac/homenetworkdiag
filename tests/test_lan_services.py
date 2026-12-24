"""DNS checks, Pi-hole, other DHCP servers and address conflicts (invented data)."""
import socket
import struct
import threading
import time
from types import SimpleNamespace

import pytest

from meshlens import config, graphs
from meshlens.analysis_lan import lan_issues
from meshlens.collectors import pihole
from meshlens.net import dhcp, dns

NOW = 1_800_000_000.0
A, B, UNIT = "02:00:00:00:00:01", "02:00:00:00:00:02", "02:00:00:00:00:64"
ROUTER = "10.0.0.1"


# ---------------------------------------------------------------- DNS

def server(answers):
    """A UDP server that answers each query with the packets ``answers(query)`` returns; gives its port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))

    def run():
        q, addr = s.recvfrom(512)
        for a in answers(q):
            s.sendto(a, addr)
        s.close()
    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()[1]


@pytest.mark.parametrize("rcode, ok", [(0, True), (3, True), (2, False), (5, False)])
def test_dns_probe_answers(rcode, ok):
    r = dns.probe("dns:127.0.0.1", 2000, server(lambda q: [q[:2] + bytes([0x81, 0x80 | rcode]) + q[4:]]))
    assert r.ok is ok and (r.rtt_ms is not None) is ok


def test_dns_probe_ignores_answer_to_another_query_and_times_out():
    wrong = lambda q: [bytes([q[0] ^ 1]) + q[1:2] + b"\x81\x80" + q[4:]]
    t0 = time.time()
    assert not dns.probe("dns:127.0.0.1", 300, server(wrong)).ok
    assert time.time() - t0 < 2


def test_dns_targets():
    cfg = config.Config()
    cfg.router.host = ROUTER
    assert [t["target"] for t in dns.targets(cfg)] == ["dns:10.0.0.1", "dns:1.1.1.1"]
    cfg.network.dns_servers = ["10.0.0.53", "10.0.1.0/24", "1.1.1.1"]
    cfg.pihole.enabled, cfg.pihole.url = True, "http://10.0.0.53:8080/admin"
    assert [(t["target"], t["kind"], t["label"]) for t in dns.targets(cfg)] == [
        ("dns:10.0.0.53", "dns", "DNS: Pi-hole"), ("dns:1.1.1.1", "dns", "DNS: 1.1.1.1")]


def minutes(kind, target, lost=lambda k: 0, ms=3.0, n=120, label=None):
    return [{"ts": NOW - 60 * (n - k), "target": target, "kind": kind, "label": label or target, "sent": 4, "lost": lost(k),
             "avg_ms": None if lost(k) == 4 else ms, "p95_ms": ms} for k in range(n)]


def found(net, devs=None):
    return {i["rule"]: i for i in lan_issues({"router_ip": ROUTER, **net}, devs or {}, NOW)}


def test_dns_failing_only_when_the_network_was_fine():
    dead = lambda k: 4 if k < 20 else 0
    pings = minutes("dns", "dns:10.0.0.53", dead, label="DNS: Pi-hole") + minutes("router", ROUTER) + minutes("internet", "1.1.1.1")
    i = found({"pings": pings})["dns_failing"]
    assert i["severity"] == "high" and "Pi-hole (10.0.0.53)" in i["title"] and "Other servers did better" in i["cause"]
    # The public server failing too points at the line; one that never answers is blocked and says nothing.
    assert "A public server failed" in found({"pings": pings + minutes("dns_public", "dns:1.1.1.1", dead)})["dns_failing"]["cause"]
    assert "public server failed" not in found({"pings": pings + minutes("dns_public", "dns:1.1.1.1", lambda k: 4)})["dns_failing"]["evidence"]
    # The router, or the whole internet, was gone in the same minutes: not DNS.
    for kind in ("router", "internet"):
        other = [p for p in pings if p["kind"] != kind]
        assert not found({"pings": other + minutes(kind, "x", dead)})
    # One lost lookup, or one bad minute, is nothing.
    assert not found({"pings": minutes("dns", "dns:10.0.0.53", lambda k: 4 if k == 9 else 0, n=600)})


def test_dns_slow():
    router = minutes("router", ROUTER, ms=1.0)
    assert found({"pings": minutes("dns", "dns:10.0.0.1", ms=180.0) + router})["dns_slow"]["severity"] == "medium"
    assert not found({"pings": minutes("dns", "dns:10.0.0.1", ms=30.0) + router})
    assert not found({"pings": minutes("dns", "dns:10.0.0.1", ms=180.0) + minutes("router", ROUTER, ms=90.0)})   # the Wi-Fi is slow, not DNS
    assert not found({"pings": minutes("dns_public", "dns:1.1.1.1", ms=300.0) + router})


def test_dns_checks_stay_out_of_the_latency_graph():
    pings = minutes("router", ROUTER, label="Router") + minutes("dns", "dns:10.0.0.1", ms=9.0, label="DNS: Router")
    assert list(graphs.latency_series(pings)["avg"]) == ["Router"]
    assert graphs.dns_series(pings)["Router"][0][1] == 9.0


# ---------------------------------------------------------------- Pi-hole

SLOT = NOW - NOW % 600
V6_CLIENTS = {"clients": {"10.0.0.9": {"name": None, "total": 7}},
              "history": [{"timestamp": SLOT - 600, "data": {"10.0.0.9": 7, "others": 0}}, {"timestamp": SLOT, "data": {"10.0.0.9": 0, "others": 0}}]}
V6_HISTORY = {"history": [{"timestamp": SLOT - 600, "total": 7, "cached": 1, "blocked": 2, "forwarded": 4},
                          {"timestamp": SLOT, "total": 0, "cached": 0, "blocked": 0, "forwarded": 0}]}
V5_CLIENTS = {"clients": [{"name": "", "ip": "10.0.0.9"}], "over_time": {str(int(SLOT - 600)): [7], str(int(SLOT)): [0]}}
V5_HISTORY = {"domains_over_time": {str(int(SLOT - 600)): 7, str(int(SLOT)): 0}, "ads_over_time": {str(int(SLOT - 600)): 2, str(int(SLOT)): 0}}


def test_pihole_versions_read_the_same():
    assert pihole.parse_v6(V6_CLIENTS, V6_HISTORY) == pihole.parse_v5(V5_CLIENTS, V5_HISTORY)
    assert pihole.parse_v5({"clients": [], "over_time": []}, V5_HISTORY)["clients"] == []


def test_pihole_poll_stores_updates_and_backs_off(tmp_home, monkeypatch):
    from meshlens.store import db
    monkeypatch.setattr(pihole.secrets, "get_secret", lambda *a: "pw")
    db.upsert_device(A, NOW, ip="10.0.0.9", name="tv")
    cfg = config.Config()
    data, seen = pihole.parse_v6(V6_CLIENTS, V6_HISTORY), []

    async def fetch(url, version, secret, verify):
        seen.append((url, version, secret))
        if isinstance(data, Exception):
            raise data
        return data
    c = pihole.PiholeCollector(lambda: cfg, fetch)
    assert not c.due(NOW)                                       # off by default
    cfg.pihole.enabled, cfg.pihole.url = True, "http://10.0.0.53"
    assert c.due(NOW)
    c.poll(NOW)
    assert not c.due(NOW + 299) and c.due(NOW + 300) and c.status["error"] is None
    data["clients"][0]["queries"] = 9                           # that slot was still filling up
    c.poll(NOW + 300)
    assert db.dns_top(0) == [{"mac": A, "ip": "10.0.0.9", "queries": 9}]
    assert db.dns_history(0, A) == [{"ts": SLOT - 600, "queries": 9}]
    use = graphs.dns_use(db.dns_top(0), db.dns_totals(0), {A: db.device(A)}, ROUTER)
    assert use["rows"][0]["name"] == "tv" and use["queries"] == 7 and use["blocked_pct"] == 28.6
    data = pihole.LoginError("no")
    c.poll(NOW + 600)
    assert "LoginError" in c.status["error"] and not c.due(NOW + 600 + 1799) and c.due(NOW + 600 + 1800)
    assert "pw" not in str(c.status)


def test_dns_usage_counts_hours(tmp_home):
    from meshlens.store import db
    db.store_dns_usage([{"ts": NOW - 600, "ip": "10.0.0.9", "queries": 50}, {"ts": NOW - 3 * 3600, "ip": "10.0.0.9", "queries": 20}], [])
    assert db.dns_usage(NOW) == [{"mac": None, "ip": "10.0.0.9", "last_hour": 50, "hourly": [0, 0, 20]}]


def test_dns_busy():
    u = lambda n, usual, hours=48, **kw: {"dns_usage": [{"mac": A, "ip": "10.0.0.9", "last_hour": n, "hourly": [usual] * hours, **kw}],
                                          "units": [{"mac": UNIT}]}
    assert found(u(1500, 100))["dns_busy"]["severity"] == "low"
    assert not found(u(1500, 800)) and not found(u(400, 10)) and not found(u(1500, 100, hours=5))
    assert found(u(20000, 0, hours=2))["dns_busy"]["severity"] == "medium"
    assert not found(u(20000, 100, mac=UNIT)) and not found(u(20000, 100, ip=ROUTER)) and not found(u(20000, 100, mac=None))


# ---------------------------------------------------------------- DHCP

def offer(xid, kind=2, op=2):
    q = bytearray(dhcp.discover(xid)[:240])
    q[0] = op
    return bytes(q) + bytes([53, 1, kind, 0, 3, 4, 10, 0, 0, 1, 6, 8, 10, 0, 0, 53, 10, 0, 0, 54, 255])


def test_dhcp_offer_parsing():
    assert dhcp.parse_offer(offer(7), 7) == {"router": ["10.0.0.1"], "dns": ["10.0.0.53", "10.0.0.54"]}
    assert dhcp.parse_offer(offer(8), 7) is None                # somebody else's
    assert dhcp.parse_offer(offer(7, op=1), 7) is None          # a request, not a reply
    assert dhcp.parse_offer(offer(7, kind=5), 7) is None        # an ACK
    assert dhcp.parse_offer(offer(7)[:100], 7) is None
    assert dhcp.parse_offer(offer(7)[:-5], 7)["dns"] == ["10.0.0.53"]      # cut short
    d = dhcp.discover(7)
    assert struct.unpack(">BBBBI", d[:8]) == (1, 1, 6, 0, 7) and d[10:12] == b"\x80\x00" and d[240:243] == b"\x35\x01\x01"


@pytest.fixture
def disc(tmp_home):
    from meshlens.discovery import Discovery
    cfg = config.Config()
    cfg.router.host = ROUTER
    return SimpleNamespace(d=Discovery(lambda: cfg, tmp_home), cfg=cfg)


def test_other_dhcp_server_is_reported_until_listed(disc, monkeypatch):
    from meshlens.store import db
    offers = [{"ip": ROUTER, "router": [ROUTER], "dns": []}, {"ip": "10.0.0.77", "router": ["10.0.0.77"], "dns": []}]
    monkeypatch.setattr(dhcp, "find_servers", lambda router: offers)
    db.upsert_device(A, NOW, ip="10.0.0.77", name="old-extender")
    disc.d.run_dhcp(NOW)
    i = found({"inventory": db.inventory_events(0)}, {A: db.device(A)})["rogue_dhcp"]
    assert i["severity"] == "high" and "old-extender (10.0.0.77)" in i["title"] and "router 10.0.0.77" in i["evidence"]
    disc.cfg.network.dhcp_servers = ["10.0.0.77"]
    disc.d.run_dhcp(NOW + 3600)
    assert len(db.inventory_events(0)) == 1

    def refuse(router):
        raise PermissionError("port 68")
    monkeypatch.setattr(dhcp, "find_servers", refuse)
    disc.d.run_dhcp(NOW + 7200)
    assert disc.d.status["dhcp"]["error"] == "port 68"


# ---------------------------------------------------------------- addresses

def watch(disc, *sweeps, units=()):
    from meshlens.discovery import split_proxied
    from meshlens.store import db
    for k, arp in enumerate(sweeps):
        disc.d._watch_addresses(arp, split_proxied(arp, list(units))[0], ROUTER, NOW + k * 900)
    return db.inventory_events(0)


def test_address_conflict_needs_going_back_and_forth(disc):
    a, b = {"10.0.0.9": A}, {"10.0.0.9": B}
    ev = watch(disc, a, a, b)
    assert len(ev) == 1 and not found({"inventory": ev})        # given to another device: normal
    ev = watch(disc, a, b)
    i = found({"inventory": ev}, {A: {"mac": A, "name": "nas"}, B: {"mac": B, "name": "printer"}})["address_conflict"]
    assert i["severity"] == "high" and "nas" in i["evidence"] and "printer" in i["evidence"]
    same = {A: {"mac": A, "name": "pi"}, B: {"mac": B, "name": "pi"}}       # cable and Wi-Fi of one device: dual_homed says so
    assert not found({"inventory": ev}, same)


def test_devices_behind_units_and_extenders_are_not_conflicts(disc):
    from meshlens.store import db
    db.upsert_unit(UNIT, role="node")
    ext = "02:00:00:00:00:aa"
    own, via_unit = {"10.0.0.9": A}, {"10.0.0.9": UNIT}
    via_ext = {"10.0.0.9": ext, "10.0.0.20": ext}
    assert watch(disc, own, via_unit, own, via_ext, own, via_unit, own, units=db.units()) == []


def test_router_address(disc):
    r, x = {ROUTER: UNIT}, {ROUTER: B}
    i = found({"inventory": watch(disc, r, x)})["router_address_conflict"]
    assert i["severity"] == "medium" and "moved" in i["title"]
    assert found({"inventory": watch(disc, r)})["router_address_conflict"]["severity"] == "high"
