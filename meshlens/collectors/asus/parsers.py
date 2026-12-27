"""Parsers for ASUS Asuswrt / AiMesh command output and state files.

All functions are pure (text in, data out) so they can be tested with
fixtures. Formats were verified on stock firmware 3.0.0.6.102 on a ZenWiFi BT8
(MediaTek) and BD4 (Qualcomm) on 13 November 2026 (docs/05-asus-aimesh.md).
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from typing import Any

MAC_RE = r"[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}"


def norm_mac(m: str) -> str:
    return m.strip().lower()


def is_randomised(mac: str) -> bool:
    """Locally administered (private / randomised) MAC address."""
    return bool(int(mac[:2], 16) & 0x02)


# ---------------------------------------------------------------- sections

def split_sections(text: str, marker: str = "@@@ ") -> dict[str, str]:
    """Split batch output into {key: body} on lines starting with ``marker``."""
    out: dict[str, list[str]] = {}
    key = None
    # Files without a trailing newline (e.g. /tmp/clientlist.json) leave the next marker mid-line: split it off.
    text = re.sub(r"(?<!\n)" + re.escape(marker) + r"(?=[\w:.\-]+\n)", "\n" + marker, text)
    for line in text.splitlines():
        if line.startswith(marker):
            key = line[len(marker):].strip()
            out[key] = []
        elif key is not None:
            out[key].append(line)
    return {k: "\n".join(v).strip("\n") for k, v in out.items()}


def parse_nvram_kv(text: str) -> dict[str, str]:
    """Lines of ``key=value`` (from ``nvram get`` in the batch script)."""
    out = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def which_tools(text: str) -> set[str]:
    """Lines of ``tool: /path`` or ``tool: MISSING``."""
    present = set()
    for line in text.splitlines():
        if ":" in line:
            tool, path = line.split(":", 1)
            if path.strip() and path.strip() != "MISSING":
                present.add(tool.strip())
    return present


def chip_family(tools: set[str], wl_ifnames: str = "") -> str:
    """Wi-Fi chip family from the tools present, else from the radio interface names (``wl_ifnames``).

    Older MediaTek firmware (e.g. RT-AX57 Go) has neither ``mwctl`` nor ``iw``; its radios are still ra*/rax*.
    """
    if "mwctl" in tools:
        return "mediatek"
    if "wlanconfig" in tools or "cfg80211tool" in tools:
        return "qualcomm"
    if "wl" in tools:
        return "broadcom"
    names = wl_ifnames.split()
    if any(re.fullmatch(r"ra[ix]?\d+", n) for n in names):
        return "mediatek"
    if any(re.fullmatch(r"(ath|wifi)\d+", n) for n in names):
        return "qualcomm"
    if any(re.fullmatch(r"(eth|wl)\d+(\.\d+)?", n) for n in names):
        return "broadcom"
    return "unknown"


# ---------------------------------------------------------------- interfaces

# Default for the tri-band BT8 (ra = 2.4, rai = 5, rax = 6). Dual-band MediaTek units name their 5 GHz radio rax
# (RT-AX57 Go: wl_ifnames "ra0 rax0"), so prefer iface_band_map() built from the unit's own wl_ifnames.
_BAND_BY_PREFIX = [("rax", "6"), ("rai", "5"), ("ra", "2.4"), ("apclix", "6"), ("apclii", "5"), ("apcli", "2.4")]
_APCLI = {"ra": "apcli", "rai": "apclii", "rax": "apclix"}


def band_of_freq(mhz: float | int | None) -> str | None:
    """Band from a centre frequency in MHz."""
    if not mhz:
        return None
    if 2400 <= mhz < 2500:
        return "2.4"
    if 4900 <= mhz < 5925:
        return "5"
    if 5925 <= mhz <= 7125:
        return "6"
    return None


def iface_band_map(identity: dict[str, str] | None) -> dict[str, str]:
    """MediaTek prefix -> band from the unit's own radio list (``wl_ifnames``, in wl0, wl1, wl2 order).

    wl0 is 2.4 GHz, wl1 5 GHz; a third radio is 6 GHz (BT8). The station (backhaul) interface of each radio
    follows it: ra -> apcli, rai -> apclii, rax -> apclix.
    """
    names = ((identity or {}).get("wl_ifnames") or "").split()
    out: dict[str, str] = {}
    for idx, n in enumerate(names):
        m = re.fullmatch(r"(ra[ix]?)\d+", n)
        if not m:
            continue
        band = ("2.4", "5", "6")[idx] if idx < 3 else None
        if band:
            out[m.group(1)] = band
            out[_APCLI[m.group(1)]] = band
    return out


def band_of_iface(iface: str, bands: dict[str, str] | None = None) -> str | None:
    """Band of an interface name: MediaTek ra*/rai*/rax* (per ``bands`` when known), Qualcomm ath0*/ath1*."""
    if bands:
        m = re.match(r"(apcli[ix]?|ra[ix]?)\d", iface)
        if m and m.group(1) in bands:
            return bands[m.group(1)]
    for prefix, band in _BAND_BY_PREFIX:
        if iface.startswith(prefix):
            return band
    m = re.match(r"ath([0-9])", iface)
    if m:
        return {"0": "2.4", "1": "5", "2": "6"}.get(m.group(1))
    return None


def parse_iw_dev(text: str, bands: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """``iw dev``: interfaces with type, ssid, channel, width, tx power (band from the frequency when shown)."""
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"Interface (\S+)", s)
        if m:
            cur = {"iface": m.group(1), "band": band_of_iface(m.group(1), bands)}
            out.append(cur)
            continue
        if cur is None:
            continue
        if s.startswith("addr "):
            cur["addr"] = norm_mac(s.split()[1])
        elif s.startswith("ssid "):
            cur["ssid"] = s[5:]
        elif s.startswith("type "):
            cur["type"] = s[5:]
        elif s.startswith("channel "):
            m = re.match(r"channel (\d+) \((\d+) MHz\), width: (\d+) MHz", s)
            if m:
                cur["channel"], cur["freq"], cur["width"] = int(m.group(1)), int(m.group(2)), int(m.group(3))
                cur["band"] = band_of_freq(cur["freq"]) or cur["band"]
        elif s.startswith("txpower "):
            cur["txpower_dbm"] = float(s.split()[1])
    return out


def parse_proc_stat(text: str) -> dict[str, list[int]]:
    """``grep '^cpu' /proc/stat`` -> {"cpu": [jiffies...], "cpu0": [...], ...}."""
    out = {}
    for line in text.splitlines():
        p = line.split()
        if p and p[0].startswith("cpu"):
            try:
                out[p[0]] = [int(x) for x in p[1:]]
            except ValueError:
                pass
    return out


def cpu_usage(prev: dict[str, list[int]], cur: dict[str, list[int]]) -> dict[str, Any] | None:
    """Busy % overall and per core between two /proc/stat readings (idle = idle + iowait)."""
    def busy(a: list[int], b: list[int]) -> tuple[float, float] | None:
        if len(a) < 5 or len(b) < 5:
            return None
        total = sum(b) - sum(a)
        idle = (b[3] + b[4]) - (a[3] + a[4])
        soft = (b[6] - a[6]) if len(a) > 6 and len(b) > 6 else 0
        if total <= 0 or idle < 0:
            return None
        return round(100 * (total - idle) / total, 1), round(100 * soft / total, 1)
    o = busy(prev.get("cpu", []), cur.get("cpu", []))
    if o is None:
        return None
    cores = [busy(prev[k], cur[k]) for k in sorted(cur) if k != "cpu" and k in prev]
    cores = [c for c in cores if c]
    return {"cpu_pct": o[0], "softirq_pct": o[1], "cores": [c[0] for c in cores],
            "max_core_pct": max((c[0] for c in cores), default=o[0])}


def parse_meminfo(text: str) -> dict[str, Any]:
    kv = {}
    for line in text.splitlines():
        m = re.match(r"(\w+):\s+(\d+)", line)
        if m:
            kv[m.group(1)] = int(m.group(2))
    total = kv.get("MemTotal")
    if not total:
        return {}
    avail = kv.get("MemAvailable", kv.get("MemFree", 0) + kv.get("Buffers", 0) + kv.get("Cached", 0))
    return {"mem_total_mb": round(total / 1024), "mem_avail_mb": round(avail / 1024),
            "mem_used_pct": round(100 * (total - avail) / total, 1)}


def parse_thermal(text: str) -> dict[str, Any]:
    """Thermal zones (millidegrees) -> hottest sensor in °C."""
    temps = {}
    for line in text.splitlines():
        p = line.split()
        if len(p) == 2 and p[1].lstrip("-").isdigit():
            v = int(p[1])
            temps[p[0]] = v / 1000 if abs(v) > 200 else float(v)
    return {"temp_c": round(max(temps.values()), 1), "temps": temps} if temps else {}


def parse_conntrack(text: str) -> dict[str, Any]:
    nums = [int(x) for x in text.split() if x.isdigit()]
    return {"conntrack": nums[0], "conntrack_max": nums[1]} if len(nums) >= 2 else {}


def parse_df(text: str) -> dict[str, Any]:
    out = {}
    for line in text.splitlines()[1:]:
        p = line.split()
        if len(p) >= 6 and p[4].endswith("%"):
            out[{"/jffs": "jffs_pct", "/tmp": "tmp_pct"}.get(p[5], p[5])] = int(p[4][:-1])
    return {k: v for k, v in out.items() if k in ("jffs_pct", "tmp_pct")}


def parse_proc_arp(text: str) -> dict[str, str]:
    """``/proc/net/arp`` -> {ip: mac} (complete entries only)."""
    out = {}
    for line in text.splitlines()[1:]:
        p = line.split()
        if len(p) >= 4 and re.fullmatch(MAC_RE, p[3]) and p[3] != "00:00:00:00:00:00" and p[2] != "0x0":
            out[p[0]] = norm_mac(p[3])
    return out


def parse_conn_counts(text: str) -> list[dict[str, Any]]:
    """``<count> <ip>`` lines (connections per local address, counted on the router) -> busiest first."""
    out = []
    for line in text.splitlines():
        p = line.split()
        if len(p) == 2 and p[0].isdigit() and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", p[1]):
            out.append({"ip": p[1], "count": int(p[0])})
    return sorted(out, key=lambda x: -x["count"])


def dhcp_pool(settings: dict[str, str], leases: int) -> dict[str, Any] | None:
    """Pool size from the router's DHCP range and how much of it is leased."""
    import ipaddress
    try:
        a, b = ipaddress.ip_address(settings["dhcp_start"]), ipaddress.ip_address(settings["dhcp_end"])
    except (KeyError, ValueError):
        return None
    size = int(b) - int(a) + 1
    if size <= 0:
        return None
    return {"start": str(a), "end": str(b), "size": size, "leases": leases, "pct": round(100 * leases / size, 1)}


def parse_links(text: str) -> dict[str, dict[str, Any]]:
    """``<iface> <carrier_changes> <operstate> <speed>`` per line."""
    out = {}
    for line in text.splitlines():
        p = line.split()
        if len(p) >= 2 and p[1].isdigit():
            out[p[0]] = {"changes": int(p[1]), "state": p[2] if len(p) > 2 else None,
                         "speed": int(p[3]) if len(p) > 3 and p[3].lstrip("-").isdigit() and int(p[3]) > 0 else None}
    return out


WIRED_PREFIXES = ("eth", "lan", "wan", "ppp")


def is_wired(iface: str) -> bool:
    return iface.startswith(WIRED_PREFIXES) and "." not in iface


def parse_uptime(text: str) -> dict[str, Any]:
    """``cat /proc/uptime /proc/loadavg``: seconds up, then load averages."""
    lines = [l.split() for l in text.splitlines() if l.strip()]
    out: dict[str, Any] = {}
    try:
        out["uptime_s"] = int(float(lines[0][0]))
        out["load"] = [float(x) for x in lines[1][:3]]
    except (IndexError, ValueError):
        pass
    return out


# ---------------------------------------------------------------- mesh and clients (router state files)

def parse_cfgmnt(text: str) -> dict[str, dict[str, Any]]:
    """``/tmp/cfgmnt_log.txt`` (the mesh controller's node record) -> {node_mac: details}."""
    t = text.strip()
    if "{" not in t:
        return {}
    try:
        d = json.loads(t[t.index("{"):])
    except ValueError:
        return {}
    out = {}
    for c in d.get("client_list") or []:
        if not isinstance(c, dict) or not c.get("mac"):
            continue
        out[norm_mac(c["mac"])] = {
            "alias": c.get("alias") or None, "model": c.get("model_name") or None, "productid": c.get("product_id") or None,
            "firmware": c.get("fwver") or None, "ip": c.get("ip") or None, "online": str(c.get("online")) == "1",
            "level": int(c["level"]) if str(c.get("level", "")).lstrip("-").isdigit() else None,
            "rssi2g": int(c["rssi2g"]) if str(c.get("rssi2g", "")).lstrip("-").isdigit() else None,
            "rssi5g": int(c["rssi5g"]) if str(c.get("rssi5g", "")).lstrip("-").isdigit() else None,
            "rssi6g": int(c["rssi6g"]) if str(c.get("rssi6g", "")).lstrip("-").isdigit() else None,
        }
    return out


def parse_cfg_device_list(text: str) -> list[dict[str, Any]]:
    """``nvram get cfg_device_list``: ``<Model>IP>MAC>is_main<Model>...``."""
    out = []
    for part in text.strip().split("<"):
        f = part.split(">")
        if len(f) >= 4 and re.fullmatch(MAC_RE, f[2] or ""):
            out.append({"model": f[0], "ip": f[1], "mac": norm_mac(f[2]), "main": f[3].strip() == "1"})
    return out


def _json(text: str) -> Any:
    text = text.strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def parse_clientlist(text: str) -> list[dict[str, Any]]:
    """``/tmp/clientlist.json``: {unit_mac: {band_key: {client_mac: {ip, rssi}}, wired_mac: {...}}}."""
    out = []
    for unit, bands in (_json(text) or {}).items():
        if not isinstance(bands, dict):
            continue
        for band_key, clients in bands.items():
            if not isinstance(clients, dict):
                continue
            for mac, info in clients.items():
                info = info if isinstance(info, dict) else {}
                rssi = info.get("rssi")
                out.append({
                    "unit": norm_mac(unit),
                    "band_key": band_key,
                    "band": None if band_key == "wired_mac" else {"2": "2.4"}.get(
                        band_key.split("_")[0].replace("G", ""), band_key.split("_")[0].replace("G", "")),
                    "wired": band_key == "wired_mac",
                    "mac": norm_mac(mac),
                    "ip": info.get("ip") or None,
                    "rssi": int(rssi) if rssi not in (None, "") else None,
                })
    return out


def parse_allwclientlist(text: str) -> dict[str, dict[str, Any]]:
    """``/tmp/allwclientlist.json``: per client interface, Wi-Fi security, MLO."""
    out = {}
    for unit, bands in (_json(text) or {}).items():
        for band_key, clients in (bands or {}).items():
            for mac, info in (clients or {}).items():
                out[norm_mac(mac)] = {
                    "unit": norm_mac(unit), "band_key": band_key,
                    "iface": info.get("ifname"), "auth": info.get("wifi_auth"),
                    "mlo": bool(info.get("mlo_active")), "ts": info.get("ts"),
                    # Wi-Fi 7 devices: per-link MAC here, the MLD MAC is the one with the IP and DHCP name.
                    "mld": (norm_mac(info["mld_mac"]) if info.get("mld_mac") and
                            norm_mac(info["mld_mac"]) not in ("00:00:00:00:00:00", norm_mac(mac)) else None),
                }
    return out


def parse_wiredclientlist(text: str) -> list[dict[str, str]]:
    out = []
    for unit, clients in (_json(text) or {}).items():
        for mac in (clients or {}):
            out.append({"unit": norm_mac(unit), "mac": norm_mac(mac)})
    return out


def parse_nmp_clients(text: str) -> dict[str, dict[str, Any]]:
    """``/jffs/nmp_cl_json.js``: the ASUS app's device database (names, vendor, type...)."""
    out = {}
    for mac, d in (_json(text) or {}).items():
        if not isinstance(d, dict):
            continue
        out[norm_mac(mac)] = {
            "name": d.get("name") or None,
            "name_src": d.get("name_src"),
            "vendor": d.get("vendor") or None,
            "vendorclass": d.get("vendorclass") or None,
            "type": d.get("type"),
            "online": str(d.get("online")) == "1",
            "wireless": d.get("wireless"),
            "conn_ts": d.get("conn_ts"),
        }
    return out


def parse_relist(text: str) -> dict[str, dict[str, str]]:
    """``/tmp/relist.json``: backhaul station MACs per mesh node."""
    return {norm_mac(k): {b: norm_mac(v) for b, v in (vals or {}).items() if v} for k, vals in (_json(text) or {}).items()}


def parse_node_settings(text: str) -> dict[str, Any]:
    """``/tmp/<node-mac>.json``: alias and preferred parent ("" = read and set to Auto, None = not in the file)."""
    d = _json(text) or {}
    misc = d.get("misc") or {}
    prefer = d.get("prefer_ap") or {}
    target = prefer.get("amas_wlc_target_bssid")
    if target is not None:
        target = next((norm_mac(x) for x in target.split("<") if x), "")
    return {"alias": misc.get("cfg_alias"), "prefer_parent": target}


def parse_leases(text: str) -> list[dict[str, Any]]:
    """dnsmasq leases: ``expiry mac ip hostname clientid``."""
    out = []
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 4 and re.fullmatch(MAC_RE, f[1]):
            out.append({"expiry": int(f[0]) if f[0].isdigit() else None, "mac": norm_mac(f[1]), "ip": f[2],
                        "hostname": None if f[3] == "*" else f[3]})
    return out


# ---------------------------------------------------------------- per-client radio stats

_GEN = {"eht": "Wi-Fi 7", "he": "Wi-Fi 6", "vht": "Wi-Fi 5", "ht": "Wi-Fi 4"}


def rate_capability(info: str) -> dict[str, Any]:
    """MediaTek ``tx_rate_info``: '2340 vhtmcs 3 vhtnss 2' / 'hemcs 9 henss 2' / 'mcs 7' -> standard, streams, MCS.
    It describes the rate in use, so a plain legacy number (e.g. '6') says nothing about the device."""
    m = re.search(r"\b(eht|he|vht)mcs (\d+) \1nss (\d+)", info)
    if m:
        return {"wifi_gen": _GEN[m.group(1)], "nss": int(m.group(3)), "mcs": int(m.group(2))}
    m = re.search(r"\bmcs (\d+)", info)
    if m:
        mcs = int(m.group(1))
        return {"wifi_gen": "Wi-Fi 4", "nss": mcs // 8 + 1, "mcs": mcs % 8}
    w = re.search(r"\b(\d+)MHz", info)
    return {"width": int(w.group(1))} if w else {}


def mode_capability(mode: str) -> dict[str, Any]:
    """Qualcomm MODE column, e.g. IEEE80211_MODE_11AXA_HE80 -> Wi-Fi 6, 80 MHz."""
    m = mode.replace("IEEE80211_MODE_", "")
    gen = ("Wi-Fi 7" if m.startswith("11BE") else "Wi-Fi 6" if m.startswith("11AX") else "Wi-Fi 5" if m.startswith("11AC")
           else "Wi-Fi 4" if m.startswith(("11NG", "11NA")) else "legacy" if m.startswith(("11A", "11B", "11G")) else None)
    w = re.search(r"(\d+)$", m)
    return {"wifi_gen": gen, "width": int(w.group(1)) if w else None}


def parse_hostapd_all_sta(text: str, iface: str) -> list[dict[str, Any]]:
    """``hostapd_cli -i <if> all_sta``: blocks starting with a MAC line."""
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        s = line.strip()
        if re.fullmatch(MAC_RE, s):
            cur = {"mac": norm_mac(s), "iface": iface, "band": band_of_iface(iface)}
            out.append(cur)
        elif cur is not None and "=" in s:
            k, v = s.split("=", 1)
            if k in ("rx_packets", "tx_packets", "rx_bytes", "tx_bytes", "inactive_msec", "connected_time"):
                cur[k] = int(v) if v.lstrip("-").isdigit() else None
            elif k == "signal":
                cur["rssi"] = int(v) if v.lstrip("-").isdigit() else None
            elif k in ("rx_rate_info", "tx_rate_info"):
                parts = v.split()
                cur[k.replace("_info", "")] = float(parts[0]) / 10 if parts and parts[0].isdigit() else None
                cur[k] = v
                cur.update({kk: vv for kk, vv in rate_capability(v).items() if vv is not None and kk not in cur})
            elif k == "flags":
                cur["flags"] = v
    return out


def parse_wlanconfig_list_sta(text: str, iface: str) -> list[dict[str, Any]]:
    """Qualcomm ``wlanconfig <if> list sta`` table."""
    out = []
    for line in text.splitlines():
        f = line.split()
        if not f or not re.fullmatch(MAC_RE, f[0]) or len(f) < 9:
            continue
        def rate(x: str) -> float | None:
            m = re.match(r"(\d+(?:\.\d+)?)M", x)
            return float(m.group(1)) if m else None
        def num(x: str) -> int | None:
            return int(x) if x.lstrip("-").isdigit() else None
        mode_i = next((i for i, x in enumerate(f) if x.startswith("IEEE80211_MODE_")), None)
        cap: dict[str, Any] = {}
        if mode_i is not None:
            cap = mode_capability(f[mode_i])
            nss = [num(x) for x in f[mode_i + 1:mode_i + 3]]
            if nss and all(n is not None for n in nss):
                cap["nss"] = max(nss)
        out.append({"mac": norm_mac(f[0]), "iface": iface, "band": band_of_iface(iface), **cap,
                    "channel": num(f[2]), "tx_rate": rate(f[3]), "rx_rate": rate(f[4]),
                    "rssi": num(f[5]), "rssi_min": num(f[6]), "rssi_max": num(f[7]), "idle_s": num(f[8]),
                    "assoc_time": next((x for x in f if re.fullmatch(r"\d{2}:\d{2}:\d{2}", x)), None)})
    return out


def parse_inet_flows(text: str) -> dict[str, tuple[str, int, int]]:
    """``inet_flows`` lines ``proto|src|dst|sport|dport|bytes_out|bytes_in`` -> {key: (local src, out, in)}.

    ``out`` is the original direction (device -> internet), ``in`` the reply direction.
    """
    out: dict[str, tuple[str, int, int]] = {}
    for line in text.splitlines():
        f = line.strip().split("|")
        if len(f) != 7 or not f[1] or not f[5].isdigit() or not f[6].isdigit():
            continue
        key = "|".join(f[:5])
        prev = out.get(key)
        b_out, b_in = int(f[5]), int(f[6])
        if prev:      # same 5-tuple listed twice (ICMP without ports): add them up
            b_out, b_in = prev[1] + b_out, prev[2] + b_in
        out[key] = (f[1], b_out, b_in)
    return out


def flow_deltas(prev: dict[str, tuple[str, int, int]] | None,
                cur: dict[str, tuple[str, int, int]]) -> dict[str, list[int]]:
    """Bytes per local address since the previous poll: {ip: [bytes_in, bytes_out]}.

    Summing table totals doesn't work (connections close between polls, so totals fall). Instead each
    connection's growth since the last poll is counted; a connection not seen before counts in full; a counter
    that went down means the 5-tuple was reused by a new connection, so it counts in full too. Connections that
    open and close between two polls are missed (an underestimate). With no previous poll nothing is counted.
    """
    if prev is None:
        return {}
    per: dict[str, list[int]] = {}
    for key, (src, b_out, b_in) in cur.items():
        p = prev.get(key)
        if p is None or b_out < p[1] or b_in < p[2]:
            d_out, d_in = b_out, b_in
        else:
            d_out, d_in = b_out - p[1], b_in - p[2]
        if d_out or d_in:
            t = per.setdefault(src, [0, 0])
            t[0] += d_in
            t[1] += d_out
    return per


TA_COLUMNS = {"mac", "app_name", "cat_name", "timestamp", "tx", "rx"}


def ta_schema_ok(text: str) -> bool:
    """``PRAGMA table_info(traffic)`` output (``cid|name|type|notnull|dflt|pk``) has the columns the query uses."""
    cols = {f[1] for f in (line.split("|") for line in text.splitlines()) if len(f) >= 3}
    return TA_COLUMNS <= cols


def parse_ta_traffic(text: str) -> list[dict[str, Any]]:
    """ASUS Traffic Analyzer hourly totals ``mac|app|category|hour|tx|rx`` (tx = sent by the device)."""
    out = []
    for line in text.splitlines():
        f = line.strip().split("|")
        if len(f) != 6 or not re.fullmatch(MAC_RE, f[0].strip()) or not f[3].isdigit():
            continue
        try:
            tx, rx = int(f[4] or 0), int(f[5] or 0)
        except ValueError:
            continue
        out.append({"hour": int(f[3]), "mac": norm_mac(f[0].strip()), "app": f[1] or "Unknown",
                    "category": f[2] or None, "bytes_out": tx, "bytes_in": rx})
    return out


def parse_apstats_sta(text: str) -> dict[str, dict[str, Any]]:
    """Qualcomm ``apstats -s -m <mac>`` (STA level), filtered to the header and the data byte/packet lines.

    ``Tx`` is from the access point's side (data sent to the device), as with hostapd's ``tx_bytes``.
    """
    out: dict[str, dict[str, Any]] = {}
    cur: dict[str, Any] | None = None
    keys = {"Tx Data Bytes": "tx_bytes", "Rx Data Bytes": "rx_bytes", "Tx Data Packets": "tx_packets",
            "Rx Data Packets": "rx_packets"}
    for line in text.splitlines():
        m = re.match(r"Node Level Stats:\s*(" + MAC_RE + r")(?:.*under VAP (\S+?)\))?", line.strip())
        if m:
            cur = out.setdefault(norm_mac(m.group(1)), {"iface": m.group(2)})
            continue
        m = re.match(r"((?:Tx|Rx) Data (?:Bytes|Packets))\s+=\s*(\d+)\s*$", line.strip())
        if m and cur is not None:
            cur[keys[m.group(1)]] = int(m.group(2))
    return out


# ---------------------------------------------------------------- radio health

def parse_mwctl_stat(text: str) -> dict[str, Any]:
    """MediaTek ``mwctl dev <if> stat``."""
    out: dict[str, Any] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        k, v = (x.strip() for x in line.split("=", 1))
        k = re.sub(r"\s+", " ", k)
        if k == "CurrentTemperature":
            out["temperature"] = float(v) if v.replace(".", "").isdigit() else None
        elif k == "Tx success":
            out["tx_success"] = int(v)
        elif k == "Tx fail count":
            m = re.match(r"(\d+), PER=([\d.]+)%", v)
            if m:
                out["tx_fail"], out["tx_fail_pct"] = int(m.group(1)), float(m.group(2))
        elif k == "Rx success":
            out["rx_success"] = int(v)
        elif k == "Rx with CRC":
            m = re.match(r"(\d+), PER=([\d.]+)%", v)
            if m:
                out["rx_crc"], out["rx_crc_pct"] = int(m.group(1)), float(m.group(2))
        elif k == "Last TX Rate":
            out["last_tx_rate"] = v
        elif k == "Last RX Rate":
            out["last_rx_rate"] = v
        elif k == "proxy arp enable":
            out["proxy_arp"] = v == "1"
        elif k == "WNM BSS Transition Management enable":
            out["bss_transition"] = v == "1"
    return out


def parse_mac_table(text: str, iface: str, bands: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Older MediaTek ``iwpriv <radio> get_mac_table`` (units without mwctl / hostapd_cli, e.g. RT-AX57 Go).

    The column set differs between driver versions, so the header row decides what each column is: MAC, AID,
    RSSI0..RSSIn (the strongest chain is used), Idle (seconds), Rate/TxRate (Mbit/s). UNVERIFIED on a real unit:
    the collector also keeps the raw output (``raw_unparsed`` in the daily JSON Lines) so the format can be checked.
    """
    head: list[str] | None = None
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        toks = line.split()
        if not toks:
            continue
        if toks[0].upper() == "MAC" and len(toks) > 2:
            head = [t.upper() for t in toks]
            continue
        if head is None or not re.fullmatch(MAC_RE, toks[0]):
            continue
        row = dict(zip(head, toks))
        rssis = []
        for k, v in row.items():
            if k.startswith("RSSI") and re.fullmatch(r"-\d+", v) and int(v) < 0:
                rssis.append(int(v))
        st: dict[str, Any] = {"mac": norm_mac(toks[0]), "iface": iface, "band": band_of_iface(iface, bands),
                              "rssi": max(rssis) if rssis else None, "source": "iwpriv"}
        for key in ("TXRATE", "RATE", "LASTTXRATE"):
            if re.fullmatch(r"\d+(\.\d+)?", row.get(key, "")):
                st["tx_rate"] = float(row[key])
                break
        if re.fullmatch(r"\d+(\.\d+)?", row.get("RXRATE", "")):
            st["rx_rate"] = float(row["RXRATE"])
        if re.fullmatch(r"\d+", row.get("IDLE", "")):
            st["inactive_msec"] = int(row["IDLE"]) * 1000
        if row.get("BW"):
            m = re.match(r"(\d+)", row["BW"])
            if m:
                st["width"] = int(m.group(1))
        out.append(st)
    return out


def parse_iwconfig(text: str, bands: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """``iwconfig``: per interface signal / noise / bit rate, and the band from ``Frequency`` when shown."""
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in text.splitlines():
        if line and not line[0].isspace():
            name = line.split()[0]
            cur = {"iface": name, "band": band_of_iface(name, bands)}
            out.append(cur)
            m = re.search(r'ESSID:"([^"]*)"', line)
            if m:
                cur["ssid"] = m.group(1)
        if cur is None:
            continue
        m = re.search(r"Signal level=(-?\d+) dBm\s+Noise level=(-?\d+) dBm", line)
        if m:
            cur["signal"], cur["noise"] = int(m.group(1)), int(m.group(2))
        m = re.search(r"Bit Rate[:=]([\d.]+) (\w)b/s", line)
        if m:
            cur["bitrate_mbps"] = float(m.group(1)) * (1000 if m.group(2) == "G" else 1)
        m = re.search(r"Frequency[:=]([\d.]+) GHz", line)
        if m:
            cur["freq"] = round(float(m.group(1)) * 1000)
            cur["band"] = band_of_freq(cur["freq"]) or cur["band"]
        m = re.search(r"Channel[:=](\d+)", line)
        if m:
            cur["channel"] = int(m.group(1))
    return [i for i in out if len(i) > 2]


def parse_proc_net_dev(text: str) -> dict[str, dict[str, int]]:
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*([\w.@-]+):\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+\d+\s+\d+\s+\d+\s+\d+\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)", line)
        if m:
            out[m.group(1)] = {"rx_bytes": int(m.group(2)), "rx_packets": int(m.group(3)), "rx_errs": int(m.group(4)),
                               "rx_drop": int(m.group(5)), "tx_bytes": int(m.group(6)), "tx_packets": int(m.group(7)),
                               "tx_errs": int(m.group(8)), "tx_drop": int(m.group(9))}
    return out


# ---------------------------------------------------------------- log events

_MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}

_EVENT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("connect", re.compile(rf"hapdevent: hapdevent_proc_event\(\d+\): (?P<iface>[\w.]+): Assoc (?P<mac>{MAC_RE})")),
    ("disconnect", re.compile(rf"hapdevent: hapdevent_proc_event\(\d+\): (?P<iface>[\w.=]+): Disassoc (?P<mac>{MAC_RE})")),
    ("kick", re.compile(rf"roamast: (?P<iface>[\w.]+): disconnect weak signal strength station \[(?P<mac>{MAC_RE})\]")),
    ("roam_candidate", re.compile(
        rf"roamast: determine candidate node \[(?P<target>{MAC_RE})\]\(rssi: (?P<target_rssi>-?\d+)dbm\) for client "
        rf"\[(?P<mac>{MAC_RE})\]\(rssi: (?P<rssi>-?\d+)dbm from client\)")),
    ("roam", re.compile(rf"roamast: Roam a client \[(?P<mac>{MAC_RE})\], status \[(?P<status>\d+)\]")),
    ("moved_away", re.compile(
        rf"roamast: \[EXAP\]Deauth old sta in (?P<iface>[\w.]+): (?P<mac>{MAC_RE}), because sta is already connected to "
        rf"(?P<new_unit>{MAC_RE})")),
    # Qualcomm driver lines (BD4)
    ("leave", re.compile(rf"vap-\d+\((?P<iface>\w+)\): \[(?P<mac>{MAC_RE})\]_ieee80211_node_leave: station with aid \d+ , "
                         rf"rssi=(?P<rssi>-?\d+)")),
    ("assoc_failed", re.compile(r"vap-\d+\((?P<iface>\w+)\):wlan_mlme_assoc_resp assoc failed with status (?P<status>\d+)")),
    # Unit-level events (no device): radar on a DFS channel, the forced channel change, channel re-planning, restarts.
    ("radar", re.compile(r"Radar found on channel=(?P<channel>\d+)")),
    ("channel_change", re.compile(r"ieee80211_dfs_action: Changing to DFS chan (?P<to_channel>\d+)")),
    ("channel_replan", re.compile(r"trigger acs word\((?P<iface>\w+)\) channel\((?P<channel>\d+)\) bw\((?P<bw>\d+)\)"
                                  r"(?: unavbl_ch\((?P<unavailable>[\d,]+)\))?")),
    ("unit_reboot", re.compile(r"current \[reboot\] parent \[[\w.-]+\],\[(?P<by>[\w.-]+)\]")),
    # Serious router messages (curated: things that hurt the network, not routine noise).
    ("router_warning", re.compile(r"(?P<what>no address range available|DHCPNAK|nf_conntrack: table full|possible SYN flooding|"
                                  r"Out of memory|oom-killer|segfault|Kernel panic|Unable to handle kernel|hung_task|BUG: )")),
]


def _event_time(line: str, now: datetime) -> float | None:
    m = re.match(r"([A-Z][a-z]{2}) +(\d+) (\d{2}):(\d{2}):(\d{2})", line)
    if not m or m.group(1) not in _MONTHS:
        return None
    month = _MONTHS[m.group(1)]
    year = now.year - (1 if month > now.month else 0)  # Syslog has no year; December lines read in January.
    dt = datetime(year, month, int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)))
    return time.mktime(dt.timetuple())


def parse_log_events(text: str, unit: str, now: datetime | None = None,
                     bands: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Wi-Fi events from syslog lines (MediaTek and Qualcomm units share hapdevent/roamast)."""
    now = now or datetime.now()
    out = []
    for line in text.splitlines():
        for kind, pat in _EVENT_PATTERNS:
            m = pat.search(line)
            if not m:
                continue
            ts = _event_time(line, now)
            if ts is None:
                break
            g = {k: v for k, v in m.groupdict().items() if v is not None}
            detail = {}
            for k in ("target", "new_unit"):
                if k in g:
                    detail[k] = norm_mac(g.pop(k))
            if "crash_log" in line:        # the boot-time copy of an earlier line, with no real clock time
                break
            for k in ("target_rssi", "rssi", "status", "channel", "to_channel", "bw"):
                if k in g:
                    detail[k] = int(g.pop(k))
            for k in ("unavailable", "by", "what"):
                if k in g:
                    detail[k] = g.pop(k)
            iface = g.pop("iface", None)
            if iface and iface.startswith("initiator="):
                detail["initiator"] = iface.split("=", 1)[1]
                iface = None
            out.append({
                "ts": ts, "unit": unit, "kind": kind,
                "mac": norm_mac(g["mac"]) if "mac" in g else None,
                "iface": iface, "band": band_of_iface(iface, bands) if iface else None,
                "detail": detail,
                "raw_hash": hashlib.sha1(line.strip().encode()).hexdigest(),
            })
            break
    return out
