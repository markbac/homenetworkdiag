"""SQLite store.

Connection handling is taken from ``homelab-unified`` (``db/connection.py``):
one connection per thread, WAL mode. All SQL lives in this module.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS devices (
  mac TEXT PRIMARY KEY,
  first_seen REAL, last_seen REAL,
  ip TEXT,
  name TEXT, name_src TEXT,
  vendor TEXT, vendor_src TEXT,
  type TEXT,
  randomised INTEGER DEFAULT 0,
  wired INTEGER,
  wifi_auth TEXT, unit TEXT, band TEXT,
  -- manual enrichment (ENR-01): always wins over detected values
  user_name TEXT, owner TEXT, room TEXT, user_type TEXT, tags TEXT, notes TEXT,
  user_kind TEXT,                 -- the user's choice: mobile / fixed / gadget (D-40); empty = MeshLens guesses
  watched INTEGER DEFAULT 0,
  -- discovery (DEV-01, SVC-*)
  names TEXT,                     -- JSON {source: name}: dhcp, mdns, netbios, dns, ssdp
  services TEXT,                  -- JSON list of mDNS/SSDP services
  model TEXT, dtype TEXT,         -- detected model, classified type
  os_hint TEXT,                   -- DHCP vendor class, e.g. MSFT 5.0 (Windows), android-dhcp-17
  last_alive REAL,                -- last answered a ping / ARP
  ports_scanned REAL,
  wifi_gen TEXT, wifi_nss INTEGER, wifi_width INTEGER  -- standard and streams seen on its Wi-Fi link
);

CREATE TABLE IF NOT EXISTS units (
  mac TEXT PRIMARY KEY,           -- unit's main MAC (as in cfg_device_list)
  model TEXT, productid TEXT, ip TEXT, role TEXT, alias TEXT,
  chip TEXT, firmware TEXT,
  macs TEXT,                      -- JSON list: every radio/BSSID/backhaul address of the unit
  reachable INTEGER, last_seen REAL, last_error TEXT,
  parent_hint TEXT,               -- preferred parent BSSID from the node's own settings
  backhaul TEXT,                  -- JSON [{parent, band, rssi, ts}]: this node's backhaul radios seen as clients
  info TEXT,                      -- JSON snapshot: identity, uptime, load, interfaces, ports (Router tab)
  via_unit TEXT                   -- for a unit reached through another unit's Wi-Fi backhaul (seen in the router's ARP table)
);

CREATE TABLE IF NOT EXISTS station_samples (
  ts REAL, unit TEXT, mac TEXT, iface TEXT, band TEXT, ssid TEXT,
  rssi INTEGER, tx_rate REAL, rx_rate REAL, tx_bytes INTEGER, rx_bytes INTEGER,
  inactive_ms INTEGER, connected_s INTEGER
);
CREATE INDEX IF NOT EXISTS station_mac_ts ON station_samples(mac, ts);
CREATE INDEX IF NOT EXISTS station_ts ON station_samples(ts);
CREATE INDEX IF NOT EXISTS station_mac_ts_band ON station_samples(mac, ts, band, rssi);   -- band history without table reads

CREATE TABLE IF NOT EXISTS radio_samples (
  ts REAL, unit TEXT, iface TEXT, band TEXT,
  tx_fail_pct REAL, rx_crc_pct REAL, temperature REAL, noise REAL, data TEXT
);
CREATE INDEX IF NOT EXISTS radio_ts ON radio_samples(ts);

CREATE TABLE IF NOT EXISTS iface_counters (
  ts REAL, unit TEXT, iface TEXT, rx_bytes INTEGER, tx_bytes INTEGER,
  rx_packets INTEGER, tx_packets INTEGER, rx_errs INTEGER, rx_drop INTEGER, tx_errs INTEGER, tx_drop INTEGER,
  carrier_changes INTEGER
);
CREATE INDEX IF NOT EXISTS iface_ts ON iface_counters(ts);
CREATE INDEX IF NOT EXISTS iface_unit_iface_ts ON iface_counters(unit, iface, ts);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL, unit TEXT, kind TEXT, mac TEXT, iface TEXT, detail TEXT,
  raw_hash TEXT,
  UNIQUE(unit, raw_hash)
);
CREATE INDEX IF NOT EXISTS events_mac_ts ON events(mac, ts);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);

CREATE TABLE IF NOT EXISTS unit_settings (
  ts REAL, unit TEXT, data TEXT
);

CREATE TABLE IF NOT EXISTS ports (
  mac TEXT, proto TEXT, port INTEGER, ip TEXT, service TEXT, banner TEXT, title TEXT, risk TEXT,
  first_seen REAL, last_seen REAL, open INTEGER,
  PRIMARY KEY (mac, proto, port)
);

CREATE TABLE IF NOT EXISTS inventory_events (
  ts REAL, mac TEXT, kind TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS inv_ts ON inventory_events(ts);

CREATE TABLE IF NOT EXISTS plc_adapters (
  mac TEXT PRIMARY KEY, ip TEXT, name TEXT, product TEXT, firmware TEXT,
  attached_to_router INTEGER, bridged TEXT, last_seen REAL
);

CREATE TABLE IF NOT EXISTS plc_rates (
  ts REAL, src TEXT, dst TEXT, tx_mbps INTEGER, rx_mbps INTEGER
);
CREATE INDEX IF NOT EXISTS plc_ts ON plc_rates(ts);

CREATE TABLE IF NOT EXISTS ping_minutes (
  ts REAL, target TEXT, kind TEXT, label TEXT,
  sent INTEGER, lost INTEGER, avg_ms REAL, min_ms REAL, max_ms REAL, p95_ms REAL, jitter_ms REAL,
  busy INTEGER   -- 1: MeshLens's own sweep or full poll ran in this minute (D-47)
);
CREATE INDEX IF NOT EXISTS ping_ts ON ping_minutes(ts);
CREATE INDEX IF NOT EXISTS ping_target_ts ON ping_minutes(target, ts);

-- Pi-hole: DNS lookups per address and in total, per 10 minutes.
CREATE TABLE IF NOT EXISTS dns_clients (
  ts REAL, ip TEXT, mac TEXT, queries INTEGER,
  PRIMARY KEY (ts, ip)
);

CREATE TABLE IF NOT EXISTS dns_totals (
  ts REAL PRIMARY KEY, queries INTEGER, blocked INTEGER
);

CREATE TABLE IF NOT EXISTS speed_tests (
  ts REAL, server TEXT, down_mbps REAL, up_mbps REAL,
  idle_ms REAL, down_loaded_ms REAL, up_loaded_ms REAL, grade TEXT, trigger TEXT, error TEXT,
  location TEXT                   -- where the test ran: pc (this PC), router, probe:<id>; empty = pc
);

CREATE TABLE IF NOT EXISTS host_lan (
  ts REAL, adapter TEXT, rx_mbps REAL, tx_mbps REAL, ucast_pps REAL, mcast_pps REAL, bcast_pps REAL,
  discards INTEGER, errors INTEGER
);
CREATE INDEX IF NOT EXISTS host_lan_ts ON host_lan(ts);

CREATE TABLE IF NOT EXISTS air_scan (
  ts REAL, bssid TEXT, ssid TEXT, band TEXT, channel INTEGER, signal_pct INTEGER, rssi INTEGER,
  util_pct INTEGER, stations INTEGER, radio TEXT, own_unit TEXT
);
CREATE INDEX IF NOT EXISTS air_scan_ts ON air_scan(ts);

CREATE TABLE IF NOT EXISTS unit_samples (
  ts REAL, unit TEXT, cpu_pct REAL, max_core_pct REAL, softirq_pct REAL, load1 REAL,
  mem_used_pct REAL, mem_avail_mb INTEGER, mem_total_mb INTEGER, temp_c REAL,
  conntrack INTEGER, conntrack_max INTEGER, jffs_pct INTEGER, tmp_pct INTEGER, uptime_s INTEGER
);
CREATE INDEX IF NOT EXISTS unit_samples_ts ON unit_samples(ts);

CREATE TABLE IF NOT EXISTS conn_samples (
  ts REAL, ip TEXT, mac TEXT, count INTEGER
);
CREATE INDEX IF NOT EXISTS conn_samples_ts ON conn_samples(ts);

-- Internet bytes per local address since the previous poll, from the router's connection table (estimate).
CREATE TABLE IF NOT EXISTS device_traffic (
  ts REAL, secs REAL, ip TEXT, mac TEXT, bytes_in INTEGER, bytes_out INTEGER
);
CREATE INDEX IF NOT EXISTS device_traffic_ts ON device_traffic(ts);
CREATE INDEX IF NOT EXISTS device_traffic_mac_ts ON device_traffic(mac, ts);

CREATE TABLE IF NOT EXISTS daily_device_traffic (
  day TEXT, mac TEXT, ip TEXT, bytes_in INTEGER, bytes_out INTEGER,
  PRIMARY KEY (day, mac, ip)
);

-- ASUS Traffic Analyzer hourly totals per device and app (only when the user has turned it on).
CREATE TABLE IF NOT EXISTS app_traffic (
  hour REAL, mac TEXT, app TEXT, category TEXT, bytes_in INTEGER, bytes_out INTEGER,
  PRIMARY KEY (hour, mac, app, category)
);

-- Managed switches: counters per port (UniFi bytes, TP-Link Easy Smart packets) and devices seen on each port.
CREATE TABLE IF NOT EXISTS switch_ports (
  ts REAL, switch TEXT, port INTEGER, name TEXT, up INTEGER, speed INTEGER,
  rx_bytes INTEGER, tx_bytes INTEGER, rx_packets INTEGER, tx_packets INTEGER, rx_errors INTEGER, tx_errors INTEGER,
  macs TEXT
);
CREATE INDEX IF NOT EXISTS switch_ports_ts ON switch_ports(ts);

CREATE TABLE IF NOT EXISTS probes (
  id TEXT PRIMARY KEY, ip TEXT, chip TEXT, bands TEXT, firmware TEXT,
  adopted INTEGER, paired INTEGER, room TEXT, spot TEXT,
  first_seen REAL, last_seen REAL, last_scan REAL, last_error TEXT,
  info TEXT, env TEXT, air TEXT
);

CREATE TABLE IF NOT EXISTS probe_aps (
  ts REAL, probe TEXT, bssid TEXT, ssid TEXT, band TEXT, channel INTEGER, rssi INTEGER, width INTEGER,
  pmf TEXT, akm TEXT, clients INTEGER, own INTEGER, joined INTEGER
);
CREATE INDEX IF NOT EXISTS probe_aps_ts ON probe_aps(ts);

CREATE TABLE IF NOT EXISTS probe_clients (
  ts REAL, probe TEXT, mac TEXT, bssid TEXT, channel INTEGER, rssi INTEGER, frames INTEGER, bytes INTEGER
);
CREATE INDEX IF NOT EXISTS probe_clients_ts ON probe_clients(ts);

-- ESP32 devices in ESP Fleet: the latest reading, and how the connection was at each reading.
CREATE TABLE IF NOT EXISTS esp_devices (
  mac TEXT PRIMARY KEY, seen REAL, data TEXT
);

CREATE TABLE IF NOT EXISTS esp_samples (
  ts REAL, mac TEXT, rssi INTEGER, bssid TEXT, channel INTEGER, uptime INTEGER,
  gateway_ms REAL, gateway_lost REAL, drops INTEGER, moves INTEGER, rejoins INTEGER,
  here_rssi INTEGER, better_bssid TEXT, better_rssi INTEGER   -- its router and the strongest other unit, from its own list
);
CREATE INDEX IF NOT EXISTS esp_samples_ts ON esp_samples(ts);
CREATE INDEX IF NOT EXISTS esp_samples_mac_ts ON esp_samples(mac, ts);

CREATE TABLE IF NOT EXISTS issue_log (
  rule TEXT, subject TEXT, title TEXT, severity TEXT,
  first_seen REAL, last_seen REAL, resolved_at REAL,
  PRIMARY KEY (rule, subject)
);

CREATE TABLE IF NOT EXISTS changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, note TEXT
);

CREATE TABLE IF NOT EXISTS hidden_issues (
  rule TEXT, subject TEXT, hidden_at REAL, title TEXT,
  PRIMARY KEY (rule, subject)
);

CREATE TABLE IF NOT EXISTS daily_device_summary (
  day TEXT, mac TEXT, kicks INTEGER, roams INTEGER, connects INTEGER, disconnects INTEGER,
  min_rssi INTEGER, max_rssi INTEGER,
  avg_rssi REAL, avg_tx_rate REAL, samples INTEGER, score INTEGER,
  PRIMARY KEY (day, mac)
);

CREATE TABLE IF NOT EXISTS device_normals (
  mac TEXT PRIMARY KEY, updated REAL, data TEXT
);
"""

_local = threading.local()
_path: Path | None = None
_write_lock = threading.Lock()


def init(path: Path) -> None:
    """Set the database path and create/migrate the schema."""
    global _path
    _path = path
    c = conn()
    c.executescript(SCHEMA)
    _add_missing_columns(c)
    c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    c.commit()


def _add_missing_columns(c: sqlite3.Connection) -> None:
    """Lightweight migration: add columns that newer versions of SCHEMA define."""
    import re
    tables = []
    for chunk in SCHEMA.split("CREATE TABLE IF NOT EXISTS ")[1:]:
        m = re.match(r"(\w+) \((.*)\);", chunk.split("CREATE INDEX")[0].strip(), re.S)
        if m:
            tables.append((m.group(1), m.group(2)))
    for table, body in tables:
        have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        for line in body.splitlines():
            line = line.split("--")[0].strip().rstrip(",")
            for col in (x.strip() for x in line.split(",")):
                m = re.match(r"(\w+) (TEXT|INTEGER|REAL)\b(.*)", col)
                if not m or m.group(1) in have or m.group(1).upper() in ("PRIMARY", "UNIQUE"):
                    continue
                extra = m.group(3)
                if "PRIMARY" in extra.upper() or "UNIQUE" in extra.upper():
                    continue  # SQLite cannot add key columns; tables with them are created whole.
                c.execute(f"ALTER TABLE {table} ADD COLUMN {m.group(1)} {m.group(2)}{extra}")
                have.add(m.group(1))


def conn() -> sqlite3.Connection:
    if _path is None:
        raise RuntimeError("store.db.init() has not been called")
    c = getattr(_local, "conn", None)
    if c is None or getattr(_local, "path", None) != _path:
        c = sqlite3.connect(str(_path), check_same_thread=False, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        _local.conn, _local.path = c, _path
    return c


def close() -> None:
    c = getattr(_local, "conn", None)
    if c is not None:
        c.close()
        _local.conn = None


def _rows(cur: sqlite3.Cursor) -> list[dict[str, Any]]:
    return [dict(r) for r in cur.fetchall()]


# ---------------------------------------------------------------- writes

def upsert_device(mac: str, now: float, **fields: Any) -> None:
    """Create or update a device; only non-None detected fields overwrite."""
    mac = mac.lower()
    cols = {k: v for k, v in fields.items() if v is not None}
    with _write_lock:
        c = conn()
        c.execute("INSERT OR IGNORE INTO devices(mac, first_seen, last_seen) VALUES (?, ?, ?)", (mac, now, now))
        sets = ", ".join(f"{k} = ?" for k in cols)
        c.execute(f"UPDATE devices SET last_seen = ?{', ' + sets if sets else ''} WHERE mac = ?",
                  (now, *cols.values(), mac))
        c.commit()


def update_enrichment(mac: str, **fields: Any) -> bool:
    """Manual enrichment (ENR-01). Unknown keys are ignored."""
    allowed = {"user_name", "owner", "room", "user_type", "user_kind", "tags", "notes", "watched"}
    cols = {k: v for k, v in fields.items() if k in allowed}
    if not cols:
        return False
    with _write_lock:
        c = conn()
        cur = c.execute(f"UPDATE devices SET {', '.join(f'{k} = ?' for k in cols)} WHERE mac = ?",
                        (*cols.values(), mac.lower()))
        c.commit()
        return cur.rowcount > 0


def firmware_key(fw: str | None) -> str | None:
    """The comparable part of an ASUS firmware string: '3.0.0.6.102_58601-gbeaed27_514-g99923_M7EE' -> '3.0.0.6.102_58601'."""
    import re
    m = re.match(r"\s*(\d+(?:\.\d+)+(?:_\d+)?)", fw or "")
    return m.group(1) if m else ((fw or "").strip() or None)


FLAP_SECONDS = 3600


def _fw_note(name: str, a: str, b: str) -> str:
    return f"Firmware on {name} changed: {a} → {b} (recorded automatically)"


def collapse_firmware_flaps() -> int:
    """Remove automatically recorded firmware changes that were undone within the hour (pairs cancel out).
    Returns how many notes were removed; safe to run again."""
    import re
    pat = re.compile(r"^Firmware on (.+) changed: (\S+) → (\S+) \(recorded automatically\)$")
    with _write_lock:
        c = conn()
        rows = c.execute("SELECT id, ts, note FROM changes WHERE note LIKE 'Firmware on % (recorded automatically)' "
                         "ORDER BY ts, id").fetchall()
        kept: dict[str, list[tuple[int, float, str, str]]] = {}
        gone: list[int] = []
        for rid, ts, note in rows:
            m = pat.match(note)
            if not m:
                continue
            name, a, b = m.groups()
            stack = kept.setdefault(name, [])
            if stack and stack[-1][2] == b and stack[-1][3] == a and ts - stack[-1][1] <= FLAP_SECONDS:
                gone += [stack.pop()[0], rid]
            else:
                stack.append((rid, ts, a, b))
        c.executemany("DELETE FROM changes WHERE id = ?", [(i,) for i in gone])
        c.commit()
    return len(gone)


def upsert_unit(mac: str, **fields: Any) -> None:
    """Insert or update a mesh unit. A firmware change on a known unit is recorded as a change (Settings → Changes)."""
    mac = mac.lower()
    cols = {k: v for k, v in fields.items() if v is not None}
    with _write_lock:
        c = conn()
        old = c.execute("SELECT firmware, alias, model FROM units WHERE mac = ?", (mac,)).fetchone()
        c.execute("INSERT OR IGNORE INTO units(mac) VALUES (?)", (mac,))
        if cols:
            c.execute(f"UPDATE units SET {', '.join(f'{k} = ?' for k in cols)} WHERE mac = ?", (*cols.values(), mac))
        if old and old[0] and cols.get("firmware"):
            a, b = firmware_key(old[0]), firmware_key(cols["firmware"])
            if a and b and a != b:
                name = cols.get("alias") or old[1] or cols.get("model") or old[2] or mac
                now = time.time()
                # During an update the router and the unit can report different versions on alternate polls;
                # a change that undoes this unit's previous one within the hour cancels it instead.
                undo = c.execute("SELECT id FROM changes WHERE note = ? AND ts >= ? ORDER BY ts DESC LIMIT 1",
                                 (_fw_note(name, b, a), now - FLAP_SECONDS)).fetchone()
                if undo:
                    c.execute("DELETE FROM changes WHERE id = ?", (undo[0],))
                else:
                    c.execute("INSERT INTO changes(ts, note) VALUES (?, ?)", (now, _fw_note(name, a, b)))
        c.commit()


def note_app_version(version: str) -> str | None:
    """Remember which MeshLens version last ran; on an update, record it as a change. Returns the note added, if any."""
    with _write_lock:
        c = conn()
        row = c.execute("SELECT value FROM meta WHERE key = 'app_version'").fetchone()
        note = None
        if row and row[0] and row[0] != version:
            note = f"MeshLens updated: {row[0]} → {version} (recorded automatically)"
            c.execute("INSERT INTO changes(ts, note) VALUES (?, ?)", (time.time(), note))
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('app_version', ?)", (version,))
        c.commit()
        return note


def insert_many(table: str, rows: Iterable[dict[str, Any]]) -> int:
    rows = list(rows)
    if not rows:
        return 0
    keys = list(rows[0].keys())
    with _write_lock:
        c = conn()
        c.executemany(f"INSERT INTO {table}({', '.join(keys)}) VALUES ({', '.join('?' for _ in keys)})",
                      [tuple(r.get(k) for k in keys) for r in rows])
        c.commit()
    return len(rows)


def insert_events(events: Iterable[dict[str, Any]]) -> int:
    """Insert events, skipping ones already stored (same unit + raw line hash)."""
    n = 0
    with _write_lock:
        c = conn()
        for e in events:
            cur = c.execute(
                "INSERT OR IGNORE INTO events(ts, unit, kind, mac, iface, detail, raw_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (e["ts"], e["unit"], e["kind"], e.get("mac"), e.get("iface"), json.dumps(e.get("detail") or {}),
                 e["raw_hash"]))
            n += cur.rowcount
        c.commit()
    return n


def prune(raw_days: int, summary_days: int, now: float | None = None) -> None:
    """Retention (D-20, D-25)."""
    now = now or time.time()
    cut = now - raw_days * 86400
    with _write_lock:
        c = conn()
        for t in ("station_samples", "radio_samples", "iface_counters", "events", "unit_settings", "inventory_events",
                  "plc_rates", "ping_minutes", "host_lan", "air_scan", "unit_samples", "conn_samples",
                  "probe_aps", "probe_clients", "device_traffic", "switch_ports", "dns_clients", "dns_totals", "esp_samples"):
            c.execute(f"DELETE FROM {t} WHERE ts < ?", (cut,))
        day_cut = time.strftime("%Y-%m-%d", time.localtime(now - summary_days * 86400))
        c.execute("DELETE FROM daily_device_summary WHERE day < ?", (day_cut,))
        c.execute("DELETE FROM daily_device_traffic WHERE day < ?", (day_cut,))
        c.execute("DELETE FROM app_traffic WHERE hour < ?", (now - summary_days * 86400,))
        c.execute("DELETE FROM speed_tests WHERE ts < ?", (now - summary_days * 86400,))
        c.commit()


# ---------------------------------------------------------------- reads

def devices() -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM devices ORDER BY COALESCE(user_name, name, mac)"))


def device(mac: str) -> dict[str, Any] | None:
    r = conn().execute("SELECT * FROM devices WHERE mac = ?", (mac.lower(),)).fetchone()
    return dict(r) if r else None


def units() -> list[dict[str, Any]]:
    out = _rows(conn().execute("SELECT * FROM units ORDER BY role DESC, alias"))
    for u in out:
        u["macs"] = json.loads(u["macs"] or "[]")
        u["backhaul"] = json.loads(u.get("backhaul") or "[]")
        u["info"] = json.loads(u.get("info") or "{}")
    return out


def latest_stations() -> list[dict[str, Any]]:
    """Most recent sample per device (where each device is connected now)."""
    return _rows(conn().execute(
        """SELECT s.* FROM station_samples s
           JOIN (SELECT mac, MAX(ts) AS ts FROM station_samples GROUP BY mac) m ON m.mac = s.mac AND m.ts = s.ts"""))


def station_history(mac: str, since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM station_samples WHERE mac = ? AND ts >= ? ORDER BY ts", (mac.lower(), since)))


def events(since: float, mac: str | None = None, kinds: list[str] | None = None, limit: int = 1000,
           until: float | None = None) -> list[dict[str, Any]]:
    q = "SELECT * FROM events WHERE ts >= ?"
    args: list[Any] = [since]
    if until is not None:
        q += " AND ts <= ?"
        args.append(until)
    if mac:
        q += " AND mac = ?"
        args.append(mac.lower())
    if kinds:
        q += f" AND kind IN ({', '.join('?' for _ in kinds)})"
        args += kinds
    q += " ORDER BY ts DESC LIMIT ?"
    args.append(limit)
    out = _rows(conn().execute(q, args))
    from ..collectors.asus.parsers import band_of_iface
    bands = unit_bands()
    for e in out:
        e["detail"] = json.loads(e["detail"] or "{}")
        e["band"] = band_of_iface(e["iface"], bands.get(e.get("unit") or "")) if e.get("iface") else None
    return out


def unit_bands() -> dict[str, dict[str, str]]:
    """Interface prefix -> band per unit (from its radio list; dual-band MediaTek units call 5 GHz rax)."""
    out = {}
    for mac, info in conn().execute("SELECT mac, info FROM units"):
        try:
            b = (json.loads(info or "{}") or {}).get("bands")
        except ValueError:
            b = None
        if b:
            out[mac] = b
    return out


def station_samples_between(since: float, until: float) -> list[dict[str, Any]]:
    return _rows(conn().execute(
        "SELECT ts, unit, mac, band, rssi, tx_rate FROM station_samples WHERE ts >= ? AND ts <= ? ORDER BY ts", (since, until)))


def band_history(since: float, macs: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
    """Per device: samples on 5/6 GHz and on 2.4 GHz since ``since``, and when each band was last seen.

    ``macs`` limits it to those devices (much faster on a week of samples)."""
    macs = sorted(set(macs)) if macs is not None else None
    if macs is not None and not macs:
        return {}
    where = f" AND mac IN ({', '.join('?' for _ in macs)})" if macs else ""
    rows = conn().execute(
        f"""SELECT mac, SUM(band IN ('5', '6')), SUM(band = '2.4'),
                  MAX(CASE WHEN band IN ('5', '6') THEN ts END), MAX(CASE WHEN band = '2.4' THEN ts END),
                  AVG(CASE WHEN band IN ('5', '6') THEN rssi END)
           FROM station_samples WHERE ts >= ?{where} GROUP BY mac""", (since, *(macs or [])))
    return {m: {"hi": hi or 0, "lo": lo or 0, "last_hi": lh, "last_lo": ll, "hi_rssi": round(r) if r is not None else None}
            for m, hi, lo, lh, ll, r in rows}


def latest_radio() -> list[dict[str, Any]]:
    out = _rows(conn().execute(
        """SELECT r.* FROM radio_samples r
           JOIN (SELECT unit, iface, MAX(ts) AS ts FROM radio_samples GROUP BY unit, iface) m
             ON m.unit = r.unit AND m.iface = r.iface AND m.ts = r.ts"""))
    for r in out:
        r["data"] = json.loads(r["data"] or "{}")
    return out


def station_samples_since(since: float) -> list[dict[str, Any]]:
    """Compact per-sample rows for analysis."""
    return _rows(conn().execute(
        "SELECT ts, unit, mac, band, rssi, tx_rate, connected_s FROM station_samples WHERE ts >= ? ORDER BY ts", (since,)))


def latest_settings() -> dict[str, dict[str, str]]:
    """Most recent settings snapshot per unit."""
    rows = conn().execute(
        """SELECT s.unit, s.data FROM unit_settings s
           JOIN (SELECT unit, MAX(ts) AS ts FROM unit_settings GROUP BY unit) m ON m.unit = s.unit AND m.ts = s.ts""")
    return {r["unit"]: json.loads(r["data"] or "{}") for r in rows}


def rollup_day(day: str, start: float, end: float, score_fn) -> int:
    """Fill daily_device_summary for one local day (D-25: kept for a year)."""
    c = conn()
    ev = {r["mac"]: dict(r) for r in c.execute(
        """SELECT mac, SUM(kind = 'kick') AS kicks, SUM(kind = 'roam_candidate') AS roams,
                  SUM(kind = 'connect') AS connects, SUM(kind = 'disconnect') AS disconnects
           FROM events WHERE ts >= ? AND ts < ? AND mac IS NOT NULL GROUP BY mac""", (start, end))}
    st = {r["mac"]: dict(r) for r in c.execute(
        """SELECT mac, MIN(rssi) AS min_rssi, MAX(rssi) AS max_rssi, AVG(rssi) AS avg_rssi,
                  AVG(tx_rate) AS avg_tx_rate, COUNT(*) AS samples
           FROM station_samples WHERE ts >= ? AND ts < ? GROUP BY mac""", (start, end))}
    rows = []
    for mac in set(ev) | set(st):
        e, s = ev.get(mac, {}), st.get(mac, {})
        r = {"day": day, "mac": mac, "kicks": e.get("kicks") or 0, "roams": e.get("roams") or 0,
             "connects": e.get("connects") or 0, "disconnects": e.get("disconnects") or 0,
             "min_rssi": s.get("min_rssi"), "max_rssi": s.get("max_rssi"),
             "avg_rssi": round(s["avg_rssi"], 1) if s.get("avg_rssi") is not None else None,
             "avg_tx_rate": round(s["avg_tx_rate"], 1) if s.get("avg_tx_rate") is not None else None,
             "samples": s.get("samples") or 0}
        r["score"] = score_fn(r["kicks"], r["roams"], r["disconnects"], r["avg_rssi"])
        rows.append(r)
    with _write_lock:
        c.execute("DELETE FROM daily_device_summary WHERE day = ?", (day,))
        if rows:
            keys = list(rows[0])
            c.executemany(f"INSERT INTO daily_device_summary({', '.join(keys)}) VALUES ({', '.join('?' for _ in keys)})",
                          [tuple(r[k] for k in keys) for r in rows])
        c.commit()
    return len(rows)


def rollup_traffic_day(day: str, start: float, end: float) -> int:
    """Internet bytes per device for one local day (kept like the other daily summaries)."""
    c = conn()
    rows = [dict(r) for r in c.execute(
        """SELECT COALESCE(mac, '') AS mac, CASE WHEN mac IS NULL THEN ip ELSE '' END AS ip,
                  SUM(bytes_in) AS bytes_in, SUM(bytes_out) AS bytes_out
           FROM device_traffic WHERE ts >= ? AND ts < ? GROUP BY 1, 2""", (start, end))]
    with _write_lock:
        c.execute("DELETE FROM daily_device_traffic WHERE day = ?", (day,))
        c.executemany("INSERT INTO daily_device_traffic(day, mac, ip, bytes_in, bytes_out) VALUES (?, ?, ?, ?, ?)",
                      [(day, r["mac"], r["ip"], r["bytes_in"], r["bytes_out"]) for r in rows])
        c.commit()
    return len(rows)


def device_traffic_totals(since: float, until: float | None = None) -> list[dict[str, Any]]:
    """Internet bytes per device (or per address when the device is unknown) in a period."""
    return _rows(conn().execute(
        """SELECT mac, CASE WHEN mac IS NULL THEN ip END AS ip, MAX(ip) AS last_ip,
                  SUM(bytes_in) AS bytes_in, SUM(bytes_out) AS bytes_out, MIN(ts) AS first, MAX(ts) AS last
           FROM device_traffic WHERE ts >= ? AND ts < ? GROUP BY mac, CASE WHEN mac IS NULL THEN ip END""",
        (since, until if until is not None else time.time() + 1)))


def store_app_traffic(rows: list[dict[str, Any]]) -> int:
    """Hourly app totals; an hour read again (still filling up) replaces the earlier reading."""
    with _write_lock:
        c = conn()
        c.executemany("INSERT OR REPLACE INTO app_traffic(hour, mac, app, category, bytes_in, bytes_out) VALUES (?, ?, ?, ?, ?, ?)",
                      [(r["hour"], r["mac"], r["app"], r.get("category") or "", r["bytes_in"], r["bytes_out"]) for r in rows])
        c.commit()
    return len(rows)


def app_traffic(since: float, mac: str | None = None) -> list[dict[str, Any]]:
    """Totals per app (and device) in a period, biggest first."""
    q = """SELECT mac, app, category, SUM(bytes_in) AS bytes_in, SUM(bytes_out) AS bytes_out FROM app_traffic
           WHERE hour >= ?"""
    args: list[Any] = [since - 3600]
    if mac:
        q += " AND mac = ?"
        args.append(mac.lower())
    return _rows(conn().execute(q + " GROUP BY mac, app, category ORDER BY SUM(bytes_in) + SUM(bytes_out) DESC", args))


def switch_ports_since(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM switch_ports WHERE ts >= ? ORDER BY ts", (since,)))


def device_traffic_history(since: float, mac: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT ts, secs, ip, mac, bytes_in, bytes_out FROM device_traffic WHERE ts >= ?", [since]
    if mac:
        q += " AND mac = ?"
        args.append(mac.lower())
    return _rows(conn().execute(q + " ORDER BY ts", args))


def daily_traffic(since_day: str, mac: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT * FROM daily_device_traffic WHERE day >= ?", [since_day]
    if mac:
        q += " AND mac = ?"
        args.append(mac.lower())
    return _rows(conn().execute(q + " ORDER BY day", args))


def meta_get(key: str) -> str | None:
    row = conn().execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def meta_set(key: str, value: str) -> None:
    with _write_lock:
        c = conn()
        c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
        c.commit()


def device_normals_get() -> dict[str, dict[str, Any]]:
    """Learned normals per device (D-40), as stored by the hourly learn."""
    return {r["mac"]: {**json.loads(r["data"] or "{}"), "updated": r["updated"]}
            for r in conn().execute("SELECT mac, updated, data FROM device_normals")}


def device_normals_put(normals: dict[str, dict[str, Any]], now: float) -> None:
    """Replace all stored normals."""
    with _write_lock:
        c = conn()
        c.execute("DELETE FROM device_normals")
        c.executemany("INSERT INTO device_normals(mac, updated, data) VALUES (?, ?, ?)",
                      [(m, now, json.dumps(n)) for m, n in normals.items()])
        c.commit()


def station_samples_thin(since: float, step: int = 600) -> list[dict[str, Any]]:
    """About one station reading per device per ``step`` seconds (polls are ~1 minute apart), for learning."""
    return _rows(conn().execute(
        "SELECT ts, mac, unit, band, rssi FROM station_samples WHERE ts >= ? AND (CAST(ts AS INTEGER) % ?) < 70",
        (since, step)))


def link_rates_since(since: float, until: float) -> Iterator[dict[str, Any]]:
    """Every reading with a link speed, by device then time. Yields rows: a week is too many to hold in memory."""
    for r in conn().execute(
            """SELECT ts, mac, unit, band, rssi, tx_rate FROM station_samples
               WHERE ts >= ? AND ts < ? AND tx_rate > 0 ORDER BY mac, ts""", (since, until)):
        yield dict(r)


def daily_summary(since_day: str, mac: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT * FROM daily_device_summary WHERE day >= ?", [since_day]
    if mac:
        q += " AND mac = ?"
        args.append(mac.lower())
    return _rows(conn().execute(q + " ORDER BY day", args))


# ---------------------------------------------------------------- discovery

def merge_names(mac: str, names: dict[str, str]) -> None:
    """Record names per source (SVC-03) without touching the router/DHCP name or the user's name."""
    d = device(mac)
    if not d:
        return
    cur = json.loads(d.get("names") or "{}")
    cur.update({k: v for k, v in names.items() if v})
    fields: dict[str, Any] = {"names": json.dumps(cur, sort_keys=True)}
    if not d.get("name"):
        for src in ("mdns", "netbios", "dhcp", "ssdp", "dns"):
            if cur.get(src):
                fields["name"], fields["name_src"] = cur[src], src
                break
    set_device_fields(mac, **fields)


def set_device_fields(mac: str, **fields: Any) -> None:
    """Update detected fields of an existing device (None values are written)."""
    if not fields:
        return
    with _write_lock:
        c = conn()
        c.execute(f"UPDATE devices SET {', '.join(f'{k} = ?' for k in fields)} WHERE mac = ?", (*fields.values(), mac.lower()))
        c.commit()


def device_by_ip(ip: str) -> dict[str, Any] | None:
    r = conn().execute("SELECT * FROM devices WHERE ip = ? ORDER BY last_seen DESC LIMIT 1", (ip,)).fetchone()
    return dict(r) if r else None


def record_ports(mac: str, ip: str, found: list[dict[str, Any]], scanned: list[int], proto: str,
                 now: float) -> list[dict[str, Any]]:
    """Store a scan result; returns open/close changes (PRT-03)."""
    mac = mac.lower()
    changes = []
    c = conn()
    before = {r["port"]: dict(r) for r in c.execute("SELECT * FROM ports WHERE mac = ? AND proto = ?", (mac, proto))}
    first_scan = not before
    with _write_lock:
        for f in found:
            old = before.get(f["port"])
            if not old or not old["open"]:
                changes.append({"kind": "port_opened", "port": f["port"], "proto": proto, "service": f.get("service"),
                                "first_scan": first_scan})
            c.execute("""INSERT INTO ports(mac, proto, port, ip, service, banner, title, risk, first_seen, last_seen, open)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                         ON CONFLICT(mac, proto, port) DO UPDATE SET ip = excluded.ip, service = excluded.service,
                           banner = COALESCE(excluded.banner, banner), title = COALESCE(excluded.title, title),
                           risk = excluded.risk, last_seen = excluded.last_seen, open = 1""",
                      (mac, proto, f["port"], ip, f.get("service"), f.get("banner"), f.get("title"), f.get("risk"), now, now))
        open_now = {f["port"] for f in found}
        for port, old in before.items():
            if old["open"] and port in scanned and port not in open_now:
                c.execute("UPDATE ports SET open = 0 WHERE mac = ? AND proto = ? AND port = ?", (mac, proto, port))
                changes.append({"kind": "port_closed", "port": port, "proto": proto, "service": old.get("service")})
        c.execute("UPDATE devices SET ports_scanned = ? WHERE mac = ?", (now, mac))
        for ch in changes:
            c.execute("INSERT INTO inventory_events(ts, mac, kind, detail) VALUES (?, ?, ?, ?)",
                      (now, mac, ch["kind"], json.dumps(ch)))
        c.commit()
    return changes


def open_ports(mac: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT * FROM ports WHERE open = 1", []
    if mac:
        q += " AND mac = ?"
        args.append(mac.lower())
    return _rows(conn().execute(q + " ORDER BY mac, port", args))


def inventory_events(since: float, mac: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT * FROM inventory_events WHERE ts >= ?", [since]
    if mac:
        q += " AND mac = ?"
        args.append(mac.lower())
    out = _rows(conn().execute(q + " ORDER BY ts DESC", args))
    for e in out:
        e["detail"] = json.loads(e["detail"] or "{}")
    return out


def add_inventory_event(ts: float, mac: str, kind: str, detail: dict[str, Any]) -> None:
    with _write_lock:
        c = conn()
        c.execute("INSERT INTO inventory_events(ts, mac, kind, detail) VALUES (?, ?, ?, ?)",
                  (ts, mac.lower(), kind, json.dumps(detail)))
        c.commit()


# ---------------------------------------------------------------- DNS lookups (Pi-hole)

def store_dns_usage(clients: list[dict[str, Any]], totals: list[dict[str, Any]]) -> None:
    """Pi-hole returns the last 24 h each time; the newest 10 minutes are still filling up, so rows are replaced.
    The device is the one using the address when the row was first stored."""
    macs = {d["ip"]: d["mac"] for d in sorted(devices(), key=lambda d: d["last_seen"] or 0) if d.get("ip")}
    with _write_lock:
        c = conn()
        c.executemany("""INSERT INTO dns_clients(ts, ip, mac, queries) VALUES (?, ?, ?, ?)
                         ON CONFLICT(ts, ip) DO UPDATE SET queries = excluded.queries, mac = COALESCE(mac, excluded.mac)""",
                      [(r["ts"], r["ip"], macs.get(r["ip"]), r["queries"]) for r in clients if r["queries"]])
        c.executemany("INSERT OR REPLACE INTO dns_totals(ts, queries, blocked) VALUES (?, ?, ?)",
                      [(r["ts"], r["queries"], r["blocked"]) for r in totals])
        c.commit()


def dns_usage(now: float, days: int = 7) -> list[dict[str, Any]]:
    """Per device: lookups in the last hour, and in each whole hour before it since the device was first counted."""
    per: dict[tuple[str | None, str], dict[int, int]] = {}
    for r in conn().execute("""SELECT mac, CASE WHEN mac IS NULL THEN ip END AS k, MAX(ip) AS ip,
                                      CAST((? - ts) / 3600 AS INTEGER) AS ago, SUM(queries) AS n
                               FROM dns_clients WHERE ts > ? AND ts <= ? GROUP BY mac, k, ago""",
                            (now + 300, now - days * 86400, now + 300)):
        per.setdefault((r["mac"], r["ip"]), {})[r["ago"]] = r["n"]
    return [{"mac": mac, "ip": ip, "last_hour": h.get(0, 0), "hourly": [h.get(k, 0) for k in range(1, max(h) + 1)]}
            for (mac, ip), h in per.items()]


def dns_top(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("""SELECT mac, MAX(ip) AS ip, SUM(queries) AS queries FROM dns_clients WHERE ts >= ?
                                   GROUP BY mac, CASE WHEN mac IS NULL THEN ip END ORDER BY queries DESC""", (since,)))


def dns_history(since: float, mac: str) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT ts, SUM(queries) AS queries FROM dns_clients WHERE ts >= ? AND mac = ? GROUP BY ts ORDER BY ts",
                                (since, mac)))


def dns_totals(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM dns_totals WHERE ts >= ? ORDER BY ts", (since,)))


# ---------------------------------------------------------------- powerline

def store_plc(adapters: list[dict[str, Any]], rates: list[dict[str, Any]], now: float) -> None:
    with _write_lock:
        c = conn()
        for a in adapters:
            c.execute("""INSERT INTO plc_adapters(mac, ip, name, product, firmware, attached_to_router, bridged, last_seen)
                         VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                         ON CONFLICT(mac) DO UPDATE SET ip = excluded.ip, name = excluded.name, product = excluded.product,
                           firmware = excluded.firmware, attached_to_router = excluded.attached_to_router,
                           bridged = excluded.bridged, last_seen = excluded.last_seen""",
                      (a["mac"], a.get("ip"), a.get("name"), a.get("product"), a.get("firmware"),
                       1 if a.get("attached_to_router") else 0, json.dumps(a.get("bridged") or []), now))
        c.executemany("INSERT INTO plc_rates(ts, src, dst, tx_mbps, rx_mbps) VALUES (?, ?, ?, ?, ?)",
                      [(now, r["src"], r["dst"], r["tx_mbps"], r["rx_mbps"]) for r in rates])
        c.commit()


def plc_adapters() -> list[dict[str, Any]]:
    out = _rows(conn().execute("SELECT * FROM plc_adapters ORDER BY attached_to_router DESC, name"))
    for a in out:
        a["bridged"] = json.loads(a["bridged"] or "[]")
    return out


def plc_latest_rates() -> list[dict[str, Any]]:
    return _rows(conn().execute(
        "SELECT r.* FROM plc_rates r JOIN (SELECT MAX(ts) AS ts FROM plc_rates) m ON r.ts = m.ts ORDER BY src, dst"))


def plc_rate_history(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM plc_rates WHERE ts >= ? ORDER BY ts", (since,)))


# ---------------------------------------------------------------- monitors

def ping_minutes(since: float, target: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT * FROM ping_minutes WHERE ts >= ?", [since]
    if target:
        q += " AND target = ?"
        args.append(target)
    return _rows(conn().execute(q + " ORDER BY ts", args))


def speed_tests(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM speed_tests WHERE ts >= ? ORDER BY ts", (since,)))


def iface_counters_since(since: float, unit: str | None = None) -> list[dict[str, Any]]:
    """All counters since ``since`` (a day is ~300k rows on a big mesh: pass ``unit`` where you can)."""
    if unit:
        return _rows(conn().execute("SELECT * FROM iface_counters WHERE unit = ? AND ts >= ? ORDER BY ts", (unit, since)))
    return _rows(conn().execute("SELECT * FROM iface_counters WHERE ts >= ? ORDER BY ts", (since,)))


def iface_first_last(since: float) -> list[dict[str, Any]]:
    """The first and last counter sample per unit and interface since ``since`` (for errors over the period)."""
    c = conn()
    # Interfaces present now (the last hour), then two index seeks each: far cheaper than grouping a day of rows.
    last = c.execute("SELECT MAX(ts) FROM iface_counters").fetchone()[0]
    if last is None:
        return []
    pairs = c.execute("SELECT DISTINCT unit, iface FROM iface_counters WHERE ts >= ?", (max(since, last - 3600),)).fetchall()
    out: list[dict[str, Any]] = []
    for unit, iface in pairs:
        for order in ("ASC", "DESC"):
            out += _rows(c.execute(
                f"""SELECT * FROM iface_counters WHERE unit = ? AND iface = ? AND ts >= ? AND rx_errs IS NOT NULL
                    ORDER BY ts {order} LIMIT 1""", (unit, iface, since)))
    out.sort(key=lambda r: r["ts"])
    return out


def throughput_counters(since: float, wan_ifaces: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Byte counters for the traffic graphs only: internet ports and MediaTek radios (not VLANs or uplinks).

    ``wan_ifaces``: the router's physical internet port (e.g. eth1), read alongside ppp0.
    """
    wan = sorted({"ppp0", "eth0", *[w for w in wan_ifaces if w]})
    return _rows(conn().execute(
        f"""SELECT ts, unit, iface, rx_bytes, tx_bytes, rx_packets, tx_packets FROM iface_counters
           WHERE ts >= ? AND (iface IN ({', '.join('?' for _ in wan)})
                 OR ((iface LIKE 'ra%' OR iface LIKE 'at%') AND iface NOT LIKE '%.%'))
           ORDER BY ts""", (since, *wan)))


def unit_restarts(since: float) -> list[dict[str, Any]]:
    """Each time a unit's uptime went down (D-50): ``unit``, ``boot`` (sample time minus the new uptime), ``seen``."""
    rows = conn().execute(
        """SELECT unit, ts, uptime_s FROM (
             SELECT unit, ts, uptime_s, LAG(uptime_s) OVER (PARTITION BY unit ORDER BY ts) AS prev
             FROM unit_samples WHERE ts >= ? AND uptime_s IS NOT NULL)
           WHERE uptime_s < prev - 60 ORDER BY ts""", (since,)).fetchall()
    return [{"unit": r[0], "boot": r[1] - r[2], "seen": r[1]} for r in rows]


def radio_counters_since(since: float) -> list[dict[str, Any]]:
    """Raw frame counters per radio (MediaTek units), for error rates over a recent window (D-48)."""
    out = []
    for r in _rows(conn().execute("SELECT ts, unit, iface, band, data FROM radio_samples WHERE ts >= ? ORDER BY ts", (since,))):
        d = json.loads(r.pop("data") or "{}")
        if d.get("tx_success") is not None:
            out.append({**r, **{k: d.get(k) for k in ("tx_success", "tx_fail", "rx_success", "rx_crc")}})
    return out


def radio_samples_since(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute(
        "SELECT ts, unit, iface, band, tx_fail_pct, rx_crc_pct, temperature, noise FROM radio_samples WHERE ts >= ? ORDER BY ts",
        (since,)))


def host_lan_since(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM host_lan WHERE ts >= ? ORDER BY ts", (since,)))


def air_scan_since(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM air_scan WHERE ts >= ? ORDER BY ts", (since,)))


def air_scan_latest() -> list[dict[str, Any]]:
    return _rows(conn().execute(
        "SELECT * FROM air_scan WHERE ts = (SELECT MAX(ts) FROM air_scan) ORDER BY band, channel, signal_pct DESC"))


def add_speed_tests(rows: list[dict[str, Any]]) -> int:
    """Insert results not already stored (same location and time to the second)."""
    n = 0
    with _write_lock:
        c = conn()
        for r in rows:
            if c.execute("SELECT 1 FROM speed_tests WHERE COALESCE(location, 'pc') = ? AND ABS(ts - ?) < 1",
                         (r.get("location") or "pc", r["ts"])).fetchone():
                continue
            keys = [k for k in ("ts", "server", "down_mbps", "up_mbps", "idle_ms", "down_loaded_ms", "up_loaded_ms",
                                "grade", "trigger", "error", "location") if k in r]
            c.execute(f"INSERT INTO speed_tests({', '.join(keys)}) VALUES ({', '.join('?' for _ in keys)})",
                      [r[k] for k in keys])
            n += 1
        c.commit()
    return n


def unit_samples_since(since: float, unit: str | None = None) -> list[dict[str, Any]]:
    q, args = "SELECT * FROM unit_samples WHERE ts >= ?", [since]
    if unit:
        q += " AND unit = ?"
        args.append(unit)
    return _rows(conn().execute(q + " ORDER BY ts", args))


def conn_samples_since(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM conn_samples WHERE ts >= ? ORDER BY ts", (since,)))


# ---------------------------------------------------------------- issues the user chose to hide

def hidden_issues() -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM hidden_issues ORDER BY hidden_at DESC"))


def set_issue_hidden(rule: str, subject: str, hidden: bool, title: str | None = None) -> None:
    with _write_lock:
        c = conn()
        if hidden:
            c.execute("INSERT OR REPLACE INTO hidden_issues(rule, subject, hidden_at, title) VALUES (?, ?, ?, ?)",
                      (rule, subject, time.time(), title))
        else:
            c.execute("DELETE FROM hidden_issues WHERE rule = ? AND subject = ?", (rule, subject))
        c.commit()


# ---------------------------------------------------------------- ESP32 probes

_PROBE_JSON = ("info", "env", "air")


def upsert_probe(pid: str, **fields: Any) -> None:
    cols = {k: v for k, v in fields.items() if v is not None}
    with _write_lock:
        c = conn()
        c.execute("INSERT OR IGNORE INTO probes(id) VALUES (?)", (pid,))
        if cols:
            c.execute(f"UPDATE probes SET {', '.join(f'{k} = ?' for k in cols)} WHERE id = ?", (*cols.values(), pid))
        c.commit()


def _probe_row(p: dict[str, Any]) -> dict[str, Any]:
    for k in _PROBE_JSON:
        try:
            p[k] = json.loads(p.get(k) or "null")
        except ValueError:
            p[k] = None
    return p


def probes() -> list[dict[str, Any]]:
    return [_probe_row(p) for p in _rows(conn().execute("SELECT * FROM probes ORDER BY room, id"))]


def probe(pid: str) -> dict[str, Any] | None:
    r = _rows(conn().execute("SELECT * FROM probes WHERE id = ?", (pid,)))
    return _probe_row(r[0]) if r else None


def delete_probe(pid: str) -> None:
    with _write_lock:
        c = conn()
        c.execute("DELETE FROM probes WHERE id = ?", (pid,))
        c.commit()


def probe_aps_since(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM probe_aps WHERE ts >= ? ORDER BY ts", (since,)))


def probe_clients_since(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM probe_clients WHERE ts >= ? ORDER BY ts", (since,)))


# ---------------------------------------------------------------- issue history (new / ongoing / resolved)

def esp_devices() -> dict[str, dict[str, Any]]:
    """mac -> the latest reading of each device in ESP Fleet."""
    return {r["mac"]: {**json.loads(r["data"]), "mac": r["mac"], "seen": r["seen"]}
            for r in _rows(conn().execute("SELECT * FROM esp_devices"))}


def put_esp_devices(devices: dict[str, dict[str, Any]]) -> None:
    """Replace the list: a device removed from ESP Fleet goes, and its samples stay until they are too old."""
    with _write_lock:
        c = conn()
        c.execute("DELETE FROM esp_devices")
        c.executemany("INSERT INTO esp_devices(mac, seen, data) VALUES (?, ?, ?)",
                      [(m, d["seen"], json.dumps(d)) for m, d in devices.items()])
        c.commit()


def esp_samples_since(since: float, mac: str | None = None) -> list[dict[str, Any]]:
    return _rows(conn().execute(f"SELECT * FROM esp_samples WHERE ts >= ?{' AND mac = ?' if mac else ''} ORDER BY ts",
                                (since, mac) if mac else (since,)))


def log_issues(current: list[dict[str, Any]], now: float) -> dict[tuple[str, str], dict[str, Any]]:
    """Record which issues are present now; mark ones that disappeared as resolved. Returns the log by key."""
    keys = {(i["rule"], str(i.get("subject"))): i for i in current if i["severity"] != "info"}
    with _write_lock:
        c = conn()
        for (rule, subj), i in keys.items():
            c.execute("""INSERT INTO issue_log(rule, subject, title, severity, first_seen, last_seen, resolved_at)
                         VALUES (?, ?, ?, ?, ?, ?, NULL)
                         ON CONFLICT(rule, subject) DO UPDATE SET title = excluded.title, severity = excluded.severity,
                           last_seen = excluded.last_seen,
                           first_seen = CASE WHEN issue_log.resolved_at IS NOT NULL THEN excluded.first_seen ELSE issue_log.first_seen END,
                           resolved_at = NULL""", (rule, subj, i["title"], i["severity"], now, now))
        for rule, subj in [tuple(r) for r in c.execute("SELECT rule, subject FROM issue_log WHERE resolved_at IS NULL")]:
            if (rule, subj) not in keys:
                c.execute("UPDATE issue_log SET resolved_at = ? WHERE rule = ? AND subject = ?", (now, rule, subj))
        c.execute("DELETE FROM issue_log WHERE resolved_at IS NOT NULL AND resolved_at < ?", (now - 30 * 86400,))
        c.commit()
    return {(r["rule"], r["subject"]): r for r in _rows(conn().execute("SELECT * FROM issue_log"))}


def issue_log_open() -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM issue_log WHERE resolved_at IS NULL ORDER BY first_seen DESC"))


def resolved_issues(since: float) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM issue_log WHERE resolved_at >= ? ORDER BY resolved_at DESC", (since,)))


# ---------------------------------------------------------------- changes the user marked

def add_change(ts: float, note: str) -> int:
    with _write_lock:
        c = conn()
        cur = c.execute("INSERT INTO changes(ts, note) VALUES (?, ?)", (ts, note))
        c.commit()
        return int(cur.lastrowid)


def changes(since: float = 0) -> list[dict[str, Any]]:
    return _rows(conn().execute("SELECT * FROM changes WHERE ts >= ? ORDER BY ts DESC", (since,)))


def delete_change(cid: int) -> None:
    with _write_lock:
        c = conn()
        c.execute("DELETE FROM changes WHERE id = ?", (cid,))
        c.commit()


def events_count(since: float, until: float, kinds: list[str]) -> int:
    q = f"SELECT COUNT(*) FROM events WHERE ts >= ? AND ts < ? AND kind IN ({', '.join('?' for _ in kinds)})"
    return conn().execute(q, (since, until, *kinds)).fetchone()[0]
