"""Is a request coming from inside the home? (D-39: no password at home, when that is switched on.)

A home address alone proves nothing: a reverse proxy or a tunnel such as Cloudflare's runs inside the house too, so
visitors from outside arrive from a home address. A request counts as home only when every sign agrees, and anything
unclear is treated as outside, which just means being asked for the password.
"""
from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

# Added by Cloudflare to everything that comes through it.
TUNNEL_HEADERS = ("CF-Connecting-IP", "CF-Ray", "CF-Visitor", "CDN-Loop", "Cf-Access-Jwt-Assertion")


def _ip(text: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address((text or "").strip())
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def home_address(text: str | None, subnets: Iterable[str]) -> bool:
    ip = _ip(text)
    return ip is not None and (ip.is_loopback or any(ip in ipaddress.ip_network(s, strict=False) for s in subnets))


def home_name(host: str, subnets: Iterable[str], names: Iterable[str]) -> bool:
    """The address typed in the browser: a home IP, localhost, a .local name or one of the configured names.

    Besides spotting outside names, this stops a hostile website from pointing its own name at MeshLens (DNS rebinding).
    """
    try:
        name = (urlsplit("//" + host.strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if _ip(name):
        return home_address(name, subnets)
    if name == "localhost" or name.endswith(".local"):
        return True
    return any(name == n.lower() or (n.startswith(".") and name.endswith(n.lower())) for n in names if n)


def from_home(remote: str | None, host: str, headers: Mapping[str, str], subnets: list[str], names: list[str]) -> bool:
    if any(h in headers for h in TUNNEL_HEADERS) or "Forwarded" in headers:
        return False
    getall = getattr(headers, "getall", lambda k, d: [headers[k]] if k in headers else d)
    hops = [x for line in getall("X-Forwarded-For", []) for x in line.split(",")]
    hosts = [host] + [x for line in getall("X-Forwarded-Host", []) for x in line.split(",")]
    if not all(home_address(a, subnets) for a in [remote, *hops]) or not all(home_name(h, subnets, names) for h in hosts):
        return False
    # Without a cookie to protect, other websites open in the same browser must not be able to act on MeshLens.
    origin = headers.get("Origin")
    if origin is not None and urlsplit(origin).netloc.lower() != host.lower():
        return False
    return headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")
