"""Analysis: turns raw collections into issues with a cause and a fix, plus health scores (DIA-01..05).

Pure functions over plain dicts so every rule can be tested without a database.
Each issue says what was seen (evidence), why it probably happens (cause) and what
to try (fixes), and links to the matching Help section.
"""
from __future__ import annotations

import math
import statistics
import time
from collections import Counter, defaultdict
from typing import Any, Iterable

from .config import AnalysisConfig
from .journeys import _bursts

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}

# Settings keys on ASUS units: wl0 = 2.4 GHz, wl1 = 5 GHz, wl2 = second 5 GHz or 6 GHz, wl3 = 6 GHz.
_WL_BAND = {"wl0": "2.4 GHz", "wl1": "5 GHz", "wl2": "5/6 GHz", "wl3": "6 GHz"}
_IFACE_WL = {"2.4": "wl0", "5": "wl1", "6": "wl2"}

USB_ADAPTER_HINT = ("If this is a Windows PC with a USB Wi-Fi adapter: plug it into a USB extension cable away from "
                    "the PC case and USB 3 ports, install the maker's latest driver, and in Device Manager → adapter → "
                    "Advanced set \"Roaming aggressiveness\" to Lowest or Medium-low and turn off power saving.")


# 802.11 association status codes seen on mesh units: (meaning, cause, fixes).
_JOIN_STATUS: dict[int | None, tuple[str, str, list[str]]] = {
    53: ("invalid PMKID",
         "When a WPA3 device moves between units it offers a saved key from its last connection (PMKID caching) to save "
         "time. This unit doesn't recognise the key and refuses; a well-behaved device then does a full login, but this one "
         "keeps retrying with the old key and gives up, bouncing back to the unit it came from. Common with mixed-chip "
         "meshes (MediaTek router, Qualcomm nodes) and some smart speakers and TVs.",
         ["Bind the device to one unit (AiMesh → the client → Bind) so it stops trying to roam.",
          "Move it to a WPA2 network (e.g. an IoT network set to WPA2-Personal), which doesn't use this key caching.",
          "Update the firmware on all units so they match, and the device's own software."]),
    30: ("rejected temporarily, try again later",
         "With Protected Management Frames (PMF, part of WPA3) the unit still thinks the device is connected and checks "
         "with the old connection before allowing a new one. This happens when a device vanishes without saying goodbye "
         "(sleep, weak signal, driver reset) and comes straight back.",
         ["Update the device's Wi-Fi driver (Windows: from the adapter maker, not Windows Update).",
          "Turn off Wi-Fi power saving on the device.",
          "If it is a PC with a USB adapter, see the weak-signal tips: it is probably dropping out before rejoining."]),
    17: ("unit full", "The unit has as many devices as it allows on that radio.",
         ["Spread devices across units, or move some to another band."]),
    None: ("refused", "The unit refused the device's request to join.",
           ["Forget the network on the device and join again; update its Wi-Fi driver or firmware."]),
}


def _label(score: float | None) -> str | None:
    if score is None:
        return None
    return "good" if score >= 80 else "fair" if score >= 60 else "poor"


def device_score(kicks: int, roam_attempts: int, disconnects: int, typical_rssi: float | None,
                 slow: bool = False) -> int:
    """0-100, 100 = no problems. Shared by live analysis and the daily summaries."""
    s = 100.0
    s -= min(50, kicks * 10)
    s -= min(20, roam_attempts * 2)
    s -= min(25, disconnects * 4)
    if typical_rssi is not None and typical_rssi < -65:
        s -= min(30, (-65 - typical_rssi) * 2)
    if slow:
        s -= 10
    return max(0, round(s))


def _issue(rule: str, severity: str, scope: str, subject: str | None, title: str, evidence: str, cause: str,
           fixes: list[str], ts_from: float | None = None, ts_to: float | None = None, **extra: Any) -> dict[str, Any]:
    return {"rule": rule, "severity": severity, "scope": scope, "subject": subject, "title": title,
            "evidence": evidence, "cause": cause, "fixes": fixes, "from": ts_from, "to": ts_to,
            "help": f"issue-{rule}", **extra}



def _dur(s: float) -> str:
    return f"{max(1, round(s / 60))} min" if s < 5400 else f"{s / 3600:.0f} h"


def _by_unit(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r.get("unit"):
            out[r["unit"]].append(r)
    return out


def _busy_hours(counts: list[int]) -> str | None:
    """'mostly 17–19h' when most rough patches fall in a few neighbouring hours."""
    total = sum(counts)
    if total < 3 or len(counts) != 24:
        return None
    best = max(range(24), key=lambda h: counts[h] + counts[(h + 1) % 24])
    lo, hi = best, (best + 1) % 24
    share = counts[lo] + counts[hi]
    while share < 0.6 * total and (hi - lo) % 24 < 5:
        if counts[(lo - 1) % 24] >= counts[(hi + 1) % 24]:
            lo = (lo - 1) % 24
            share += counts[lo]
        else:
            hi = (hi + 1) % 24
            share += counts[hi]
    if share < 0.6 * total:
        return None
    return f"mostly {lo}–{(hi + 1) % 24}h"


def _pattern(starts: list[float]) -> dict[str, int] | None:
    """Bursts that start at the same minute past the hour (within 2 minutes), at least 4 times: a timer."""
    if len(starts) < 4:
        return None
    mins = [time.localtime(t).tm_min for t in starts]
    best = max(range(60), key=lambda m: sum(1 for x in mins if min(abs(x - m), 60 - abs(x - m)) <= 2))
    near = [t for t, x in zip(starts, mins) if min(abs(x - best), 60 - abs(x - best)) <= 2]
    if len(near) < 4 or len(near) < 0.8 * len(starts):
        return None
    gaps = sorted(b - a for a, b in zip(near, near[1:]))
    every = max(1, round(statistics.median(gaps) / 3600)) if gaps else 1
    minute = round(statistics.median(time.localtime(t).tm_min for t in near))
    return {"minute": minute, "every_h": every}


def _drop_issue(mac: str, name: str, kind: str, normal: dict[str, Any] | None, drops: list[dict[str, Any]],
                bursts: list[tuple[float, float, int]], f: dict[str, Any], cfg: AnalysisConfig,
                period_days: float) -> dict[str, Any] | None:
    """One issue per device for its disconnects in the period, judged against its own normal (D-40)."""
    total = len(drops)
    first, last = bursts[0][0], bursts[-1][1]
    usual = f"normally about {normal['disc_median']:.0f} a day (9 days in 10 under {normal['disc_p90']:.0f})" if normal else ""
    if kind == "mobile":
        # Phones roam and sleep: only "far more than usual" is worth a look, and only once we know usual.
        if not normal:
            return None
        if not (total >= 3 * normal["disc_median"] * period_days and total > normal["disc_p90"] * period_days
                and total >= 2 * cfg.flapping_count):
            return None
        return _issue(
            "dropping_more", "medium", "device", mac, f"{name} is dropping far more than usual",
            f"{total} disconnects between {_hm(first)} and {_hm(last)}; {usual}.",
            "Phones and laptops disconnect all the time as they move and sleep, so MeshLens compares this one with its "
            "own last few weeks. This is well above that: something changed (an update, a new place it is used, a "
            "unit or setting that changed).",
            ["Open the device and use \"What happened at…\" on one of the bursts to see where it was and what it did.",
             "Check for a recent phone or laptop update, or a new battery-saving setting.",
             "If it is always in one room now, check that room's nearest unit."],
            first, last, count=total, bursts=len(bursts), vs_normal=round(total / max(1.0, normal["disc_median"] * period_days), 1))
    good_signal = f["typical_rssi"] is not None and f["typical_rssi"] >= -67
    pat = _pattern([b[0] for b in bursts])
    at_normal = bool(normal) and total <= max(normal["disc_p90"] * period_days, cfg.flapping_count)
    evidence = (f"Disconnected {total} times in {len(bursts)} burst{'s' if len(bursts) != 1 else ''} between "
                f"{_hm(first)} and {_hm(last)}"
                + (f"; its typical signal is {f['typical_rssi']:.0f} dBm" if f["typical_rssi"] is not None else "") + ".")
    if pat:
        evidence += (f" It drops every {pat['every_h']} h at :{pat['minute']:02d}: looks like a timer or scheduled "
                     "check on the device, not the Wi-Fi.")
    if at_normal:
        evidence += f" This has been its normal for {normal['days']} days ({usual})."
    elif normal:
        evidence += f" That is more than usual: {usual}."
    cause = ("Its signal is good, so the device itself is leaving: usually Wi-Fi power saving, a driver "
             "problem, or the device sleeping and waking." if good_signal else
             "It is disconnecting at a weak or unknown signal: coverage, interference or power saving.")
    fixes = (["Turn off Wi-Fi power saving on the device (Windows: Power options and the adapter's Advanced "
              "settings; phones: battery optimisation for the apps that matter).",
              "Update the Wi-Fi driver or firmware.", "Forget the network on the device and join again."]
             + ([USB_ADAPTER_HINT] if not good_signal else []))
    if pat:
        fixes.insert(0, "Look for a schedule on the device at that minute: an update check, energy saving, a sleep timer.")
    return _issue("flapping", "low" if at_normal else "medium", "device", mac, f"{name} keeps disconnecting",
                  evidence, cause, fixes, first, last, count=total, bursts=len(bursts), pattern=pat,
                  at_normal=at_normal)


def _moved_unit(mac: str, name: str, rows: list[dict[str, Any]], normal: dict[str, Any] | None, kind: str | None,
                uname: Any) -> dict[str, Any] | None:
    """A fixed device on a unit it rarely uses (< 10 % of its readings) for over an hour."""
    if kind != "fixed" or not normal or not normal.get("units") or not rows:
        return None
    now_unit = rows[-1].get("unit")
    if not now_unit or normal["units"].get(now_unit, 0) >= 0.10:
        return None
    since = rows[-1]["ts"]
    for r in reversed(rows):
        if r.get("unit") != now_unit:
            break
        since = r["ts"]
    if rows[-1]["ts"] - since < 3600:
        return None
    usual = max(normal["units"], key=normal["units"].get)
    return _issue(
        "moved_unit", "low", "device", mac, f"{name} has moved to {uname(now_unit)}",
        f"On {uname(now_unit)} since {_hm(since)}; normally on {uname(usual)} "
        f"({normal['units'][usual]:.0%} of its readings over {normal['days']} days).",
        "A device that doesn't move switching units usually means its usual unit was down, restarted, or a "
        "setting changed, and it hasn't moved back.",
        ["Check the usual unit is up; restart the device's Wi-Fi to let it pick again.",
         "For a TV or console, binding it to its unit (AiMesh → the client → Bind) or a cable keeps it put."],
        since, rows[-1]["ts"])


def _thresholds(settings: dict[str, dict[str, str]], units: list[dict[str, Any]]) -> dict[str, int]:
    """Roaming-assistant thresholds per band from the main router's settings."""
    main = next((u["mac"] for u in units if u.get("role") == "router"), None)
    s = settings.get(main or "", {}) if main else (next(iter(settings.values()), {}) if settings else {})
    out = {}
    for wl in _WL_BAND:
        v = s.get(f"{wl}_user_rssi")
        try:
            if v not in (None, "", "0"):
                out[wl] = int(v)
        except ValueError:
            pass
    return out


RADIO_WINDOW_H = 6


def _radio_trend(now_pct: float | None, total_pct: float | None) -> str:
    if now_pct is None or total_pct is None:
        return ""
    if now_pct >= total_pct + 3 and now_pct >= 1.3 * total_pct:
        return ", worse than before"
    if now_pct <= total_pct - 3 and now_pct <= 0.7 * total_pct:
        return ", better than before"
    return ""
RADIO_MIN_FRAMES = 2000   # fewer frames than this in the window: too few to judge, keep the since-restart figures


def radio_recent(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Error rates per radio from how its counters grew between samples (D-48).

    The radio's own percentages count since it last restarted, so they say little about now. Growth between
    consecutive samples is summed; a counter that went down (restart or wrap) skips that step.
    Returns ``unit|iface`` -> tx_fail_pct, rx_crc_pct, tx_frames, rx_frames, hours."""
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by[f"{r['unit']}|{r['iface']}"].append(r)
    out: dict[str, dict[str, Any]] = {}
    for key, rs in by.items():
        rs.sort(key=lambda r: r["ts"])
        sums = dict.fromkeys(("tx_success", "tx_fail", "rx_success", "rx_crc"), 0)
        for a, b in zip(rs, rs[1:]):
            d = {k: (b.get(k) or 0) - (a.get(k) or 0) for k in sums}
            if any(v < 0 for v in d.values()):
                continue
            for k, v in d.items():
                sums[k] += v
        tx, rx = sums["tx_success"] + sums["tx_fail"], sums["rx_success"] + sums["rx_crc"]
        out[key] = {"tx_frames": tx, "rx_frames": rx,
                    "tx_fail_pct": round(100 * sums["tx_fail"] / tx, 1) if tx else None,
                    "rx_crc_pct": round(100 * sums["rx_crc"] / rx, 1) if rx else None,
                    "hours": round((rs[-1]["ts"] - rs[0]["ts"]) / 3600, 1) if len(rs) > 1 else 0}
    return out


def analyse(events: Iterable[dict[str, Any]], samples: Iterable[dict[str, Any]], radios: list[dict[str, Any]],
            units: list[dict[str, Any]], devices: list[dict[str, Any]], settings: dict[str, dict[str, str]],
            cfg: AnalysisConfig | None = None, now: float | None = None, net: dict[str, Any] | None = None,
            hidden: Iterable[tuple[str, str]] | None = None, normals: dict[str, dict[str, Any]] | None = None,
            pairs: dict[str, str] | None = None, hours: float = 24.0) -> dict[str, Any]:
    """Run every rule. Returns issues (most severe first) and device / unit / network health.

    ``hidden``: (rule, subject) pairs the user chose to hide. Those issues are still returned, marked
    ``hidden: True``, but don't count towards the issue totals, the summary or the health scores.
    """
    from .normals import canonicalise, device_kind
    cfg = cfg or AnalysisConfig()
    now = now or time.time()
    normals = normals or {}
    pairs = pairs or {}
    period_days = max(hours, 1.0) / 24
    events = sorted(canonicalise(events, pairs), key=lambda e: e["ts"])
    samples = canonicalise(samples, pairs)
    devs = {d["mac"]: d for d in devices}
    kind_of = {m: device_kind(d) for m, d in devs.items()}

    def ready(mac: str) -> dict[str, Any] | None:
        n = normals.get(mac)
        return n if n and n.get("ready") else None
    unit_name = {}
    for u in units:
        for m in [u["mac"], *(u.get("macs") or [])]:
            unit_name[m] = u.get("alias") or u.get("model") or u["mac"]

    def uname(mac: str | None) -> str:
        return unit_name.get(mac or "", mac or "?")

    from .names import display_name, distinct_names
    uniq_names = distinct_names(devices, pairs, now)

    def dname(mac: str) -> str:
        return uniq_names.get(mac) or display_name(devs.get(mac), mac)

    def bname(mac: str) -> str:
        """Plain name, for counts such as "2 × Speaker"."""
        return display_name(devs.get(mac), mac)

    thresholds = _thresholds(settings, units)
    issues: list[dict[str, Any]] = []

    # ------------------------------------------------ per-device facts
    per_kind: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    rssi_ev: dict[str, list[tuple[float, int]]] = defaultdict(list)
    for e in events:
        if e.get("mac"):
            per_kind[e["mac"]][e["kind"]].append(e)
            r = (e.get("detail") or {}).get("rssi")
            if r is not None:
                rssi_ev[e["mac"]].append((e["ts"], r))

    smp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unit_seen: dict[str, list[tuple[float, str]]] = defaultdict(list)   # unit -> (ts, client mac), for client counts
    for s in samples:
        smp[s["mac"]].append(s)
        if s.get("unit"):
            unit_seen[s["unit"]].append((s["ts"], s["mac"]))

    facts: dict[str, dict[str, Any]] = {}
    for mac in set(per_kind) | set(smp):
        rows = smp.get(mac, [])
        rssis = [r["rssi"] for r in rows if r.get("rssi") is not None]
        rates = [r["tx_rate"] for r in rows if r.get("tx_rate")]
        last = rows[-1] if rows else {}
        band = last.get("band")
        typical = statistics.median(rssis) if len(rssis) >= 3 else None
        rate = statistics.median(rates) if len(rates) >= 5 else None
        slow_limit = cfg.slow_rate_mbps_24 if band == "2.4" else cfg.slow_rate_mbps_5
        slow = rate is not None and rate < slow_limit
        k = per_kind.get(mac, {})
        facts[mac] = {"typical_rssi": typical, "typical_rate": rate, "band": band, "unit": last.get("unit"),
                      "samples": len(rows), "slow": slow, "kicks": len(k.get("kick", [])),
                      "roam_attempts": len(k.get("roam_candidate", [])), "disconnects": len(k.get("disconnect", []))}

    # ------------------------------------------------ device rules
    for mac, kinds in per_kind.items():
        f = facts[mac]
        name = dname(mac)

        kicks = kinds.get("kick", [])
        for start, end, n in _bursts([e["ts"] for e in kicks], cfg.kick_loop_count, cfg.kick_loop_minutes * 60):
            near = [r for t, r in rssi_ev[mac] if start - 600 <= t <= end]
            near += [s["rssi"] for s in smp.get(mac, []) if start - 600 <= s["ts"] <= end and s.get("rssi") is not None]
            band = next((e.get("band") for e in kicks if start <= e["ts"] <= end and e.get("band")), None)
            limit = thresholds.get(_IFACE_WL.get(band or "", ""), None)
            fixes = ["Move the device closer to a mesh unit, or a unit closer to where the device is used.",
                     "If it supports 5 GHz, make sure it uses it; if it never moves, use a network cable."]
            if limit is not None and limit > -78:
                fixes.append(f"Lower the router's Roaming assistant threshold for {band} GHz from {limit} dBm to about "
                             f"-75 dBm (Wireless → Professional) so it kicks less eagerly.")
            fixes.append(USB_ADAPTER_HINT)
            issues.append(_issue(
                "kick_loop", "high", "device", mac, f"{name} keeps getting kicked off Wi-Fi",
                f"Kicked {n} times between {_hm(start)} and {_hm(end)}"
                + (f"; signal was down to {min(near)} dBm" if near else "") + ".",
                "The mesh's roaming assistant disconnects a device whose signal drops below "
                + (f"its threshold ({limit} dBm on {band} GHz)" if limit is not None else "its threshold")
                + ", hoping it reconnects to a closer unit. If it rejoins the same unit with the same weak signal, "
                  "it loops: each kick is a few seconds offline, which feels like lag or dropouts.",
                fixes, start, end, count=n))

        cands = kinds.get("roam_candidate", [])
        for start, end, n in _bursts([e["ts"] for e in cands], cfg.roam_storm_count, cfg.roam_storm_seconds):
            issues.append(_issue(
                "roam_storm", "high", "device", mac, f"{name} is bounced between mesh units",
                f"{n} roam attempts within {int(end - start) or 1} s around {_hm(start)}.",
                "The device sits where two units are about equally strong (or both weak), so the mesh keeps "
                "trying to move it. Every attempt can briefly stall traffic.",
                ["Move the device a little towards one unit, or move a unit so one is clearly stronger.",
                 "Lower the Roaming assistant threshold so it only steps in when the signal is really poor."],
                start, end, count=n))

        # Sticky: the router found a clearly better unit but the device did not move.
        sticky = []
        moved = [e["ts"] for e in kinds.get("moved_away", [])] + [e["ts"] for e in kinds.get("connect", [])]
        for e in cands:
            d = e.get("detail") or {}
            if d.get("target_rssi") is None or d.get("rssi") is None:
                continue
            if d["target_rssi"] - d["rssi"] >= cfg.sticky_margin_db and not any(e["ts"] <= t <= e["ts"] + 120 for t in moved):
                sticky.append(e)
        if len(sticky) >= 2:
            d = sticky[-1]["detail"]
            issues.append(_issue(
                "sticky_client", "medium", "device", mac, f"{name} sticks to a weaker unit",
                f"{len(sticky)} times the mesh saw a unit {d['target_rssi'] - d['rssi']} dB stronger "
                f"({uname(d.get('target'))}, {d['target_rssi']} dBm vs {d['rssi']} dBm) but the device stayed.",
                "The device decides when to roam. Some (often older laptops, USB adapters and IoT devices) ignore "
                "the mesh's suggestions and hold on to the first unit they joined.",
                ["Turn Wi-Fi off and on when you move, to make it join the nearest unit.",
                 "Update the Wi-Fi driver; on Windows raise \"Roaming aggressiveness\" one step.",
                 "For devices that never move, a cable or a unit closer to them is the real fix."],
                sticky[0]["ts"], sticky[-1]["ts"], count=len(sticky)))

        drops = kinds.get("disconnect", [])
        bursts = _bursts([e["ts"] for e in drops], cfg.flapping_count, cfg.flapping_minutes * 60)
        if bursts:
            issue = _drop_issue(mac, name, kind_of.get(mac, "unknown"), ready(mac), drops, bursts, f, cfg, period_days)
            if issue:
                issues.append(issue)

    for mac, f in facts.items():
        name = dname(mac)
        if kind_of.get(mac) == "mobile":
            continue   # a phone's signal and link rate follow where it is carried and whether it is asleep
        moved = _moved_unit(mac, name, smp.get(mac, []), ready(mac), kind_of.get(mac), uname)
        if moved:
            issues.append(moved)
        if f["typical_rssi"] is not None and f["typical_rssi"] < cfg.weak_rssi_dbm and f["samples"] >= 5:
            issues.append(_issue(
                "weak_signal", "medium", "device", mac, f"{name} has a weak signal",
                f"Typical signal {f['typical_rssi']:.0f} dBm on {f['band'] or '?'} GHz via {uname(f['unit'])} "
                f"({f['samples']} readings).",
                "Below about -70 dBm the link drops to slow rates and retries a lot; the device is at the edge "
                "of coverage, behind walls, floors or furniture, or its antenna is weak.",
                ["Move the device or the nearest unit so there are fewer walls between them.",
                 "Use 5 GHz where possible at short range; 2.4 GHz only reaches further.",
                 "For a fixed device (TV, console, desktop) use a cable or a powerline adapter."]))
        if f["slow"] and f["samples"] >= 5:
            issues.append(_issue(
                "slow_link", "low", "device", mac, f"{name} has a slow Wi-Fi link",
                f"Typical link rate {f['typical_rate']:.0f} Mbit/s on {f['band'] or '?'} GHz.",
                "The link rate is the speed the radio negotiated. It is low with a weak signal, an old Wi-Fi "
                "standard, or simply because the device was idle (phones drop their rate when asleep).",
                ["Check it while the device is in use; if still low, improve the signal (see Weak signal).",
                 "Older 2.4 GHz-only devices cannot go faster; that is normal for them."]))

    # ------------------------------------------------ unit / radio rules
    for r in radios:
        band = r.get("band")
        uname_r = uname(r.get("unit"))
        tx, rx = r.get("tx_fail_pct"), r.get("rx_crc_pct")
        rec = ((net or {}).get("radio_recent") or {}).get(f"{r.get('unit')}|{r.get('iface')}")
        recent = bool(rec and rec["tx_frames"] >= RADIO_MIN_FRAMES and rec["tx_fail_pct"] is not None)
        total_tx, total_rx = tx, rx
        if recent:   # judge the last few hours, not everything since the unit restarted (D-48)
            tx, rx = rec["tx_fail_pct"], rec["rx_crc_pct"]
        worst = max(x for x in (tx, rx, 0) if x is not None)
        bad = (tx or 0) >= cfg.radio_tx_fail_bad or (rx or 0) >= cfg.radio_rx_err_bad
        warn = (tx or 0) >= cfg.radio_tx_fail_warn or (rx or 0) >= cfg.radio_rx_err_warn
        if bad or warn:
            if band == "2.4":
                fixes = ["Set 2.4 GHz to 20 MHz channel width and a fixed channel of 1, 6 or 11 (whichever neighbours "
                         "use least; the probes' Wi-Fi survey shows this).",
                         "Move devices that can use 5 GHz off 2.4 GHz.",
                         "Keep units away from microwaves, baby monitors, cordless phones, USB 3 hubs and TVs."]
            else:
                fixes = ["Use a fixed channel instead of Auto if neighbours keep moving onto yours.",
                         "Try a narrower channel width (80 instead of 160 MHz) if the unit is far from its devices."]
            issues.append(_issue(
                "radio_errors", "high" if bad else "medium", "unit", r.get("unit"),
                f"{uname_r} {band or '?'} GHz radio has many failed transmissions",
                (f"In the last {rec['hours']:.0f} hours: transmit failures {tx}%, receive errors "
                 f"{rx if rx is not None else '?'}%" + _radio_trend(tx, total_tx)
                 + f" (since the unit last restarted: {total_tx if total_tx is not None else '?'}%, "
                 f"{total_rx if total_rx is not None else '?'}%)." if recent else
                 f"Transmit failures {tx if tx is not None else '?'}%, receive errors {rx if rx is not None else '?'}% "
                 "(counted since the unit last restarted)."),
                "Frames that fail or arrive corrupted must be resent. Usually interference from neighbouring "
                "networks or other equipment, or devices at the edge of coverage pulling the radio down.",
                fixes, worst=worst, band=band))
        temp = r.get("temperature")
        if temp is not None and temp >= cfg.radio_temp_warn:
            issues.append(_issue(
                "radio_hot", "medium", "unit", r.get("unit"), f"{uname_r} is running hot",
                f"Radio temperature {temp:.0f} °C.",
                "Hot radios lower their power or become unstable.",
                ["Give the unit space and airflow; keep it out of cupboards and direct sun."]))

    for u in units:
        if u.get("reachable"):
            continue
        err = u.get("last_error") or "no answer"
        unmanaged = "cfg_device_list" in err
        ssh_closed = "SSH isn't open" in err
        via = next((x.get("alias") or x["mac"] for x in units if x["mac"] == u.get("via_unit")), None)
        name = u.get("alias") or u.get("model") or u["mac"]
        # A unit MeshLens has had nothing from for a long time is a blind spot, whatever the reason.
        silent = now - u["last_seen"] if u.get("last_seen") else None
        long_silent = silent is not None and silent >= cfg.unit_silent_hours * 3600
        sev = "high" if long_silent else "medium"
        quiet = f" (no data for {_ago(silent)})" if long_silent else ""
        since = f" MeshLens last read it {_hm(u['last_seen'])}." if long_silent else ""
        if ssh_closed:
            issues.append(_issue(
                "unit_ssh_closed", sev, "unit", u["mac"], f"MeshLens can't read {name} directly{quiet}",
                f"{name} is online in the mesh but SSH is closed on it" + (f"; it connects through {via}" if via else "") + "." + since,
                "SSH is a setting the main router sends to every node. This node never applied it (the router's own record "
                "also leaves it out of the list of synced nodes), so MeshLens can only see it through the router: its "
                "devices and its link, but not its radios, logs, CPU or memory.",
                ["Re-send the setting: on the main router's web UI, Administration → System → Enable SSH, click Apply "
                 "(keep LAN only and the same port).",
                 "Then restart the node so it re-syncs; MeshLens tries it on every poll and starts reading it by itself.",
                 "If it still won't sync, check its firmware in the ASUS app, or remove and re-add it."]))
            continue
        issues.append(_issue(
            "unit_unreachable", sev, "unit", u["mac"],
            (f"MeshLens cannot read {name}" if not unmanaged else f"{name} isn't fully synced with the mesh") + quiet,
            err + (f"; it connects through {via}" if via else "") + ("." + since if since else ""),
            ("The unit is part of the mesh (it serves devices and the router keeps its settings file), but the router "
             "doesn't list it as a synced node. Settings pushed from the router, including SSH, then don't reach it, "
             "which is why MeshLens can't read it. Common causes: a firmware version different from the other units, "
             "or a settings sync that got stuck." if unmanaged else
             "The unit did not answer over SSH: it may be off, its backhaul down, or SSH not enabled on it."),
            (["In the ASUS app, open the unit and check its firmware matches the others; update it if not.",
              "Restart the unit (power off and on); it re-syncs with the router when it rejoins.",
              "If it still isn't listed, remove it from the mesh in the ASUS app and add it again."] if unmanaged else
             ["Check the unit is powered and shows as connected in the ASUS app.",
              "SSH is set on the main router and applies to nodes after they sync; reboot the node if needed."])))

    # Many devices dropping off one unit at once points at the unit, not the devices.
    by_unit: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in events:
        if e["kind"] in ("disconnect", "kick", "leave") and e.get("unit") and e.get("mac"):
            by_unit[e["unit"]].append(e)
    # Restarts: logged reboot lines, plus boot times worked out from each unit's uptime samples.
    boots: dict[str, set[float]] = defaultdict(set)
    for e in events:
        if e["kind"] == "unit_reboot" and e.get("unit"):
            boots[e["unit"]].add(e["ts"])
    for s in (net or {}).get("unit_samples") or []:
        if s.get("uptime_s") is not None and s.get("unit"):
            boots[s["unit"]].add(round((s["ts"] - s["uptime_s"]) / 300) * 300)
    for unit, evs in by_unit.items():
        seen = sorted(unit_seen.get(unit, []))
        i, last_end = 0, 0.0
        for j in range(len(evs)):
            while evs[j]["ts"] - evs[i]["ts"] > 60:
                i += 1
            macs = {e["mac"] for e in evs[i:j + 1]}
            start = evs[i]["ts"]
            # A few phones going to sleep together on a busy unit is ordinary: scale with the unit's clients.
            clients = len({m for t, m in seen if start - 900 <= t <= start} | macs)
            need = max(cfg.mass_drop_devices, math.ceil(0.3 * clients))
            if len(macs) >= need and start > last_end:
                # Take in the rest of the burst for the count.
                k = j
                while k + 1 < len(evs) and evs[k + 1]["ts"] - start <= 60:
                    k += 1
                macs = {e["mac"] for e in evs[i:k + 1]}
                last_end = evs[k]["ts"] + 60
                boot = next((b for b in sorted(boots.get(unit, ())) if start - 300 <= b <= start + 600), None)
                issues.append(_issue(
                    "mass_drop", "high", "unit", unit, f"Many devices dropped off {uname(unit)} at once",
                    f"{len(macs)}" + (f" of {clients}" if clients > len(macs) else "")
                    + f" devices disconnected within a minute at {_hm(start)}."
                    + (f" {uname(unit)} restarted at about {_hm(boot)[-5:]}, which explains it." if boot else ""),
                    "When several devices drop together the cause is the unit, not the devices: a radio restart, "
                    "a lost backhaul link, a power blip, or a burst of interference.",
                    ["Check the unit's uptime and backhaul in the ASUS app around that time.",
                     "If it repeats, update the mesh firmware and check the unit's power supply.",
                     "A wired (Ethernet) backhaul removes the wireless backhaul as a cause."],
                    start, evs[k]["ts"], count=len(macs), devices=sorted(macs)))

    # Failed joins: the Qualcomm driver logs "assoc failed with status N" without the device's address, but the
    # same device's leave/disconnect line is logged in the same second on the same unit, so pair them by time.
    fails = [e for e in events if e["kind"] == "assoc_failed"]
    if fails:
        departures: dict[str, list[tuple[float, str]]] = defaultdict(list)
        for e in events:
            if e["kind"] in ("leave", "disconnect") and e.get("mac") and e.get("unit"):
                departures[e["unit"]].append((e["ts"], e["mac"]))
        by_dev: dict[tuple[str, str, int], list[float]] = defaultdict(list)
        unpaired: dict[tuple[str, int], int] = defaultdict(int)
        for f in fails:
            status = (f.get("detail") or {}).get("status")
            near = [(abs(t - f["ts"]), m) for t, m in departures.get(f.get("unit") or "", []) if abs(t - f["ts"]) <= 2]
            if f.get("mac"):
                by_dev[(f["mac"], f["unit"], status)].append(f["ts"])
            elif near:
                by_dev[(min(near)[1], f["unit"], status)].append(f["ts"])
            else:
                unpaired[(f.get("unit"), status)] += 1
        for (mac, unit, status), ts in by_dev.items():
            if len(ts) < getattr(cfg, "join_fail_count", 10):
                continue
            meaning, cause, fixes = _JOIN_STATUS.get(status, _JOIN_STATUS[None])
            issues.append(_issue(
                "join_failures", "medium", "device", mac, f"{dname(mac)} keeps failing to join {uname(unit)}",
                f"{len(ts)} failed joins to {uname(unit)} with status {status} ({meaning}) "
                + (f"at {_hm(min(ts))}" if max(ts) - min(ts) < 120 else f"between {_hm(min(ts))} and {_hm(max(ts))}")
                + ". Paired with the device by time: the unit logs these without the device's address.",
                cause, fixes, min(ts), max(ts), count=len(ts), status=status))

    # Indoor devices that keep wandering onto an outdoor unit (weak through walls, so they drop and come back).
    outdoor = {m for u in units if "outdoor" in (u.get("model") or "").lower() for m in [u["mac"], *(u.get("macs") or [])]}
    if outdoor:
        for mac, rows in smp.items():
            d = devs.get(mac) or {}
            mobile = any(k in (d.get("dtype") or d.get("type") or "").lower() for k in ("phone", "tablet", "laptop", "watch"))
            if len(rows) < 20 or mac in unit_name or mobile or d.get("randomised"):
                continue   # phones and laptops really do go into the garden
            out_rows = [r for r in rows if r.get("unit") in outdoor]
            share = len(out_rows) / len(rows)
            if not 0.05 <= share <= 0.7:
                continue   # never there, or it lives outside
            rs = [r["rssi"] for r in out_rows if r.get("rssi") is not None]
            typical = statistics.median(rs) if rs else None
            if typical is None or typical > -68:
                continue
            ou = out_rows[-1]["unit"]
            drops = len(per_kind.get(mac, {}).get("disconnect", []))
            issues.append(_issue(
                "outdoor_wander", "medium" if drops >= 10 else "low", "device", mac,
                f"{dname(mac)} keeps joining the outdoor unit {uname(ou)}",
                f"{share:.0%} of its readings are on {uname(ou)}, typically at {typical:.0f} dBm; the rest on indoor units"
                + (f"; {drops} disconnects in the period" if drops else "") + ".",
                "An outdoor unit is heard faintly through walls and windows. Devices near the edge of the house sometimes pick "
                "it, get a weak, slow link, then drop and rejoin an indoor unit, again and again.",
                ["Bind the device to the nearest indoor unit (ASUS app → the client → Bind / AiMesh preferred node).",
                 "For a TV or other fixed device, a cable or binding is the reliable fix.",
                 "If many indoor devices do this, lower the outdoor unit's transmit power or set a higher roaming threshold on it."],
                rows[0]["ts"], rows[-1]["ts"]))

    # Crowded 2.4 GHz radios (devices connected in the last 10 minutes).
    recent: dict[tuple[str, str], set[str]] = defaultdict(set)
    for mac, rows in smp.items():
        if rows and rows[-1]["ts"] >= now - 600 and rows[-1].get("band") == "2.4" and rows[-1].get("unit"):
            recent[(rows[-1]["unit"], "2.4")].add(mac)
    for (unit, _band), macs in recent.items():
        if len(macs) >= cfg.crowded_clients_24:
            issues.append(_issue(
                "crowded_radio", "low", "unit", unit, f"{uname(unit)} 2.4 GHz has {len(macs)} devices",
                f"{len(macs)} devices on one 2.4 GHz radio.",
                "Devices share airtime; many slow 2.4 GHz devices (smart plugs, cameras) leave less for the rest.",
                ["Move devices that support 5 GHz off 2.4 GHz.", "Spread smart-home devices over units, or use a "
                 "separate IoT network on 2.4 GHz only."]))

    # ------------------------------------------------ link speed against each device's usual (D-44)
    from . import linkspeed
    slow = linkspeed.slow_spells(samples, {m: n["rates"] for m, n in normals.items() if n.get("rates")})
    together = linkspeed.interference(slow)
    for g in together:
        who = [f"{n} × {name}" if n > 1 else name for name, n in Counter(bname(s["mac"]) for s in g["spells"]).items()]
        names = " and ".join(filter(None, [", ".join(who[:-1]), who[-1]]))
        issues.append(_issue(
            "interference_24", "medium", "unit", g["unit"], f"2.4 GHz interference slowed {names}",
            f"{_hm(g['from'])} to {_hm(g['to'])[-5:]} on {uname(g['unit'])}, with normal signal: "
            + "; ".join(f"{dname(s['mac'])} at {s['rate']:g} of {s['usual']:g} Mbit/s" for s in g["spells"]) + ".",
            "Devices on the same radio slowed down together while their signal stayed the same. That is usually something "
            "else transmitting on 2.4 GHz, such as a microwave oven, a baby monitor or a neighbour's Wi-Fi.",
            ["Note what was switched on at that time. If it matches an appliance, move the devices or the unit away from it.",
             "Try a 2.4 GHz channel further from the interference (1, 6 or 11 at 20 MHz), then compare.",
             "For speakers and other fixed devices, a cable avoids the problem."],
            g["from"], g["to"], band="2.4", devices=sorted(s["mac"] for s in g["spells"])))
    grouped = {(s["mac"], s["from"]) for g in together for s in g["spells"]}
    for s in slow:
        mac = s["mac"]
        if ((mac, s["from"]) in grouped or s["prior"] > 1
                or not (kind_of.get(mac) == "fixed" or (devs.get(mac) or {}).get("watched"))):
            continue
        weaker = s["signal_change"] is not None and s["signal_change"] < linkspeed.SIGNAL_DROP_DB
        issues.append(_issue(
            "speed_drop", "low", "device", mac, f"{dname(mac)} was far slower than usual",
            f"{s['rate']:g} Mbit/s instead of its usual {s['usual']:g} on {s['band']} GHz via {uname(s['unit'])}, "
            f"{_hm(s['from'])} to {_hm(s['to'])[-5:]}"
            + (f", with a signal {-s['signal_change']:.0f} dB weaker than usual." if weaker else "."),
            "The signal was weaker too, so it had moved, joined a unit further away, or something was in the way."
            if weaker else "The signal had not dropped. It was either idle and saving power, or something was interfering.",
            ["If you noticed a problem at that time, check which unit it was on and whether something was in the way."
             if weaker else "Ignore it if the device was idle. If you noticed a problem at that time, look for something "
             "nearby that was switched on."],
            s["from"], s["to"]))

    # ------------------------------------------------ episodes (rough patches, leftovers, struggling units, 6 GHz edge)
    from . import episodes
    for mac, ps in episodes.rough_patches(events).items():
        kind, n = kind_of.get(mac, "unknown"), ready(mac)
        cnt = len(ps)
        if kind == "mobile":
            if not n or cnt < max(3, 3 * n["patch_median"] * period_days) or cnt <= n["patch_p90"] * period_days:
                continue
            sev = "medium"
        else:
            if n and cnt <= max(1, n["patch_p90"] * period_days):
                sev = "low"
            else:
                sev = "medium" if cnt >= 3 else "low"
        when = "; ".join(f"{_hm(p['from'])} ({p['joins']} joins: " + " → ".join(uname(u) for u in p["units"]) + ")"
                         for p in ps[-3:])
        evidence = f"{cnt} rough patch{'es' if cnt != 1 else ''}: {when}."
        if n:
            hrs = _busy_hours(n.get("patch_hours") or [])
            evidence += f" Normal for it: usually about {n['patch_median']:.0f} a day" + (f", {hrs}" if hrs else "") + "."
        issues.append(_issue(
            "rough_patches", sev, "device", mac, f"{dname(mac)} had rough patches",
            evidence,
            "A rough patch is three or more joins within two minutes: the device couldn't settle on a unit, so it "
            "had moments with no connection or a slow one. It happens where two units are about equally weak.",
            ["Open the device and use \"What happened at…\" on a rough patch to see where it went.",
             "If they happen at the same hours, it is one spot in the house: a unit nearer that spot is the fix."],
            ps[0]["from"], ps[-1]["to"], count=cnt,
            patches=[{"from": p["from"], "to": p["to"], "joins": p["joins"]} for p in ps]))

    for unit, rows in _by_unit(episodes.leftover_listings(samples)).items():
        if len(rows) < 2:
            continue
        longest = max(r["to"] - r["from"] for r in rows)
        issues.append(_issue(
            "leftover_listing", "low", "unit", unit, f"{uname(unit)} keeps listing devices after they leave",
            f"{len(rows)} times a device stayed in {uname(unit)}'s list after joining another unit (longest "
            f"{_dur(longest)}): " + ", ".join(sorted({dname(r['mac']) for r in rows})[:5]) + ".",
            "When a device moves without saying goodbye, the old unit keeps it listed until it times out. Traffic "
            "for it can be sent the wrong way meanwhile, and client counts are too high.",
            ["Nothing to set on stock ASUS firmware; if it is frequent, keep the unit's firmware up to date.",
             "MeshLens counts the device where it really is."],
            rows[0]["from"], rows[-1]["to"], count=len(rows), devices=sorted({r["mac"] for r in rows})))

    sj = episodes.struggling_joins(events, (net or {}).get("pings") or [], units)
    for unit, rows in _by_unit(sj).items():
        if len(rows) < 2:
            continue
        worst = max(rows, key=lambda r: (r["lost"], r["p95"] or 0))
        issues.append(_issue(
            "joined_struggling_unit", "medium" if len(rows) >= 5 else "low", "unit", unit,
            f"Devices joined {uname(unit)} while its link was struggling",
            f"{len(rows)} joins to {uname(unit)} in minutes when MeshLens's pings to it were failing (worst "
            f"{_hm(worst['ts'])}: {worst['lost']} of 30 lost"
            + (f", slowest {worst['p95']:.0f} ms" if worst.get("p95") else "") + "): "
            + ", ".join(sorted({dname(r['mac']) for r in rows})[:5]) + ".",
            "A unit whose link back to the router is dropping packets still accepts devices. They then get a poor "
            "connection, and often hop again a minute later.",
            ["Check this unit's backhaul on the Topology tab: a closer uplink unit, or a cable (Ethernet backhaul), is "
             "the lasting fix.", "If it is an outdoor or far unit, choosing its uplink unit in the ASUS app may help."],
            rows[0]["ts"], rows[-1]["ts"], count=len(rows), devices=sorted({r["mac"] for r in rows})))

    for unit, rows in _by_unit(episodes.six_ghz_edge(samples)).items():
        if len(rows) < 2:
            continue
        issues.append(_issue(
            "six_ghz_edge", "low", "unit", unit, f"6 GHz from {uname(unit)} doesn't reach where some devices are",
            f"{len(rows)} times a device on {uname(unit)}'s 6 GHz at {min(r['rssi'] for r in rows)} dBm or so fell back "
            "to 2.4 GHz within 10 minutes: " + ", ".join(sorted({dname(r['mac']) for r in rows})[:5]) + ".",
            "6 GHz is fast but short-range and stopped by walls more than 5 GHz. At the edge, devices drop to 2.4 GHz, "
            "which is slow and crowded.",
            ["Nothing to change on the device; a unit nearer where they are used, or 5 GHz there, is the fix."],
            rows[0]["ts"], rows[-1]["fell_at"], count=len(rows), devices=sorted({r["mac"] for r in rows})))

    # ------------------------------------------------ patterns across devices
    def _score(mac: str, f: dict[str, Any]) -> int:
        if kind_of.get(mac) != "mobile":
            return device_score(f["kicks"], f["roam_attempts"], f["disconnects"], f["typical_rssi"], f["slow"])
        # Phones: only drops above their own normal count, and signal/rate follow the person carrying it.
        n = ready(mac)
        extra = max(0, f["disconnects"] - round(n["disc_p90"] * period_days)) if n else 0
        return device_score(f["kicks"], f["roam_attempts"], extra, None, False)

    scores = {mac: _score(mac, f) for mac, f in facts.items()}
    by_vendor: dict[str, list[str]] = defaultdict(list)
    for mac in facts:
        v = (devs.get(mac) or {}).get("vendor")
        if v:
            by_vendor[v].append(mac)
    for vendor, macs in by_vendor.items():
        poor = [m for m in macs if scores[m] < 60]
        if len(poor) >= 2 and len(poor) * 2 >= len(macs):
            issues.append(_issue(
                "vendor_pattern", "medium", "network", vendor, f"Devices with {vendor} Wi-Fi are unstable as a group",
                f"{len(poor)} of {len(macs)} {vendor} devices are unstable: " + ", ".join(dname(m) for m in poor[:6]) + ".",
                "When devices of one maker misbehave together, it is usually their Wi-Fi chip or driver, not where "
                "they are.",
                ["Update drivers or firmware for these devices.", "Turn off Wi-Fi power saving on them.",
                 USB_ADAPTER_HINT], devices=poor))

    # ------------------------------------------------ settings review (main router, read-only)
    main = next((u for u in units if u.get("role") == "router"), None)
    s = settings.get(main["mac"], {}) if main else {}
    for wl, label in _WL_BAND.items():
        v = thresholds.get(wl)
        if v is not None and v > -70:
            issues.append(_issue(
                "aggressive_roaming", "medium", "network", wl, f"Roaming assistant on {label} is aggressive",
                f"Threshold {v} dBm.", "Devices are disconnected while their signal is still usable, which causes "
                "kick loops for devices that cannot find a better unit.",
                ["Set it to about -70 to -75 dBm (Wireless → Professional → Roaming assistant)."]))
    if s.get("wps_enable") == "1":
        issues.append(_issue("wps_on", "low", "network", "wps", "WPS is switched on", "wps_enable = 1.",
                             "WPS push-button/PIN joining is a known weak point and rarely needed.",
                             ["Turn WPS off (Wireless → WPS) unless you use it."]))
    if s.get("misc_http_x") == "1":
        issues.append(_issue("remote_admin", "high", "network", "misc_http_x", "Router admin page is reachable from the internet",
                             "Web access from WAN is enabled.", "Anyone on the internet can try to log in to the router.",
                             ["Turn off Administration → System → Enable Web Access from WAN, or limit it to known addresses."]))
    if s.get("dmz_ip"):
        issues.append(_issue("dmz", "medium", "network", "dmz_ip", "A device is in the DMZ",
                             f"DMZ points at {s['dmz_ip']}.", "Every incoming connection from the internet goes to that device.",
                             ["Use specific port forwards instead, or turn the DMZ off."]))
    if s.get("upnp_enable") == "1":
        issues.append(_issue("upnp_on", "info", "network", "upnp", "UPnP is on",
                             "Devices can open ports on the router by themselves.",
                             "Handy for consoles and video calls; a risk if a device is compromised.",
                             ["Leave it on if consoles or games need it; otherwise turn it off (WAN → Virtual Server)."]))
    if s.get("emf_enable") == "0":
        issues.append(_issue("igmp_snooping_off", "info", "network", "emf", "IGMP snooping is off",
                             "Multicast (casting, IPTV, Sonos, smart-home discovery) is sent like broadcast to every device.",
                             "On Wi-Fi this uses airtime at the slowest rate and can add lag for everyone.",
                             ["If you use IPTV or a lot of casting, try turning on IGMP snooping (LAN → IPTV) and check "
                              "casting still works."]))

    # ------------------------------------------------ watched and new devices
    for d in devices:
        if d.get("watched") and d.get("last_seen") and now - d["last_seen"] > cfg.watched_offline_hours * 3600:
            issues.append(_issue("watched_offline", "medium", "device", d["mac"], f"{dname(d['mac'])} has not been seen",
                                 f"Last seen {_ago(now - d['last_seen'])} ago.",
                                 "A device you are watching is off the network.", ["Check it is powered and connected."]))
        if d.get("first_seen") and now - d["first_seen"] < 86400:
            issues.append(_issue("new_device", "info", "device", d["mac"], f"New device: {dname(d['mac'])}",
                                 f"First seen {_ago(now - d['first_seen'])} ago"
                                 + (f", made by {d['vendor']}" if d.get("vendor") else "") + ".",
                                 "A device joined the network for the first time (private-address phones also appear "
                                 "new when they change address).",
                                 ["If you don't recognise it, give it a name in Devices or change the Wi-Fi password."]))

    if net:
        from .analysis_net import net_issues
        issues += net_issues(net, devs, now)
        from .analysis_lan import lan_issues
        issues += lan_issues(net, devs, now)
        from . import espdevices
        issues += espdevices.issues(net, devs, now)
        if net.get("restarts"):
            from .reboots import tie_issues
            unit_of = {a: u["mac"] for u in units for a in (u["mac"], u.get("ip"), *(u.get("macs") or [])) if a}
            tie_issues(issues, net["restarts"], unit_of, unit_name)
    issues.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], -(i.get("to") or 0)))
    hide = {(r, str(s)) for r, s in (hidden or [])}
    for i in issues:
        i["hidden"] = (i["rule"], str(i.get("subject"))) in hide
    live = [i for i in issues if not i["hidden"]]
    from .insights import build
    insights = build(issues, units, now)

    # ------------------------------------------------ health
    dev_health = {mac: {"score": scores[mac], "label": _label(scores[mac]), **facts[mac]} for mac in facts}
    unit_health: dict[str, dict[str, Any]] = {}
    for u in units:
        managed = not any(x in (u.get("last_error") or "") for x in ("cfg_device_list", "SSH isn't open"))
        if not managed:
            unit_health[u["mac"]] = {"score": None, "label": None, "note": "not a managed node"}
            continue
        sc = 0.0 if not u.get("reachable") else 100.0
        notes = []
        if u.get("reachable"):
            for r in radios:
                if r.get("unit") != u["mac"]:
                    continue
                for val, warn, bad in ((r.get("tx_fail_pct"), cfg.radio_tx_fail_warn, cfg.radio_tx_fail_bad),
                                       (r.get("rx_crc_pct"), cfg.radio_rx_err_warn, cfg.radio_rx_err_bad)):
                    if val is not None and val >= bad:
                        sc -= 20
                    elif val is not None and val >= warn:
                        sc -= 8
            # Each "many devices dropped at once" counts, but a busy day can't take the unit to zero on its own.
            sc -= min(30, 10 * sum(1 for i in live if i["rule"] == "mass_drop" and i["subject"] == u["mac"]))
            clients = [m for m, f in facts.items() if f["unit"] in [u["mac"], *(u.get("macs") or [])]]
            if clients:
                share = sum(1 for m in clients if scores[m] < 60) / len(clients)
                sc -= min(20, 40 * share)
                notes.append(f"{len(clients)} Wi-Fi devices")
        sc = max(0, round(sc))
        unit_health[u["mac"]] = {"score": sc, "label": _label(sc), "note": ", ".join(notes)}

    u_scores = [h["score"] for h in unit_health.values() if h["score"] is not None]
    d_scores = list(scores.values())
    net = None
    if u_scores or d_scores:
        parts = []
        if u_scores:
            parts.append((0.4, sum(u_scores) / len(u_scores)))
        if d_scores:
            parts.append((0.6, sum(d_scores) / len(d_scores)))
        w = sum(p[0] for p in parts)
        net = sum(p[0] * p[1] for p in parts) / w
        net -= min(25, 5 * sum(1 for i in live if i["severity"] == "high"))
        net = max(0, round(net))
    counts = {k: sum(1 for i in live if i["severity"] == k) for k in SEVERITY_ORDER}
    return {
        "generated": now,
        "issues": issues,
        "insights": insights,
        "devices": dev_health,
        "units": unit_health,
        "network": {"score": net, "label": _label(net), "issue_counts": counts,
                    "devices_poor": sum(1 for s in d_scores if s < 60), "devices_seen": len(d_scores),
                    "hidden": len(issues) - len(live),
                    "summary": _summary(net, insights)},
    }


def _summary(score: int | None, insights: list[dict[str, Any]]) -> str:
    if score is None:
        return "Not enough data yet: MeshLens needs a few router polls before it can judge the network."
    head = f"Network health {score}/100 ({_label(score)})."
    act = [i for i in insights if i["severity"] in ("high", "medium")]
    if not act:
        return head + " Nothing needs attention."
    return head + (f" {len(act)} problem{'s need' if len(act) != 1 else ' needs'} attention, starting with: "
                   + "; ".join(i["title"] for i in act[:3]) + ".")


def compare_periods(rows: list[dict[str, Any]], days: int, today: str) -> dict[str, Any]:
    """Totals for the last ``days`` days vs the ``days`` before (before/after a change)."""
    import datetime as dt
    t = dt.date.fromisoformat(today)
    cur_from = (t - dt.timedelta(days=days - 1)).isoformat()
    prev_from = (t - dt.timedelta(days=2 * days - 1)).isoformat()

    def agg(rs: list[dict[str, Any]]) -> dict[str, Any]:
        n_days = max(1, len({r["day"] for r in rs}))
        scored = [r["score"] for r in rs if r.get("score") is not None]
        return {"days_with_data": len({r["day"] for r in rs}),
                "kicks_per_day": round(sum(r["kicks"] or 0 for r in rs) / n_days, 1),
                "roam_attempts_per_day": round(sum(r["roams"] or 0 for r in rs) / n_days, 1),
                "disconnects_per_day": round(sum(r["disconnects"] or 0 for r in rs) / n_days, 1),
                "avg_device_score": round(sum(scored) / len(scored)) if scored else None}

    cur = [r for r in rows if r["day"] >= cur_from]
    prev = [r for r in rows if prev_from <= r["day"] < cur_from]
    return {"days": days, "current": agg(cur), "previous": agg(prev)}


def trend(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Network totals per day from the daily device summaries."""
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by[r["day"]].append(r)
    out = []
    for day in sorted(by):
        rs = by[day]
        scored = [r["score"] for r in rs if r.get("score") is not None]
        out.append({"day": day, "devices": len(rs), "kicks": sum(r["kicks"] or 0 for r in rs),
                    "roam_attempts": sum(r["roams"] or 0 for r in rs),
                    "disconnects": sum(r["disconnects"] or 0 for r in rs),
                    "poor_devices": sum(1 for s in scored if s < 60),
                    "avg_score": round(sum(scored) / len(scored)) if scored else None})
    return out


def _hm(ts: float) -> str:
    return time.strftime("%d %b %H:%M", time.localtime(ts))


def _ago(s: float) -> str:
    return f"{s / 60:.0f} min" if s < 5400 else f"{s / 3600:.0f} h" if s < 172800 else f"{s / 86400:.0f} days"
