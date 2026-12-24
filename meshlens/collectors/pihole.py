"""Pi-hole: DNS lookups per device and how many were blocked, per 10 minutes (read-only; v6 and v5).

Only counts are read, never the names that were looked up.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

import aiohttp

from .. import secrets
from ..store import db

log = logging.getLogger("meshlens.pihole")

TIMEOUT = aiohttp.ClientTimeout(total=15)


class LoginError(RuntimeError):
    pass


def parse_v6(clients: dict[str, Any], history: dict[str, Any]) -> dict[str, Any]:
    return {"clients": [{"ts": h["timestamp"], "ip": ip, "queries": n} for h in clients["history"]
                        for ip, n in h["data"].items() if ip != "others"],
            "totals": [{"ts": h["timestamp"], "queries": h["total"], "blocked": h["blocked"]} for h in history["history"]]}


def parse_v5(clients: dict[str, Any], history: dict[str, Any]) -> dict[str, Any]:
    ips = [c["ip"] for c in clients["clients"]]
    over = clients["over_time"] or {}                 # an empty list when nothing was looked up yet
    return {"clients": [{"ts": int(ts), "ip": ip, "queries": n} for ts, ns in (over.items() if over else ())
                        for ip, n in zip(ips, ns)],
            "totals": [{"ts": int(ts), "queries": n, "blocked": history["ads_over_time"].get(ts, 0)}
                       for ts, n in history["domains_over_time"].items()]}


async def fetch(url: str, version: str, secret: str, verify: bool) -> dict[str, Any]:
    url, ssl = url.rstrip("/"), None if verify else False
    async with aiohttp.ClientSession(timeout=TIMEOUT) as s:
        async def get(path: str, **kw: Any) -> Any:
            async with s.get(url + path, ssl=ssl, **kw) as r:
                if r.status == 401:
                    raise LoginError("Pi-hole did not accept the login")
                r.raise_for_status()
                return await r.json(content_type=None)

        if str(version) == "5":
            clients = await get("/admin/api.php", params={"overTimeDataClients": "", "getClientNames": "", "auth": secret})
            if not isinstance(clients, dict):          # v5 answers [] to a wrong token
                raise LoginError("Pi-hole did not accept the API token")
            return parse_v5(clients, await get("/admin/api.php", params={"overTimeData10mins": "", "auth": secret}))
        async with s.post(f"{url}/api/auth", json={"password": secret}, ssl=ssl) as r:
            sess = ((await r.json(content_type=None)) or {}).get("session") or {}
        if not sess.get("valid"):
            raise LoginError("Pi-hole did not accept the password")
        headers = {"X-FTL-SID": sess["sid"]} if sess.get("sid") else {}
        try:
            return parse_v6(await get("/api/history/clients", params={"N": "0"}, headers=headers),
                            await get("/api/history", headers=headers))
        finally:                                       # Pi-hole allows only a few logins at a time
            if headers:
                async with s.delete(f"{url}/api/auth", headers=headers, ssl=ssl):
                    pass


class PiholeCollector:
    POLL_SECONDS = 300
    BACKOFF_SECONDS = 1800             # after a refused login, which Pi-hole counts against us

    def __init__(self, cfg_getter: Callable[[], Any], fetcher=fetch):
        self.cfg = cfg_getter
        self.fetcher = fetcher
        self.next_poll = 0.0
        self.status: dict[str, Any] = {"last_poll": None, "error": None}

    def due(self, now: float) -> bool:
        p = self.cfg().pihole
        return p.enabled and bool(p.url) and now >= self.next_poll

    def poll(self, now: float | None = None) -> None:
        now = now or time.time()
        cfg = self.cfg()
        p = cfg.pihole
        self.next_poll = now + self.POLL_SECONDS
        try:
            secret = secrets.get_secret("pihole", secrets.service_ident("pihole", cfg)) or ""
            data = asyncio.run(self.fetcher(p.url, p.version, secret, p.verify_tls))
        except Exception as e:
            if isinstance(e, LoginError):
                self.next_poll = now + self.BACKOFF_SECONDS
            (log.info if self.status["error"] else log.warning)("Pi-hole: %s: %s", type(e).__name__, e)
            self.status["error"] = f"{type(e).__name__}: {e}"
            return
        db.store_dns_usage(data["clients"], data["totals"])
        self.status.update(last_poll=now, error=None)
