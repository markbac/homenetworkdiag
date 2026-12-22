# Device normals, rough patches and the weekly report — design

Date: 2026-12-22. Approved by the user in conversation ("flag phones only if well above their normal, run with it";
"do all seven, run with it").

## Why

The issue list is dominated by things that are normal for the device: 38 open "keeps disconnecting" issues on
22 Dec, ~15 of them phones that simply roam, 9 a Roku TV that drops on a clock (every 2 h at :02), 13 a
smart gadget that has always been at -69 dBm. The same device gets a new issue every hour. Real trouble (the
user's Pixel 10 Pro hopping three units in 76 s on Sun 20 Dec 17:54 while the Garden unit was dropping pings)
is invisible in the noise. Wattson solved the same problem for energy: learn each thing's own normal, show
departures from it, say how sure it is, group repeats.

## Goals

1. Every device has a **kind**: mobile (phone, tablet, laptop, watch), fixed (TV, PC, console, speaker,
   streamer, printer), gadget (smart plug, bulb, sensor, ESP/lwIP), or unknown. Guessed from the user's type,
   the classified type, name and maker; the user can correct it on the device page.
2. Every device has a **normal**, learned from up to 28 days: disconnects per day (median and 90th
   percentile), rough patches per day, usual units and bands (share of readings), usual signal, usual hours
   online, the hours its rough patches happen. Stored, refreshed hourly; needs 7 days before it is used.
3. **Issues compare with the device's own normal.**
   - Mobile: no "keeps disconnecting", "weak signal" or "slow link" for ordinary roaming. Only flagged when
     well above its own normal (at least 3x its median and above its 90th percentile, and at least 2x the
     fixed threshold), as "X is dropping far more than usual".
   - Fixed and gadget: flagged as before, but as **one issue per device per rule** for the period (count,
     first, last, number of bursts), and marked "has been like this for N days (its normal)" with low severity
     when it matches its normal, medium when it is above it.
   - A **regular pattern** (bursts starting at the same minute past the hour, at least 4 times) is reported
     once, as "drops every N h at :MM: looks like a timer or scheduled check".
   - Fixed devices on a unit they normally don't use (< 10 % of their readings) for over an hour:
     "moved off its usual unit" (low).
4. **Paired addresses are one device.** Wi-Fi 7 multi-link phones use one address on the BT8 units and an
   adjacent one on the BD4 units (main router `apm1_mlo=1`). Randomised addresses that share the first five
   bytes, differ by one in the last, and carry the same host name are merged: events and samples are
   rewritten to the canonical address (the one seen most) before analysis; the device page lists both.
5. **Rough patches**: three or more joins within 2 minutes (merged when they touch). Per device, per period,
   with units and bands visited. Issue only when above the device's normal (mobile) or at all for fixed
   devices; the normal records the hours they usually happen ("mostly 17–19h").
6. **Leftover listings**: the same device listed by two units in the same poll for 3+ polls running, the
   old unit's connected time still rising. One issue per unit (low): "First Floor keeps listing devices after
   they leave (N times, longest 6 min)".
7. **Joined a struggling unit**: a join to a unit in a minute when MeshLens's pings to that unit lost >= 3 of
   30 or p95 > 150 ms. One issue per unit (medium when >= 5 in the period): names the devices and times.
8. **6 GHz edge**: a device on 6 GHz at <= -72 dBm that falls to 2.4 GHz within 10 minutes. One issue per
   unit (low) listing devices and times: 6 GHz from that unit doesn't reach where they are used.
9. **"What happened at…"**: device page, pick a time (default now), MeshLens writes the story for ±30 min:
   numbered steps in plain words (where it was, signal, moves, gaps, leftover listings, band falls), unit
   health at the time (ping loss/latency per unit), internet health, and a one-line headline. Rough patches
   and issue windows link to it. API `GET /api/devices/{mac}/story?at=<ts>&span=<s>`.
10. **Weekly report**: report page `/report?week=1`, linked from the Overview. Last 7 days vs the 7 before:
    network score, devices above their normal, worst devices, unit health (ping loss, reboots), rough
    patches by hour of day, new and resolved issues. Optional phone message through Home Assistant
    (`reports.weekly_notify`, a notify service name; uses the HA integration's existing URL and token);
    **off by default**, sent Monday 08:07 local, headline plus link.

## Non-goals

- No router changes (D-04 stands). Settings advice stays in words.
- No machine learning: medians, percentiles and counts only, explainable on screen.
- No alerts beyond the optional weekly message (D-19 amended, not dropped).

## Anti-goals

- A phone that is genuinely failing must not be hidden: "well above normal" still flags it.
- No issue may name a device without saying what was seen and when.
- The normal must not learn a fault as normal silently: when a fixed device's normal is itself bad, the
  issue stays (low) and says so.

## Approaches considered

1. **Per-device baselines stored in a table, rules consult them (chosen).** Hourly job learns from
   `daily_device_summary` and the last 14 days of samples/events; analysis reads the stored normals. Cheap at
   request time, explainable, survives restarts.
2. Compute normals on every analysis request. Simplest, but scans weeks of samples every 60 s cache miss on
   a Pi-class host; rejected.
3. Only change thresholds per kind (no learning). Fixes phones but not the Roku/gadget repeats or "far more
   than usual"; rejected as too shallow for what was asked.

## How it fits the code

- New pure modules: `meshlens/normals.py` (kind, address pairs, learn), `meshlens/episodes.py` (rough
  patches, leftover listings, struggling-unit joins, 6 GHz edge), `meshlens/story.py` (what happened at),
  `meshlens/weekly.py` (weekly report data). Pure functions over dicts, tested without a database, like
  `journeys.py`.
- `store/db.py`: table `device_normals(mac PRIMARY KEY, updated REAL, data TEXT)`; queries for the learning
  window; `daily_device_summary` gains `patches INTEGER` (added with ALTER, NULL for old days).
- `engine.py`: hourly learn in the loop; `_analyse` passes normals, pairs and pings to `analysis.analyse`;
  weekly message at most once per ISO week.
- `analysis.py`: flapping/weak/slow rules consult kind and normal; grouping; pattern; moved-off-unit; new
  rules from `episodes.py` added to the issue list.
- Web: device page gets kind selector, "Normal for this device" card, "What happened at…" box, rough patch
  list; report page gets the weekly mode; Overview links to it. Help entries for each new rule.
- Decision log: D-40 (normals and kinds), D-41 (paired addresses), D-42 (weekly report and optional HA
  message, amends D-19).

## Left to the builder

Exact wording, card layout within the existing UI kit, query shapes and indexes, test fixtures (use
anonymised slices of the live data shapes seen on 22 Dec).
