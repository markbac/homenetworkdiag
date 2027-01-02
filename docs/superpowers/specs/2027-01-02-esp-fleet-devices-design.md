# ESP32 connections from ESP Fleet: design

Approved 2027-01-02. MeshLens side only; the format is agreed with ESP Fleet in "What ESP Fleet sends" below.

## Why

The routers say how they see an ESP32, but not how the ESP32 sees them: which routers it hears in its place, how long the
gateway takes to answer it, why it lost its connection. The EspFleet library (2.2) measures all of that.

## Goals

- New ESP32 devices appear without set-up in MeshLens, and get no extra requests.
- Per device: signal, ping and loss to the gateway, drops, changes of router, restarts.
- An issue when a device stays on a weak router although it hears a much stronger one.
- What each place hears of each router, and Zigbee/Thread channels beside the Wi-Fi channels.

Not goals: changing anything on a device; advice on Zigbee channels; replacing the ESP32 probes.

## Approaches

1. **Read ESP Fleet (chosen).** Devices already check in there every 30 seconds, signed. One service owns the data, others use it.
   Needs the connection details in the check-in, and nothing new arrives while ESP Fleet is down.
2. Read each device (`/api/status`, found by mDNS). Needs only MeshLens, but is an extra request per device and trusts any
   device that announces itself. This was the first choice, and the user changed it.
3. Extend the probe collector. It is built around pairing each probe.

## What ESP Fleet sends

`GET <address>/api/connections` with `Authorization: Bearer <key>`: `{"devices": [...]}`, each with `id` (the Wi-Fi MAC without
colons), `name`, `project`, `version`, `library`, `chip`, `ip`, `age` (seconds since its check-in), `uptime`, `reset`, `rssi`,
`bssid`, `channel`, `link`, `radio` and `radio_age`. `link` and `radio` are those of section 6 of the ESP32 device standard, or null.

## Design

- `collectors/espfleet.py` asks every 5 minutes. No redirects, at most 1 MB and 64 devices; each value is checked, and a bad one left out.
- **Events** (`fleet_drop`, `fleet_rejoin`, `fleet_router`, `fleet_restart`) come from comparing with the reading before. Their own kinds, so the
  routers' disconnects aren't counted twice. The first reading only sets a baseline.
- **Restarts** reset the counters. The uptime also starts again at 0 after 2^32 ms (49.7 days): that is not a restart.
- **Issue `weak_router`**: the device's router is at or below `weak_rssi_dbm`, and another unit at least 10 dB stronger (or
  `sticky_margin_db` when that is more), from a router list under 30 minutes old, for 30 minutes. The library itself moves at
  10 dB, so less than that is no fault.
- **Probes**: the C5 probe is also an EspFleet device. Its probe name ends in the last half of its MAC, which ties the two.
- **Channel plan**: the router lists are not used in it. They hold only your own network, so they would look like a survey that
  found no neighbours.
- **Shown** on Router → ESP devices, in the device's own graphs, and as an export dataset.
