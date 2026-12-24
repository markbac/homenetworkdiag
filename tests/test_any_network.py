"""The starting router and subnet come from the network MeshLens is on."""
import ipaddress

from meshlens import config

ROUTES = """Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT
docker0 000011AC 00000000 0001 0 0 0 0000FFFF 0 0 0
eth0 00000000 0100A8C0 0003 0 0 100 00000000 0 0 0
eth0 0000A8C0 00000000 0001 0 0 100 00FEFFFF 0 0 0
"""


def test_linux_routes_give_router_and_subnet():
    assert config._route_table(ROUTES) == ("192.168.0.1", "192.168.0.0/23")


def test_no_default_route():
    assert config._route_table("\n".join(r for r in ROUTES.splitlines() if "0100A8C0" not in r)) is None
    assert config._route_table("") is None


def test_defaults_are_usable_here_and_saved_settings_win():
    cfg = config.Config()
    assert ipaddress.ip_address(cfg.router.host) in ipaddress.ip_network(cfg.network.subnets[0])
    assert config.validate(cfg) == []
    saved = config.from_dict({"router": {"host": "172.20.0.1"}, "network": {"subnets": ["172.20.0.0/16"]}})
    assert (saved.router.host, saved.network.subnets) == ("172.20.0.1", ["172.20.0.0/16"])
