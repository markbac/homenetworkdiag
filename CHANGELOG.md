# Changelog

## Unreleased

- **ESP32 devices, as they see it** (Router → ESP devices): signal, ping to the router, lost connections with the reason, rejoins because nothing
  got through, changes of router and restarts, read from ESP Fleet every 5 minutes. Also what each place hears of each router, and Zigbee and Thread channels beside
  your Wi-Fi channels. Off until you enter ESP Fleet's address and key in Settings; needs EspFleet library 2.2 on the devices.
- **Stays on a weak router**: reported when an ESP32 device has a weak signal for 30 minutes although it hears another unit at least 10 dB stronger.
- **Mesh structure on the Topology tab**: the mesh units on their own, with the unit each connects through, its bands and signal, and
  its device count. A unit with a fixed uplink shows whether it is using it, and is flagged there and on the diagram when it is not.
- **Problems caused by a restart are grouped with it**: devices dropping off a unit during the scheduled restart or a firmware
  update are shown as expected (info), not as high issues. Problems at an unexpected restart appear in one insight with it.
- **Restarts sorted by cause**: restarts at the reboot schedule (read from the units, or learned after three weeks), during firmware
  updates or after a restart request are expected and no longer raise issues. Restarts nothing explains are reported as *restarted
  unexpectedly*, with how many there were in the last 30 days.
- **Cleaner latency findings**: minutes when MeshLens's own scans or full router poll run are left out, and an internet spike only
  counts against your ISP when the router answered normally in the same minute. Slow minutes on the way to the router are reported as
  *Lag between the MeshLens server and the router*, naming the mesh unit that stayed fast (the delay is past it).
- **Radio errors over the last 6 hours** instead of since the unit last restarted, shown next to the old figure with whether it is
  getting worse.
- **Devices with the same name are told apart** in issue titles by the end of their address, e.g. two phones of one model.
- **DNS checks**: a lookup at each of your DNS servers every 15 seconds, on the Tests and Graphs tabs, with a public server to compare
  with. Reported when lookups keep failing or stay slow while the router and the internet are fine. On by default.
- **Pi-hole**: lookups per device and the share blocked, read every 5 minutes (v6 and v5; counts only, never the names). *Top DNS users*
  on the Graphs tab, a graph per device, an export dataset, and an issue when a device suddenly makes far more lookups than usual.
- **Second DHCP server**: checked hourly without taking an address. List your own under Settings → Network.
- **Address conflicts**: two devices going back and forth on one address, or another device answering for the router's address.
- **Works on any network from the first start**: the router and subnet start as those of the network MeshLens is on, instead of fixed
  addresses. Saved settings are not changed. `deploy.ps1` takes any host (`-HostName`, or set `MESHLENS_HOST`).
- **Phone messages through Home Assistant** (Settings → Phone messages, all off by default): a daily summary from 08:07 with the health
  score and top three problems, and alerts when a mesh unit or a device you watch stops answering, or a watched device is far slower
  than usual. No alerts from 22:00 to 07:30.
- **Home Assistant events** (optional) for channel changes, many devices dropping at once, and high-severity issues starting or clearing.
- **One entry per problem on the Overview**: issues with the same cause are grouped, with the likely cause, what to do first and the
  issues behind it. The five that matter most are shown; the Analysis tab still lists everything.
- **2.4 GHz interference**: noticed when two or more devices on one unit fall to a quarter of their usual speed at the same time with
  their signal unchanged.
- **Far slower than usual**: noticed for devices that stay put and devices you watch. Usual speeds are learned from the last 7 days.
- **Channel plan without a survey**: when nothing has been heard (e.g. MeshLens on a server without Wi-Fi) it says so instead of
  naming channel 1 as the quietest, and raises no 2.4 GHz channel issue. Radar advice for 5 GHz still works.
- **False "Protected management frames differ" issue**: the setting is no longer compared where it belongs to the hidden network
  between mesh units rather than to a network your devices join.
- **Show MeshLens on a wall board**: Settings → Web interface → *Pages allowed to show MeshLens inside them*. List the board's
  address (e.g. `http://board.example.uk`) and it can show MeshLens as one of its screens. Empty (the default) keeps every
  other page from framing MeshLens.
- **Neutralino look**: the dashboard uses the Neutralino UI kit shared with the other apps. A new header with the
  MeshLens logo, the ◐ **Appearance** button (light or dark, colour, spacing; remembered in that browser) and the Neutralino
  mark top right, which shows About: the version and its release date, a Help button and *More about this app*. Seafoam colours; tabs and the settings menu are bold with the open one filled in.
  Charts redraw in the new colours when you switch. On a phone the Report and Phone buttons are left out of the header.
  The printable report keeps its own light look.
- **Page layout** (UI kit 1.2.0): the header lines up with the page in the kit's centred column, and on a phone the tabs
  are behind a ☰ button instead of scrolling sideways.
- **No password at home** (optional): untick Settings → Web interface → *Ask for the password at home too* and the dashboard
  opens without a login from your own subnets, and still asks from anywhere else. Visitors through a tunnel or reverse proxy
  reach MeshLens from a home address, so the name used, the forwarding headers and the address must all say "home".

## 0.9.4 — 26 November 2026

- **PDF report**: 📄 Report (top right) opens a printable report of the whole network (health, issues with what to try,
  every router and mesh unit with firmware, channels, radio health and ports, the network diagram on a landscape page,
  all the graphs, every device grouped by unit, stability, speed tests, changes, powerline and probes). Choose the period
  and which devices to list, then Save as PDF from the browser's print window.
- **Internet traffic counted correctly** (#17): the Internet traffic graph and the diagram's "now ↓/↑" use the router's
  physical internet port (eth1 on the BT8) with Ethernet/PPPoE headers taken off, instead of `ppp0`. With hardware acceleration,
  ppp0 missed almost everything: a 200 MB download added 0.4 MB to it and 212 MB to eth1. The note under the graph says
  which counter is used. Older history is redrawn from eth1 too.
- **Top internet users** (#18): how much each device downloaded and uploaded in the period (Graphs tab), its internet use in
  its own graphs, daily totals kept for 12 months, new **internet** and **internet_daily** export datasets, and an info note
  when one device uses most of the line for an hour. Estimates from the router's connection table.
- **Data used for devices on BD4 units** (#19): byte counters per station now come from `apstats`, so the device graphs'
  "Data used over Wi-Fi" works on Qualcomm units too.
- **ASUS Traffic Analyzer** (#20): if you have turned it on in the router, each device's graphs list the apps it used.
  MeshLens never turns it on; Help explains the trade-off.
- **Traffic inside the house per switch port** (#21): UniFi switches (through the controller; with which devices are on
  each port) and TP-Link Easy Smart switches (packets per port), every 5 minutes, with errors reported like router port
  errors. A device on a UniFi port gets a "Traffic at its switch port" graph.

## 0.9.3 — 20 November 2026

- **Updates are marked as changes automatically**: when MeshLens is updated, and when a mesh unit's firmware changes, a change
  is recorded (Settings → Changes you made), drawn on every graph and compared before / after like the ones you mark.
  The first start of 0.9.3 only remembers the version, so updates are recorded from the next one on.

## 0.9.2 — 20 November 2026

- **Lower CPU use**: the analysis is about five times faster (new indexes for band history and interface counters; errors
  per port read from the first and last sample instead of a day of rows), runs one at a time with callers sharing the result,
  and is kept for a minute (the tray icon reuses one up to 5 minutes old). The Graphs tab reads only the counters it draws and
  is cached for a minute. The first start after updating builds two indexes, which takes a few seconds.
- **Clickable addresses in issues**: a MAC in an issue opens that device, or the Router page when it is one of your own units;
  an address never seen on your network explains whether it is private (randomised) or maker-assigned.
- **Probe alerts recognise your own units**: disconnect floods sent by one of your mesh units are marked low and explained as
  steering or roaming (or a device that keeps talking to a unit it is no longer joined to), not an attack.
- **Click a graph to enlarge it** in a pop-up (Esc or a click outside closes it).

## 0.9.1 — 19 November 2026

- **Guidance in the app**: every issue links to step-by-step instructions for the ASUS web UI and app (fixed channel, 2.4 GHz
  channel, Smart Connect rule, binding a device, PMF, firmware, removing a loop, Ethernet backhaul, roaming assistant, IGMP
  snooping, QoS, turning off a Pi's Wi-Fi, watching devices), says how to check the fix worked, and links to the page to act on.
- **Glossary** in Help (backhaul, band steering, BSS load, bufferbloat, DFS, dBm, kick, loop, PMF, PMKID, powerline, probe, roam).
- **Issue list**: repeated issues for the same device are grouped (×N, with the times); issues are marked **new** for their first
  day and listed as **resolved** once not seen for a day; a loading indicator while the analysis runs.
- **Mark a change** (Overview) with a before/after comparison (Settings → Changes you made) and markers on every graph.
- **Setup checklist** (Settings, and on the Overview while anything is left).
- **Hidden issues** list in Settings, with "Show this again".
- **Key devices**: servers, switches, hubs and powerline adapters that aren't watched are suggested (one click to watch them all).
- Help for the device page's "Where it was connected" (unit and band) graph; change markers on every graph.
- Fixed: pages wider than the screen on phones when a settings table had long values.

## 0.9.0 — 19 November 2026

- Dual-band MediaTek nodes (RT-AX57 Go): chip detection without `mwctl`, bands per unit (`rax` = 5 GHz there), interfaces from
  `iwconfig`, station table via `iwpriv get_mac_table` (unverified format, raw output kept), backhaul traffic per band.
- Channel plan for 5 GHz blocks and 2.4 GHz 1/6/11; radar incidents with devices dropped and pushed to 2.4 GHz.
- New issues: network loop behind powerline, stuck on 2.4 GHz, failed joins (status 53 / 30), dual-homed host, PMF and
  firmware mismatch, speed path changed, outdoor wander, mesh-wide restart, suspect name, channel plan, duplicate unit name.
- Hide an issue per device / unit; "Show hidden".
- ESP32 probes (c5-probe API 0.2.0): discovery, pairing, room, access points, air monitor, alerts, environment; Probes page.

## 0.8.1 and earlier

See the GitHub releases.
