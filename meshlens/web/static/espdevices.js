"use strict";
// Router → ESP devices: ESP32 devices in ESP Fleet, what each place hears of each router, and Zigbee/Thread beside Wi-Fi.

async function renderEspDevices() {
  const v = await api("/api/esp-devices"), st = v.status || {};
  if (routerSel !== "esp") return;
  const dash = '<span class="muted">–</span>', dbm = (r) => r == null ? dash : `<span class="${rssiClass(r)}">${esc(r)} dBm</span>`;
  const state = !v.enabled ? 'Not set up: enter ESP Fleet\'s address and key under <a href="#" data-goto="settings" data-set="espfleet">Settings → ESP Fleet</a>.'
    : st.error ? `<span class="warn">Can't read ESP Fleet: ${esc(st.error)}.</span>` : st.last_poll ? `Last read ${esc(ago(st.last_poll))}.` : "Not read yet.";
  const list = tbl(["Device", "Router", "Signal", "Gateway ping", "Pings lost", "Drops (24 h)", "Rejoins (24 h)", "Moves", "Last restart"], v.devices.map((d) => `
    <tr data-mac="${esc(d.mac)}" class="clickrow"><td><b>${esc(d.name)}</b> <span class="muted small">${esc(d.place !== d.name ? d.place : "")}</span>
        ${d.online ? "" : `<span class="pill warn">last heard ${esc(ago(d.seen))}</span>`}${d.probe ? ` <span class="pill">probe</span>` : ""}
        <div class="muted small">${esc([d.project, d.version, d.chip].filter(Boolean).join(" · "))}</div></td>
      <td>${esc(d.router) || dash}${d.band ? ` <span class="pill b${d.band === "5" ? "5" : "24"}">${esc(d.band)} GHz</span>` : ""}
        ${d.joined_for != null ? `<div class="muted small">for ${esc(fmtUptime(d.joined_for))}</div>` : ""}</td>
      <td>${dbm(d.rssi)}</td><td class="${pctClass(d.gateway_ms, 50, 200)}">${d.gateway_ms != null ? esc(d.gateway_ms) + " ms" : dash}</td>
      <td class="${pctClass(d.gateway_lost, 4, 15)}">${d.gateway_lost != null ? esc(d.gateway_lost) + "%" : dash}</td>
      <td class="${d.drops_24h ? "warn" : ""}">${d.details ? esc(d.drops_24h) : dash}${d.drops ? `<div class="muted small">${esc(d.drops)} since its restart${d.drop_reason ? `,<br>${esc(d.drop_reason.replaceAll("_", " ").toLowerCase())}` : ""}</div>` : ""}</td>
      <td class="${d.rejoins_24h ? "warn" : ""}">${d.rejoins != null ? esc(d.rejoins_24h) : dash}</td>
      <td>${d.moves != null ? esc(d.moves) : dash}</td>
      <td>${d.uptime != null ? esc(ago(d.seen - d.uptime)) : dash}<div class="muted small">${esc(d.reset)}</div></td></tr>`), "clickable");
  const heard = tbl(["Place", ...v.routers.map(esc), "Looked"], v.heard.map((h) => `<tr><td>${esc(h.place)}</td>
    ${v.routers.map((u) => { const c = h.cells[u]; return `<td>${c ? `${c.joined ? "<b>● " : ""}${dbm(c.rssi)}${c.joined ? "</b>" : ""} <span class="muted small">ch ${esc(c.channel ?? "?")}</span>` : dash}</td>`; }).join("")}
    <td class="muted small">${esc(ago(h.at))}</td></tr>`));
  const nets = (c) => c.networks.map((n) => `${esc({ zigbee: "Zigbee", thread: "Thread" }[n.kind] || "Unknown")} ${esc(n.name || n.pan)}
      <span class="muted small">${n.rssi != null ? esc(n.rssi) + " dBm, " : ""}heard in ${esc(n.heard_by.join(", "))}${n.open ? ", open to new devices" : ""}</span>`).join("<br>") || dash;
  const zigbee = tbl(["Channel", "Networks on it", "Noise", "Your Wi-Fi over it", "Neighbours' Wi-Fi over it"], v.zigbee.map((c) => `
    <tr><td><b>${esc(c.channel)}</b></td><td>${nets(c)}</td><td>${c.noise != null ? esc(c.noise) + " dBm" : dash}</td>
      <td class="${c.yours.length && c.networks.length ? "warn" : ""}">${c.yours.length ? "channel " + esc(c.yours.join(", ")) : dash}</td>
      <td>${v.wifi_surveyed ? esc(c.neighbours) : "?"}</td></tr>`));
  $("#router-body").innerHTML = `
  <div class="card"><h3>ESP32 devices <span class="muted small">their connection, as each device sees it</span> <button class="help" data-help="esp-devices">?</button></h3>
    <p class="muted small">${state} The devices report to ESP Fleet by themselves; MeshLens asks them nothing.</p>
    ${v.devices.length ? list : ""}</div>
  ${v.heard.length ? `<div class="card"><h3>What each place hears of each router</h3>${heard}
    <p class="muted small">● is the router it is on. A device looks 2 minutes after it starts, then every 6 hours, or every 10 minutes when its signal is weak.</p></div>` : ""}
  ${v.zigbee.length ? `<div class="card"><h3>Zigbee and Thread channels beside Wi-Fi <span class="muted small">2.4 GHz</span></h3>${zigbee}
    <p class="muted small">Last listened ${esc(ago(v.zigbee_at))}. Zigbee and Thread share 2.4 GHz with Wi-Fi: a network on a channel that your own Wi-Fi covers has to wait for it.
      Noise is the loudest any device measured, and nearer 0 is louder.</p></div>` : ""}`;
}
